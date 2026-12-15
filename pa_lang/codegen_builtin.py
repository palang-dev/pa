"""Stdlib primitives, intrinsics, local/.paw calls, and aggregate/lvalue address lowering mixin for FnGen."""
from __future__ import annotations

import ast

from . import _ir as ir
from .codegen_types import (
    CSR, F32T, F64T, I8, I32T, I64T, PAARG, PARET, PTR,
    TAG_BOOL, TAG_BUF, TAG_FLOAT, TAG_INT, TAG_STR, TAG_VOID,
    UNSIGNED, VEC, VIEW, CodegenError, ci, is_agg, is_view,
)
from .infer import const_value
from .paw import ELEM_CODES, PawFunc
from .stdlib_spec import STDLIB_PRIMITIVES, PrimSpec
from .types import (
    BOOL, BYTES_VIEW, F32, F64, I32, I64, SCALARS, STR_BUF_T, STR_VIEW,
    U8, U32, U64, VOID, BytesOwned, FixedList, HandleT, MapT, Ptr, Span,
    StackVec, StrOwned, StructT, Type, Vec, is_bytes, is_csr, is_str, resolve,
)


class FnGenBuiltinMixin:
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
                at = resolve(self.ty(a_raw))
                if isinstance(at, (FixedList, Span)):
                    p, n, _ = self.seq_view(a_raw)
                    tmp_vec = self.alloca(VEC, "mut_vec_view")
                    b.store(p, b.gep(tmp_vec, [ci(0), ci(0)], inbounds=True, source_etype=VEC))
                    b.store(n, b.gep(tmp_vec, [ci(0), ci(1)], inbounds=True, source_etype=VEC))
                    b.store(n, b.gep(tmp_vec, [ci(0), ci(2)], inbounds=True, source_etype=VEC))
                    c_args.append(tmp_vec)
                else:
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
