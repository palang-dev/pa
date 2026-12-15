"""Statement lowering and owned-field / CSR / Vec lifecycle mixin for FnGen."""
from __future__ import annotations

import ast

from . import _ir as ir
from .codegen_types import CSR, I8, I64T, PTR, RAII_NODE, VEC, VIEW, VOIDT, ci, is_agg
from .infer import const_value
from .types import (
    BYTES_OWNED, BYTES_VIEW, I64, PROC_CMD_T, STR_BUF_T, STR_VIEW, U8, UNKNOWN, VOID,
    BytesOwned, FixedList, HandleT, MapT, Span, StackVec, StrOwned, StructT, Type, Vec,
    has_owned_field, is_bytes, is_csr, is_str, resolve,
)


class FnGenStmtMixin:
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

        worker = type(self)(self.mg, self.fi, wfn, is_par_worker=True)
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
