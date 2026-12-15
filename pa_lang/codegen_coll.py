"""Collection, Vec/CSR, Map, StrBuf, ProcCmd, string method, and f-string lowering mixin for FnGen."""
from __future__ import annotations

import ast

from . import _ir as ir
from .codegen_types import F64T, I1, I8, I32T, I64T, PTR, VEC, VIEW, VOIDT, ci, is_agg
from .types import (
    BOOL, F32, F64, I64, STR_VIEW, U8,
    MapT, StackVec, StrOwned, Type, Vec,
    is_csr, is_str, resolve,
)


class FnGenCollMixin:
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

    # ---- StrBuf, Bytes, ProcCmd, str methods, f-strings --------------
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
