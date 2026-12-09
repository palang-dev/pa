"""LLVM IR generation for Pa (pure-Python IR builder, no llvmlite binary required).

Memory model: scalars are SSA values; FixedList / Vec / StackVec / @struct live in memory and are
handled by address. StackVec and Vec share the {T*, len, cap} header (StackVec's pointer targets an
entry-block alloca). .paw calls are lowered to marshaling stubs around runtime_bridge.c.
"""
from __future__ import annotations

import ast
from typing import Optional

from . import _ir as ir

from .infer import FuncInferer, ModuleInfo, _decorators, const_value, analyze
from .paw import ELEM_CODES, PawFunc
from .stdlib_spec import STDLIB_PRIMITIVES, PrimSpec
from .types import (
    BOOL, BYTES_OWNED, BYTES_VIEW, F32, F64, I32, I64, LLVM_MATH_INTRINSICS, MATH_BINARY, MATH_PRED, MATH_TERNARY, MATH_UNARY,
    PROC_CMD_T, PROC_RES_T, STR_BUF_T, STR_VIEW, U8, U32, U64, UNKNOWN, VOID, BytesOwned, FixedList, HandleT, MapT, Ptr, Span, StackVec,
    StructT, Type, Vec, resolve, is_numeric, StrOwned, is_str, is_bytes, is_csr, is_scalar_struct, has_owned_field, has_view_field, Scalar,
)

UNSIGNED = (U8, U32, U64)
INT_SCALARS = (I32, I64, U8, U32, U64)

PTR = ir.PointerType()
I1, I8, I32T, I64T = ir.IntType(1), ir.IntType(8), ir.IntType(32), ir.IntType(64)
F32T, F64T, VOIDT = ir.FloatType(), ir.DoubleType(), ir.VoidType()
VEC = ir.LiteralStructType([PTR, I64T, I64T])
CSR = ir.LiteralStructType([VEC, VEC])
VIEW = ir.LiteralStructType([PTR, I64T])
RAII_NODE = ir.LiteralStructType([PTR, PTR, PTR])
PAARG = ir.LiteralStructType([I32T, I32T, I64T, F64T, PTR, I64T])
PARET = ir.LiteralStructType([I64T, F64T, PTR, I64T])
TAG_INT, TAG_FLOAT, TAG_BOOL, TAG_STR, TAG_BUF, TAG_VOID = range(6)


class PBuilder(ir.IRBuilder):
    """IRBuilder that reports every pointer as the opaque `ptr` type (llvmlite tracks typed ones)."""

    def gep(self, *a, **k):
        r = super().gep(*a, **k)
        r.type = PTR
        return r

    def alloca(self, *a, **k):
        r = super().alloca(*a, **k)
        r.type = PTR
        return r


class CodegenError(Exception):
    def __init__(self, msg: str, node=None):
        super().__init__(msg)
        self.line = getattr(node, "lineno", 0)


def is_agg(t: Type) -> bool:
    return isinstance(resolve(t), (FixedList, Vec, StackVec, StructT))


def is_view(t: Type) -> bool:
    r = resolve(t)
    return isinstance(r, Span) or r in (STR_VIEW, BYTES_VIEW)


def is_int(t: Type) -> bool:
    return t in INT_SCALARS


def ci(n: int, ty=I32T) -> ir.Constant:
    return ir.Constant(ty, n)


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


class FnGen:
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

    def _iter_owned_fields(self, slot, t: StructT, b, prefix: str = ""):
        """Yield (label, field_ptr, field_type) for every leaf Vec / HandleT inside an owned @struct."""
        st_lt = self.lt(t)
        for idx, (fname, ft) in enumerate(t.fields):
            rft = resolve(ft)
            if not (isinstance(rft, (Vec, HandleT)) or has_owned_field(rft)):
                continue
            fptr = b.gep(slot, [ci(0), ci(idx)], inbounds=True, source_etype=st_lt)
            lbl = f"{prefix}.{fname}" if prefix else fname
            if isinstance(rft, StructT):
                yield from self._iter_owned_fields(fptr, rft, b, lbl)
            else:
                yield (lbl, fptr, rft)

    def free_owned_struct(self, slot, t: StructT) -> None:
        for _, fptr, ft in self._iter_owned_fields(slot, t, self.b):
            if isinstance(ft, HandleT):
                self.free_handle(fptr, ft)
            elif is_csr(ft):
                self.free_csr(fptr)
            elif isinstance(ft, Vec):
                self.free_vec(fptr)

    def null_owned_struct(self, slot, t: StructT) -> None:
        """Clear owned pointer slots after moving an owned @struct out via `return`."""
        for _, fptr, ft in self._iter_owned_fields(slot, t, self.b):
            if isinstance(ft, HandleT):
                self.b.store(ir.Constant(PTR, None), fptr)
            elif is_csr(ft):
                self.b.store(ir.Constant(PTR, None), self.b.gep(self.csr_data(fptr), [ci(0), ci(0)], inbounds=True, source_etype=VEC))
                self.b.store(ir.Constant(PTR, None), self.b.gep(self.csr_offs(fptr), [ci(0), ci(0)], inbounds=True, source_etype=VEC))
            elif isinstance(ft, Vec):
                self.b.store(ir.Constant(PTR, None), self.b.gep(fptr, [ci(0), ci(0)], inbounds=True, source_etype=VEC))

    def construct_owned_struct_into(self, ptr, st: StructT, call_node: ast.Call) -> None:
        """Construct an owned RAII @struct in-place into `ptr` (frees any prior owned fields first)."""
        self.free_owned_struct(ptr, st)
        self.memset_zero(ptr, st.size)
        names = [n for n, _ in st.fields]
        bound = list(zip(names, call_node.args)) + [(k.arg, k.value) for k in call_node.keywords if k.arg]
        st_lt = self.lt(st)
        for fname, val in bound:
            idx = names.index(fname)
            ft = st.fields[idx][1]
            fptr = self.b.gep(ptr, [ci(0), ci(idx)], inbounds=True, source_etype=st_lt)
            self.store_to(fptr, ft, val, fresh_ok=True)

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

    def csr_data(self, slot, b=None):
        return (b or self.b).gep(slot, [ci(0), ci(0)], inbounds=True, source_etype=CSR)

    def csr_offs(self, slot, b=None):
        return (b or self.b).gep(slot, [ci(0), ci(1)], inbounds=True, source_etype=CSR)

    def free_csr(self, slot) -> None:
        self.free_vec(self.csr_data(slot))
        self.free_vec(self.csr_offs(slot))

    def store_vec_header(self, b, slot, ptr, n, cap) -> None:
        vals = [x if isinstance(x, ir.Value) else ci(x, I64T) for x in (ptr, n, cap)]
        for i, v in enumerate(vals):
            b.store(v, b.gep(slot, [ci(0), ci(i)], inbounds=True, source_etype=VEC))

    # ---- statements --------------------------------------------------
    def block(self, stmts) -> None:
        for s in stmts:
            if self.terminated():
                return
            self.stmt(s)

    def stmt(self, s) -> None:
        h = getattr(self, "s_" + type(s).__name__, None)
        if h is None:
            self.err(f"statement '{type(s).__name__}' is not supported by the code generator", s)
        h(s)

    def s_Pass(self, s): pass

    def s_Break(self, s) -> None:
        if not self.loops:
            self.err("'break' outside a loop", s)
        self.b.branch(self.loops[-1][1])

    def s_Continue(self, s) -> None:
        if not self.loops:
            self.err("'continue' outside a loop", s)
        self.b.branch(self.loops[-1][0])

    def s_Expr(self, s) -> None:
        if isinstance(s.value, ast.Constant):
            return
        self.call_stmt(s.value)

    def call_stmt(self, e) -> None:
        if isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute):
            if isinstance(e.func.value, ast.Name) and e.func.value.id in self.info.paw:
                self.paw_call(e)
                return
            attr = e.func.attr
            if attr == "append":
                return self.append(e)
            rt = self.ty(e.func.value)
            if isinstance(rt, (Vec, StackVec)) and attr in ("pop", "clear", "reserve"):
                if attr == "pop" and is_agg(rt.elem):
                    self.vec_pop_agg(e)
                elif attr == "pop":
                    self.vec_pop_scalar(e)
                elif attr == "clear":
                    self.vec_clear(e)
                else:
                    self.vec_reserve(e)
                return
            if isinstance(rt, MapT) and attr in ("set", "delete", "clear", "reserve"):
                self.map_method(e, rt)
                return
            if rt == STR_BUF_T:
                self.strbuf_method(e)
                return
            if rt == PROC_CMD_T:
                self.proccmd_method(e)
                return
            if rt == BYTES_OWNED and attr == "write" and len(e.args) == 1:
                self.bytes_write_method(e)
                return
            if isinstance(rt, StructT) and f"{rt.name}__{attr}" in self.info.funcs:
                self.local_call(e, f"{rt.name}__{attr}", prefix_args=(e.func.value,))
                return
            if is_str(rt) and attr in ("find", "rfind", "strip", "lstrip", "rstrip", "startswith", "endswith", "replace"):
                self.str_method(e)
                return
        if isinstance(e, ast.Call) and isinstance(e.func, ast.Name) \
                and (e.func.id in ("sb_push", "__pa_sb_push") or e.func.id.endswith("_sb_push")) \
                and len(e.args) == 2 and isinstance(e.args[1], ast.JoinedStr):
            sb_a = e.args[0]
            if isinstance(sb_a, ast.Call) and isinstance(sb_a.func, ast.Name) and sb_a.func.id == "mut" and sb_a.args:
                sb_a = sb_a.args[0]
            self.emit_joined_str_into_sb(self.value(sb_a), e.args[1])
            return
        if is_agg(self.ty_or_void(e)):
            self.addr(e)
        else:
            self.value(e)

    def ty_or_void(self, e) -> Type:
        t = resolve(self.info.expr_types.get(id(e), VOID))
        return VOID if t == UNKNOWN else t

    def s_AnnAssign(self, s) -> None:
        if isinstance(s.target, ast.Name) and s.value is not None:
            self.assign_name(s.target.id, s.value, s)

    def s_Assign(self, s) -> None:
        tgt = s.targets[0]
        if isinstance(tgt, ast.Tuple) and isinstance(s.value, ast.Tuple) and len(tgt.elts) == len(s.value.elts):
            return self.assign_parallel(tgt.elts, s.value.elts, s)
        if isinstance(tgt, ast.Name):
            return self.assign_name(tgt.id, s.value, s)
        if isinstance(tgt, ast.Subscript) and not isinstance(tgt.slice, ast.Slice):
            bt = self.ty(tgt.value)
            if isinstance(bt, MapT):
                return self.map_set_item(tgt.value, bt, tgt.slice, s.value, s)
        ptr, t = self.lvalue(tgt)
        if isinstance(s.value, ast.List) and not s.value.elts and isinstance(resolve(t), Vec):
            self.reset_vec(ptr, resolve(t))
        else:
            self.store_to(ptr, t, s.value, fresh_ok=True)

    def assign_parallel(self, lhs_elts, rhs_elts, s) -> None:
        """Evaluate all RHS expressions first, then assign left-to-right (Python swap semantics)."""
        evaled = []
        for rv in rhs_elts:
            rt = resolve(self.ty(rv))
            if isinstance(rt, (Vec, StackVec, HandleT)) or has_owned_field(rt):
                self.err("parallel tuple assignment is only supported for scalars, views, and value @structs", s)
            if is_agg(rt):
                tmp = self.alloca(self.lt(rt, rv), "par_tmp")
                self.memcpy(tmp, self.addr(rv), rt.size)
                evaled.append((tmp, rt, True, rv))
            else:
                evaled.append((self.value(rv), rt, False, rv))
        for lt, (val_or_tmp, vt, is_tmp_ptr, rv) in zip(lhs_elts, evaled):
            if isinstance(lt, ast.Name):
                ptr, dt = self.slots[lt.id]
            else:
                ptr, dt = self.lvalue(lt)
            dt = resolve(dt)
            if isinstance(dt, (Vec, StackVec, HandleT)):
                self.err("parallel tuple assignment is only supported for scalars, views, and value @structs", s)
            if is_tmp_ptr:
                self.memcpy(ptr, val_or_tmp, dt.size)
            else:
                self.narrow_check(val_or_tmp, vt, dt, rv, False, "assignment")
                self.b.store(self.coerce(val_or_tmp, vt, dt), ptr)

    def assign_name(self, name: str, val, s) -> None:
        slot, t = self.slots[name]
        if isinstance(val, ast.List) and not val.elts:
            return self.reset_vec(slot, t)
        self.store_to(slot, t, val, fresh_ok=True)

    def reset_vec(self, slot, t) -> None:
        if is_csr(t):
            self.free_csr(slot)
            self.store_vec_header(self.b, self.csr_data(slot), ir.Constant(PTR, None), 0, 0)
            self.store_vec_header(self.b, self.csr_offs(slot), ir.Constant(PTR, None), 0, 0)
        elif isinstance(t, Vec):
            self.free_vec(slot)
            self.store_vec_header(self.b, slot, ir.Constant(PTR, None), 0, 0)
        else:
            self.b.store(ci(0, I64T), self.b.gep(slot, [ci(0), ci(1)], inbounds=True, source_etype=VEC))

    def free_vec(self, slot) -> None:
        hp0 = self.b.gep(slot, [ci(0), ci(0)], inbounds=True, source_etype=VEC)
        p = self.b.load(hp0, typ=PTR)
        self.b.call(self.mg.free, [p])
        self.b.store(ir.Constant(PTR, None), hp0)

    def free_handle(self, slot, t: HandleT) -> None:
        p = self.b.load(slot, typ=PTR)
        self.b.store(ir.Constant(PTR, None), slot)
        self.b.call(self.mg.get_dtor(t.dtor), [p])

    def store_to(self, ptr, t: Type, val, fresh_ok: bool = False) -> None:
        """Store expression `val` into memory at `ptr` of declared type t (value semantics)."""
        t = resolve(t)
        if isinstance(t, StructT) and has_owned_field(t):
            if isinstance(val, ast.Call) and isinstance(val.func, ast.Name) and val.func.id == t.name:
                self.construct_owned_struct_into(ptr, t, val)
                return
            if isinstance(val, ast.Call) and not (isinstance(val.func, ast.Name) and val.func.id == "mut"):
                self.free_owned_struct(ptr, t)
                res = self.value(val)
                self.b.store(res, ptr)
                return
            self.err(f"owned RAII @struct '{t.name}' cannot be copied; construct inline or borrow via mut()", val)
        if isinstance(t, Vec) and isinstance(val, ast.List) and not val.elts:
            self.reset_vec(ptr, t)
            return
        if isinstance(t, HandleT):
            nv = self.value(val)
            self.free_handle(ptr, t)
            self.b.store(nv, ptr)
            return
        if not is_agg(t):
            vt = self.ty(val)
            if isinstance(t, Span) and (
                isinstance(vt, (FixedList, Vec, StackVec, Span))
                or (t.elem == U8 and vt == BYTES_VIEW)
            ):
                self.b.store(self.span_view_of(val), ptr)
                return
            if t == STR_VIEW and is_str(vt):
                self.b.store(self.view_of(val), ptr)
                return
            if t == BYTES_VIEW and (is_bytes(vt) or is_str(vt)):
                self.b.store(self.bytes_view_of(val), ptr)
                return
            v = self.value(val)
            self.narrow_check(v, vt, t, val, False, "assignment")
            self.b.store(self.coerce(v, vt, t), ptr)
            return
        if isinstance(t, StrOwned) and self.ty(val) == STR_VIEW:
            return self.string_from_view(ptr, self.value(val))
        if isinstance(t, BytesOwned) and self.ty(val) == BYTES_VIEW:
            return self.string_from_view(ptr, self.value(val))
        src = self.addr(val)
        if isinstance(t, (Vec, StackVec)):
            fresh = (isinstance(val, ast.Call) and not (isinstance(val.func, ast.Name) and val.func.id == "mut")) \
                or (isinstance(val, ast.BinOp) and isinstance(t, Vec)) \
                or (isinstance(val, ast.List) and is_csr(t)) \
                or isinstance(val, ast.JoinedStr)
            if is_csr(t):
                if fresh and fresh_ok:
                    self.free_csr(ptr)
                    self.memcpy(ptr, src, 48)
                else:
                    self.vec_assign(self.csr_data(ptr), resolve(t.elem), self.csr_data(src), resolve(resolve(self.ty(val)).elem))
                    self.vec_assign(self.csr_offs(ptr), Vec(I64), self.csr_offs(src), Vec(I64))
            elif isinstance(t, Vec) and fresh and fresh_ok:
                self.free_vec(ptr)
                self.memcpy(ptr, src, 24)
            else:
                self.vec_assign(ptr, t, src, resolve(self.ty(val)))
        else:
            self.memcpy(ptr, src, t.size)

    def string_from_view(self, slot, view) -> None:
        """Copy a str_view into an owned String slot (frees the previous buffer)."""
        b = self.b
        n, sp = b.extract_value(view, 1), b.extract_value(view, 0)
        self.free_vec(slot)
        self.guard(b.icmp_signed("<", n, ci((1 << 62), I64T)), "OverflowError", "string length overflow", self.fi.node)
        dp = self.checked_alloc(b.add(n, ci(1, I64T)), 1, self.fi.node)
        self.memcpy(dp, sp, n)
        self.store_vec_header(b, slot, dp, n, n)

    def view_of(self, e):
        """str_view value of any string-like expression (String is viewed in place)."""
        t = self.ty(e)
        if isinstance(t, StrOwned):
            return self.view_from_header(self.addr(e))
        if t == STR_VIEW:
            return self.value(e)
        self.err(f"'{ast.unparse(e)}' is not a string", e)

    def view_from_header(self, h):
        b = self.b
        p = b.load(b.gep(h, [ci(0), ci(0)], inbounds=True, source_etype=VEC), typ=PTR)
        n = b.load(b.gep(h, [ci(0), ci(1)], inbounds=True, source_etype=VEC), typ=I64T)
        return b.insert_value(b.insert_value(ir.Constant(VIEW, ir.Undefined), p, 0), n, 1)

    def concat_views(self, views: list):
        """Allocate one buffer for all views (no intermediate temporaries) -> fresh String header address."""
        b = self.b
        lens = [b.extract_value(v, 1) for v in views]
        total = lens[0]
        for ln in lens[1:]:
            self.guard(b.icmp_signed("<=", ln, b.sub(ci((1 << 62), I64T), total)),
                       "OverflowError", "string concatenation length overflow", self.fi.node)
            total = b.add(total, ln)
        p = self.checked_alloc(b.add(total, ci(1, I64T)), 1, self.fi.node)
        off = ci(0, I64T)
        for v, ln in zip(views, lens):
            self.memcpy(b.gep(p, [off], inbounds=True, source_etype=I8), b.extract_value(v, 0), ln)
            off = b.add(off, ln)
        tmp = self.alloca(VEC, "str")
        self.store_vec_header(b, tmp, p, total, total)
        return tmp

    def vec_assign(self, dst, dt, src, st) -> None:
        """Deep copy a Vec/StackVec header + elements into dst (value semantics)."""
        b = self.b
        n = b.load(b.gep(src, [ci(0), ci(1)], inbounds=True, source_etype=VEC), typ=I64T)
        sp = b.load(b.gep(src, [ci(0), ci(0)], inbounds=True, source_etype=VEC), typ=PTR)
        if isinstance(dt, StackVec):
            dp = b.load(b.gep(dst, [ci(0), ci(0)], inbounds=True, source_etype=VEC), typ=PTR)
        else:
            self.free_vec(dst)
            dp = self.checked_alloc(n, dt.elem.size, self.fi.node)
            b.store(dp, b.gep(dst, [ci(0), ci(0)], inbounds=True, source_etype=VEC))
            b.store(n, b.gep(dst, [ci(0), ci(2)], inbounds=True, source_etype=VEC))
        nbytes = b.mul(n, ci(dt.elem.size, I64T))
        self.memcpy(dp, sp, nbytes)
        b.store(n, b.gep(dst, [ci(0), ci(1)], inbounds=True, source_etype=VEC))

    def s_AugAssign(self, s) -> None:
        if isinstance(s.target, ast.Name) and isinstance(self.slots[s.target.id][1], StrOwned) \
                and isinstance(s.op, ast.Add):
            slot = self.slots[s.target.id][0]
            tmp = self.concat_views([self.view_from_header(slot), self.view_of(s.value)])
            self.free_vec(slot)
            self.memcpy(slot, tmp, 24)
            return
        ptr, t = self.lvalue(s.target)
        cur = self.b.load(ptr, typ=self.lt(t))
        rt = self.ty(s.value)
        res_t = self.binop_type(t, rt, s.op)
        r = self.binop(s.op, self.coerce(cur, t, res_t), self.coerce(self.value(s.value), rt, res_t), res_t, s)
        self.b.store(self.coerce(r, res_t, t), ptr)

    def lvalue(self, node):
        """Address + Pa type of an assignable scalar/aggregate location."""
        if isinstance(node, ast.Name):
            return self.slots[node.id]
        if isinstance(node, (ast.Subscript, ast.Attribute)):
            return self.addr_of(node), self.ty(node)
        self.err("unsupported assignment target", node)

    def s_Return(self, s) -> None:
        if s.value is None:
            return self.emit_return_value(None)
        rt = resolve(self.fi.ret)
        if is_agg(rt):
            if isinstance(rt, StructT) and has_owned_field(rt):
                if isinstance(s.value, ast.Name) and s.value.id in self.slots:
                    vname = s.value.id
                    if vname in self.fi.params:
                        self.err(f"cannot return borrowed parameter '{vname}' of owned RAII @struct '{rt.name}'", s)
                    vslot, _ = self.slots[vname]
                    v = self.b.load(vslot, typ=self.lt(rt))
                    self.null_owned_struct(vslot, rt)
                elif isinstance(s.value, ast.Call) and isinstance(s.value.func, ast.Name) and s.value.func.id == rt.name:
                    tmp = self.alloca(self.lt(rt), "ret_owned")
                    self.memset_zero(tmp, rt.size)
                    self.construct_owned_struct_into(tmp, rt, s.value)
                    v = self.b.load(tmp, typ=self.lt(rt))
                elif isinstance(s.value, ast.Call):
                    v = self.value(s.value)
                else:
                    self.err(f"cannot move owned RAII @struct '{rt.name}' from '{ast.unparse(s.value)}'", s)
            elif isinstance(rt, Vec) and isinstance(s.value, ast.Name) and s.value.id in self.slots:
                vname = s.value.id
                vslot, vt = self.slots[vname]
                if vname in self.fi.params or isinstance(vt, StackVec):
                    tmp = self.alloca(self.lt(rt), "ret_copy")
                    if is_csr(rt):
                        self.store_vec_header(self.b, self.csr_data(tmp), ir.Constant(PTR, None), 0, 0)
                        self.store_vec_header(self.b, self.csr_offs(tmp), ir.Constant(PTR, None), 0, 0)
                        self.vec_assign(self.csr_data(tmp), resolve(rt.elem), self.csr_data(vslot), resolve(vt.elem))
                        self.vec_assign(self.csr_offs(tmp), Vec(I64), self.csr_offs(vslot), Vec(I64))
                    else:
                        self.store_vec_header(self.b, tmp, ir.Constant(PTR, None), 0, 0)
                        self.vec_assign(tmp, rt, vslot, vt)
                    v = self.b.load(tmp, typ=self.lt(rt))
                else:
                    v = self.b.load(vslot, typ=self.lt(rt))
                    if is_csr(rt):
                        self.b.store(ir.Constant(PTR, None), self.b.gep(self.csr_data(vslot), [ci(0), ci(0)], inbounds=True, source_etype=VEC))
                        self.b.store(ir.Constant(PTR, None), self.b.gep(self.csr_offs(vslot), [ci(0), ci(0)], inbounds=True, source_etype=VEC))
                    else:
                        self.b.store(ir.Constant(PTR, None), self.b.gep(vslot, [ci(0), ci(0)], inbounds=True, source_etype=VEC))
            else:
                src = self.addr(s.value)
                v = self.b.load(src, typ=self.lt(rt))
        else:
            v = self.coerce(self.value(s.value), self.ty(s.value), rt)
        self.emit_return_value(v)

    def emit_return_value(self, v) -> None:
        for name, (slot, t) in self.slots.items():
            if name not in self.fi.params:
                if isinstance(t, StructT) and has_owned_field(t):
                    self.free_owned_struct(slot, t)
                elif isinstance(t, Vec):
                    if is_csr(t):
                        self.free_csr(slot)
                    else:
                        self.free_vec(slot)
                elif isinstance(t, HandleT):
                    loc = self.fi.locals.get(name)
                    if loc and not loc.escapes and name not in self.returned:
                        self.free_handle(slot, t)
        if self.raii_mark is not None:
            self.b.call(self.mg.raii_restore, [self.raii_mark])
        rt = self.fn.function_type.return_type
        if rt == VOIDT:
            self.b.ret_void()
        else:
            self.b.ret(v if v is not None else ir.Constant(rt, None))

    def s_If(self, s) -> None:
        c = self.cond(s.test)
        then_b = self.fn.append_basic_block("then")
        else_b = self.fn.append_basic_block("else")
        end_b = self.fn.append_basic_block("endif")
        self.b.cbranch(c, then_b, else_b)
        for blk, body in ((then_b, s.body), (else_b, s.orelse)):
            self.b.position_at_end(blk)
            self.block(body)
            if not self.terminated():
                self.b.branch(end_b)
        self.b.position_at_end(end_b)

    def s_While(self, s) -> None:
        cb, bb, eb = (self.fn.append_basic_block(n) for n in ("wcond", "wbody", "wend"))
        self.b.branch(cb)
        self.b.position_at_end(cb)
        self.b.cbranch(self.cond(s.test), bb, eb)
        self.b.position_at_end(bb)
        self.loops.append((cb, eb))
        self.block(s.body)
        self.loops.pop()
        if not self.terminated():
            self.b.branch(cb)
        self.b.position_at_end(eb)

    def s_For(self, s) -> None:
        it = s.iter
        if (isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "enumerate"
                and isinstance(s.target, ast.Tuple) and len(s.target.elts) == 2
                and all(isinstance(e, ast.Name) for e in s.target.elts)
                and len(it.args) in (1, 2)):
            idx_slot, idx_vt = self.slots[s.target.elts[0].id]
            val_slot, val_vt = self.slots[s.target.elts[1].id]
            seq_ast = it.args[0]
            start_v = self.coerce(self.value(it.args[1]), self.ty(it.args[1]), I64) if len(it.args) == 2 else ci(0, I64T)
            if is_csr(self.ty(seq_ast)):
                base = self.addr(seq_ast)
                elem_t = resolve(self.ty(seq_ast).elem).elem
                nrows = self.csr_nrows(base)
                idx = self.alloca(I64T, "enum_row_i")
                self.b.store(ci(0, I64T), idx)
                def _bind_csr():
                    cur = self.b.load(idx, typ=I64T)
                    self.b.store(self.coerce(self.b.add(cur, start_v), I64, idx_vt), idx_slot)
                    self.b.store(self.csr_row_view_val(base, elem_t, cur, s, check=False), val_slot)
                self.loop(s, lambda: self.b.icmp_signed("<", self.b.load(idx, typ=I64T), nrows),
                          _bind_csr,
                          lambda: self.b.store(self.b.add(self.b.load(idx, typ=I64T), ci(1, I64T)), idx))
                return
            ptr, n, elem = self.seq_view(seq_ast)
            idx = self.alloca(I64T, "enum_i")
            self.b.store(ci(0, I64T), idx)
            def _bind_seq():
                cur = self.b.load(idx, typ=I64T)
                self.b.store(self.coerce(self.b.add(cur, start_v), I64, idx_vt), idx_slot)
                self.bind_elem(val_slot, val_vt, ptr, idx, elem)
            self.loop(s, lambda: self.b.icmp_signed("<", self.b.load(idx, typ=I64T), n),
                      _bind_seq,
                      lambda: self.b.store(self.b.add(self.b.load(idx, typ=I64T), ci(1, I64T)), idx))
            return
        if not isinstance(s.target, ast.Name):
            self.err("for-target must be a simple name", s)
        slot, vt = self.slots[s.target.id]
        if (isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "parallel") \
                or id(s) in self.parallel_top_loops:
            return self.for_parallel(s)
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "range":
            return self.for_range(s, slot, vt)
        if is_csr(self.ty(it)):
            base = self.addr(it)
            elem_t = resolve(self.ty(it).elem).elem
            nrows = self.csr_nrows(base)
            idx = self.alloca(I64T, "row_i")
            self.b.store(ci(0, I64T), idx)
            self.loop(s, lambda: self.b.icmp_signed("<", self.b.load(idx, typ=I64T), nrows),
                      lambda: self.b.store(self.csr_row_view_val(base, elem_t, self.b.load(idx, typ=I64T), s, check=False), slot),
                      lambda: self.b.store(self.b.add(self.b.load(idx, typ=I64T), ci(1, I64T)), idx))
            return
        ptr, n, elem = self.seq_view(it)
        idx = self.alloca(I64T, "i")
        self.b.store(ci(0, I64T), idx)
        self.loop(s, lambda: self.b.icmp_signed("<", self.b.load(idx, typ=I64T), n),
                  lambda: self.bind_elem(slot, vt, ptr, idx, elem),
                  lambda: self.b.store(self.b.add(self.b.load(idx, typ=I64T), ci(1, I64T)), idx))

    def bind_elem(self, slot, vt, ptr, idx, elem) -> None:
        ep = self.b.gep(ptr, [self.b.load(idx, typ=I64T)], inbounds=True, source_etype=self.lt(elem))
        if is_agg(elem):
            self.memcpy(slot, ep, elem.size)
        else:
            self.b.store(self.coerce(self.b.load(ep, typ=self.lt(elem)), elem, vt), slot)

    def for_parallel(self, s: ast.For) -> None:
        """Outline a data-parallel loop body into an internal worker function dispatched via pa_parallel_for."""
        args = [self.coerce(self.value(a), self.ty(a), I64) for a in s.iter.args]
        if len(args) == 1:
            start, stop = ci(0, I64T), args[0]
        elif len(args) == 2:
            start, stop = args[0], args[1]
        else:
            self.err("parallel loop expects 1 or 2 range arguments", s)

        # Collect thread-private locals (loop var + variables assigned inside loop body) vs captured outer vars
        priv_names: set[str] = {s.target.id}
        referenced: set[str] = set()
        for n in ast.walk(ast.Module(body=s.body, type_ignores=[])):
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        priv_names.add(t.id)
                    elif isinstance(t, ast.Tuple):
                        for elt in t.elts:
                            if isinstance(elt, ast.Name):
                                priv_names.add(elt.id)
            elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
                priv_names.add(n.target.id)
            elif isinstance(n, ast.For):
                if isinstance(n.target, ast.Name):
                    priv_names.add(n.target.id)
                elif isinstance(n.target, ast.Tuple):
                    for elt in n.target.elts:
                        if isinstance(elt, ast.Name):
                            priv_names.add(elt.id)
            elif isinstance(n, ast.Name) and n.id in self.slots:
                referenced.add(n.id)
        captured_names = sorted(n for n in referenced if n not in priv_names)

        ctx_ty = ir.LiteralStructType([PTR] * max(len(captured_names), 1))
        self.mg.par_counter += 1
        wname = f"pa_par_{self.fi.name}_{self.mg.par_counter}"
        wfn = ir.Function(self.mg.m, ir.FunctionType(VOIDT, [I64T, I64T, PTR]), wname)
        wfn.linkage = "internal"

        worker = FnGen(self.mg, self.fi, wfn, is_par_worker=True)
        for idx, cname in enumerate(captured_names):
            _, ct = self.slots[cname]
            p = worker.entry_b.load(
                worker.entry_b.gep(wfn.args[2], [ci(0), ci(idx)], inbounds=True, source_etype=ctx_ty),
                typ=PTR,
            )
            worker.slots[cname] = (p, ct)

        priv_heap = []
        for pname in sorted(priv_names):
            if pname not in self.slots:
                continue
            pt = resolve(self.slots[pname][1])
            worker.init_local(pname, pt)
            if isinstance(pt, (Vec, HandleT)):
                priv_heap.append((pname, worker.slots[pname][0], pt))

        if priv_heap:
            worker.raii_mark = worker.entry_b.call(self.mg.raii_mark, [])
            for pname, pslot, pt in priv_heap:
                if isinstance(pt, HandleT):
                    nd = worker.alloca(RAII_NODE, pname + ".raii_h")
                    worker.entry_b.call(self.mg.raii_push_dtor, [nd, pslot, self.mg.get_dtor(pt.dtor)])
                elif is_csr(pt):
                    n1 = worker.alloca(RAII_NODE, pname + ".raii_d")
                    n2 = worker.alloca(RAII_NODE, pname + ".raii_o")
                    worker.entry_b.call(self.mg.raii_push, [n1, worker.csr_data(pslot, worker.entry_b)])
                    worker.entry_b.call(self.mg.raii_push, [n2, worker.csr_offs(pslot, worker.entry_b)])
                else:
                    nd = worker.alloca(RAII_NODE, pname + ".raii")
                    worker.entry_b.call(self.mg.raii_push, [nd, pslot])

        iv_slot = worker.slots[s.target.id][0]
        worker.b.store(wfn.args[0], iv_slot)

        def step_fn() -> None:
            for _, pslot, pt in priv_heap:
                if isinstance(pt, HandleT):
                    worker.free_handle(pslot, pt)
                else:
                    worker.reset_vec(pslot, pt)
            worker.b.store(worker.b.add(worker.b.load(iv_slot, typ=I64T), ci(1, I64T)), iv_slot)

        worker.loop(
            s,
            lambda: worker.b.icmp_signed("<", worker.b.load(iv_slot, typ=I64T), wfn.args[1]),
            lambda: None,
            step_fn,
        )
        if worker.raii_mark is not None:
            worker.b.call(self.mg.raii_restore, [worker.raii_mark])
        worker.b.ret_void()
        worker.entry_b.branch(wfn.basic_blocks[1])

        ctx_slot = self.alloca(ctx_ty, "par_ctx")
        for idx, cname in enumerate(captured_names):
            self.b.store(
                self.slots[cname][0],
                self.b.gep(ctx_slot, [ci(0), ci(idx)], inbounds=True, source_etype=ctx_ty),
            )
        self.b.call(self.mg.parallel_for, [start, stop, wfn, ctx_slot])

    def for_range(self, s, slot, vt) -> None:
        args = [self.coerce(self.value(a), self.ty(a), vt) for a in s.iter.args]
        lt = self.lt(vt)
        start, stop, step = (args[0], args[1], args[2]) if len(args) == 3 else \
            (ir.Constant(lt, 0), args[0], ir.Constant(lt, 1)) if len(args) == 1 else (args[0], args[1], ir.Constant(lt, 1))
        self.b.store(start, slot)
        cur = lambda: self.b.load(slot, typ=lt)
        if len(s.iter.args) < 3:
            cond = lambda: self.b.icmp_signed("<", cur(), stop)
        else:
            cv = const_value(s.iter.args[2], self.info.consts)
            if cv == 0:
                self.err("range() step must not be zero", s)
            if cv is not None:
                op = "<" if cv > 0 else ">"
                cond = lambda: self.b.icmp_signed(op, cur(), stop)
            else:                    # runtime step: decide the direction once, before the loop
                self.guard(self.b.icmp_signed("!=", step, ir.Constant(lt, 0)), "ValueError",
                           "range() arg 3 must not be zero", s)
                up = self.b.icmp_signed(">", step, ir.Constant(lt, 0))
                cond = lambda: self.b.select(up, self.b.icmp_signed("<", cur(), stop),
                                             self.b.icmp_signed(">", cur(), stop))
        pushed_bce = False
        if self.mg.check_bounds and len(s.iter.args) == 1 and s.target.id not in self._bce_loop_var_mut:
            stop_ast = s.iter.args[0]
            if (isinstance(stop_ast, ast.Call) and isinstance(stop_ast.func, ast.Name)
                    and stop_ast.func.id == "len" and len(stop_ast.args) == 1
                    and isinstance(stop_ast.args[0], ast.Name)
                    and stop_ast.args[0].id not in self._bce_vec_mut):
                self.bce_scopes.append((s.target.id, stop_ast.args[0].id, None, None))
                pushed_bce = True
            else:
                cs = const_value(stop_ast, self.info.consts)
                if cs is not None and cs >= 0:
                    self.bce_scopes.append((s.target.id, None, cs, None))
                    pushed_bce = True
                elif isinstance(stop_ast, ast.Name) and stop_ast.id not in self._bce_var_reassigned:
                    self.bce_scopes.append((s.target.id, None, None, stop_ast.id))
                    pushed_bce = True
        self.loop(s, cond, lambda: None, lambda: self.b.store(self.b.add(cur(), step), slot))
        if pushed_bce:
            self.bce_scopes.pop()

    def loop(self, s, cond_fn, prologue, step_fn, body=None) -> None:
        cb, bb, sb, eb = (self.fn.append_basic_block(n) for n in ("fcond", "fbody", "fstep", "fend"))
        self.b.branch(cb)
        self.b.position_at_end(cb)
        self.b.cbranch(cond_fn(), bb, eb)
        self.b.position_at_end(bb)
        prologue()
        self.loops.append((sb, eb))
        self.block(s.body if body is None else body)
        self.loops.pop()
        if not self.terminated():
            self.b.branch(sb)
        self.b.position_at_end(sb)
        step_fn()
        self.b.branch(cb)
        self.b.position_at_end(eb)

    # ---- append ------------------------------------------------------
    def append(self, e: ast.Call) -> None:
        recv = e.func.value
        t = self.ty(recv)
        if is_csr(t):
            return self.csr_append_row(self.addr(recv), t, e.args[0])
        if not isinstance(t, (Vec, StackVec)):
            self.err("append() requires a list built from []", e)
        if is_agg(t.elem):
            val_addr = self.addr(e.args[0])
            base = self.addr(recv)
            b = self.b
            hp = lambda i: b.gep(base, [ci(0), ci(i)], inbounds=True, source_etype=VEC)
            n = b.load(hp(1), typ=I64T)
            if isinstance(t, Vec):
                self.grow_if_full(base, hp, n, t)
            ptr = b.load(hp(0), typ=PTR)
            ep = b.gep(ptr, [n], inbounds=True, source_etype=self.lt(t.elem))
            self.memcpy(ep, val_addr, t.elem.size)
            b.store(b.add(n, ci(1, I64T)), hp(1))
            return
        arg_t = self.ty(e.args[0])
        if t.elem == STR_VIEW and is_str(arg_t):
            val = self.view_of(e.args[0])
        else:
            val = self.coerce(self.value(e.args[0]), arg_t, t.elem)
        base = self.addr(recv)
        b = self.b
        hp = lambda i: b.gep(base, [ci(0), ci(i)], inbounds=True, source_etype=VEC)
        n = b.load(hp(1), typ=I64T)
        if isinstance(t, Vec):
            self.grow_if_full(base, hp, n, t)
        ptr = b.load(hp(0), typ=PTR)
        ep = b.gep(ptr, [n], inbounds=True, source_etype=self.lt(t.elem))
        b.store(val, ep)
        b.store(b.add(n, ci(1, I64T)), hp(1))

    def csr_nrows(self, base):
        b = self.b
        offs_h = self.csr_offs(base)
        olen = b.load(b.gep(offs_h, [ci(0), ci(1)], inbounds=True, source_etype=VEC), typ=I64T)
        return b.select(b.icmp_signed(">", olen, ci(0, I64T)), b.sub(olen, ci(1, I64T)), ci(0, I64T))

    def csr_row_view_val(self, base, elem_t: Type, idx, node, check: bool = True):
        b = self.b
        if check:
            self.check_index(idx, self.csr_nrows(base), node)
        offs_h = self.csr_offs(base)
        op = b.load(b.gep(offs_h, [ci(0), ci(0)], inbounds=True, source_etype=VEC), typ=PTR)
        start = b.load(b.gep(op, [idx], inbounds=True, source_etype=I64T), typ=I64T)
        end = b.load(b.gep(op, [b.add(idx, ci(1, I64T))], inbounds=True, source_etype=I64T), typ=I64T)
        dp = b.load(b.gep(self.csr_data(base), [ci(0), ci(0)], inbounds=True, source_etype=VEC), typ=PTR)
        rp = b.gep(dp, [start], inbounds=True, source_etype=self.lt(elem_t))
        v = b.insert_value(ir.Constant(VIEW, ir.Undefined), rp, 0)
        return b.insert_value(v, b.sub(end, start), 1)

    def _ensure_vec_cap(self, vec_slot, need, elem_size: int) -> None:
        b = self.b
        hp = lambda i: b.gep(vec_slot, [ci(0), ci(i)], inbounds=True, source_etype=VEC)
        cap = b.load(hp(2), typ=I64T)
        grow, cont = self.fn.append_basic_block("csr_grow"), self.fn.append_basic_block("csr_grown")
        b.cbranch(b.icmp_signed(">", need, cap), grow, cont)
        b.position_at_end(grow)
        self.guard(b.icmp_signed("<=", cap, ci((1 << 61), I64T)), "OverflowError", "vector capacity overflow", self.fi.node)
        doubled = b.select(b.icmp_signed("==", cap, ci(0, I64T)), ci(16, I64T), b.mul(cap, ci(2, I64T)))
        newcap = b.select(b.icmp_signed(">", need, doubled), need, doubled)
        newp = self.checked_realloc(b.load(hp(0), typ=PTR), newcap, elem_size, self.fi.node)
        b.store(newp, hp(0))
        b.store(newcap, hp(2))
        b.branch(cont)
        b.position_at_end(cont)

    def csr_append_row(self, base, csr_t: Type, row_expr) -> None:
        b = self.b
        elem_t = resolve(csr_t.elem).elem
        data_h, offs_h = self.csr_data(base), self.csr_offs(base)
        dh = lambda i: b.gep(data_h, [ci(0), ci(i)], inbounds=True, source_etype=VEC)
        oh = lambda i: b.gep(offs_h, [ci(0), ci(i)], inbounds=True, source_etype=VEC)
        dlen = b.load(dh(1), typ=I64T)
        if isinstance(row_expr, ast.List) and not row_expr.elts:
            new_dlen = dlen
        else:
            rptr, rn, relem = self.seq_view(row_expr)
            new_dlen = b.add(dlen, rn)
            self._ensure_vec_cap(data_h, new_dlen, elem_t.size)
            dp = b.load(dh(0), typ=PTR)
            dst = b.gep(dp, [dlen], inbounds=True, source_etype=self.lt(elem_t))
            if relem == elem_t:
                self.memcpy(dst, rptr, b.mul(rn, ci(elem_t.size, I64T)))
            else:
                # Element-wise coercion (e.g. appending i64 row into Vec[Vec[f64]])
                idx = self.alloca(I64T, "ci")
                b.store(ci(0, I64T), idx)
                c_bb, b_bb, e_bb = (self.fn.append_basic_block(k) for k in ("c_cond", "c_body", "c_end"))
                b.branch(c_bb)
                b.position_at_end(c_bb)
                iv = b.load(idx, typ=I64T)
                b.cbranch(b.icmp_signed("<", iv, rn), b_bb, e_bb)
                b.position_at_end(b_bb)
                sv = b.load(b.gep(rptr, [iv], inbounds=True, source_etype=self.lt(relem)), typ=self.lt(relem))
                b.store(self.coerce(sv, relem, elem_t), b.gep(dst, [iv], inbounds=True, source_etype=self.lt(elem_t)))
                b.store(b.add(iv, ci(1, I64T)), idx)
                b.branch(c_bb)
                b.position_at_end(e_bb)
            b.store(new_dlen, dh(1))
        # Append new_dlen to offsets (initializing offsets[0] = 0 on first row)
        olen = b.load(oh(1), typ=I64T)
        init_bb, push_bb, done_bb = (self.fn.append_basic_block(k) for k in ("off_init", "off_push", "off_done"))
        b.cbranch(b.icmp_signed("==", olen, ci(0, I64T)), init_bb, push_bb)
        b.position_at_end(init_bb)
        self._ensure_vec_cap(offs_h, ci(2, I64T), 8)
        op0 = b.load(oh(0), typ=PTR)
        b.store(ci(0, I64T), b.gep(op0, [ci(0, I64T)], inbounds=True, source_etype=I64T))
        b.store(new_dlen, b.gep(op0, [ci(1, I64T)], inbounds=True, source_etype=I64T))
        b.store(ci(2, I64T), oh(1))
        b.branch(done_bb)
        b.position_at_end(push_bb)
        self._ensure_vec_cap(offs_h, b.add(olen, ci(1, I64T)), 8)
        op1 = b.load(oh(0), typ=PTR)
        b.store(new_dlen, b.gep(op1, [olen], inbounds=True, source_etype=I64T))
        b.store(b.add(olen, ci(1, I64T)), oh(1))
        b.branch(done_bb)
        b.position_at_end(done_bb)

    def grow_if_full(self, base, hp, n, t) -> None:
        b = self.b
        cap = b.load(hp(2), typ=I64T)
        grow, cont = self.fn.append_basic_block("grow"), self.fn.append_basic_block("grown")
        b.cbranch(b.icmp_signed(">=", n, cap), grow, cont)
        b.position_at_end(grow)
        self.guard(b.icmp_signed("<=", cap, ci((1 << 61), I64T)), "OverflowError", "vector capacity overflow", self.fi.node)
        newcap = b.select(b.icmp_signed("==", cap, ci(0, I64T)), ci(16, I64T), b.mul(cap, ci(2, I64T)))
        newp = self.checked_realloc(b.load(hp(0), typ=PTR), newcap, t.elem.size, self.fi.node)
        b.store(newp, hp(0))
        b.store(newcap, hp(2))
        b.branch(cont)
        b.position_at_end(cont)

    # ---- conditions & arithmetic -------------------------------------
    def cond(self, e) -> ir.Value:
        v, t = self.value(e), self.ty(e)
        if v.type == I1:
            return v
        if isinstance(v.type, (ir.FloatType, ir.DoubleType)):
            return self.b.fcmp_ordered("!=", v, ir.Constant(v.type, 0.0))
        return self.b.icmp_signed("!=", v, ir.Constant(v.type, 0))

    def coerce(self, v, frm: Type, to: Type):
        frm, to = resolve(frm), resolve(to)
        want = self.lt(to)
        if v.type == want or to == UNKNOWN:
            return v
        b = self.b
        fi_, ti = isinstance(v.type, ir.IntType), isinstance(want, ir.IntType)
        if want == I1:
            return b.fcmp_ordered("!=", v, ir.Constant(v.type, 0.0)) if not fi_ else b.icmp_signed("!=", v, ir.Constant(v.type, 0))
        if fi_ and ti:
            if v.type.width < want.width:
                return b.zext(v, want) if frm in (U8, U32, BOOL) else b.sext(v, want)
            return b.trunc(v, want)
        if fi_ and not ti:
            return b.uitofp(v, want) if frm in (U8, U32, U64, BOOL) else b.sitofp(v, want)
        if not fi_ and ti:
            return b.fptoui(v, want) if to in UNSIGNED else b.fptosi(v, want)
        if not isinstance(v.type, (ir.FloatType, ir.DoubleType)) or not isinstance(want, (ir.FloatType, ir.DoubleType)):
            self.err(f"cannot coerce {frm.fmt()} to {to.fmt()}", None)
        return b.fpext(v, want) if want == F64T else b.fptrunc(v, want)

    def binop_type(self, a: Type, b: Type, op) -> Type:
        from .types import promote
        if isinstance(op, ast.Div):
            return F32 if (F32 in (a, b) and F64 not in (a, b)) else F64
        return promote(a, b)

    def binop(self, op, l, r, t: Type, node):
        b, fl = self.b, t in (F32, F64)
        if isinstance(op, ast.Add): return b.fadd(l, r) if fl else b.add(l, r)
        if isinstance(op, ast.Sub): return b.fsub(l, r) if fl else b.sub(l, r)
        if isinstance(op, ast.Mult): return b.fmul(l, r) if fl else b.mul(l, r)
        if isinstance(op, ast.Div): return b.fdiv(l, r)
        if isinstance(op, ast.FloorDiv):
            if fl:
                self.err("float // is not supported", node)
            return self.int_divmod(l, r, node, True, unsigned=(t in UNSIGNED))
        if isinstance(op, ast.Mod):
            return b.frem(l, r) if fl else self.int_divmod(l, r, node, False, unsigned=(t in UNSIGNED))
        if isinstance(op, ast.Pow):
            if fl:
                lf = b.fpext(l, F64T) if t == F32 else l
                rf = b.fpext(r, F64T) if t == F32 else r
                res = b.call(self.mg.math_fns["pow"], [lf, rf])
                return b.fptrunc(res, F32T) if t == F32 else res
            return self.int_pow(l, r, t, node)
        if fl:
            self.err(f"operator {type(op).__name__} on floats is not supported", node)
        rshift = b.lshr if t in UNSIGNED else b.ashr
        for cls, f in ((ast.BitAnd, b.and_), (ast.BitOr, b.or_), (ast.BitXor, b.xor)):
            if isinstance(op, cls):
                return f(l, r)
        for cls, f in ((ast.LShift, b.shl), (ast.RShift, rshift)):
            if isinstance(op, cls):
                bitwidth = 8 if t == U8 else 32 if t in (I32, U32) else 64
                rhs_node = node.right if isinstance(node, ast.BinOp) else getattr(node, "value", None)
                cv = const_value(rhs_node, self.info.consts) if rhs_node is not None else None
                if cv is not None and not (0 <= cv < bitwidth):
                    raise CodegenError(f"shift count {cv} out of range for {t.name} (0..{bitwidth - 1})", node)
                self.guard(b.icmp_unsigned("<", r, ir.Constant(r.type, bitwidth)), "ValueError",
                           f"shift count out of range for {t.name}", node)
                return f(l, r)
        self.err(f"operator {type(op).__name__} is not supported", node)

    def int_pow(self, l, r, t: Type, node):
        """Integer exponentiation by squaring; negative signed exponent raises ValueError."""
        b = self.b
        ty = l.type
        zero, one = ir.Constant(ty, 0), ir.Constant(ty, 1)
        if t not in UNSIGNED:
            self.guard(b.icmp_signed(">=", r, zero), "ValueError",
                       "negative integer exponent (use float base for negative powers)", node)
        res_slot = self.alloca(ty, "pow_res")
        base_slot = self.alloca(ty, "pow_base")
        exp_slot = self.alloca(ty, "pow_exp")
        b.store(one, res_slot)
        b.store(l, base_slot)
        b.store(r, exp_slot)
        cond_bb = self.fn.append_basic_block("pow_cond")
        body_bb = self.fn.append_basic_block("pow_body")
        end_bb = self.fn.append_basic_block("pow_end")
        b.branch(cond_bb)
        b.position_at_end(cond_bb)
        exp = b.load(exp_slot, typ=ty)
        b.cbranch(b.icmp_unsigned("!=", exp, zero), body_bb, end_bb)
        b.position_at_end(body_bb)
        cur_res = b.load(res_slot, typ=ty)
        cur_base = b.load(base_slot, typ=ty)
        odd = b.icmp_unsigned("!=", b.and_(exp, one), zero)
        b.store(b.select(odd, b.mul(cur_res, cur_base), cur_res), res_slot)
        b.store(b.mul(cur_base, cur_base), base_slot)
        b.store(b.lshr(exp, one), exp_slot)
        b.branch(cond_bb)
        b.position_at_end(end_bb)
        return b.load(res_slot, typ=ty)

    def int_divmod(self, l, r, node, is_div: bool, unsigned: bool = False):
        """Integer // and %: divisor 0 raises ZeroDivisionError; x // -1 and x % -1 cannot trap on INT_MIN."""
        b = self.b
        self.guard(b.icmp_signed("!=", r, ir.Constant(r.type, 0)), "ZeroDivisionError",
                   "integer division or modulo by zero", node)
        if unsigned:
            return b.udiv(l, r) if is_div else b.urem(l, r)
        m1 = b.icmp_signed("==", r, ir.Constant(r.type, -1))
        safe = b.select(m1, ir.Constant(r.type, 1), r)
        if is_div:
            return b.select(m1, b.neg(l), b.sdiv(l, safe))
        return b.select(m1, ir.Constant(r.type, 0), b.srem(l, safe))

    # ---- expressions (scalars / views by value) ----------------------
    def value(self, e) -> ir.Value:
        h = getattr(self, "v_" + type(e).__name__, None)
        if h is None:
            self.err(f"expression '{type(e).__name__}' is not supported by the code generator", e)
        return h(e)

    def v_Constant(self, e):
        v = e.value
        if isinstance(v, bool): return ir.Constant(I1, int(v))
        if isinstance(v, int): return ci(v, I32T if self.ty(e) == I32 else I64T)
        if isinstance(v, float): return ir.Constant(F64T, v)
        if isinstance(v, str):
            raw = v.encode("utf-8")
            view = ir.Constant(VIEW, ir.Undefined)
            view = self.b.insert_value(view, self.mg.cstr(v), 0)
            return self.b.insert_value(view, ci(len(raw), I64T), 1)
        if isinstance(v, bytes):
            view = ir.Constant(VIEW, ir.Undefined)
            view = self.b.insert_value(view, self.mg.cbytes(v), 0)
            return self.b.insert_value(view, ci(len(v), I64T), 1)
        self.err("unsupported constant", e)

    def v_Name(self, e):
        if e.id in self.slots:
            slot, t = self.slots[e.id]
            return self.b.load(slot, typ=self.lt(t, e))
        if e.id in self.info.consts:
            return ci(self.info.consts[e.id], I32T if self.ty(e) == I32 else I64T)
        if e.id in self.info.fconsts:
            val, t = self.info.fconsts[e.id]
            if t == BOOL:
                return ir.Constant(I1, int(val))
            if t == F64:
                return ir.Constant(F64T, val)
            return self.v_Constant(ast.Constant(value=val))
        self.err(f"unknown name '{e.id}'", e)

    def v_UnaryOp(self, e):
        if isinstance(e.op, ast.Not):
            return self.b.xor(self.cond(e.operand), ir.Constant(I1, 1))
        v, t = self.value(e.operand), self.ty(e.operand)
        if t == BOOL:
            v, t = self.coerce(v, t, I32), I32
        if isinstance(e.op, ast.USub):
            return self.b.fneg(v) if t in (F32, F64) else self.b.neg(v)
        if isinstance(e.op, ast.Invert):
            return self.b.not_(v)
        return v

    def v_BinOp(self, e):
        lt_, rt = self.ty(e.left), self.ty(e.right)
        t = self.binop_type(lt_, rt, e.op)
        l, r = self.coerce(self.value(e.left), lt_, t), self.coerce(self.value(e.right), rt, t)
        return self.binop(e.op, l, r, t, e)

    def v_Compare(self, e):
        res, left = None, e.left
        for op, right in zip(e.ops, e.comparators):
            c = self.compare_one(op, left, right, e)
            res = c if res is None else self.b.and_(res, c)
            left = right
        return res

    def compare_one(self, op, a, bnode, e):
        from .types import promote
        at, bt = self.ty(a), self.ty(bnode)
        if isinstance(op, (ast.In, ast.NotIn)) and isinstance(bt, MapT):
            mv = self.value(bnode)
            kargs, ktys, ksuf = self._map_key_args(bt, a)
            fn = self.mg.get_map_fn(f"pa_map_has_{ksuf}", I32T, [PTR, *ktys])
            r = self.b.call(fn, [mv, *kargs])
            return self.b.icmp_signed("==" if isinstance(op, ast.NotIn) else "!=", r, ci(0, I32T))
        if isinstance(op, (ast.In, ast.NotIn)) and is_str(at) and is_str(bt):
            self.mg.stdlib_used = True
            hp, hn, _ = self.seq_view(bnode)
            np, nn, _ = self.seq_view(a)
            fn = self.mg.get_map_fn("pa_bytes_find", I64T, [PTR, I64T, PTR, I64T, I64T])
            pos = self.b.call(fn, [hp, hn, np, nn, ci(0, I64T)])
            return self.b.icmp_signed("<" if isinstance(op, ast.NotIn) else ">=", pos, ci(0, I64T))
        if is_str(at) and is_str(bt) and isinstance(op, (ast.Eq, ast.NotEq)):
            return self.str_equal(a, bnode, isinstance(op, ast.NotEq))
        if is_bytes(at) and is_bytes(bt) and isinstance(op, (ast.Eq, ast.NotEq)):
            return self.bytes_equal(a, bnode, isinstance(op, ast.NotEq))
        t = promote(at, bt)
        l, r = self.coerce(self.value(a), at, t), self.coerce(self.value(bnode), bt, t)
        name = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=", ast.Eq: "==", ast.NotEq: "!="}.get(type(op))
        if name is None:
            self.err("unsupported comparison operator", e)
        if t in (F32, F64):
            return self.b.fcmp_ordered(name, l, r) if name != "!=" else self.b.fcmp_unordered("!=", l, r)
        if t in (U8, U32, U64, BOOL):
            return self.b.icmp_unsigned(name, l, r)
        return self.b.icmp_signed(name, l, r)

    def bytes_view_of(self, e):
        """bytes_view / str_view value {ptr, i64} of any byte-like or string-like expression."""
        b = self.b
        p, n, _ = self.seq_view(e)
        v = b.insert_value(ir.Constant(VIEW, ir.Undefined), p, 0)
        return b.insert_value(v, n, 1)

    def span_view_of(self, e):
        """Zero-copy Span view {ptr, i64} of any FixedList, Vec, StackVec, or Span expression."""
        t = self.ty(e)
        if isinstance(t, Span):
            return self.value(e)
        b = self.b
        p, n, _ = self.seq_view(e)
        v = b.insert_value(ir.Constant(VIEW, ir.Undefined), p, 0)
        return b.insert_value(v, n, 1)

    def bytes_equal(self, a, bnode, negate: bool):
        b = self.b
        pa, la, _ = self.seq_view(a)
        pb, lb, _ = self.seq_view(bnode)
        same_len = b.icmp_signed("==", la, lb)
        n = b.select(same_len, la, ci(0, I64T))
        r = b.call(self.mg.memcmp, [pa, pb, n])
        eq = b.and_(same_len, b.icmp_signed("==", r, ci(0)))
        return b.xor(eq, ir.Constant(I1, 1)) if negate else eq

    def str_equal(self, a, bnode, negate: bool):
        b = self.b
        va, vb = self.view_of(a), self.view_of(bnode)
        la, lb = b.extract_value(va, 1), b.extract_value(vb, 1)
        same_len = b.icmp_signed("==", la, lb)
        n = b.select(same_len, la, ci(0, I64T))
        r = b.call(self.mg.memcmp, [b.extract_value(va, 0), b.extract_value(vb, 0), n])
        eq = b.and_(same_len, b.icmp_signed("==", r, ci(0)))
        return b.xor(eq, ir.Constant(I1, 1)) if negate else eq

    def v_BoolOp(self, e):
        is_and = isinstance(e.op, ast.And)
        res = self.alloca(I1, "bool")
        self.b.store(self.cond(e.values[0]), res)
        end = self.fn.append_basic_block("bend")
        for v in e.values[1:]:
            nxt = self.fn.append_basic_block("bnext")
            cur = self.b.load(res, typ=I1)
            self.b.cbranch(cur, nxt, end) if is_and else self.b.cbranch(cur, end, nxt)
            self.b.position_at_end(nxt)
            self.b.store(self.cond(v), res)
        self.b.branch(end)
        self.b.position_at_end(end)
        return self.b.load(res, typ=I1)

    def v_IfExp(self, e):
        t = self.ty(e)
        if is_agg(t):
            self.err("conditional expression of aggregates is not supported", e)
        slot = self.alloca(self.lt(t), "ifx")
        tb, eb, nb = (self.fn.append_basic_block(n) for n in ("ift", "ife", "ifend"))
        self.b.cbranch(self.cond(e.test), tb, eb)
        for blk, x in ((tb, e.body), (eb, e.orelse)):
            self.b.position_at_end(blk)
            self.b.store(self.coerce(self.value(x), self.ty(x), t), slot)
            self.b.branch(nb)
        self.b.position_at_end(nb)
        return self.b.load(slot, typ=self.lt(t))

    def v_Subscript(self, e):
        if isinstance(e.slice, ast.Slice):
            return self.str_slice(e)
        bt = self.ty(e.value)
        if isinstance(bt, MapT):
            return self.map_get_item(e.value, bt, e.slice, e)
        if is_csr(bt) and not isinstance(e.slice, ast.Tuple):
            return self.csr_row_view_val(self.addr(e.value), resolve(bt.elem).elem, self.index_value(e.slice), e)
        t = self.ty(e)
        return self.b.load(self.addr_of(e), typ=self.lt(t, e))

    def str_slice(self, e):
        """Zero-copy str_view / bytes_view slice s[a:b] with Python-compatible negative-index and [0, len] clamping."""
        b = self.b
        t = self.ty(e.value)
        if not (is_str(t) or is_bytes(t)):
            self.err("slices are only supported on strings/bytes (use span(arr, start, len) for lists)", e)
        if e.slice.step is not None:
            self.err("stepped slicing is not supported (not contiguous)", e)
        ptr, n, _ = self.seq_view(e.value)
        zero = ci(0, I64T)

        def clamp_idx(expr, default):
            if expr is None:
                return default
            idx = self.coerce(self.value(expr), self.ty(expr), I64)
            neg = b.icmp_signed("<", idx, zero)
            idx = b.select(neg, b.add(idx, n), idx)
            idx = b.select(b.icmp_signed("<", idx, zero), zero, idx)
            return b.select(b.icmp_signed(">", idx, n), n, idx)

        lo = clamp_idx(e.slice.lower, zero)
        hi = clamp_idx(e.slice.upper, n)
        hi = b.select(b.icmp_signed("<", hi, lo), lo, hi)
        p = b.gep(ptr, [lo], inbounds=True, source_etype=I8)
        ln = b.sub(hi, lo)
        v = b.insert_value(ir.Constant(VIEW, ir.Undefined), p, 0)
        return b.insert_value(v, ln, 1)

    def v_Attribute(self, e):
        if isinstance(e.value, ast.Name) and e.value.id in self.cached_struct_vals:
            bt = self.ty(e.value)
            if isinstance(bt, StructT):
                idx = [n for n, _ in bt.fields].index(e.attr)
                return self.b.extract_value(self.cached_struct_vals[e.value.id], idx)
        return self.b.load(self.addr_of(e), typ=self.lt(self.ty(e), e))

    def v_Call(self, e):
        f = e.func
        if isinstance(f, ast.Attribute):
            if isinstance(f.value, ast.Name) and f.value.id in self.info.paw:
                return self.paw_call(e)
            rt = self.ty(f.value)
            if isinstance(rt, (Vec, StackVec)):
                if f.attr == "pop":
                    return self.vec_pop_scalar(e)
                if f.attr == "clear":
                    self.vec_clear(e)
                    return ci(0, I32T)
                if f.attr == "reserve":
                    self.vec_reserve(e)
                    return ci(0, I32T)
            if isinstance(rt, MapT):
                return self.map_method(e, rt)
            if rt == STR_BUF_T:
                return self.strbuf_method(e)
            if rt == PROC_CMD_T:
                return self.proccmd_method(e)
            if isinstance(rt, StructT) and f"{rt.name}__{f.attr}" in self.info.funcs:
                return self.local_call(e, f"{rt.name}__{f.attr}", prefix_args=(f.value,))
            if is_str(rt) and f.attr in ("find", "rfind", "strip", "lstrip", "rstrip", "startswith", "endswith", "replace"):
                return self.str_method(e)
            self.err(f"method call '.{f.attr}()' is not supported", e)
        name = f.id
        if name in self.info.funcs:
            return self.local_call(e, name)
        if name in STDLIB_PRIMITIVES:
            return self.emit_stdlib_prim(STDLIB_PRIMITIVES[name], e)
        if name in self.mg.math_fns:
            want = 3 if name in MATH_TERNARY else (2 if name in MATH_BINARY else 1)
            if len(e.args) != want or e.keywords:
                self.err(f"{name}() expects {want} positional argument(s)", e)
            args = [self.coerce(self.value(a), self.ty(a), F64) for a in e.args]
            return self.b.call(self.mg.math_fns[name], args)
        if name in MATH_PRED:
            return self.emit_math_pred(name, e)
        h = getattr(self, "i_" + name, None)
        if h is None:
            self.err(f"call to unknown function '{name}'", e)
        return h(e)

    def emit_math_pred(self, name: str, e):
        if len(e.args) != 1 or e.keywords:
            self.err(f"{name}() expects 1 positional argument", e)
        b = self.b
        x = self.coerce(self.value(e.args[0]), self.ty(e.args[0]), F64)
        if name == "isnan":
            return b.fcmp_unordered("!=", x, x)
        inf = ir.Constant(F64T, float("inf"))
        ax = b.call(self.mg.llvm_fabs, [x])
        if name == "isinf":
            return b.fcmp_ordered("==", ax, inf)
        return b.fcmp_ordered("<", ax, inf)

    # ---- Vec methods (pop, clear, reserve) ---------------------------
    def vec_pop_ptr(self, e):
        recv = e.func.value
        t = self.ty(recv)
        if not isinstance(t, (Vec, StackVec)):
            self.err("pop() requires a Vec/StackVec", e)
        base = self.addr(recv)
        b = self.b
        hp = lambda i: b.gep(base, [ci(0), ci(i)], inbounds=True, source_etype=VEC)
        n = b.load(hp(1), typ=I64T)
        self.guard(b.icmp_signed(">", n, ci(0, I64T)), "IndexError", "pop from empty list", e)
        new_n = b.sub(n, ci(1, I64T))
        b.store(new_n, hp(1))
        ptr = b.load(hp(0), typ=PTR)
        return b.gep(ptr, [new_n], inbounds=True, source_etype=self.lt(t.elem)), t.elem

    def vec_pop_scalar(self, e):
        ep, elem = self.vec_pop_ptr(e)
        return self.b.load(ep, typ=self.lt(elem, e))

    def vec_pop_agg(self, e):
        ep, elem = self.vec_pop_ptr(e)
        tmp = self.alloca(self.lt(elem, e), "popv")
        self.memcpy(tmp, ep, elem.size)
        return tmp

    def vec_clear(self, e) -> None:
        recv = e.func.value
        t = self.ty(recv)
        base = self.addr(recv)
        if is_csr(t):
            self.b.store(ci(0, I64T), self.b.gep(self.csr_data(base), [ci(0), ci(1)], inbounds=True, source_etype=VEC))
            self.b.store(ci(0, I64T), self.b.gep(self.csr_offs(base), [ci(0), ci(1)], inbounds=True, source_etype=VEC))
        else:
            self.b.store(ci(0, I64T), self.b.gep(base, [ci(0), ci(1)], inbounds=True, source_etype=VEC))

    def vec_reserve(self, e) -> None:
        recv = e.func.value
        t = self.ty(recv)
        cap = self.coerce(self.value(e.args[0]), self.ty(e.args[0]), I64)
        self.guard(self.b.icmp_signed(">=", cap, ci(0, I64T)), "ValueError", "reserve capacity must be non-negative", e)
        if isinstance(t, Vec) and not is_csr(t):
            self._ensure_vec_cap(self.addr(recv), cap, t.elem.size)

    # ---- Map[K, V] lowering ------------------------------------------
    def _map_key_args(self, mt: MapT, kexpr):
        if mt.key == STR_VIEW:
            v = self.view_of(kexpr)
            return [self.b.extract_value(v, 0), self.b.extract_value(v, 1)], [PTR, I64T], "str"
        kv = self.coerce(self.value(kexpr), self.ty(kexpr), I64)
        return [kv], [I64T], "i64"

    def _map_val_suffix(self, mt: MapT):
        if isinstance(mt.val, StrOwned):
            return "str", VIEW
        if mt.val == F64:
            return "f64", F64T
        return "i64", I64T

    def map_set_item(self, m_expr, mt: MapT, k_expr, v_expr, node) -> None:
        mv = self.value(m_expr)
        kargs, ktys, ksuf = self._map_key_args(mt, k_expr)
        vsuf, _ = self._map_val_suffix(mt)
        if vsuf == "str":
            vv = self.view_of(v_expr)
            vargs, vtys = [self.b.extract_value(vv, 0), self.b.extract_value(vv, 1)], [PTR, I64T]
        elif vsuf == "f64":
            vargs, vtys = [self.coerce(self.value(v_expr), self.ty(v_expr), F64)], [F64T]
        else:
            vargs, vtys = [self.coerce(self.value(v_expr), self.ty(v_expr), I64)], [I64T]
        fn = self.mg.get_map_fn(f"pa_map_set_{ksuf}_{vsuf}", VOIDT, [PTR, *ktys, *vtys])
        self.b.call(fn, [mv, *kargs, *vargs])

    def map_get_item(self, m_expr, mt: MapT, k_expr, node):
        mv = self.value(m_expr)
        kargs, ktys, ksuf = self._map_key_args(mt, k_expr)
        vsuf, vlt = self._map_val_suffix(mt)
        line = ci(getattr(node, "lineno", 0), I64T)
        fn_str = self.mg.cstr(self.fi.name)
        if vsuf == "str":
            out = self.alloca(VIEW, "mval")
            fn = self.mg.get_map_fn(f"pa_map_get_{ksuf}_str_checked", VOIDT, [PTR, PTR, *ktys, I64T, PTR])
            self.b.call(fn, [out, mv, *kargs, line, fn_str])
            return self.b.load(out, typ=VIEW)
        fn = self.mg.get_map_fn(f"pa_map_get_{ksuf}_{vsuf}_checked", vlt, [PTR, *ktys, I64T, PTR])
        return self.b.call(fn, [mv, *kargs, line, fn_str])

    def map_method(self, e: ast.Call, mt: MapT):
        attr = e.func.attr
        mv = self.value(e.func.value)
        vsuf, vlt = self._map_val_suffix(mt)
        if attr == "set":
            self.map_set_item(e.func.value, mt, e.args[0], e.args[1], e)
            return ci(0, I32T)
        if attr == "clear":
            fn = self.mg.get_map_fn("pa_map_clear", VOIDT, [PTR])
            self.b.call(fn, [mv])
            return ci(0, I32T)
        if attr == "reserve":
            cap = self.coerce(self.value(e.args[0]), self.ty(e.args[0]), I64)
            fn = self.mg.get_map_fn("pa_map_reserve", VOIDT, [PTR, I64T])
            self.b.call(fn, [mv, cap])
            return ci(0, I32T)
        if attr == "has":
            kargs, ktys, ksuf = self._map_key_args(mt, e.args[0])
            fn = self.mg.get_map_fn(f"pa_map_has_{ksuf}", I32T, [PTR, *ktys])
            r = self.b.call(fn, [mv, *kargs])
            return self.b.icmp_signed("!=", r, ci(0, I32T))
        if attr == "delete":
            kargs, ktys, ksuf = self._map_key_args(mt, e.args[0])
            fn = self.mg.get_map_fn(f"pa_map_del_{ksuf}", I32T, [PTR, *ktys])
            r = self.b.call(fn, [mv, *kargs])
            return self.b.icmp_signed("!=", r, ci(0, I32T))
        if attr == "get":
            kargs, ktys, ksuf = self._map_key_args(mt, e.args[0])
            if vsuf == "str":
                dv = self.view_of(e.args[1])
                out = self.alloca(VIEW, "mget")
                fn = self.mg.get_map_fn(f"pa_map_get_{ksuf}_str_or", VOIDT, [PTR, PTR, *ktys, PTR, I64T])
                self.b.call(fn, [out, mv, *kargs, self.b.extract_value(dv, 0), self.b.extract_value(dv, 1)])
                return self.b.load(out, typ=VIEW)
            dv = self.coerce(self.value(e.args[1]), self.ty(e.args[1]), F64 if vsuf == "f64" else I64)
            fn = self.mg.get_map_fn(f"pa_map_get_{ksuf}_{vsuf}_or", vlt, [PTR, *ktys, vlt])
            return self.b.call(fn, [mv, *kargs, dv])
        if attr == "key_at":
            idx = self.coerce(self.value(e.args[0]), self.ty(e.args[0]), I64)
            line = ci(getattr(e, "lineno", 0), I64T)
            fn_str = self.mg.cstr(self.fi.name)
            if mt.key == STR_VIEW:
                out = self.alloca(VIEW, "mkey")
                fn = self.mg.get_map_fn("pa_map_key_at_str", VOIDT, [PTR, PTR, I64T, I64T, PTR])
                self.b.call(fn, [out, mv, idx, line, fn_str])
                return self.b.load(out, typ=VIEW)
            fn = self.mg.get_map_fn("pa_map_key_at_i64", I64T, [PTR, I64T, I64T, PTR])
            return self.b.call(fn, [mv, idx, line, fn_str])
        if attr == "val_at":
            idx = self.coerce(self.value(e.args[0]), self.ty(e.args[0]), I64)
            line = ci(getattr(e, "lineno", 0), I64T)
            fn_str = self.mg.cstr(self.fi.name)
            if vsuf == "str":
                out = self.alloca(VIEW, "mval")
                fn = self.mg.get_map_fn("pa_map_val_at_str", VOIDT, [PTR, PTR, I64T, I64T, PTR])
                self.b.call(fn, [out, mv, idx, line, fn_str])
                return self.b.load(out, typ=VIEW)
            fn = self.mg.get_map_fn(f"pa_map_val_at_{vsuf}", vlt, [PTR, I64T, I64T, PTR])
            return self.b.call(fn, [mv, idx, line, fn_str])
        self.err(f"unsupported Map method '.{attr}()'", e)

    # ---- Stdlib runtime primitives -----------------------------------
    def emit_stdlib_prim(self, spec: PrimSpec, e: ast.Call, *, want_addr: bool = False):
        if len(e.args) != len(spec.params) or e.keywords:
            self.err(f"{spec.name}() expects {len(spec.params)} positional argument(s)", e)
        fn = self.mg.get_prim(spec)
        b = self.b
        c_args: list[ir.Value] = []
        out_slot = None
        if is_agg(spec.ret):
            out_slot = self.alloca(self.lt(spec.ret, e), "prim_vec")
            c_args.append(out_slot)
        elif is_view(spec.ret):
            out_slot = self.alloca(VIEW, "prim_view")
            c_args.append(out_slot)
        for (kind, pt), a in zip(spec.params, e.args):
            a_raw = a.args[0] if (isinstance(a, ast.Call) and isinstance(a.func, ast.Name) and a.func.id == "mut" and a.args) else a
            if kind in ("view", "mut_view"):
                p, n, elem = self.seq_view(a_raw)
                c_args.extend([p, b.mul(n, ci(elem.size, I64T)) if elem.size != 1 else n])
            elif kind == "mut_vec":
                c_args.append(self.addr(a_raw))
            elif pt == BOOL:
                c_args.append(b.zext(self.cond(a_raw), I32T))
            elif isinstance(pt, HandleT):
                c_args.append(self.value(a_raw))
            else:
                c_args.append(self.coerce(self.value(a_raw), self.ty(a_raw), pt))
        r = b.call(fn, c_args)
        if is_agg(spec.ret):
            return out_slot if want_addr else b.load(out_slot, typ=self.lt(spec.ret, e))
        if is_view(spec.ret):
            return b.load(out_slot, typ=VIEW)
        if spec.ret == BOOL:
            return b.icmp_signed("!=", r, ci(0, I32T))
        if spec.ret == VOID:
            return ci(0, I32T)
        return r

    # ---- intrinsics --------------------------------------------------
    def i_len(self, e):
        t0 = self.ty(e.args[0])
        if isinstance(t0, MapT):
            fn = self.mg.get_map_fn("pa_map_len", I64T, [PTR])
            return self.b.call(fn, [self.value(e.args[0])])
        if is_csr(t0):
            return self.csr_nrows(self.addr(e.args[0]))
        _, n, _ = self.seq_view(e.args[0])
        return n

    def i_ord(self, e):
        if len(e.args) != 1 or e.keywords:
            self.err("ord() expects 1 positional argument", e)
        a0 = e.args[0]
        if isinstance(a0, ast.Constant) and isinstance(a0.value, (str, bytes)) and len(a0.value) == 1:
            return ci(ord(a0.value), I64T)
        p, n, _ = self.seq_view(a0)
        b = self.b
        self.guard(b.icmp_signed(">", n, ci(0, I64T)), "ValueError", "ord() expected a non-empty character", e)
        ch = b.load(p, typ=I8)
        return b.zext(ch, I64T)

    def _emit_vec_reduce(self, e, kind: str):
        """Emit SIMD-vectorizable (reassoc nsz contract) dot or squared-L2 reduction over f32/f64 sequences."""
        if len(e.args) != 2 or e.keywords:
            self.err(f"{kind}() expects 2 positional sequence arguments", e)
        pa, na, ea = self.seq_view(e.args[0])
        pb, nb, eb = self.seq_view(e.args[1])
        if ea not in (F32, F64) or eb not in (F32, F64):
            self.err(f"{kind}() requires float (f32/f64) sequences, got {ea.fmt()} and {eb.fmt()}", e)
        b = self.b
        self.guard(b.icmp_signed("==", na, nb), "ValueError", f"{kind}() requires equal-length sequences", e)
        acc_t = F32 if (ea == F32 and eb == F32) else F64
        acc_lt = F32T if acc_t == F32 else F64T
        elt_a, elt_b = self.lt(ea), self.lt(eb)
        flags = ("reassoc", "nsz", "contract")

        entry_bb = b.block
        body_bb = self.fn.append_basic_block(f"{kind}.body")
        end_bb = self.fn.append_basic_block(f"{kind}.end")

        has_work = b.icmp_signed(">", na, ci(0, I64T))
        b.cbranch(has_work, body_bb, end_bb)

        b.position_at_end(body_bb)
        i_phi = b.phi(I64T, f"{kind}.i")
        acc_phi = b.phi(acc_lt, f"{kind}.acc")
        i_phi.add_incoming(ci(0, I64T), entry_bb)
        acc_phi.add_incoming(ir.Constant(acc_lt, 0.0), entry_bb)
        va = b.load(b.gep(pa, [i_phi], inbounds=True, source_etype=elt_a), typ=elt_a)
        vb = b.load(b.gep(pb, [i_phi], inbounds=True, source_etype=elt_b), typ=elt_b)
        if ea != acc_t:
            va = b.fpext(va, F64T)
        if eb != acc_t:
            vb = b.fpext(vb, F64T)
        if kind == "dot":
            term = b.fmul(va, vb, flags=flags)
        else:
            diff = b.fsub(va, vb, flags=flags)
            term = b.fmul(diff, diff, flags=flags)
        nxt_acc = b.fadd(acc_phi, term, flags=flags)
        nxt_i = b.add(i_phi, ci(1, I64T))
        i_phi.add_incoming(nxt_i, body_bb)
        acc_phi.add_incoming(nxt_acc, body_bb)
        b.cbranch(b.icmp_signed("<", nxt_i, na), body_bb, end_bb)

        b.position_at_end(end_bb)
        res_phi = b.phi(acc_lt, f"{kind}.res")
        res_phi.add_incoming(ir.Constant(acc_lt, 0.0), entry_bb)
        res_phi.add_incoming(nxt_acc, body_bb)
        return b.fpext(res_phi, F64T) if acc_t == F32 else res_phi

    def i_dot(self, e):
        return self._emit_vec_reduce(e, "dot")

    def i_l2_sq(self, e):
        return self._emit_vec_reduce(e, "l2_sq")

    def i_int(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), I64)
    def i_int64(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), I64)
    def i_i64(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), I64)
    def i_int32(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), I32)
    def i_i32(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), I32)
    def i_uint8(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), U8)
    def i_u8(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), U8)
    def i_uint32(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), U32)
    def i_u32(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), U32)
    def i_uint(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), U64)
    def i_uint64(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), U64)
    def i_u64(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), U64)
    def i_float(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), F64)
    def i_float64(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), F64)
    def i_f64(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), F64)
    def i_float32(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), F32)
    def i_f32(self, e): return self.coerce(self.value(e.args[0]), self.ty(e.args[0]), F32)
    def i_bool(self, e): return self.cond(e.args[0])
    def i_mut(self, e): return self.value(e.args[0])

    def i_abs(self, e):
        t = self.ty(e.args[0])
        v = self.value(e.args[0])
        if t in UNSIGNED:
            return v
        neg = self.b.fneg(v) if t in (F32, F64) else self.b.neg(v)
        lt0 = self.b.fcmp_ordered("<", v, ir.Constant(v.type, 0.0)) if t in (F32, F64) else self.b.icmp_signed("<", v, ir.Constant(v.type, 0))
        return self.b.select(lt0, neg, v)

    def minmax(self, e, op):
        t = self.ty(e)
        vals = [self.coerce(self.value(a), self.ty(a), t) for a in e.args]
        out = vals[0]
        for v in vals[1:]:
            if t in (F32, F64):
                c = self.b.fcmp_ordered(op, v, out)
            elif t in UNSIGNED:
                c = self.b.icmp_unsigned(op, v, out)
            else:
                c = self.b.icmp_signed(op, v, out)
            out = self.b.select(c, v, out)
        return out

    def i_min(self, e): return self.minmax(e, "<")
    def i_max(self, e): return self.minmax(e, ">")

    def i_alloc(self, e):
        from .types import SCALARS
        tname = e.args[0].id
        elem = SCALARS.get(tname) or self.info.structs.get(tname)
        if elem is None:
            self.err(f"alloc: unknown type '{tname}'", e)
        n = self.coerce(self.value(e.args[1]), self.ty(e.args[1]), I64)
        return self.checked_alloc(n, elem.size, e)

    def i_free(self, e):
        self.b.call(self.mg.free, [self.value(e.args[0])])
        return ir.Constant(I32T, 0)

    def i_span(self, e):
        b = self.b
        base_t = self.ty(e.args[0])
        ptr, n, elem = self.seq_view(e.args[0])
        start = self.coerce(self.value(e.args[1]), self.ty(e.args[1]), I64)
        ln = self.coerce(self.value(e.args[2]), self.ty(e.args[2]), I64)
        self.guard(b.icmp_signed(">=", start, ci(0, I64T)), "IndexError", "span start must be non-negative", e)
        self.guard(b.icmp_signed(">=", ln, ci(0, I64T)), "IndexError", "span length must be non-negative", e)
        if not isinstance(base_t, Ptr):
            self.guard(b.icmp_signed("<=", start, n), "IndexError", "span start out of range", e)
            self.guard(b.icmp_signed("<=", ln, b.sub(n, start)), "IndexError", "span length out of range", e)
        p = b.gep(ptr, [start], inbounds=True, source_etype=self.lt(elem))
        v = b.insert_value(ir.Constant(VIEW, ir.Undefined), p, 0)
        return b.insert_value(v, ln, 1)

    def i_copy(self, e):
        b = self.b
        a0 = e.args[0]
        if isinstance(a0, ast.Call) and isinstance(a0.func, ast.Name) and a0.func.id == "mut" and a0.args:
            a0 = a0.args[0]
        dst_t, src_t = self.ty(a0), self.ty(e.args[1])
        dst, dst_n, elem = self.seq_view(a0)
        src, src_n, src_elem = self.seq_view(e.args[1])
        if elem != src_elem:
            self.err(f"copy: element type mismatch ({elem.fmt()} vs {src_elem.fmt()})", e)
        cnt = self.coerce(self.value(e.args[2]), self.ty(e.args[2]), I64)
        self.guard(b.icmp_signed(">=", cnt, ci(0, I64T)), "ValueError", "copy count must be non-negative", e)
        if not isinstance(dst_t, Ptr):
            self.guard(b.icmp_signed("<=", cnt, dst_n), "IndexError", "copy count exceeds destination length", e)
        if not isinstance(src_t, Ptr):
            self.guard(b.icmp_signed("<=", cnt, src_n), "IndexError", "copy count exceeds source length", e)
        self.memmove(dst, src, b.mul(cnt, ci(elem.size, I64T)))
        return ir.Constant(I32T, 0)

    def i_zeroize(self, e):
        a0 = e.args[0]
        if isinstance(a0, ast.Call) and isinstance(a0.func, ast.Name) and a0.func.id == "mut" and a0.args:
            a0 = a0.args[0]
        t = self.ty(a0)
        if isinstance(t, Ptr):
            self.err("zeroize requires a sized buffer/Vec/span (not raw ptr)", e)
        if t == STR_VIEW:
            self.err("cannot zeroize read-only str_view", e)
        ptr, n, elem = self.seq_view(a0)
        self.b.call(self.mg.pa_zeroize, [ptr, self.b.mul(n, ci(elem.size, I64T))])
        return ir.Constant(I32T, 0)

    def i_ct_eq(self, e):
        pa, na, ea = self.seq_view(e.args[0])
        pb, nb, eb = self.seq_view(e.args[1])
        if ea != eb:
            self.err(f"ct_eq requires matching element types ({ea.fmt()} vs {eb.fmt()})", e)
        res = self.b.call(self.mg.pa_ct_eq, [pa, self.b.mul(na, ci(ea.size, I64T)),
                                             pb, self.b.mul(nb, ci(eb.size, I64T))])
        return self.b.icmp_signed("!=", res, ci(0, I32T))

    def i_print(self, e):
        b, mg = self.b, self.mg
        for k, a in enumerate(e.args):
            if k:
                b.call(mg.p_sep, [])
            t = self.ty(a)
            if is_str(t):
                v = self.view_of(a)
                b.call(mg.p_str, [b.extract_value(v, 0), b.extract_value(v, 1)])
            elif t == BYTES_VIEW or isinstance(t, BytesOwned):
                p, n, _ = self.seq_view(a)
                b.call(mg.p_str, [p, n])
            elif t == BOOL:
                b.call(mg.p_bool, [b.zext(self.value(a), I32T)])
            elif t in (F32, F64):
                b.call(mg.p_f64, [self.coerce(self.value(a), t, F64)])
            elif t == U64:
                b.call(mg.p_u64, [self.value(a)])
            elif t in (I64, I32, U8, U32):
                b.call(mg.p_i64, [self.coerce(self.value(a), t, I64)])
            else:
                self.err(f"print() cannot print a value of type {t.fmt()}", e)
        b.call(mg.p_nl, [])
        return ir.Constant(I32T, 0)

    # ---- local calls & paw FFI ---------------------------------------
    def local_call(self, e, name: str, *, prefix_args=()):
        callee = self.info.funcs[name]
        names = list(callee.params)
        bound = list(zip(names, list(prefix_args) + list(e.args))) + [(k.arg, k.value) for k in e.keywords]
        by_name = dict(bound)
        args = []
        for pname in names:
            a = by_name.get(pname)
            if a is None:
                self.err(f"missing argument '{pname}' in call to '{name}'", e)
            pt = callee.params[pname]
            at = self.ty(a)
            if is_agg(pt):
                if isinstance(pt, StrOwned) and at == STR_VIEW:
                    v = self.view_of(a)
                    tmp = self.alloca(VEC, "sv_hdr")
                    ln = self.b.extract_value(v, 1)
                    self.store_vec_header(self.b, tmp, self.b.extract_value(v, 0), ln, ln)
                    args.append(tmp)
                elif isinstance(pt, Vec) and pt.elem == U8 and not is_agg(at) and (is_bytes(at) or is_str(at)):
                    p, ln, _ = self.seq_view(a)
                    tmp = self.alloca(VEC, "bv_hdr")
                    self.store_vec_header(self.b, tmp, p, ln, ln)
                    args.append(tmp)
                else:
                    args.append(self.addr(a))
            elif pt == STR_VIEW and is_str(at):
                args.append(self.view_of(a))
            elif pt == BYTES_VIEW and (is_bytes(at) or is_str(at)):
                args.append(self.bytes_view_of(a))
            elif isinstance(pt, Span) and (
                isinstance(at, (FixedList, Vec, StackVec, Span))
                or (pt.elem == U8 and at == BYTES_VIEW)
            ):
                args.append(self.span_view_of(a))
            else:
                v = self.value(a)
                self.narrow_check(v, at, pt, a, False, f"argument '{pname}' of {name}()")
                args.append(self.coerce(v, at, pt))
        return self.b.call(self.mg.fns[name], args)

    def paw_call(self, e):
        mod = self.info.paw[e.func.value.id]
        pf: PawFunc = mod.funcs[e.func.attr]
        self.mg.paw_used.add(mod.name)
        b = self.b
        arr = self.alloca(ir.ArrayType(PAARG, max(len(pf.params), 1)), "pawargs")
        for i, ((pn, pt), a) in enumerate(zip(pf.params, e.args)):
            self.fill_arg(b.gep(arr, [ci(0), ci(i)], inbounds=True, source_etype=ir.ArrayType(PAARG, max(len(pf.params), 1))), pt, a)
        ret = self.alloca(PARET, "pawret")
        rt, relem = self.ret_codes(pf.ret)
        b.call(self.mg.call_paw, [self.mg.cstr(mod.name), self.mg.cstr(pf.name), arr, ci(len(pf.params)),
                                  ci(rt), ci(relem), ci(1 if pf.allow_nan else 0), ret])
        return self.unbox_ret(pf.ret, ret)

    @staticmethod
    def ret_codes(t: Type):
        if t == VOID: return TAG_VOID, 0
        if isinstance(t, Vec): return TAG_BUF, ELEM_CODES[t.elem.name]
        tag = TAG_BOOL if t == BOOL else TAG_FLOAT if t in (F32, F64) else TAG_INT
        return tag, ELEM_CODES[t.name]

    def fill_arg(self, p, pt: Type, a) -> None:
        b = self.b
        fld = lambda i: b.gep(p, [ci(0), ci(i)], inbounds=True, source_etype=PAARG)
        at = self.ty(a)
        if pt == STR_VIEW:
            v = self.view_of(a)
            tag, elem, ptr, n = TAG_STR, 0, b.extract_value(v, 0), b.extract_value(v, 1)
            vals = (tag, elem, 0, 0.0, ptr, n)
        elif isinstance(pt, (FixedList, Vec, Span)):
            ptr, n, _ = self.seq_view(a)
            vals = (TAG_BUF, ELEM_CODES[pt.elem.name], 0, 0.0, ptr, n)
        else:
            v0 = self.value(a)
            self.narrow_check(v0, at, pt, a, True, f"argument {pt.name} of .paw call")
            v = self.coerce(v0, at, pt)
            elem = ELEM_CODES[pt.name]
            if pt == BOOL:
                vals = (TAG_BOOL, elem, b.zext(v, I64T), 0.0, None, 0)
            elif pt in (F32, F64):
                vals = (TAG_FLOAT, elem, 0, self.coerce(v, pt, F64), None, 0)
            else:
                iv = v if pt in (I64, U64) else (b.zext(v, I64T) if pt in (U8, U32) else b.sext(v, I64T))
                vals = (TAG_INT, elem, iv, 0.0, None, 0)
        tys = (I32T, I32T, I64T, F64T, PTR, I64T)
        for i, (v, ty) in enumerate(zip(vals, tys)):
            if not isinstance(v, ir.Value):
                v = ir.Constant(ty, None if ty == PTR and v is None else v)
            b.store(v, fld(i))

    def unbox_ret(self, t: Type, ret):
        b = self.b
        fld = lambda i, ty: b.load(b.gep(ret, [ci(0), ci(i)], inbounds=True, source_etype=PARET), typ=ty)
        if t == VOID:
            return ir.Constant(I32T, 0)
        if isinstance(t, Vec):
            tmp = self.alloca(VEC, "pawvec")
            n = fld(3, I64T)
            for i, v in enumerate((fld(2, PTR), n, n)):
                b.store(v, b.gep(tmp, [ci(0), ci(i)], inbounds=True, source_etype=VEC))
            return tmp
        if t in (F32, F64):
            return self.coerce(fld(1, F64T), F64, t)
        v = fld(0, I64T)
        if t == BOOL:
            return b.icmp_signed("!=", v, ci(0, I64T))
        return v if t in (I64, U64) else b.trunc(v, self.lt(t))

    # ---- addresses (aggregates & lvalues) ----------------------------
    def addr(self, e) -> ir.Value:
        """Address of an aggregate-typed expression (a temp is materialized if needed)."""
        h = getattr(self, "a_" + type(e).__name__, None)
        if h is None:
            self.err(f"aggregate expression '{type(e).__name__}' is not supported by the code generator", e)
        return h(e)

    def a_Name(self, e):
        if e.id not in self.slots:
            self.err(f"unknown name '{e.id}'", e)
        return self.slots[e.id][0]

    def a_Subscript(self, e): return self.addr_of(e)
    def a_Attribute(self, e): return self.addr_of(e)

    def emit_joined_str_into_sb(self, sb, e: ast.JoinedStr) -> None:
        self.mg.stdlib_used = True
        b = self.b
        fn_push = self.mg.get_map_fn("pa_sb_push", VOIDT, [PTR, PTR, I64T])
        fn_i64 = self.mg.get_map_fn("pa_sb_push_i64", VOIDT, [PTR, I64T])
        fn_f64 = self.mg.get_map_fn("pa_sb_push_f64", VOIDT, [PTR, F64T])
        fn_f64_fix = self.mg.get_map_fn("pa_sb_push_f64_fixed", VOIDT, [PTR, F64T, I64T])
        fn_bool = self.mg.get_map_fn("pa_sb_push_bool", VOIDT, [PTR, I32T])
        for part in e.values:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                if part.value:
                    raw = part.value.encode("utf-8")
                    gp = self.mg.cbytes(raw)
                    b.call(fn_push, [sb, gp, ci(len(raw), I64T)])
            elif isinstance(part, ast.FormattedValue):
                vt = self.ty(part.value)
                fspec = ""
                if (isinstance(part.format_spec, ast.JoinedStr)
                        and len(part.format_spec.values) == 1
                        and isinstance(part.format_spec.values[0], ast.Constant)
                        and isinstance(part.format_spec.values[0].value, str)):
                    fspec = part.format_spec.values[0].value.strip()
                if len(fspec) >= 3 and fspec[0] == "." and fspec[-1] == "f" and fspec[1:-1].isdigit():
                    prec = int(fspec[1:-1])
                    b.call(fn_f64_fix, [sb, self.coerce(self.value(part.value), vt, F64), ci(prec, I64T)])
                elif is_str(vt):
                    sv = self.view_of(part.value)
                    b.call(fn_push, [sb, b.extract_value(sv, 0), b.extract_value(sv, 1)])
                elif vt == BOOL:
                    b.call(fn_bool, [sb, b.zext(self.cond(part.value), I32T)])
                elif vt in (F32, F64):
                    b.call(fn_f64, [sb, self.coerce(self.value(part.value), vt, F64)])
                else:
                    b.call(fn_i64, [sb, self.coerce(self.value(part.value), vt, I64)])

    def bytes_write_method(self, e: ast.Call) -> None:
        self.mg.stdlib_used = True
        b = self.b
        dst_ptr = self.addr(e.func.value)
        sv = self.bytes_view_of(e.args[0])
        fn = self.mg.get_map_fn("pa_bytes_append_view", VOIDT, [PTR, PTR, I64T])
        b.call(fn, [dst_ptr, b.extract_value(sv, 0), b.extract_value(sv, 1)])

    def strbuf_method(self, e: ast.Call, *, want_addr: bool = False):
        self.mg.stdlib_used = True
        b = self.b
        attr = e.func.attr
        sb = self.value(e.func.value)
        if attr == "push" and len(e.args) == 1:
            if isinstance(e.args[0], ast.JoinedStr):
                self.emit_joined_str_into_sb(sb, e.args[0])
                return ci(0, I32T)
            sv = self.view_of(e.args[0])
            fn = self.mg.get_map_fn("pa_sb_push", VOIDT, [PTR, PTR, I64T])
            b.call(fn, [sb, b.extract_value(sv, 0), b.extract_value(sv, 1)])
            return ci(0, I32T)
        if attr == "push_int" and len(e.args) == 1:
            fn = self.mg.get_map_fn("pa_sb_push_i64", VOIDT, [PTR, I64T])
            b.call(fn, [sb, self.coerce(self.value(e.args[0]), self.ty(e.args[0]), I64)])
            return ci(0, I32T)
        if attr == "push_f64" and len(e.args) == 1:
            fn = self.mg.get_map_fn("pa_sb_push_f64", VOIDT, [PTR, F64T])
            b.call(fn, [sb, self.coerce(self.value(e.args[0]), self.ty(e.args[0]), F64)])
            return ci(0, I32T)
        if attr == "push_byte" and len(e.args) == 1:
            fn = self.mg.get_map_fn("pa_sb_push_byte", VOIDT, [PTR, I8])
            b.call(fn, [sb, self.coerce(self.value(e.args[0]), self.ty(e.args[0]), U8)])
            return ci(0, I32T)
        if attr == "clear" and not e.args:
            fn = self.mg.get_map_fn("pa_sb_clear", VOIDT, [PTR])
            b.call(fn, [sb])
            return ci(0, I32T)
        if attr == "len" and not e.args:
            fn = self.mg.get_map_fn("pa_sb_len", I64T, [PTR])
            return b.call(fn, [sb])
        if attr == "view" and not e.args:
            out = self.alloca(VIEW, "sbv")
            fn = self.mg.get_map_fn("pa_sb_view", VOIDT, [PTR, PTR])
            b.call(fn, [out, sb])
            return b.load(out, typ=VIEW)
        if attr == "to_str" and not e.args:
            out = self.alloca(VEC, "sbstr")
            fn = self.mg.get_map_fn("pa_sb_to_str", VOIDT, [PTR, PTR])
            b.call(fn, [out, sb])
            return out if want_addr else b.load(out, typ=VEC)
        self.err(f"StrBuf.{attr}() signature mismatch", e)

    def proccmd_method(self, e: ast.Call):
        self.mg.stdlib_used = True
        b = self.b
        attr = e.func.attr
        cmd = self.value(e.func.value)
        if attr in ("arg", "cwd") and len(e.args) == 1:
            sv = self.view_of(e.args[0])
            fn = self.mg.get_map_fn(f"pa_proc_cmd_{attr}", VOIDT, [PTR, PTR, I64T])
            b.call(fn, [cmd, b.extract_value(sv, 0), b.extract_value(sv, 1)])
            return ci(0, I32T)
        if attr == "stdin" and len(e.args) == 1:
            p, n, _ = self.seq_view(e.args[0])
            fn = self.mg.get_map_fn("pa_proc_cmd_stdin", VOIDT, [PTR, PTR, I64T])
            b.call(fn, [cmd, p, n])
            return ci(0, I32T)
        if attr == "env" and len(e.args) == 2:
            kv, vv = self.view_of(e.args[0]), self.view_of(e.args[1])
            fn = self.mg.get_map_fn("pa_proc_cmd_env", VOIDT, [PTR, PTR, I64T, PTR, I64T])
            b.call(fn, [cmd, b.extract_value(kv, 0), b.extract_value(kv, 1), b.extract_value(vv, 0), b.extract_value(vv, 1)])
            return ci(0, I32T)
        if attr in ("timeout_ms", "max_output") and len(e.args) == 1:
            fn = self.mg.get_map_fn(f"pa_proc_cmd_{attr}", VOIDT, [PTR, I64T])
            b.call(fn, [cmd, self.coerce(self.value(e.args[0]), self.ty(e.args[0]), I64)])
            return ci(0, I32T)
        if attr == "run" and not e.args:
            fn = self.mg.get_map_fn("pa_proc_run", PTR, [PTR])
            return b.call(fn, [cmd])
        self.err(f"ProcCmd.{attr}() signature mismatch", e)

    def str_method(self, e: ast.Call, *, want_addr: bool = False):
        self.mg.stdlib_used = True
        b = self.b
        attr = e.func.attr
        sp, sn, _ = self.seq_view(e.func.value)
        if attr == "find" and len(e.args) in (1, 2):
            np, nn, _ = self.seq_view(e.args[0])
            st = self.coerce(self.value(e.args[1]), self.ty(e.args[1]), I64) if len(e.args) == 2 else ci(0, I64T)
            fn = self.mg.get_map_fn("pa_bytes_find", I64T, [PTR, I64T, PTR, I64T, I64T])
            return b.call(fn, [sp, sn, np, nn, st])
        if attr == "rfind" and len(e.args) == 1:
            np, nn, _ = self.seq_view(e.args[0])
            fn = self.mg.get_map_fn("pa_bytes_rfind", I64T, [PTR, I64T, PTR, I64T])
            return b.call(fn, [sp, sn, np, nn])
        if attr in ("strip", "lstrip", "rstrip") and not e.args:
            mode = 0 if attr == "strip" else (1 if attr == "lstrip" else 2)
            out = self.alloca(VIEW, "strim")
            fn = self.mg.get_map_fn("pa_str_trim", VOIDT, [PTR, PTR, I64T, I64T])
            b.call(fn, [out, sp, sn, ci(mode, I64T)])
            return b.load(out, typ=VIEW)
        if attr in ("startswith", "endswith") and len(e.args) == 1:
            pp, pn, _ = self.seq_view(e.args[0])
            ok_len = b.icmp_signed(">=", sn, pn)
            bb_cmp = self.fn.append_basic_block("str_affix_cmp")
            bb_end = self.fn.append_basic_block("str_affix_end")
            bb_pre = b.block
            b.cbranch(ok_len, bb_cmp, bb_end)
            b.position_at_end(bb_cmp)
            off = ci(0, I64T) if attr == "startswith" else b.sub(sn, pn)
            subp = b.gep(sp, [off], inbounds=True, source_etype=I8)
            fn = self.mg.get_map_fn("pa_bytes_cmp", I64T, [PTR, I64T, PTR, I64T])
            eq = b.icmp_signed("==", b.call(fn, [subp, pn, pp, pn]), ci(0, I64T))
            bb_cmp_end = b.block
            b.branch(bb_end)
            b.position_at_end(bb_end)
            phi = b.phi(I1, "affix")
            phi.add_incoming(ci(0, I1), bb_pre)
            phi.add_incoming(eq, bb_cmp_end)
            return phi
        if attr == "replace" and len(e.args) == 2:
            op, on, _ = self.seq_view(e.args[0])
            np, nn, _ = self.seq_view(e.args[1])
            out = self.alloca(VEC, "srep")
            fn = self.mg.get_map_fn("pa_str_replace", VOIDT, [PTR, PTR, I64T, PTR, I64T, PTR, I64T])
            b.call(fn, [out, sp, sn, op, on, np, nn])
            return out if want_addr else b.load(out, typ=VEC)
        self.err(f"str.{attr}() signature mismatch", e)

    def a_JoinedStr(self, e: ast.JoinedStr):
        b = self.b
        fn_new = self.mg.get_map_fn("pa_sb_new", PTR, [I64T])
        fn_to_str = self.mg.get_map_fn("pa_sb_to_str", VOIDT, [PTR, PTR])
        fn_free = self.mg.get_map_fn("pa_sb_free", VOIDT, [PTR])
        sb = b.call(fn_new, [ci(32, I64T)])
        self.emit_joined_str_into_sb(sb, e)
        out = self.alloca(VEC, "fstr")
        b.call(fn_to_str, [out, sb])
        b.call(fn_free, [sb])
        return out

    def v_JoinedStr(self, e: ast.JoinedStr):
        return self.b.load(self.a_JoinedStr(e), typ=VEC)

    def a_Call(self, e):
        f = e.func
        if isinstance(f, ast.Name) and f.id == "mut":
            return self.addr(e.args[0])
        t = self.ty(e)
        if isinstance(f, ast.Name) and f.id in self.info.structs:
            return self.struct_ctor(e, self.info.structs[f.id])
        if isinstance(f, ast.Name) and f.id in STDLIB_PRIMITIVES:
            return self.emit_stdlib_prim(STDLIB_PRIMITIVES[f.id], e, want_addr=True)
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in self.info.paw:
            return self.paw_call(e)       # Vec result: already an address
        if isinstance(f, ast.Attribute) and isinstance(self.ty(f.value), StructT):
            st_t = self.ty(f.value)
            mname = f"{st_t.name}__{f.attr}"
            if mname in self.info.funcs:
                v = self.local_call(e, mname, prefix_args=(f.value,))
                tmp = self.alloca(self.lt(t, e), "ret")
                self.b.store(v, tmp)
                return tmp
        if isinstance(f, ast.Attribute) and f.attr == "to_str" and self.ty(f.value) == STR_BUF_T:
            return self.strbuf_method(e, want_addr=True)
        if isinstance(f, ast.Attribute) and f.attr == "replace" and is_str(self.ty(f.value)):
            return self.str_method(e, want_addr=True)
        if isinstance(f, ast.Attribute) and f.attr == "pop" and isinstance(self.ty(f.value), (Vec, StackVec)):
            return self.vec_pop_agg(e)
        v = self.value(e)
        tmp = self.alloca(self.lt(t, e), "ret")
        self.b.store(v, tmp)
        return tmp

    def struct_ctor(self, e, st: StructT):
        tmp = self.alloca(self.lt(st), st.name)
        names = [n for n, _ in st.fields]
        bound = list(zip(names, e.args)) + [(k.arg, k.value) for k in e.keywords]
        for fname, val in bound:
            idx = names.index(fname)
            ft = st.fields[idx][1]
            self.store_to(self.b.gep(tmp, [ci(0), ci(idx)], inbounds=True, source_etype=self.lt(st)), ft, val)
        return tmp

    def a_List(self, e):
        t = self.ty(e)
        if is_csr(t):
            tmp = self.alloca(CSR, "csr_lit")
            self.store_vec_header(self.b, self.csr_data(tmp), ir.Constant(PTR, None), 0, 0)
            self.store_vec_header(self.b, self.csr_offs(tmp), ir.Constant(PTR, None), 0, 0)
            for row in e.elts:
                self.csr_append_row(tmp, t, row)
            return tmp
        if not isinstance(t, FixedList):
            self.err("list literal exceeds the 64KB stack limit; build it with append()", e)
        tmp = self.alloca(self.lt(t, e), "lit")
        for i, x in enumerate(e.elts):
            self.store_to(self.b.gep(tmp, [ci(0), ci(i)], inbounds=True, source_etype=self.lt(t)), t.elem, x)
        return tmp

    def flatten_concat(self, n) -> list:
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add) and isinstance(self.ty(n), StrOwned):
            return self.flatten_concat(n.left) + self.flatten_concat(n.right)
        return [n]

    def a_BinOp(self, e):
        if isinstance(self.ty(e), StrOwned) and isinstance(e.op, ast.Add):
            return self.concat_views([self.view_of(x) for x in self.flatten_concat(e)])
        if not (isinstance(e.op, ast.Mult) and isinstance(e.left, ast.List)):
            self.err("aggregate arithmetic is not supported", e)
        t = self.ty(e)
        if isinstance(t, Vec):
            return self.heap_repeat(e, t)
        if not isinstance(t, FixedList):
            self.err("unsupported list repetition", e)
        tmp = self.alloca(self.lt(t, e), "rep")
        k = len(e.left.elts)
        reps = t.n // k
        if reps * k <= 16:
            for rep in range(reps):
                self.fill_repeat(tmp, t, e, ci(rep, I64T), k)
            return tmp
        i = self.alloca(I64T, "rep.i")
        self.b.store(ci(0, I64T), i)
        self.loop(ast.Pass(), lambda: self.b.icmp_signed("<", self.b.load(i, typ=I64T), ci(reps, I64T)),
                  lambda: self.fill_repeat(tmp, t, e, self.b.load(i, typ=I64T), k),
                  lambda: self.b.store(self.b.add(self.b.load(i, typ=I64T), ci(1, I64T)), i), body=[])
        return tmp

    def heap_repeat(self, e, t: Vec):
        """`[x] * n` with runtime n, n <= 0, or above the 64KB stack limit: contiguous heap Vec."""
        b = self.b
        k = len(e.left.elts)
        raw_reps = self.coerce(self.value(e.right), self.ty(e.right), I64)
        reps = b.select(b.icmp_signed("<", raw_reps, ci(0, I64T)), ci(0, I64T), raw_reps)
        data = self.checked_alloc(reps, k * t.elem.size, e)
        total = b.mul(reps, ci(k, I64T))
        tmp = self.alloca(VEC, "bigrep")
        self.store_vec_header(b, tmp, data, total, total)
        i = self.alloca(I64T, "rep.i")
        b.store(ci(0, I64T), i)

        def body():
            rep = b.load(i, typ=I64T)
            for j, x in enumerate(e.left.elts):
                idx = b.add(b.mul(rep, ci(k, I64T)), ci(j, I64T))
                self.store_to(b.gep(data, [idx], inbounds=True, source_etype=self.lt(t.elem)), t.elem, x)

        self.loop(ast.Pass(), lambda: b.icmp_signed("<", b.load(i, typ=I64T), reps), body,
                  lambda: b.store(b.add(b.load(i, typ=I64T), ci(1, I64T)), i), body=[])
        return tmp

    def fill_repeat(self, tmp, t, e, rep, k) -> None:
        for j, x in enumerate(e.left.elts):
            idx = self.b.add(self.b.mul(rep, ci(k, I64T)), ci(j, I64T))
            p = self.b.gep(tmp, [ci(0), idx], inbounds=True, source_etype=self.lt(t))
            self.store_to(p, t.elem, x)

    def addr_of(self, e):
        """Address of a Subscript / Attribute location."""
        if isinstance(e, ast.Attribute):
            bt = self.ty(e.value)
            if not isinstance(bt, StructT):
                self.err("attribute access requires a @struct", e)
            idx = [n for n, _ in bt.fields].index(e.attr)
            return self.b.gep(self.addr(e.value), [ci(0), ci(idx)], inbounds=True, source_etype=self.lt(bt))
        if isinstance(e.slice, ast.Slice):
            self.err("slices are not supported (use span(arr, start, len))", e)
        base_t = self.ty(e.value)
        if is_csr(base_t) and isinstance(e.slice, ast.Tuple) and len(e.slice.elts) == 2:
            elem_t = resolve(base_t.elem).elem
            view = self.csr_row_view_val(self.addr(e.value), elem_t, self.index_value(e.slice.elts[0]), e)
            rptr, rlen = self.b.extract_value(view, 0), self.b.extract_value(view, 1)
            j = self.index_value(e.slice.elts[1])
            self.check_index(j, rlen, e)
            return self.b.gep(rptr, [j], inbounds=True, source_etype=self.lt(elem_t))
        ptr, n, elem = self.seq_view(e.value)
        idxs = e.slice.elts if isinstance(e.slice, ast.Tuple) else [e.slice]
        idx = self.index_value(idxs[0])
        self.static_index_check(idxs[0], base_t, e)
        if not isinstance(base_t, Ptr) and not self._is_bce_safe(e.value, idxs[0]):
            self.check_index(idx, n, e)
        ptr = self.b.gep(ptr, [idx], inbounds=True, source_etype=self.lt(elem))
        for ix in idxs[1:]:                     # m[i, j]: descend one dimension per extra index
            ptr, elem = self.index_into(ptr, elem, ix, e)
        return ptr

    def static_index_check(self, ix, container: Type, node) -> None:
        cv = const_value(ix, self.info.consts)
        if cv is not None and isinstance(container, FixedList) and not (0 <= cv < container.n):
            raise CodegenError(f"constant index {cv} is out of range for a list of length {container.n}", node)

    def index_value(self, ix):
        return self.coerce(self.value(ix), self.ty(ix), I64)

    def index_into(self, ptr, cur: Type, ix, node):
        b = self.b
        if isinstance(cur, FixedList):
            idx = self.index_value(ix)
            self.static_index_check(ix, cur, node)
            self.check_index(idx, ci(cur.n, I64T), node)
            return b.gep(ptr, [idx], inbounds=True, source_etype=self.lt(cur.elem)), cur.elem
        if isinstance(cur, (Vec, StackVec)):
            data = b.load(b.gep(ptr, [ci(0), ci(0)], inbounds=True, source_etype=VEC), typ=PTR)
            n = b.load(b.gep(ptr, [ci(0), ci(1)], inbounds=True, source_etype=VEC), typ=I64T)
            idx = self.index_value(ix)
            self.check_index(idx, n, node)
            return b.gep(data, [idx], inbounds=True, source_etype=self.lt(cur.elem)), cur.elem
        self.err(f"cannot index into {cur.fmt()} with an extra subscript", node)

    def seq_view(self, e):
        """(data pointer, length i64, element Type) of a list-like expression."""
        t = self.ty(e)
        b = self.b
        if isinstance(t, FixedList):
            return self.addr(e), ci(t.n, I64T), t.elem
        if isinstance(t, (Vec, StackVec)):
            base = self.addr(e)
            p = b.load(b.gep(base, [ci(0), ci(0)], inbounds=True, source_etype=VEC), typ=PTR)
            n = b.load(b.gep(base, [ci(0), ci(1)], inbounds=True, source_etype=VEC), typ=I64T)
            return p, n, t.elem
        if isinstance(t, Span) or t in (STR_VIEW, BYTES_VIEW):
            v = self.value(e)
            return b.extract_value(v, 0), b.extract_value(v, 1), (U8 if t in (STR_VIEW, BYTES_VIEW) else t.elem)
        if isinstance(t, Ptr):
            return self.value(e), ci(0, I64T), t.elem
        self.err(f"'{ast.unparse(e)}' of type {t.fmt()} is not list-like", e)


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
