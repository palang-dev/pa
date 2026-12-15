"""Expression, condition, coercion, arithmetic, comparison, and dispatch lowering mixin for FnGen."""
from __future__ import annotations

import ast

from . import _ir as ir
from .codegen_types import (
    F32T, F64T, I1, I8, I32T, I64T, PTR, UNSIGNED, VIEW, CodegenError, ci, is_agg,
)
from .infer import const_value
from .stdlib_spec import STDLIB_PRIMITIVES
from .types import (
    BOOL, F32, F64, I32, I64, MATH_BINARY, MATH_PRED, MATH_TERNARY,
    PROC_CMD_T, STR_BUF_T, U8, U32, U64, UNKNOWN,
    MapT, Span, StackVec, StructT, Type, Vec,
    is_bytes, is_csr, is_str, promote, resolve,
)


class FnGenExprMixin:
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
