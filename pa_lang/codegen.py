"""LLVM IR generation for Pa (pure-Python IR builder, no llvmlite binary required).

Memory model: scalars are SSA values; FixedList / Vec / StackVec / @struct live in memory and are
handled by address. StackVec and Vec share the {T*, len, cap} header (StackVec's pointer targets an
entry-block alloca). .paw calls are lowered to marshaling stubs around runtime_bridge.c.
"""
from __future__ import annotations

import ast
from typing import Optional

from . import _ir as ir
from .codegen_builtin import FnGenBuiltinMixin
from .codegen_coll import FnGenCollMixin
from .codegen_expr import FnGenExprMixin
from .codegen_stmt import FnGenStmtMixin
from .codegen_types import (
    CSR, F32T, F64T, I1, I1T, I8, I8T, I32T, I64T, INT_SCALARS,
    PAARG, PARET, PTR, PTRT, RAII_NODE,
    TAG_BOOL, TAG_BUF, TAG_FLOAT, TAG_INT, TAG_STR, TAG_VOID,
    UNSIGNED, VEC, VIEW, VOIDT,
    CodegenError, PBuilder, ci, is_agg, is_int, is_view,
)
from .infer import FuncInferer, ModuleInfo, _decorators, const_value, analyze
from .stdlib_spec import STDLIB_PRIMITIVES, PrimSpec
from .types import (
    BOOL, BYTES_VIEW, F32, F64, I32, I64, LLVM_MATH_INTRINSICS,
    MATH_BINARY, MATH_TERNARY, MATH_UNARY, STR_VIEW, U8, U32, U64, UNKNOWN, VOID,
    FixedList, HandleT, Ptr, Scalar, Span, StackVec, StructT, Type, Vec,
    has_owned_field, has_view_field, is_csr, is_scalar_struct, resolve,
)


class ModuleGen:
    def __init__(self, tree: ast.Module, info: ModuleInfo, filename: str = "<mem>", shared: bool = False,
                 mode: str = "dev", bounds_check: bool = False):
        self.tree, self.info, self.shared, self.mode = tree, info, shared, mode
        self.check_bounds = (mode == "dev") or bounds_check
        self.m = ir.Module(name=filename)
        self.struct_cache: dict = {}
        self.strings: dict = {}
        self.bstrs: dict = {}
        self.fns: dict = {}
        self.dtors: dict = {}
        self.prims: dict = {}
        self.map_fns: dict = {}
        self.paw_used: set = set()
        self.stdlib_used: bool = False
        self.net_used: bool = False
        self.par_counter = 0
        d = lambda name, ret, args, va=False: ir.Function(self.m, ir.FunctionType(ret, args, var_arg=va), name)
        self.malloc = d("malloc", PTR, [I64T])
        self.realloc = d("realloc", PTR, [PTR, I64T])
        self.free = d("free", VOIDT, [PTR])
        self.alloc_checked = d("pa_alloc_checked", PTR, [I64T, I64T, I64T, PTR])
        self.realloc_checked = d("pa_realloc_checked", PTR, [PTR, I64T, I64T, I64T, PTR])
        self.raii_mark = d("pa_raii_mark", PTR, [])
        self.raii_push = d("pa_raii_push", VOIDT, [PTR, PTR])
        self.raii_push_dtor = d("pa_raii_push_dtor", VOIDT, [PTR, PTR, PTR])
        self.raii_restore = d("pa_raii_restore", VOIDT, [PTR])
        self.cli_init = d("pa_cli_init", VOIDT, [I32T, PTR])
        self.pa_zeroize = d("pa_zeroize", VOIDT, [PTR, I64T])
        self.pa_ct_eq = d("pa_ct_eq", I32T, [PTR, I64T, PTR, I64T])
        self.parallel_for = d("pa_parallel_for", VOIDT, [I64T, I64T, PTR, PTR])
        self.printf = d("printf", I32T, [PTR], True)
        self.memcmp = d("memcmp", I32T, [PTR, PTR, I64T])
        self.rt_fault = d("pa_rt_fault", VOIDT, [PTR, PTR, I64T, PTR])
        self.rt_index_fault = d("pa_rt_index_fault", VOIDT, [I64T, I64T, I64T, PTR])
        self.p_i64 = d("pa_print_i64", VOIDT, [I64T])
        self.p_u64 = d("pa_print_u64", VOIDT, [I64T])
        self.p_f64 = d("pa_print_f64", VOIDT, [F64T])
        self.p_bool = d("pa_print_bool", VOIDT, [I32T])
        self.p_str = d("pa_print_str", VOIDT, [PTR, I64T])
        self.p_sep = d("pa_print_sep", VOIDT, [])
        self.p_nl = d("pa_print_nl", VOIDT, [])
        self.memcpy = d("llvm.memcpy.p0.p0.i64", VOIDT, [PTR, PTR, I64T, I1])
        self.memset = d("llvm.memset.p0.i64", VOIDT, [PTR, I8, I64T, I1])
        self.memmove = d("llvm.memmove.p0.p0.i64", VOIDT, [PTR, PTR, I64T, I1])
        self.llvm_fabs = d("llvm.fabs.f64", F64T, [F64T])
        self.call_paw = d("pa_call_paw", VOIDT, [PTR, PTR, PTR, I32T, I32T, I32T, I32T, PTR])
        self.math_fns = {n: d(LLVM_MATH_INTRINSICS.get(n, n), F64T, [F64T]) for n in MATH_UNARY}
        self.math_fns.update({n: d(LLVM_MATH_INTRINSICS.get(n, n), F64T, [F64T, F64T]) for n in MATH_BINARY})
        self.math_fns.update({n: d(LLVM_MATH_INTRINSICS.get(n, n), F64T, [F64T, F64T, F64T]) for n in MATH_TERNARY})

    # ---- type lowering ----------------------------------------------
    def lt(self, t: Type, node=None) -> ir.Type:
        t = resolve(t)
        if t in (I32, U32): return I32T
        if t in (I64, U64): return I64T
        if t == U8: return I8
        if t == BOOL: return I1
        if t == F32: return F32T
        if t == F64: return F64T
        if t == VOID: return VOIDT
        if is_csr(t): return CSR
        if isinstance(t, (Vec, StackVec)): return VEC
        if isinstance(t, FixedList): return ir.ArrayType(self.lt(t.elem, node), t.n)
        if isinstance(t, (Ptr, HandleT)): return PTR
        if isinstance(t, Span) or t in (STR_VIEW, BYTES_VIEW): return VIEW
        if isinstance(t, StructT):
            if t.name not in self.struct_cache:
                self.struct_cache[t.name] = ir.LiteralStructType([self.lt(ft, node) for _, ft in t.fields])
            return self.struct_cache[t.name]
        raise CodegenError(f"cannot lower type '{t.fmt()}' (inference could not determine it)", node)

    def param_lt(self, t: Type, node=None) -> ir.Type:
        return PTR if is_agg(t) else self.lt(t, node)

    def cstr(self, s: str) -> ir.Value:
        if s not in self.strings:
            data = bytearray(s.encode("utf-8") + b"\0")
            g = ir.GlobalVariable(self.m, ir.ArrayType(I8, len(data)), f".str.{len(self.strings)}")
            g.global_constant, g.linkage = True, "private"
            g.initializer = ir.Constant(ir.ArrayType(I8, len(data)), data)
            g.type = PTR
            self.strings[s] = g
        return self.strings[s]

    def cbytes(self, raw: bytes) -> ir.Value:
        if raw not in self.bstrs:
            data = bytearray(raw + b"\0")
            g = ir.GlobalVariable(self.m, ir.ArrayType(I8, len(data)), f".bytes.{len(self.bstrs)}")
            g.global_constant, g.linkage = True, "private"
            g.initializer = ir.Constant(ir.ArrayType(I8, len(data)), data)
            g.type = PTR
            self.bstrs[raw] = g
        return self.bstrs[raw]

    def get_dtor(self, dtor_name: str) -> ir.Function:
        self.stdlib_used = True
        if dtor_name not in self.dtors:
            self.dtors[dtor_name] = self.m.globals.get(dtor_name) or ir.Function(self.m, ir.FunctionType(VOIDT, [PTR]), dtor_name)
        return self.dtors[dtor_name]

    def get_map_fn(self, c_name: str, ret_ty: ir.Type, arg_tys: list[ir.Type]) -> ir.Function:
        self.stdlib_used = True
        if c_name not in self.map_fns:
            self.map_fns[c_name] = self.m.globals.get(c_name) or ir.Function(self.m, ir.FunctionType(ret_ty, arg_tys), c_name)
        return self.map_fns[c_name]

    def get_prim(self, spec: PrimSpec) -> ir.Function:
        self.stdlib_used = True
        if spec.needs_net or spec.needs_dl:
            self.net_used = True
        if spec.c_name in self.prims:
            return self.prims[spec.c_name]
        if spec.c_name in self.m.globals:
            self.prims[spec.c_name] = self.m.globals[spec.c_name]
            return self.prims[spec.c_name]
        c_args: list[ir.Type] = []
        if is_agg(spec.ret) or is_view(spec.ret):
            c_args.append(PTR)
            c_ret = VOIDT
        elif spec.ret == BOOL:
            c_ret = I32T
        elif spec.ret == VOID:
            c_ret = VOIDT
        else:
            c_ret = self.lt(spec.ret)
        for kind, pt in spec.params:
            if kind in ("view", "mut_view"):
                c_args.extend([PTR, I64T])
            elif kind == "mut_vec":
                c_args.append(PTR)
            elif pt == BOOL:
                c_args.append(I32T)
            else:
                c_args.append(self.lt(pt))
        fn = ir.Function(self.m, ir.FunctionType(c_ret, c_args), spec.c_name)
        self.prims[spec.c_name] = fn
        return fn

    def symbol(self, name: str, exported: bool) -> str:
        if name == "main":
            return "pa_user_main"
        if exported:
            return f"pa_impl_{name}" if self.shared else name     # shared libs expose guarded C wrappers
        return f"pa_fn_{name}"

    # ---- driver ------------------------------------------------------
    def reachable(self) -> list:
        funcs = self.info.funcs
        roots = [n for n, f in funcs.items() if f.exported or (n == "main" and not self.shared)]
        seen, stack = [], list(roots)
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.append(n)
            for x in ast.walk(funcs[n].node):
                if isinstance(x, ast.Call) and isinstance(x.func, ast.Name) and x.func.id in funcs:
                    stack.append(x.func.id)
                elif isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute):
                    rt_m = resolve(self.info.expr_types.get(id(x.func.value), UNKNOWN))
                    if isinstance(rt_m, StructT):
                        mname = f"{rt_m.name}__{x.func.attr}"
                        if mname in funcs:
                            stack.append(mname)
        return seen

    def _analyze_param_mutations(self, names: list) -> tuple[dict, dict]:
        """Type-aware transitive parameter mutation & direct struct-field mutation analysis."""
        mutated: dict[str, set[str]] = {}
        field_mutated: dict[str, set[str]] = {}
        alias_by_fn: dict[str, dict[str, set[str]]] = {}

        def _unwrap_mut(e):
            if isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and e.func.id == "mut" and e.args:
                return e.args[0]
            return e

        def _root(e) -> Optional[str]:
            e = _unwrap_mut(e)
            while isinstance(e, (ast.Attribute, ast.Subscript)):
                e = e.value
            return e.id if isinstance(e, ast.Name) else None

        def _is_ref_like(t: Type) -> bool:
            rt = resolve(t)
            return is_view(rt) or isinstance(rt, Ptr) or (isinstance(rt, StructT) and has_view_field(rt))

        def _collect_roots(expr, params: set[str], aliases: dict[str, set[str]]) -> set[str]:
            found: set[str] = set()
            for sub in ast.walk(expr):
                if isinstance(sub, ast.Name):
                    if sub.id in params:
                        found.add(sub.id)
                    if sub.id in aliases:
                        found.update(aliases[sub.id])
            return found

        for n in names:
            fi = self.info.funcs[n]
            params = set(fi.params.keys())
            if "parallel" in _decorators(fi.node):
                mutated[n] = set(params)
                field_mutated[n] = set(params)
                alias_by_fn[n] = {}
                continue
            aliases: dict[str, set[str]] = {}
            changed_a = True
            while changed_a:
                changed_a = False
                for st in ast.walk(fi.node):
                    if isinstance(st, ast.Assign):
                        for raw_t in st.targets:
                            if isinstance(raw_t, ast.Name) and raw_t.id not in params:
                                loc = fi.locals.get(raw_t.id)
                                if loc is not None and _is_ref_like(loc.type):
                                    rs = _collect_roots(st.value, params, aliases)
                                    prev = aliases.get(raw_t.id, set())
                                    if not rs.issubset(prev):
                                        aliases[raw_t.id] = prev | rs
                                        changed_a = True
            alias_by_fn[n] = aliases
            mset: set[str] = set()
            fset: set[str] = set()
            for node in ast.walk(fi.node):
                if isinstance(node, (ast.Assign, ast.AugAssign)):
                    tgts = []
                    if isinstance(node, ast.Assign):
                        for raw_t in node.targets:
                            tgts.extend(raw_t.elts if isinstance(raw_t, ast.Tuple) else [raw_t])
                    else:
                        tgts = [node.target]
                    for tgt in tgts:
                        if isinstance(tgt, ast.Name) and tgt.id in params:
                            mset.add(tgt.id)
                            fset.add(tgt.id)
                        elif isinstance(tgt, ast.Attribute):
                            r = _root(tgt)
                            if r in params:
                                mset.add(r)
                                fset.add(r)
                            elif r in aliases:
                                mset.update(aliases[r])
                        elif isinstance(tgt, ast.Subscript):
                            r = _root(tgt)
                            if r in params:
                                mset.add(r)
                            elif r in aliases:
                                mset.update(aliases[r])
                elif isinstance(node, ast.Call):
                    f = node.func
                    if isinstance(f, ast.Attribute):
                        r = _root(f.value)
                        if r in params:
                            mset.add(r)
                            fset.add(r)
                        elif r in aliases:
                            mset.update(aliases[r])
                        for a in list(node.args) + [k.value for k in node.keywords]:
                            mset.update(_collect_roots(a, params, aliases))
                            ra = _root(a)
                            if ra in params:
                                fset.add(ra)
                    elif isinstance(f, ast.Name) and f.id not in self.info.funcs:
                        spec = STDLIB_PRIMITIVES.get(f.id)
                        all_args = list(node.args) + [k.value for k in node.keywords]
                        for idx, a in enumerate(all_args):
                            is_m = isinstance(a, ast.Call) and isinstance(a.func, ast.Name) and a.func.id == "mut"
                            if not is_m and spec is not None and idx < len(spec.params):
                                is_m = spec.params[idx][0] in ("mut_view", "mut_vec")
                            if is_m:
                                mset.update(_collect_roots(a, params, aliases))
                                ra = _root(a)
                                if ra in params:
                                    fset.add(ra)
            mutated[n] = mset
            field_mutated[n] = fset

        changed = True
        while changed:
            changed = False
            for n in names:
                fi = self.info.funcs[n]
                params = set(fi.params.keys())
                aliases = alias_by_fn[n]
                for c in ast.walk(fi.node):
                    if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id in mutated:
                        callee = c.func.id
                        cparams = list(self.info.funcs[callee].params.keys())
                        bound = list(zip(cparams, c.args)) + [(k.arg, k.value) for k in c.keywords]
                        for cp, arg in bound:
                            if cp in mutated[callee]:
                                rs = _collect_roots(arg, params, aliases)
                                if not rs.issubset(mutated[n]):
                                    mutated[n].update(rs)
                                    changed = True
                            if cp in field_mutated[callee]:
                                ua = _unwrap_mut(arg)
                                if isinstance(ua, ast.Name) and ua.id in params and ua.id not in field_mutated[n]:
                                    field_mutated[n].add(ua.id)
                                    changed = True
        return mutated, field_mutated

    def emit(self) -> str:
        names = self.reachable()
        if not self.shared and "main" not in self.info.funcs:
            raise CodegenError("executable build needs a main() function")
        self.mutated_params, self.field_mutated_params = self._analyze_param_mutations(names)
        for n in names:
            fi = self.info.funcs[n]
            pitems = list(fi.params.items())
            ft = ir.FunctionType(self.lt_ret(fi), [self.param_lt(t, fi.node) for _, t in pitems])
            fn = ir.Function(self.m, ft, self.symbol(n, fi.exported))
            if self.shared or not fi.exported:
                fn.linkage = "internal"
            if ft.return_type == I1:
                fn.return_value.add_attribute("zeroext")
            mset = self.mutated_params.get(n, set())
            for arg, (pname, pt) in zip(fn.args, pitems):
                if is_agg(pt):
                    arg.add_attribute("nonnull")
                    if pname not in mset:
                        arg.add_attribute("readonly")
            self.fns[n] = fn
        for n in names:
            FnGen(self, self.info.funcs[n], self.fns[n]).emit()
        if self.shared:
            for n in names:
                fi = self.info.funcs[n]
                if fi.exported:
                    self.emit_abi_thunk(n, fi)
        if not self.shared:
            self.emit_c_main()
        return str(self.m)

    def emit_abi_thunk(self, name: str, fi) -> None:
        """Pointer-safe C-ABI thunk for @export functions (avoids >8B struct-by-value ABI differences)."""
        ret_t = resolve(fi.ret)
        scalar_st = is_scalar_struct(ret_t)
        ret_by_out = is_view(ret_t) or isinstance(ret_t, Vec) or scalar_st
        pts = list(fi.params.values())
        abi_params = ([PTR] if ret_by_out else []) + [PTR if is_view(t) else self.param_lt(t, fi.node) for t in pts]
        abi_ret = VOIDT if ret_by_out else self.lt_ret(fi)
        fn = ir.Function(self.m, ir.FunctionType(abi_ret, abi_params), f"pa_abi_{name}")
        if abi_ret == I1:
            fn.return_value.add_attribute("zeroext")
        b = PBuilder(fn.append_basic_block("entry"))
        args = list(fn.args)
        out_ptr = args.pop(0) if ret_by_out else None
        fwd = [b.load(a, typ=VIEW) if is_view(t) else a for a, t in zip(args, pts)]
        res = b.call(self.fns[name], fwd)
        if scalar_st:
            abi_st_lt = ir.LiteralStructType(
                [I8 if resolve(ft) == BOOL else self.lt(resolve(ft), fi.node) for _, ft in ret_t.fields]
            )
            for idx, (_, ft) in enumerate(ret_t.fields):
                fv = b.extract_value(res, idx)
                if resolve(ft) == BOOL:
                    fv = b.zext(fv, I8)
                fp = b.gep(out_ptr, [ci(0), ci(idx)], inbounds=True, source_etype=abi_st_lt)
                b.store(fv, fp)
            b.ret_void()
        elif ret_by_out:
            b.store(res, out_ptr)
            b.ret_void()
        elif abi_ret == VOIDT:
            b.ret_void()
        else:
            b.ret(res)

    def lt_ret(self, fi) -> ir.Type:
        return VOIDT if fi.ret == VOID or fi.ret == UNKNOWN else self.lt(fi.ret, fi.node)

    def emit_c_main(self) -> None:
        fi = self.info.funcs["main"]
        f = ir.Function(self.m, ir.FunctionType(I32T, [I32T, PTR]), "main")
        b = PBuilder(f.append_basic_block("entry"))
        b.call(self.cli_init, [f.args[0], f.args[1]])
        r = b.call(self.fns["main"], [])
        if fi.ret in (VOID, UNKNOWN):
            b.ret(ci(0))
        elif fi.ret in (I32, I64, U8, U32, U64, BOOL):
            w = r.type.width
            b.ret(r if w == 32 else b.trunc(r, I32T) if w > 32 else b.zext(r, I32T))
        else:
            raise CodegenError("main() must return an integer or nothing", fi.node)


class FnGen(FnGenStmtMixin, FnGenExprMixin, FnGenCollMixin, FnGenBuiltinMixin):
    def __init__(self, mg: ModuleGen, fi, fn: ir.Function, *, is_par_worker: bool = False):
        self.mg, self.fi, self.fn, self.info = mg, fi, fn, mg.info
        self.entry_b = PBuilder(fn.append_basic_block("entry"))
        self.b = PBuilder(fn.append_basic_block("body"))
        self.slots: dict = {}          # name -> (ptr, Type)
        self.cached_struct_vals: dict = {}  # non-field-mutated flat @struct params -> entry SSA value
        self.loops: list = []          # (continue_block, break_block)
        self.bce_scopes: list = []     # (var_name, bound_vec, bound_const, bound_sym)
        self._bce_vec_mut: set = set()
        self._bce_vec_clen: dict = {}
        self._bce_vec_len_var: dict = {}
        self._bce_var_reassigned: set = set()
        self._bce_loop_var_mut: set = set()
        if mg.check_bounds and not is_par_worker:
            self._init_bce_info()
        self.returned = self.returned_names()
        self.raii_mark = None
        self.parallel_top_loops = (
            set()
            if is_par_worker or "parallel" not in _decorators(fi.node)
            else {
                id(st)
                for st in fi.node.body
                if isinstance(st, ast.For)
                and isinstance(st.iter, ast.Call)
                and isinstance(st.iter.func, ast.Name)
                and st.iter.func.id == "range"
            }
        )

    # ---- helpers -----------------------------------------------------
    def err(self, msg, node):
        raise CodegenError(msg, node)

    def ty(self, node) -> Type:
        if isinstance(node, ast.Name) and node.id in self.slots:
            return resolve(self.slots[node.id][1])      # final local type wins over per-node snapshot
        t = self.info.expr_types.get(id(node))
        if t is None:
            self.err(f"no inferred type for expression '{ast.unparse(node)}'", node)
        t = resolve(t)
        if t == UNKNOWN:
            self.err(f"cannot statically infer the type of '{ast.unparse(node)}'", node)
        return t

    def lt(self, t, node=None):
        return self.mg.lt(t, node)

    def returned_names(self) -> set:
        out = set()
        for n in ast.walk(self.fi.node):
            if isinstance(n, ast.Return) and n.value is not None:
                for name in list(self.fi.locals):
                    if FuncInferer.escapes_in(n.value, name):
                        out.add(name)
        return out

    def alloca(self, ty, name=""):
        return self.entry_b.alloca(ty, name=name)

    def memcpy(self, dst, src, nbytes):
        self.b.call(self.mg.memcpy, [dst, src, ci(nbytes, I64T) if isinstance(nbytes, int) else nbytes, ir.Constant(I1, 0)])

    def memset_zero(self, dst, nbytes, b=None):
        (b or self.b).call(self.mg.memset, [dst, ci(0, I8), ci(nbytes, I64T) if isinstance(nbytes, int) else nbytes, ir.Constant(I1, 0)])

    def memmove(self, dst, src, nbytes):
        self.b.call(self.mg.memmove, [dst, src, ci(nbytes, I64T) if isinstance(nbytes, int) else nbytes, ir.Constant(I1, 0)])

    def checked_alloc(self, count, elem_size: int, node=None):
        cnt = ci(count, I64T) if isinstance(count, int) else count
        return self.b.call(self.mg.alloc_checked, [cnt, ci(elem_size, I64T), ci(getattr(node, "lineno", 0), I64T),
                                                   self.mg.cstr(self.fi.name)])

    def checked_realloc(self, ptr, count, elem_size: int, node=None):
        cnt = ci(count, I64T) if isinstance(count, int) else count
        return self.b.call(self.mg.realloc_checked, [ptr, cnt, ci(elem_size, I64T), ci(getattr(node, "lineno", 0), I64T),
                                                     self.mg.cstr(self.fi.name)])

    def fault(self, kind: str, detail: str, node) -> None:
        b = self.b
        b.call(self.mg.rt_fault, [self.mg.cstr(kind), self.mg.cstr(detail), ci(getattr(node, "lineno", 0), I64T),
                                  self.mg.cstr(self.fi.name)])
        b.unreachable()

    def guard(self, ok, kind: str, detail: str, node) -> None:
        """Continue when `ok` (i1) holds, otherwise raise a runtime fault."""
        good, bad = self.fn.append_basic_block("ok"), self.fn.append_basic_block("fault")
        self.b.cbranch(ok, good, bad)
        self.b.position_at_end(bad)
        self.fault(kind, detail, node)
        self.b.position_at_end(good)

    def check_index(self, idx, n, node) -> None:
        """dev mode (or --bounds-check): 0 <= idx < n (a negative index is out of range by design)."""
        if not self.mg.check_bounds:
            return
        good, bad = self.fn.append_basic_block("idx.ok"), self.fn.append_basic_block("idx.bad")
        self.b.cbranch(self.b.icmp_unsigned("<", idx, n), good, bad)
        self.b.position_at_end(bad)
        self.b.call(self.mg.rt_index_fault, [idx, n, ci(getattr(node, "lineno", 0), I64T), self.mg.cstr(self.fi.name)])
        self.b.unreachable()
        self.b.position_at_end(good)

    def _init_bce_info(self) -> None:
        """Static Bounds Check Elimination (BCE) safety analysis for dev / --bounds-check mode."""
        assigned_once: set[str] = set(self.fi.params)

        def scan_expr(node) -> None:
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    if isinstance(sub.func, ast.Attribute) and sub.func.attr in ("append", "pop", "clear"):
                        if isinstance(sub.func.value, ast.Name):
                            self._bce_vec_mut.add(sub.func.value.id)
                    elif isinstance(sub.func, ast.Name):
                        cnm = sub.func.id
                        if cnm not in ("len", "print", "range", "abs", "min", "max", "int", "float"):
                            for a in sub.args:
                                if isinstance(a, ast.Name):
                                    self._bce_vec_mut.add(a.id)
                                elif (isinstance(a, ast.Call) and isinstance(a.func, ast.Name)
                                      and a.func.id == "mut" and len(a.args) == 1 and isinstance(a.args[0], ast.Name)):
                                    self._bce_vec_mut.add(a.args[0].id)

        def scan_block(stmts, depth: int) -> None:
            for st in stmts:
                if isinstance(st, (ast.Assign, ast.AugAssign)):
                    tgts = st.targets if isinstance(st, ast.Assign) else [st.target]
                    for t in tgts:
                        if isinstance(t, ast.Name):
                            nm = t.id
                            if depth > 0:
                                self._bce_loop_var_mut.add(nm)
                                if isinstance(st, ast.Assign):
                                    self._bce_vec_mut.add(nm)
                            if depth > 0 or isinstance(st, ast.AugAssign) or nm in assigned_once:
                                self._bce_var_reassigned.add(nm)
                            else:
                                assigned_once.add(nm)
                    if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
                        nm = st.targets[0].id
                        val = st.value
                        if depth == 0 and nm not in self._bce_vec_clen and nm not in self._bce_vec_len_var:
                            if isinstance(val, ast.List):
                                self._bce_vec_clen[nm] = len(val.elts)
                            elif (isinstance(val, ast.BinOp) and isinstance(val.op, ast.Mult)
                                  and isinstance(val.left, ast.List)):
                                cv = const_value(val.right, self.info.consts)
                                if cv is not None and cv >= 0:
                                    self._bce_vec_clen[nm] = cv * len(val.left.elts)
                                elif len(val.left.elts) == 1 and isinstance(val.right, ast.Name):
                                    self._bce_vec_len_var[nm] = val.right.id
                            else:
                                self._bce_vec_mut.add(nm)
                    scan_expr(st.value)
                elif isinstance(st, ast.If):
                    scan_expr(st.test)
                    scan_block(st.body, depth)
                    scan_block(st.orelse, depth)
                elif isinstance(st, (ast.For, ast.While)):
                    scan_expr(st.iter if isinstance(st, ast.For) else st.test)
                    scan_block(st.body, depth + 1)
                else:
                    scan_expr(st)

        scan_block(self.fi.node.body, 0)

    def _is_bce_safe(self, seq_expr, idx_expr) -> bool:
        if not self.mg.check_bounds or not isinstance(seq_expr, ast.Name):
            return False
        vnm = seq_expr.id
        if vnm in self._bce_vec_mut:
            return False
        clen = self._bce_vec_clen.get(vnm, -1)
        vlen_sym = self._bce_vec_len_var.get(vnm)
        if isinstance(idx_expr, ast.Name):
            inm = idx_expr.id
            for bvar, bvec, bconst, bsym in self.bce_scopes:
                if bvar == inm:
                    if bvec == vnm:
                        return True
                    if bconst is not None and clen >= bconst:
                        return True
                    if bsym is not None and vlen_sym == bsym:
                        return True
        cv = const_value(idx_expr, self.info.consts)
        if cv is not None and 0 <= cv < clen:
            return True
        return False

    def narrow_check(self, v, frm: Type, to: Type, node, always: bool, what: str) -> None:
        """Integer narrowing (i64 -> i32/u8 ...) must not silently truncate."""
        frm, to = resolve(frm), resolve(to)
        if not (isinstance(frm, Scalar) and isinstance(to, Scalar) and frm.kind == "int" and to.kind == "int"
                and to.size < frm.size):
            return
        lo, hi = (0, 255) if to == U8 else (0, 2**32 - 1) if to == U32 else (-2**31, 2**31 - 1) if to == I32 else (None, None)
        cv = const_value(node, self.info.consts) if node is not None else None
        if cv is not None and lo is not None and not (lo <= cv <= hi):
            raise CodegenError(f"{what}: literal {cv} does not fit {to.name} ({lo}..{hi})", node)
        if not (always or self.mg.mode == "dev"):
            return
        t = self.b.trunc(v, self.lt(to))
        back = self.b.zext(t, v.type) if to in (U8, U32) else self.b.sext(t, v.type)
        self.guard(self.b.icmp_signed("==", back, v), "OverflowError", f"{what}: value does not fit {to.name}", node)

    def terminated(self) -> bool:
        return self.b.block.is_terminated

    # ---- function ----------------------------------------------------
    def emit(self) -> None:
        fi = self.fi
        for arg, (name, t) in zip(self.fn.args, fi.params.items()):
            if t == UNKNOWN:
                self.err(f"cannot infer the type of parameter '{name}' of '{fi.name}'", fi.node)
            if is_agg(t):
                self.slots[name] = (arg, t)
                rt = resolve(t)
                if (
                    isinstance(rt, StructT)
                    and not any(is_agg(resolve(ft)) for _, ft in rt.fields)
                    and name not in self.mg.field_mutated_params.get(fi.name, set())
                ):
                    self.cached_struct_vals[name] = self.entry_b.load(arg, typ=self.lt(rt, fi.node))
            else:
                slot = self.alloca(self.lt(t, fi.node), name)
                self.entry_b.store(arg, slot)
                self.slots[name] = (slot, t)
        for name, loc in fi.locals.items():
            if name not in self.slots:
                self.init_local(name, loc.type)
        # Register all local heap Vecs (returned ones null their pointer on move-out in s_Return)
        # and non-escaping RAII Handles on the TLS RAII stack so --shared longjmp never leaks them.
        self.raii_mark = None
        raii_locals = [
            (name, slot, t)
            for name, (slot, t) in self.slots.items()
            if name not in fi.params and (
                isinstance(t, Vec)
                or has_owned_field(t)
                or ((loc := fi.locals.get(name)) and isinstance(t, HandleT) and not loc.escapes and name not in self.returned)
            )
        ]
        if raii_locals:
            self.raii_mark = self.entry_b.call(self.mg.raii_mark, [])
            for name, slot, t in raii_locals:
                if isinstance(t, StructT) and has_owned_field(t):
                    for lbl, fptr, ft in self._iter_owned_fields(slot, t, self.entry_b, name):
                        if isinstance(ft, HandleT):
                            nd = self.alloca(RAII_NODE, lbl + ".raii_h")
                            dtor = self.mg.get_dtor(ft.dtor)
                            self.entry_b.call(self.mg.raii_push_dtor, [nd, fptr, dtor])
                        elif is_csr(ft):
                            n1 = self.alloca(RAII_NODE, lbl + ".raii_d")
                            n2 = self.alloca(RAII_NODE, lbl + ".raii_o")
                            self.entry_b.call(self.mg.raii_push, [n1, self.csr_data(fptr, self.entry_b)])
                            self.entry_b.call(self.mg.raii_push, [n2, self.csr_offs(fptr, self.entry_b)])
                        else:
                            nd = self.alloca(RAII_NODE, lbl + ".raii")
                            self.entry_b.call(self.mg.raii_push, [nd, fptr])
                elif isinstance(t, HandleT):
                    nd = self.alloca(RAII_NODE, name + ".raii_h")
                    dtor = self.mg.get_dtor(t.dtor)
                    self.entry_b.call(self.mg.raii_push_dtor, [nd, slot, dtor])
                elif is_csr(t):
                    n1 = self.alloca(RAII_NODE, name + ".raii_d")
                    n2 = self.alloca(RAII_NODE, name + ".raii_o")
                    self.entry_b.call(self.mg.raii_push, [n1, self.csr_data(slot, self.entry_b)])
                    self.entry_b.call(self.mg.raii_push, [n2, self.csr_offs(slot, self.entry_b)])
                else:
                    nd = self.alloca(RAII_NODE, name + ".raii")
                    self.entry_b.call(self.mg.raii_push, [nd, slot])
        self.block(fi.node.body)
        if not self.terminated():
            self.emit_return_value(None)
        self.entry_b.branch(self.b.function.basic_blocks[1])

    def init_local(self, name: str, t: Type) -> None:
        t = resolve(t)
        if t == UNKNOWN:
            self.err(f"cannot infer the type of local '{name}'", self.fi.node)
        slot = self.alloca(self.lt(t, self.fi.node), name)
        self.slots[name] = (slot, t)
        if isinstance(t, HandleT):
            self.entry_b.store(ir.Constant(PTR, None), slot)
        elif isinstance(t, StructT) and has_owned_field(t):
            self.memset_zero(slot, t.size, b=self.entry_b)
        elif is_csr(t):
            self.store_vec_header(self.entry_b, self.csr_data(slot, self.entry_b), ir.Constant(PTR, None), 0, 0)
            self.store_vec_header(self.entry_b, self.csr_offs(slot, self.entry_b), ir.Constant(PTR, None), 0, 0)
        elif isinstance(t, (Vec, StackVec)):
            buf = PTR(None) if False else ir.Constant(PTR, None)
            if isinstance(t, StackVec):
                arr = self.alloca(ir.ArrayType(self.lt(t.elem), t.max_n), name + ".buf")
                buf, cap = arr, t.max_n
            else:
                cap = 0
            self.store_vec_header(self.entry_b, slot, buf, 0, cap)


def generate(tree: ast.Module, info: ModuleInfo, filename: str = "<mem>", shared: bool = False,
             mode: str = "dev", bounds_check: bool = False) -> tuple:
    """Return (llvm_ir_text, set_of_paw_modules_used)."""
    mg = ModuleGen(tree, info, filename, shared, mode, bounds_check=bounds_check)
    text = mg.emit()
    return text, mg.paw_used


def generate_with_meta(tree: ast.Module, info: ModuleInfo, filename: str = "<mem>", shared: bool = False,
                       mode: str = "dev", bounds_check: bool = False) -> tuple:
    """Return (llvm_ir_text, set_of_paw_modules_used, stdlib_used, net_used)."""
    mg = ModuleGen(tree, info, filename, shared, mode, bounds_check=bounds_check)
    text = mg.emit()
    return text, mg.paw_used, mg.stdlib_used, mg.net_used
