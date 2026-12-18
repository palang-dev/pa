"""Zero-annotation bidirectional type inference + stack-bound escape analysis."""
from __future__ import annotations

import ast
import difflib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .diagnostics import DiagnosticSink, struct_surgery
from .paw import PawModule, find_paw, load_paw
from .stdlib_spec import STDLIB_PRIMITIVES
from .types import (
    BOOL, BYTES_OWNED, BYTES_VIEW, COPY_WARN_LIMIT, F32, F64, I32, I64, PROC_CMD_T, PROC_RES_T, STACK_LIMIT, STR_BUF_T, STR_OWNED, STR_VIEW, UNKNOWN, VOID,
    BUILTINS_OK, FORBIDDEN_CALLS, INTRINSICS, MATH_UNARY, MATH_BINARY, MATH_TERNARY, MATH_PRED,
    BytesOwned, DynList, FixedList, HandleT, MapT, Ptr, Span, StackVec, StructT, Type, Vec,
    is_aggregate, is_bytes, is_csr, is_numeric, has_owned_field, has_view_field, parse_annotation, promote, resolve, SCALARS, StrOwned, is_str,
    U8, U32, U64, display, simple_display, Scalar,
)

ROOT = "<root>"

_STDLIB_SYMBOL_CACHE: Optional[dict[str, str]] = None
_STDLIB_ALIASES = {
    "clock_ns": ("libpa.time", "now_ns"),
    "mono_ns": ("libpa.time", "now_ns"),
    "monotonic_ns": ("libpa.time", "now_ns"),
    "time_ns": ("libpa.time", "unix_ns"),
    "time_ms": ("libpa.time", "unix_ms"),
    "sleep": ("libpa.time", "sleep_ms"),
    "sha256": ("libpa.hash", "sha256_hex"),
    "blake3": ("libpa.hash", "blake3_hex"),
}


def _stdlib_symbol_index() -> dict[str, str]:
    """Lazily index public `def` names across bundled `libpa/*.pa` for undefined-call hints."""
    global _STDLIB_SYMBOL_CACHE
    if _STDLIB_SYMBOL_CACHE is not None:
        return _STDLIB_SYMBOL_CACHE
    idx: dict[str, str] = {}
    stdlib_dir = Path(__file__).resolve().parent / "stdlib" / "libpa"
    if stdlib_dir.is_dir():
        for p in sorted(stdlib_dir.glob("*.pa")):
            if p.name.startswith("_"):
                continue
            mod_name = f"libpa.{p.stem}"
            try:
                tree = ast.parse(p.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
                    idx.setdefault(node.name, mod_name)
    _STDLIB_SYMBOL_CACHE = idx
    return idx


def _suggest_callable(name: str, local_funcs: dict) -> Optional[tuple[str, str]]:
    if name in _STDLIB_ALIASES:
        return _STDLIB_ALIASES[name]
    std = _stdlib_symbol_index()
    if name in std:
        return (std[name], name)
    close_local = difflib.get_close_matches(name, list(local_funcs), n=1, cutoff=0.72)
    if close_local:
        return ("", close_local[0])
    close_std = difflib.get_close_matches(name, list(std), n=1, cutoff=0.72)
    if close_std:
        return (std[close_std[0]], close_std[0])
    return None


@dataclass
class LocalInfo:
    name: str
    type: Type
    line: int
    storage: str = "scalar"      # scalar | stack | heap | param | borrowed
    escapes: bool = False
    note: str = ""


@dataclass
class FuncInfo:
    name: str
    node: ast.FunctionDef
    exported: bool = False
    params: dict = field(default_factory=dict)       # name -> Type
    ret: Type = UNKNOWN
    locals: dict = field(default_factory=dict)       # name -> LocalInfo
    raii_free_lines: list = field(default_factory=list)
    copy_lines: dict = field(default_factory=dict)   # line -> bytes
    hints: list = field(default_factory=list)        # (line, name, text) -- detailed flavour
    hints_simple: list = field(default_factory=list) # (line, name, text) -- default, lowest mental load
    span_locals: dict = field(default_factory=dict)  # span var -> root container var
    borrows_param: Optional[int] = None              # param index borrowed by return view/doc
    preserves_views: bool = False                    # True if mutating call does not move existing slices (e.g. Arena bump)


@dataclass
class ModuleInfo:
    structs: dict = field(default_factory=dict)
    consts: dict = field(default_factory=dict)
    funcs: dict = field(default_factory=dict)
    callsites: dict = field(default_factory=dict)    # func -> {param_name: Type}
    paw: dict = field(default_factory=dict)          # import alias -> PawModule
    expr_types: dict = field(default_factory=dict)   # id(ast node) -> Type (final pass)
    probing: set = field(default_factory=set)
    fconsts: dict = field(default_factory=dict)      # module-level float/bool/str constants: name -> (value, Type)


def _decorators(node) -> set:
    out = set()
    for d in getattr(node, "decorator_list", []):
        t = d.func if isinstance(d, ast.Call) else d
        if isinstance(t, ast.Name):
            out.add(t.id)
    return out


def const_value(node, consts: dict):
    """Evaluate a compile-time integer expression, else None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.Name):
        return consts.get(node.id)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = const_value(node.operand, consts)
        return None if v is None else (-v if isinstance(node.op, ast.USub) else v)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "ord"
        and len(node.args) == 1
        and not node.keywords
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, (str, bytes))
        and len(node.args[0].value) == 1
    ):
        return ord(node.args[0].value)
    if isinstance(node, ast.BinOp):
        a, b = const_value(node.left, consts), const_value(node.right, consts)
        if a is None or b is None:
            return None
        ops = {ast.Add: lambda x, y: x + y, ast.Sub: lambda x, y: x - y,
               ast.Mult: lambda x, y: x * y, ast.FloorDiv: lambda x, y: x // y if y else None}
        f = ops.get(type(node.op))
        return f(a, b) if f else None
    return None


def eval_const(node, mod) -> object:
    """Compile-time value (int/float/bool/str/bytes) of a module-level constant expression, or None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (bool, int, float, str, bytes)):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in mod.consts:
            return mod.consts[node.id]
        return mod.fconsts[node.id][0] if node.id in mod.fconsts else None
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd, ast.Invert)):
        v = eval_const(node.operand, mod)
        if isinstance(node.op, ast.Invert):
            return ~v if isinstance(v, int) and not isinstance(v, bool) else None
        return (-v if isinstance(node.op, ast.USub) else v) if num(v) else None
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "float"
            and len(node.args) == 1 and not node.keywords):
        v = eval_const(node.args[0], mod)
        return float(v) if num(v) else None
    if isinstance(node, ast.BinOp):
        a, b = eval_const(node.left, mod), eval_const(node.right, mod)
        if not (num(a) and num(b)):
            return None
        try:
            if isinstance(node.op, ast.Add): return a + b
            if isinstance(node.op, ast.Sub): return a - b
            if isinstance(node.op, ast.Mult): return a * b
            if isinstance(node.op, ast.Div): return a / b
            if isinstance(node.op, ast.FloorDiv): return a // b
            if isinstance(node.op, ast.Mod): return a % b
            ints = isinstance(a, int) and isinstance(b, int)
            if isinstance(node.op, ast.BitAnd): return a & b if ints else None
            if isinstance(node.op, ast.BitOr): return a | b if ints else None
            if isinstance(node.op, ast.BitXor): return a ^ b if ints else None
            if isinstance(node.op, ast.LShift): return a << b if ints and 0 <= b < 64 else None
            if isinstance(node.op, ast.RShift): return a >> b if ints and b >= 0 else None
            if isinstance(node.op, ast.Pow):
                if isinstance(b, int) and abs(b) > 1000:
                    return None
                return a ** b
            return None
        except (ZeroDivisionError, ValueError, OverflowError):
            return None
    return None


def literal_int_type(v: int) -> Type:
    """Default integer is i64 (64-bit registers: same speed, no silent i32 overflow)."""
    return I64


def widen(old: Type, new: Type) -> Type:
    if old == new or isinstance(old, DynList) or new == UNKNOWN:
        return old
    if is_str(old) and is_str(new):
        return old if isinstance(old, StrOwned) else new
    if (old == BYTES_VIEW or isinstance(old, BytesOwned)) and (new == BYTES_VIEW or isinstance(new, BytesOwned)):
        return old if isinstance(old, BytesOwned) else new
    if (is_str(old) or is_bytes(old)) and (is_str(new) or is_bytes(new)):
        return BYTES_VIEW
    if isinstance(old, StrOwned) or isinstance(new, StrOwned):
        if (isinstance(old, StrOwned) or old in (STR_VIEW, UNKNOWN)) and (isinstance(new, StrOwned) or new in (STR_VIEW, UNKNOWN)):
            return STR_VIEW
    if old == UNKNOWN:
        return new
    if isinstance(old, (Span, Vec, Ptr)) and type(old) is type(new) and old.elem == UNKNOWN:
        return new
    if isinstance(old, Span) and old.elem == UNKNOWN and new in (STR_VIEW, BYTES_VIEW):
        return new
    if is_numeric(old) and is_numeric(new):
        return promote(old, new)
    return old


def _is_flat_seq(t: Type) -> bool:
    if not isinstance(t, (FixedList, Vec, StackVec, Span)) or isinstance(t, (StrOwned, BytesOwned)):
        return False
    el = resolve(t.elem)
    return not isinstance(el, (FixedList, Vec, StackVec, Span))


def widen_callsite(old: Type, new: Type, is_mut: bool = False) -> Type:
    """Widen a non-export parameter across multiple call sites.

    When callers pass heterogeneous contiguous sequences with the same flat element type
    (e.g. FixedList of different lengths, Vec, StackVec, and/or Span), unify to a zero-copy
    Span(elem) so local_call can lower every call site safely into {ptr, len}.
    Read-only (non-mut) String and Bytes arguments widen to zero-copy str_view / bytes_view.
    """
    if not is_mut:
        if isinstance(old, StrOwned) or isinstance(new, StrOwned):
            if (isinstance(old, StrOwned) or old in (STR_VIEW, UNKNOWN)) and (isinstance(new, StrOwned) or new in (STR_VIEW, UNKNOWN)):
                return STR_VIEW
        if isinstance(old, BytesOwned) or isinstance(new, BytesOwned):
            if (isinstance(old, BytesOwned) or old in (BYTES_VIEW, UNKNOWN)) and (isinstance(new, BytesOwned) or new in (BYTES_VIEW, UNKNOWN)):
                return BYTES_VIEW
    if old == UNKNOWN:
        return new
    if new == UNKNOWN or old == new or isinstance(old, DynList):
        return old
    if _is_flat_seq(old) and _is_flat_seq(new):
        oe, ne = resolve(old.elem), resolve(new.elem)
        if type(old) is type(new) and isinstance(old, (Span, Vec)):
            if oe == UNKNOWN:
                return new
            if ne == UNKNOWN:
                return old
        if oe == ne and oe != UNKNOWN:
            return Span(oe)
        if oe == UNKNOWN and ne != UNKNOWN:
            return Span(ne)
        if ne == UNKNOWN and oe != UNKNOWN:
            return Span(oe)
    return widen(old, new)


def paw_arg_compatible(pt: Type, at: Type) -> bool:
    if at == UNKNOWN:
        return True
    if isinstance(pt, FixedList):
        return isinstance(at, FixedList) and at.elem == pt.elem and at.n == pt.n
    if isinstance(pt, Vec):
        return isinstance(at, (FixedList, Vec, StackVec, Span)) and at.elem == pt.elem
    if isinstance(pt, Span):
        return isinstance(at, (FixedList, Vec, StackVec, Span)) and at.elem == pt.elem
    if pt == STR_VIEW:
        return is_str(at)
    if pt == BYTES_VIEW:
        return is_bytes(at)
    if pt == BOOL:
        return at == BOOL
    if isinstance(pt, Scalar) and pt.kind == "int":            # int params never accept floats (silent truncation)
        return isinstance(at, Scalar) and at.kind in ("int", "bool")
    return is_numeric(at) or at == BOOL


def camel_hint(_name: str) -> str:
    return "Record"


class FuncInferer:
    def __init__(self, mod: ModuleInfo, fn: ast.FunctionDef, info: FuncInfo, sink: DiagnosticSink):
        self.mod, self.fn, self.info, self.sink = mod, fn, info, sink
        self.env: dict = dict(info.params)
        self.dyn: dict = {}               # name -> DynList
        self.returns: list = []           # (node, Type)
        self.span_locals: dict = {}       # var -> base name (local)
        self.view_struct_borrows: dict = {}  # var -> set[base name] for view @structs
        self.allocs: dict = {}            # var -> line
        self.mut_forwarded: dict = {}     # list var -> callee it was only mut()-forwarded to

    # ---- driver ------------------------------------------------------
    def run(self) -> None:
        for n, t in self.info.params.items():
            self.info.locals[n] = LocalInfo(n, t, self.fn.lineno, "param" if is_aggregate(t) else "scalar")
        self.block(self.fn.body)
        self.finalize_lists()
        self.check_allocs()
        self.check_span_escape()
        self.info.span_locals = {k: self._span_root(v) for k, v in self.span_locals.items()}
        rts = [resolve(t) for _, t in self.returns if t != VOID]
        self.info.ret = rts[0] if rts else VOID
        for local in self.info.locals.values():
            local.type = resolve(local.type)
            self.env[local.name] = local.type
        self._infer_borrow_summary()

    def _infer_borrow_summary(self) -> None:
        pnames = list(self.info.params.keys())
        roots: set[int] = set()
        for r, rt in self.returns:
            if r.value is None:
                continue
            rrt = resolve(rt)
            if not (isinstance(rrt, (Span, HandleT)) or rrt in (STR_VIEW, BYTES_VIEW)):
                continue
            root = self._expr_borrow_root(r.value)
            if root in pnames:
                roots.add(pnames.index(root))
        self.info.borrows_param = next(iter(roots)) if len(roots) == 1 else None
        # Check if function mutates a handle only through preserves_views primitives (e.g., Arena bump wrappers)
        has_pv = False
        has_other_mut = False
        for n in ast.walk(self.fn):
            if isinstance(n, ast.Call):
                if isinstance(n.func, ast.Name) and n.func.id in STDLIB_PRIMITIVES:
                    sp = STDLIB_PRIMITIVES[n.func.id]
                    if sp.mut_args:
                        if sp.preserves_views:
                            has_pv = True
                        else:
                            has_other_mut = True
                elif isinstance(n.func, ast.Name) and n.func.id in self.mod.funcs and n.func.id != self.info.name:
                    cf = self.mod.funcs[n.func.id]
                    if cf.preserves_views:
                        has_pv = True
                elif isinstance(n.func, ast.Attribute) and n.func.attr in ("append", "extend", "pop", "clear", "reserve", "set", "delete", "write"):
                    has_other_mut = True
        self.info.preserves_views = has_pv and not has_other_mut

    def _unwrap_mut(self, expr):
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "mut" and expr.args:
            return expr.args[0]
        return expr

    def _struct_borrow_roots(self, expr) -> set[str]:
        """Collect all local borrow roots referenced by a view @struct expression."""
        expr = self._unwrap_mut(expr)
        if isinstance(expr, ast.Name):
            return set(self.view_struct_borrows.get(expr.id, ()))
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id in self.mod.structs:
            st = self.mod.structs[expr.func.id]
            names = [fn for fn, _ in st.fields]
            bound = list(zip(names, expr.args)) + [(k.arg, k.value) for k in expr.keywords]
            roots: set[str] = set()
            for fn, val in bound:
                ft = st.field_type(fn)
                if ft is None:
                    continue
                rft = resolve(ft)
                if isinstance(rft, Span) or rft in (STR_VIEW, BYTES_VIEW):
                    r = self._expr_borrow_root(val)
                    if r is not None:
                        roots.add(r)
                elif has_view_field(rft):
                    roots |= self._struct_borrow_roots(val)
            return roots
        return set()

    def _expr_borrow_root(self, expr) -> Optional[str]:
        expr = self._unwrap_mut(expr)
        if isinstance(expr, ast.Name):
            return self._span_root(expr.id)
        if isinstance(expr, ast.Attribute):
            return self._expr_borrow_root(expr.value)
        if isinstance(expr, ast.Subscript):
            if isinstance(expr.slice, ast.Slice):
                return self._expr_borrow_root(expr.value)
            bt = resolve(self.mod.expr_types.get(id(expr.value), self.env.get(expr.value.id, UNKNOWN) if isinstance(expr.value, ast.Name) else UNKNOWN))
            if is_csr(bt) or (isinstance(bt, MapT) and isinstance(bt.val, StrOwned)):
                return self._expr_borrow_root(expr.value)
        if isinstance(expr, ast.Call):
            if isinstance(expr.func, ast.Name):
                fname = expr.func.id
                if fname == "span" and expr.args:
                    return self._expr_borrow_root(expr.args[0])
                if fname in STDLIB_PRIMITIVES:
                    bi = STDLIB_PRIMITIVES[fname].borrows_arg
                    if bi is not None and bi < len(expr.args):
                        return self._expr_borrow_root(expr.args[bi])
                if fname in self.mod.funcs:
                    bi = self.mod.funcs[fname].borrows_param
                    if bi is not None and bi < len(expr.args):
                        return self._expr_borrow_root(expr.args[bi])
            elif isinstance(expr.func, ast.Attribute) and expr.func.attr in ("get", "key_at", "val_at", "view", "strip", "lstrip", "rstrip"):
                bt = resolve(self.mod.expr_types.get(id(expr.func.value), UNKNOWN))
                if isinstance(bt, MapT) or bt == STR_BUF_T or is_str(bt):
                    ret_t = resolve(self.mod.expr_types.get(id(expr), UNKNOWN))
                    if ret_t in (STR_VIEW, BYTES_VIEW):
                        return self._expr_borrow_root(expr.func.value)
        return None

    def _span_root(self, name: str) -> str:
        seen = set()
        cur = name
        while cur in self.span_locals and cur not in seen:
            seen.add(cur)
            cur = self.span_locals[cur]
        return cur

    # ---- statements --------------------------------------------------
    def block(self, stmts) -> None:
        for s in stmts:
            self.stmt(s)

    def stmt(self, s) -> None:
        if isinstance(s, ast.Assign):
            self.assign(s)
        elif isinstance(s, ast.AnnAssign):
            self.ann_assign(s)
        elif isinstance(s, ast.AugAssign):
            self.aug_assign(s)
        elif isinstance(s, ast.Expr):
            self.expr(s.value)
        elif isinstance(s, ast.Return):
            t = self.expr(s.value) if s.value else VOID
            self.returns.append((s, t))
        elif isinstance(s, ast.If):
            self.expr(s.test)
            self.block(s.body)
            self.block(s.orelse)
        elif isinstance(s, ast.While):
            self.expr(s.test)
            self.block(s.body)
        elif isinstance(s, ast.For):
            self.for_loop(s)

    def for_loop(self, s: ast.For) -> None:
        it = s.iter
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id in ("range", "parallel"):
            ts = [self.expr(a) for a in it.args]
            vt = I64
            if isinstance(s.target, ast.Name):
                self.bind(s.target.id, vt, s.lineno)
        elif isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "enumerate" and len(it.args) in (1, 2):
            lt = resolve(self.expr(it.args[0]))
            if len(it.args) == 2:
                self.expr(it.args[1])
            if is_csr(lt):
                vt = Span(resolve(lt.elem).elem)
            else:
                vt = U8 if lt in (STR_VIEW, BYTES_VIEW) else getattr(lt, "elem", UNKNOWN)
            if isinstance(s.target, ast.Tuple) and len(s.target.elts) == 2:
                if isinstance(s.target.elts[0], ast.Name):
                    self.bind(s.target.elts[0].id, I64, s.lineno)
                if isinstance(s.target.elts[1], ast.Name):
                    self.bind(s.target.elts[1].id, vt, s.lineno)
            elif isinstance(s.target, ast.Name):
                self.bind(s.target.id, vt, s.lineno)
        else:
            lt = resolve(self.expr(it))
            if is_csr(lt):
                vt = Span(resolve(lt.elem).elem)
            else:
                vt = U8 if lt in (STR_VIEW, BYTES_VIEW) else getattr(lt, "elem", UNKNOWN)
            if isinstance(s.target, ast.Name):
                self.bind(s.target.id, vt, s.lineno)
        self.block(s.body)

    @staticmethod
    def assign_compatible(old: Type, new: Type) -> bool:
        old, new = resolve(old), resolve(new)
        if UNKNOWN in (old, new) or old == new:
            return True
        if is_numeric(old) and is_numeric(new) or (old == BOOL and is_numeric(new)) or (new == BOOL and is_numeric(old)):
            return True
        if is_str(old) and is_str(new):
            return True
        if (old == BYTES_VIEW or isinstance(old, BytesOwned)) and (new == BYTES_VIEW or isinstance(new, BytesOwned)):
            return True
        if isinstance(old, (Vec, StackVec)) and isinstance(new, (Vec, StackVec)):
            return old.elem == new.elem
        return False

    def bind(self, name: str, t: Type, line: int, storage: Optional[str] = None) -> None:
        old = self.env.get(name)
        if old is not None and not isinstance(t, DynList) and not isinstance(old, DynList) \
                and not self.assign_compatible(old, t):
            self.sink.report("PA_E086", None, f"'{name}' was {display(resolve(old))} and is now assigned {display(resolve(t))}",
                             line=line, inferred_context={"variable": name, "was": display(resolve(old)), "now": display(resolve(t))},
                             causal_chain=[f"'{name}' first has type {display(resolve(old))}",
                                           f"line {line} rebinds it to {display(resolve(t))}",
                                           "a variable has exactly one storage layout"],
                             patches=[{"line": line, "action": "rename", "replacement": f"{name}2 = ..."}])
        if name in self.env:
            t = widen(self.env[name], t) if not isinstance(t, DynList) else t
        self.env[name] = t
        if name not in self.info.locals or isinstance(t, DynList):
            st = storage or ("scalar" if not is_aggregate(t) and not isinstance(t, DynList) else "stack")
            self.info.locals[name] = LocalInfo(name, t, line, st)
        else:
            self.info.locals[name].type = t
            if isinstance(t, (StrOwned, BytesOwned, HandleT)):
                self.info.locals[name].storage = "heap"

    def _assign_one(self, target, val, s) -> None:
        if isinstance(target, ast.Name):
            self.assign_name(target.id, val, s)
        else:
            vt = resolve(self.expr(val))
            if isinstance(target, ast.Subscript) and not isinstance(target.slice, ast.Tuple) \
                    and is_csr(resolve(self.expr(target.value))):
                self.sink.report(
                    "PA_E071", s,
                    "cannot replace a whole row of CSR Vec[Vec[T]] in place",
                    inferred_context={"target": ast.unparse(target)},
                    causal_chain=["Vec[Vec[T]] is stored as flat CSR (data + offsets)",
                                  "replacing a row with a different length would shift the entire buffer"],
                    patches=[{"line": s.lineno, "replacement": "# modify elements in-place with g[i][j] = val, or build a new list"}],
                )
            else:
                tt = resolve(self.expr(target))
                if isinstance(target, ast.Attribute) and isinstance(val, (ast.Name, ast.Attribute)):
                    if isinstance(tt, HandleT) or isinstance(vt, HandleT):
                        self.sink.report(
                            "PA_E070", s,
                            f"'{ast.unparse(target)} = {ast.unparse(val)}' aliases owned {(tt if isinstance(tt, HandleT) else vt).fmt()} handle (double-free risk)",
                            inferred_context={"type": (tt if isinstance(tt, HandleT) else vt).fmt()},
                            causal_chain=["bare assignment from an existing handle duplicates ownership"],
                            patches=[{"line": s.lineno, "replacement": f"# construct a fresh handle inline on the RHS instead of aliasing `{ast.unparse(val)}`"}],
                        )
                    elif has_owned_field(tt) or has_owned_field(vt):
                        ot = tt if has_owned_field(tt) else vt
                        self.sink.report(
                            "PA_E070", s,
                            f"'{ast.unparse(target)} = {ast.unparse(val)}' aliases owned RAII @struct {ot.fmt()} (double-free risk)",
                            inferred_context={"type": ot.fmt()},
                            causal_chain=[f"{ot.fmt()} contains owned heap/handle fields and is non-copyable"],
                            patches=[{"line": s.lineno, "replacement": f"# construct {ot.fmt()}(...) inline or mutate fields in place"}],
                        )

    def ann_assign(self, s: ast.AnnAssign) -> None:
        """T3: PEP 526 typed empty-list initialization `x: Vec[T] = []`."""
        if not isinstance(s.target, ast.Name) or s.value is None:
            return
        t = parse_annotation(s.annotation, self.mod.structs)
        if isinstance(t, Vec) and isinstance(s.value, ast.List) and not s.value.elts:
            self.mod.expr_types[id(s.value)] = t
            self.bind(s.target.id, t, s.lineno, "heap")
            return
        self.assign_name(s.target.id, s.value, s)

    def assign(self, s: ast.Assign) -> None:
        target = s.targets[0]
        val = s.value
        if isinstance(target, ast.Tuple) and isinstance(val, ast.Tuple) and len(target.elts) == len(val.elts):
            rhs_ts = [resolve(self.expr(v)) for v in val.elts]
            for rt in rhs_ts:
                if isinstance(rt, (Vec, StackVec, HandleT)) or has_owned_field(rt):
                    self.sink.report(
                        "PA_E031", s,
                        f"parallel tuple assignment does not support heap/handle type '{display(rt)}' (use sequential assignment)",
                        inferred_context={"type": display(rt)},
                    )
                    return
            for lt, rv in zip(target.elts, val.elts):
                self._assign_one(lt, rv, s)
            return
        self._assign_one(target, val, s)

    def assign_name(self, name: str, val, s) -> None:
        if isinstance(val, ast.List) and not val.elts:
            dl = DynList(line=s.lineno)
            self.dyn[name] = dl
            self.bind(name, dl, s.lineno, "stack")
            return
        if isinstance(val, ast.Call) and isinstance(val.func, ast.Name) and val.func.id == "alloc":
            self.allocs[name] = s.lineno
        t = self.expr(val)
        broot = self._expr_borrow_root(val)
        rt_resolved = resolve(t)
        prev_t = resolve(self.env.get(name, UNKNOWN))
        if prev_t == STR_VIEW and isinstance(rt_resolved, StrOwned) and isinstance(val, (ast.Name, ast.Attribute)):
            # T5: zero-copy read-only borrow of existing owned String into a str_view local
            t = STR_VIEW
            rt_resolved = STR_VIEW
            if broot is not None:
                self.span_locals[name] = broot
        elif prev_t == BYTES_VIEW and isinstance(rt_resolved, BytesOwned) and isinstance(val, (ast.Name, ast.Attribute)):
            # T5 parity: zero-copy read-only borrow of existing owned Bytes into a bytes_view local
            t = BYTES_VIEW
            rt_resolved = BYTES_VIEW
            if broot is not None:
                self.span_locals[name] = broot
        elif broot is not None and (isinstance(rt_resolved, (Span, HandleT)) or rt_resolved in (STR_VIEW, BYTES_VIEW)):
            if not (isinstance(val, ast.Name) and val.id not in self.span_locals):
                self.span_locals[name] = broot
        if has_view_field(rt_resolved):
            sroots = self._struct_borrow_roots(val)
            if sroots:
                self.view_struct_borrows[name] = sroots
        if isinstance(val, ast.Name):
            t = self.value_copy(name, val, t, s)
        if isinstance(t, Ptr) and isinstance(val, ast.Name):
            self.sink.report("PA_E070", s, f"'{name} = {val.id}' aliases a ptr (double-free risk)",
                             inferred_context={"type": resolve(t).fmt()},
                             causal_chain=[f"{val.id} is {t.fmt()}", f"bare assignment duplicates ownership of {name}"],
                             patches=[{"line": s.lineno, "replacement": f"copy({name}, {val.id}, count)"}])
        if isinstance(t, HandleT) and isinstance(val, (ast.Name, ast.Attribute)):
            vsrc = ast.unparse(val)
            self.sink.report("PA_E070", s, f"'{name} = {vsrc}' aliases owned {t.fmt()} handle (double-free risk)",
                             inferred_context={"type": t.fmt()},
                             causal_chain=[f"{vsrc} is an RAII-owned {t.fmt()}", "bare assignment would duplicate ownership"],
                             patches=[{"line": s.lineno, "replacement": f"# pass {vsrc} by borrow or mut({vsrc}) instead of copying the handle"}])
        if has_owned_field(t) and isinstance(val, (ast.Name, ast.Attribute)):
            vsrc = ast.unparse(val)
            self.sink.report("PA_E070", s, f"'{name} = {vsrc}' aliases owned RAII @struct {t.fmt()} (double-free risk)",
                             inferred_context={"type": t.fmt()},
                             causal_chain=[f"{vsrc} is an RAII-owned @struct {t.fmt()}", "owned structs are non-copyable"],
                             patches=[{"line": s.lineno, "replacement": f"# pass {vsrc} by borrow or mut({vsrc}) instead of copying"}])
        rt_ = resolve(t)
        st_kind = "heap" if ((isinstance(rt_, (Vec, HandleT)) and not isinstance(t, DynList)) or has_owned_field(rt_)) else None
        self.bind(name, t, s.lineno, st_kind)
        if isinstance(val, ast.Call) and isinstance(val.func, ast.Name) and val.func.id in self.mod.structs:
            self.info.locals[name].storage = "heap" if has_owned_field(rt_) else "stack"

    def value_copy(self, name: str, val: ast.Name, t: Type, s) -> Type:
        rt = resolve(t)
        if has_owned_field(rt):
            return t
        if isinstance(t, DynList):
            return Vec(t.elem or UNKNOWN)
        if not is_aggregate(rt):
            return t
        size = rt.size if not isinstance(rt, Vec) else 0
        self.info.copy_lines[s.lineno] = size
        if size > COPY_WARN_LIMIT:
            self.sink.report("PA_W001", s, f"value copy '{name} = {val.id}' memcpy's {size} bytes on the stack",
                             inferred_context={"type": rt.fmt(), "bytes": size},
                             causal_chain=[f"{val.id}: {rt.fmt()} = {size}B", "assignment has value semantics (llvm.memcpy)"])
        return t

    def aug_assign(self, s: ast.AugAssign) -> None:
        rt = self.expr(s.value)
        if isinstance(s.target, ast.Name) and isinstance(s.op, ast.Add) and is_str(self.env.get(s.target.id, UNKNOWN)) \
                and is_str(resolve(rt)):
            self.env[s.target.id] = StrOwned()
            self.info.locals[s.target.id].type = StrOwned()
            self.info.locals[s.target.id].storage = "heap"
            return
        if isinstance(s.target, ast.Name) and s.target.id in self.env:
            self.env[s.target.id] = widen(self.env[s.target.id], rt)
            self.info.locals[s.target.id].type = self.env[s.target.id]
        else:
            self.expr(s.target)

    # ---- expressions -------------------------------------------------
    def expr(self, e) -> Type:
        if e is None:
            return VOID
        m = getattr(self, "e_" + type(e).__name__, None)
        t = m(e) if m else UNKNOWN
        self.mod.expr_types[id(e)] = t
        return t

    def e_Constant(self, e) -> Type:
        v = e.value
        if isinstance(v, bool):
            return BOOL
        if isinstance(v, int):
            return literal_int_type(v)
        if isinstance(v, float):
            return F64
        if isinstance(v, str):
            return STR_VIEW
        if isinstance(v, bytes):
            return BYTES_VIEW
        return UNKNOWN

    def e_JoinedStr(self, e: ast.JoinedStr) -> Type:
        for v in e.values:
            if isinstance(v, ast.FormattedValue):
                self.expr(v.value)
        return STR_OWNED

    def e_Name(self, e) -> Type:
        if e.id in self.env:
            return self.env[e.id]
        if e.id in self.mod.consts:
            return literal_int_type(self.mod.consts[e.id])
        if e.id in self.mod.fconsts:
            return self.mod.fconsts[e.id][1]
        return UNKNOWN

    def e_UnaryOp(self, e) -> Type:
        t = self.expr(e.operand)
        return BOOL if isinstance(e.op, ast.Not) else (I32 if t == BOOL else t)

    def e_BoolOp(self, e) -> Type:
        for v in e.values:
            self.expr(v)
        return BOOL

    def e_Compare(self, e) -> Type:
        self.expr(e.left)
        for c in e.comparators:
            self.expr(c)
        return BOOL

    def e_IfExp(self, e) -> Type:
        self.expr(e.test)
        a, b = self.expr(e.body), self.expr(e.orelse)
        return widen(a, b)

    def e_BinOp(self, e) -> Type:
        if isinstance(e.op, ast.Mult) and isinstance(e.left, ast.List):
            return self.repeat_list(e)
        a, b = self.expr(e.left), self.expr(e.right)
        if isinstance(e.op, ast.Add) and is_str(resolve(a)) and is_str(resolve(b)):
            return StrOwned()
        if isinstance(e.op, ast.Add) and (isinstance(resolve(a), (FixedList, StackVec, Vec))
                                          or isinstance(resolve(b), (FixedList, StackVec, Vec))
                                          or isinstance(e.left, ast.List) or isinstance(e.right, ast.List)):
            self.sink.report("PA_E071", e, "list concatenation 'a + b' creates an implicit heap list",
                             inferred_context={"lhs": resolve(a).fmt(), "rhs": resolve(b).fmt()},
                             causal_chain=["operands are lists", "'+' on lists allocates a new heap list"])
            return UNKNOWN
        if isinstance(e.op, ast.Div):
            return F64 if not (F32 in (a, b) and F64 not in (a, b)) else F32
        return promote(a, b)

    def repeat_list(self, e: ast.BinOp) -> Type:
        elem = self.expr(e.left)
        self.expr(e.right)
        el = elem.elem if isinstance(elem, FixedList) else UNKNOWN
        if el == UNKNOWN:
            return UNKNOWN
        if has_owned_field(el):
            self.sink.report("PA_E031", e, f"lists/Vecs of owned RAII @struct '{el.fmt()}' are not supported",
                             inferred_context={"element": el.fmt()})
            return UNKNOWN
        n = const_value(e.right, self.mod.consts)
        if n is None or n <= 0:
            return Vec(el)
        return self.fixed_or_vec(FixedList(el, n * len(e.left.elts)))

    def fixed_or_vec(self, t: FixedList) -> Type:
        return Vec(t.elem) if t.size > STACK_LIMIT else t

    def e_List(self, e: ast.List) -> Type:
        if not e.elts:
            return DynList(line=e.lineno)
        if any(isinstance(x, ast.List) for x in e.elts):
            return self.nested_list(e)
        ts = [self.expr(x) for x in e.elts]
        elem = self.unify(ts)
        if elem is None:
            return self.hetero(e, [list(e.elts)] if True else [], ts)
        if has_owned_field(elem):
            self.sink.report("PA_E031", e, f"lists/Vecs of owned RAII @struct '{elem.fmt()}' are not supported",
                             inferred_context={"element": elem.fmt()})
            return UNKNOWN
        return self.fixed_or_vec(FixedList(elem, len(ts)))

    def nested_list(self, e: ast.List) -> Type:
        rows = [x for x in e.elts if isinstance(x, ast.List)]
        if len(rows) != len(e.elts):
            return self.hetero(e, None, [self.expr(x) for x in e.elts])
        row_ts = [self.expr(r) for r in rows]
        if any(t == UNKNOWN for t in row_ts):
            if any(self.row_is_hetero(r) for r in rows):
                return self.hetero(e, [list(r.elts) for r in rows], row_ts)
            return UNKNOWN
        first = row_ts[0]
        if any(t != first for t in row_ts):
            # Variable-length 2D list -> 1-level CSR Vec[Vec[T]] if all rows share a single scalar/struct element type
            elem_ts = []
            for rt in row_ts:
                if isinstance(rt, DynList) and rt.elem is None:
                    continue
                if isinstance(rt, (FixedList, Vec, StackVec, Span)):
                    elem_ts.append(resolve(rt.elem))
                else:
                    return self.hetero(e, [list(r.elts) for r in rows], row_ts)
            if not elem_ts:
                return self.hetero(e, [list(r.elts) for r in rows], row_ts)
            if any(isinstance(et, (FixedList, Vec, StackVec, Span)) for et in elem_ts):
                self.sink.report("PA_E031", e, "only 1-level ragged lists Vec[Vec[T]] are supported (3D+ nested Vec is not supported)",
                                 inferred_context={"elements": [et.fmt() for et in elem_ts]})
                return UNKNOWN
            unified = self.unify(elem_ts)
            if unified is None:
                return self.hetero(e, [list(r.elts) for r in rows], row_ts)
            return Vec(Vec(unified))
        return self.fixed_or_vec(FixedList(first, len(rows))) if isinstance(first, FixedList) or True else UNKNOWN

    def row_is_hetero(self, r: ast.List) -> bool:
        return self.unify([self.expr(x) for x in r.elts]) is None

    def unify(self, ts: list) -> Optional[Type]:
        first = ts[0]
        out = first
        for t in ts[1:]:
            if t == out:
                continue
            if is_numeric(t) and is_numeric(out) and t.kind == out.kind == "int":
                out = promote(out, t)
                continue
            return None
        return out

    def hetero(self, e: ast.List, rows, ts: list) -> Type:
        if rows is None:
            rows = []
        patches = []
        surgery = struct_surgery(rows) if rows else None
        ctx = {"element_types": [resolve(t).fmt() for t in ts]}
        if surgery:
            ctx["target_layout"] = surgery["target_layout"]
            patches = [
                {"action": "insert_before_function", "line": self.fn.lineno,
                 "replacement": surgery["struct_definition"]},
                {"action": "replace_expression", "line": e.lineno,
                 "original": ast.unparse(e), "replacement": surgery["literal"]},
            ]
        self.sink.report("PA_E030", e, "heterogeneous list cannot be laid out contiguously",
                         inferred_context=ctx,
                         causal_chain=[f"literal elements/rows have types {ctx['element_types']}",
                                       "no single T satisfies [N x T] / Vec<T>",
                                       "PyObject* pointer-chasing would be required"],
                         patches=patches)
        return UNKNOWN

    def e_Subscript(self, e) -> Type:
        bt = resolve(self.expr(e.value))
        if isinstance(e.slice, ast.Slice):
            if e.slice.lower is not None:
                self.expr(e.slice.lower)
            if e.slice.upper is not None:
                self.expr(e.slice.upper)
            if e.slice.step is not None:
                self.expr(e.slice.step)
            if is_str(bt):
                if e.slice.step is not None:
                    self.sink.report("PA_E071", e, "stepped string slicing 's[a:b:step]' is not contiguous and cannot be a zero-copy str_view",
                                     inferred_context={"base": bt.fmt()},
                                     causal_chain=["str_view requires contiguous bytes (ptr, len)", "non-unit step would require heap allocation"])
                    return UNKNOWN
                return STR_VIEW
            if is_bytes(bt):
                if e.slice.step is not None:
                    self.sink.report("PA_E071", e, "stepped byte slicing 'b[a:b:step]' is not contiguous and cannot be a zero-copy bytes_view",
                                     inferred_context={"base": bt.fmt()},
                                     causal_chain=["bytes_view requires contiguous bytes (ptr, len)", "non-unit step would require heap allocation"])
                    return UNKNOWN
                return BYTES_VIEW
            self.sink.report("PA_E071", e, "slice 'arr[a:b]' creates an implicit heap copy",
                             inferred_context={"base": bt.fmt()},
                             causal_chain=["Python slicing allocates a new list"],
                             patches=[{"line": e.lineno, "replacement": "span(arr, start, len)"}])
            return UNKNOWN
        if isinstance(e.slice, ast.Tuple):          # m[i, j] == m[i][j]
            t = bt
            for ix in e.slice.elts:
                self.expr(ix)
                if is_csr(t):
                    t = Span(resolve(t.elem).elem)
                else:
                    t = resolve(getattr(t, "elem", UNKNOWN))
            return t
        self.expr(e.slice)
        if isinstance(bt, MapT):
            return STR_VIEW if isinstance(bt.val, StrOwned) else bt.val
        if is_csr(bt):
            return Span(resolve(bt.elem).elem)
        return U8 if bt in (STR_VIEW, BYTES_VIEW) else getattr(bt, "elem", UNKNOWN)

    def e_Attribute(self, e) -> Type:
        bt = resolve(self.expr(e.value))
        if isinstance(bt, StructT):
            return bt.field_type(e.attr) or UNKNOWN
        return UNKNOWN

    def e_Call(self, e: ast.Call) -> Type:
        if isinstance(e.func, ast.Attribute):
            if isinstance(e.func.value, ast.Name) and e.func.value.id in self.mod.paw:
                return self.paw_call(e)
            return self.method_call(e)
        if isinstance(e.func, ast.Name) and e.func.id in self.mod.funcs:
            self.infer_mut_elems(e)
        arg_ts = [self.expr(a) for a in e.args]
        kw_ts = {k.arg: self.expr(k.value) for k in e.keywords}
        if not isinstance(e.func, ast.Name):
            return UNKNOWN
        n = e.func.id
        if n in self.mod.structs:
            st = self.mod.structs[n]
            if has_owned_field(st):
                names = [fn for fn, _ in st.fields]
                bound = list(zip(names, e.args)) + [(k.arg, k.value) for k in e.keywords if k.arg]
                for fname, fval in bound:
                    ft = st.field_type(fname)
                    if ft is None:
                        continue
                    rft = resolve(ft)
                    if (isinstance(rft, HandleT) or has_owned_field(rft)) and isinstance(fval, (ast.Name, ast.Attribute)):
                        self.sink.report(
                            "PA_E070", fval,
                            f"cannot alias existing '{ast.unparse(fval)}' into owned @struct field '{st.name}.{fname}' (double-free risk)",
                            inferred_context={"struct": st.name, "field": fname, "type": rft.fmt()},
                            causal_chain=[f"'{st.name}.{fname}' takes ownership of an RAII {rft.fmt()}",
                                          f"passing existing '{ast.unparse(fval)}' would duplicate ownership"],
                            patches=[{"line": fval.lineno, "replacement": f"# construct {rft.fmt()} inline inside {st.name}({fname}=...)"}],
                        )
            return st
        if n in self.mod.funcs:
            mut_pos = [
                isinstance(a, ast.Call) and isinstance(a.func, ast.Name) and a.func.id == "mut"
                for a in e.args
            ]
            mut_kw = {
                k.arg: (isinstance(k.value, ast.Call) and isinstance(k.value.func, ast.Name) and k.value.func.id == "mut")
                for k in e.keywords if k.arg
            }
            return self.local_call(n, arg_ts, kw_ts, mut_pos=mut_pos, mut_kw=mut_kw)
        return self.builtin_call(n, e, arg_ts)

    def infer_mut_elems(self, e: ast.Call) -> None:
        """`x = []` passed only as mut(x) to a callee that appends: take the element type from the callee."""
        callee = self.mod.funcs[e.func.id]
        params = [a.arg for a in callee.node.args.args]
        for p, a in list(zip(params, e.args)) + [(k.arg, k.value) for k in e.keywords]:
            if not (isinstance(a, ast.Call) and isinstance(a.func, ast.Name) and a.func.id == "mut"
                    and a.args and isinstance(a.args[0], ast.Name)):
                continue
            dl = self.dyn.get(a.args[0].id)
            if dl is not None and dl.elem is None:
                el = self.probe_append(callee, p)
                if el is not None and el != UNKNOWN:
                    dl.elem = el
                else:
                    self.mut_forwarded.setdefault(a.args[0].id, callee.name)

    def probe_append(self, callee: FuncInfo, pname: str) -> Optional[Type]:
        if callee.name in self.mod.probing:
            return None
        self.mod.probing.add(callee.name)
        saved = dict(self.mod.expr_types)
        try:
            tmp = FuncInfo(callee.name, callee.node, callee.exported)
            tmp.params = dict(initial_params(self.mod, callee))
            probe = DynList()
            tmp.params[pname] = probe
            FuncInferer(self.mod, callee.node, tmp, DiagnosticSink()).run()
            return probe.elem
        finally:
            self.mod.expr_types.clear()
            self.mod.expr_types.update(saved)
            self.mod.probing.discard(callee.name)

    def paw_call(self, e: ast.Call) -> Type:
        pm: PawModule = self.mod.paw[e.func.value.id]
        arg_ts = [resolve(self.expr(a)) for a in e.args]
        pf = pm.funcs.get(e.func.attr)
        if pf is None:
            self.sink.report("PA_E090", e, f"'{pm.name}.{e.func.attr}' is not a public typed function of {pm.name}.paw",
                             inferred_context={"available": sorted(pm.funcs)})
            return UNKNOWN
        if len(arg_ts) != len(pf.params) or e.keywords:
            self.sink.report("PA_E090", e, f"'{pm.name}.{pf.name}' expects {len(pf.params)} positional argument(s)",
                             inferred_context={"signature": [(n, t.fmt()) for n, t in pf.params]})
            return pf.ret
        for (pn, pt), at in zip(pf.params, arg_ts):
            if not paw_arg_compatible(pt, at):
                self.sink.report("PA_E090", e, f"argument '{pn}' of '{pm.name}.{pf.name}' expects {pt.fmt()}, got {at.fmt()}",
                                 inferred_context={"param": pn, "expected": pt.fmt(), "actual": at.fmt()})
        return pf.ret

    def local_call(self, n: str, arg_ts: list, kw_ts: dict,
                   mut_pos: Optional[list] = None, mut_kw: Optional[dict] = None) -> Type:
        names = list(self.mod.funcs[n].node.args.args)
        sites = self.mod.callsites.setdefault(n, {})
        for idx, (a, t) in enumerate(zip(names, arg_ts)):
            is_mut = bool(mut_pos[idx]) if mut_pos and idx < len(mut_pos) else False
            sites[a.arg] = widen_callsite(sites.get(a.arg, UNKNOWN), resolve(t), is_mut=is_mut)
        for k, t in kw_ts.items():
            is_mut = bool(mut_kw.get(k, False)) if mut_kw else False
            sites[k] = widen_callsite(sites.get(k, UNKNOWN), resolve(t), is_mut=is_mut)
        return self.mod.funcs[n].ret

    def builtin_call(self, n: str, e: ast.Call, arg_ts: list) -> Type:
        if n == "alloc" and e.args and isinstance(e.args[0], ast.Name):
            return Ptr(SCALARS.get(e.args[0].id) or self.mod.structs.get(e.args[0].id, UNKNOWN))
        if n == "span" and arg_ts:
            base_t = resolve(arg_ts[0])
            if is_str(base_t):
                return STR_VIEW
            if is_bytes(base_t):
                return BYTES_VIEW
            return Span(getattr(base_t, "elem", UNKNOWN))
        if n == "mut" and arg_ts:
            return arg_ts[0]
        if n == "len" or n == "ord":
            return I64
        if n == "print":
            return VOID
        if n in ("copy", "free"):
            return VOID
        if n == "zeroize":
            if arg_ts and resolve(arg_ts[0]) == STR_VIEW:
                self.sink.report("PA_E050", e, "cannot zeroize read-only str_view (use a mutable byte buffer / Vec[u8])",
                                 inferred_context={"callee": "zeroize"})
            return VOID
        if n == "ct_eq":
            return BOOL
        if n in ("dot", "l2_sq"):
            return F64
        if n in ("int", "int64", "i64"):
            return I64
        if n in ("int32", "i32"):
            return I32
        if n in ("uint8", "u8"):
            return U8
        if n in ("uint32", "u32"):
            return U32
        if n in ("uint", "uint64", "u64"):
            return U64
        if n in ("float", "float64", "f64"):
            return F64
        if n in ("float32", "f32"):
            return F32
        if n == "bool":
            return BOOL
        if n in MATH_UNARY or n in MATH_BINARY or n in MATH_TERNARY:
            return F64
        if n in MATH_PRED:
            return BOOL
        if n in STDLIB_PRIMITIVES:
            return STDLIB_PRIMITIVES[n].ret
        if n in ("min", "max", "abs") and arg_ts:
            out = arg_ts[0]
            for t in arg_ts[1:]:
                out = promote(out, t)
            return out
        if n not in FORBIDDEN_CALLS and n not in ("range", "parallel", "py_call", "dict", "set", "tuple", "Map"):
            hint = _suggest_callable(n, self.mod.funcs)
            if hint is not None:
                mod_name, sym = hint
                if mod_name:
                    msg = f"undefined function '{n}()' — did you mean `from {mod_name} import {sym}`?"
                    patches = [{"line": 1, "replacement": f"from {mod_name} import {sym}"}]
                    strat = f"Import `{sym}` from `{mod_name}` (or run `pac sig {mod_name}` to inspect signatures)."
                else:
                    msg = f"undefined function '{n}()' — did you mean '{sym}()'?"
                    patches = [{"line": e.lineno, "original": n, "replacement": sym}]
                    strat = f"Replace `{n}` with `{sym}`."
            else:
                msg = f"undefined function '{n}()' (not defined in this module, builtins, or imported)"
                patches = []
                strat = "Define the function or import it from a .pa / libpa.* module (use `pac sig libpa.<mod>`)."
            self.sink.report(
                "PA_E001", e, msg,
                inferred_context={"callee": n},
                strategy=strat,
                patches=patches,
            )
        return UNKNOWN

    def _report_fixed_or_span_resize(self, node, method: str, target_label: str, rt: Type) -> None:
        if isinstance(rt, FixedList):
            self.sink.report(
                "PA_E071", node,
                f"cannot call .{method}() on fixed-size stack array '{target_label}' ({rt.fmt()}); initialize as a dynamic Vec with `[]` or `[x] * 0` first",
                inferred_context={"target": target_label, "method": method, "type": rt.fmt()},
                causal_chain=[
                    f"'{target_label}' was inferred as fixed-size stack array {rt.fmt()}",
                    f".{method}() requires a dynamic Vec/StackVec built from `[]` or `[elem] * 0`",
                ],
                strategy=f"Initialize `{target_label}` as a dynamic Vec (`{target_label} = [x] * 0` then `.append(...)`, or `{target_label} = []`), or run `pac check --fix`.",
                patches=[{"line": node.lineno, "replacement": f"# initialize `{target_label}` with `[x] * 0` then append initial elements (or run `pac check --fix`)"}],
            )
        elif isinstance(rt, Span):
            self.sink.report(
                "PA_E071", node,
                f"cannot call .{method}() on borrowed view '{target_label}' ({rt.fmt()})",
                inferred_context={"target": target_label, "method": method, "type": rt.fmt()},
                causal_chain=[
                    f"'{target_label}' is a non-owning span view {rt.fmt()}",
                    f"borrowed views cannot resize their backing storage via .{method}()",
                ],
                strategy="Pass a mutable Vec (`mut(vec)`) to resize, or write into an existing span index.",
            )

    def method_call(self, e: ast.Call) -> Type:
        recv = e.func.value
        attr = e.func.attr
        arg_ts = [self.expr(a) for a in e.args]
        if attr == "append" and isinstance(recv, ast.Name) and arg_ts:
            self.expr(recv)
            self.on_append(recv.id, arg_ts[0], e)
            return VOID
        if attr == "append" and isinstance(recv, ast.Subscript) and is_csr(resolve(self.expr(recv.value))):
            self.expr(recv)
            self.sink.report(
                "PA_E071", e,
                "cannot append to an inner row of CSR Vec[Vec[T]]",
                inferred_context={"target": ast.unparse(recv)},
                causal_chain=["Vec[Vec[T]] is stored as flat CSR (data + offsets)",
                              "appending to an interior row would require shifting all subsequent rows"],
                patches=[{"line": e.lineno, "replacement": "# build each row first, then call outer.append(row)"}],
            )
            return VOID
        rt = resolve(self.expr(recv))
        if attr == "append" and isinstance(rt, (FixedList, Span)):
            self._report_fixed_or_span_resize(e, "append", ast.unparse(recv), rt)
            return VOID
        if isinstance(rt, (Vec, StackVec, DynList)):
            if attr == "pop":
                return resolve(rt.elem) if rt.elem is not None else UNKNOWN
            if attr in ("clear", "reserve"):
                return VOID
        if attr in ("pop", "clear", "reserve") and isinstance(rt, (FixedList, Span)):
            self._report_fixed_or_span_resize(e, attr, ast.unparse(recv), rt)
            return resolve(rt.elem) if attr == "pop" else VOID
        if isinstance(rt, MapT):
            if attr in ("set", "clear", "reserve"):
                return VOID
            if attr in ("has", "delete"):
                return BOOL
            if attr == "get":
                return STR_VIEW if isinstance(rt.val, StrOwned) else rt.val
            if attr == "key_at":
                return rt.key
            if attr == "val_at":
                return STR_VIEW if isinstance(rt.val, StrOwned) else rt.val
        if rt == STR_BUF_T:
            if attr in ("push", "push_int", "push_f64", "push_byte", "clear"):
                return VOID
            if attr == "len":
                return I64
            if attr == "view":
                return STR_VIEW
            if attr == "to_str":
                return STR_OWNED
        if rt == PROC_CMD_T:
            if attr in ("arg", "cwd", "env", "stdin", "timeout_ms", "max_output"):
                return VOID
            if attr == "run":
                return PROC_RES_T
        if rt == BYTES_OWNED and attr == "write":
            return VOID
        if isinstance(rt, StructT):
            mname = f"{rt.name}__{attr}"
            if mname in self.mod.funcs:
                kw_ts = {k.arg: self.expr(k.value) for k in e.keywords if k.arg}
                mut_pos = [False] + [
                    isinstance(a, ast.Call) and isinstance(a.func, ast.Name) and a.func.id == "mut"
                    for a in e.args
                ]
                mut_kw = {
                    k.arg: (isinstance(k.value, ast.Call) and isinstance(k.value.func, ast.Name) and k.value.func.id == "mut")
                    for k in e.keywords if k.arg
                }
                return self.local_call(mname, [rt] + arg_ts, kw_ts, mut_pos=mut_pos, mut_kw=mut_kw)
        if is_str(rt):
            if attr in ("find", "rfind"):
                return I64
            if attr in ("strip", "lstrip", "rstrip"):
                return STR_VIEW
            if attr in ("startswith", "endswith"):
                return BOOL
            if attr == "replace":
                return STR_OWNED
        return VOID if attr == "append" else UNKNOWN

    def on_append(self, name: str, t: Type, node) -> None:
        container = self.env.get(name)
        rc = resolve(container) if container is not None and not isinstance(container, DynList) else None
        if isinstance(rc, (FixedList, Span)):
            self._report_fixed_or_span_resize(node, "append", name, rc)
            return
        rt = resolve(t)
        if has_owned_field(rt):
            self.sink.report("PA_E031", node, f"cannot append owned RAII @struct '{rt.fmt()}' into a Vec",
                             inferred_context={"appended": rt.fmt()})
            return
        if is_csr(rt):
            self.sink.report("PA_E031", node, "only 1-level ragged lists Vec[Vec[T]] are supported (cannot nest Vec[Vec[T]] inside Vec)",
                             inferred_context={"appended": rt.fmt()})
            return
        if isinstance(rt, (FixedList, StackVec, Vec, Span)) and not isinstance(rt, StrOwned):
            if isinstance(resolve(rt.elem), (FixedList, StackVec, Vec, Span)):
                self.sink.report("PA_E031", node, "only 1-level ragged lists Vec[Vec[T]] are supported (3D+ nested list is not supported)",
                                 inferred_context={"appended": rt.fmt()})
                return
            t = Vec(resolve(rt.elem))
        if isinstance(container, DynList):
            if container.elem is None:
                container.elem = resolve(t) if not isinstance(t, DynList) else t
            elif isinstance(container.elem, Vec) and isinstance(t, Vec):
                ce, te = container.elem.elem, t.elem
                if ce != te and not (is_numeric(ce) and is_numeric(te)):
                    self.sink.report("PA_E030", node, f"append of {t.fmt()} into list[{container.elem.fmt()}]",
                                     inferred_context={"list_elem": container.elem.fmt(), "appended": t.fmt()})
                else:
                    container.elem = Vec(widen(ce, te))
            elif container.elem != t and not (is_numeric(t) and is_numeric(container.elem)):
                self.sink.report("PA_E030", node, f"append of {resolve(t).fmt()} into list[{container.elem.fmt()}]",
                                 inferred_context={"list_elem": container.elem.fmt(), "appended": resolve(t).fmt()},
                                 causal_chain=[f"'{name}' was inferred as list[{container.elem.fmt()}]",
                                               "appended value has a different type"])
            else:
                container.elem = widen(container.elem, t)

    # ---- escape / bound analysis ------------------------------------
    def finalize_lists(self) -> None:
        for name, dl in self.dyn.items():
            if dl.elem is None:
                via = self.mut_forwarded.get(name)
                summary = f"cannot infer element type of empty list '{name}'"
                if via:
                    summary += (f": it is only passed via mut() to '{via}', which has no direct append() on that "
                                "parameter (multi-level mut() forwarding is not followed)")
                self.sink.report("PA_E011", self.fn, summary,
                                 line=dl.line,
                                 inferred_context={"variable": name},
                                 causal_chain=[f"'{name} = []' at line {dl.line}",
                                               "no append() establishes an element type"],
                                 patches=[{"line": dl.line, "replacement": f"{name} = [0.0] * N  # or append a typed value"}])
                dl.final = Vec(UNKNOWN)
                continue
            bound, escapes = self.list_bound(name)
            elem = resolve(dl.elem)
            if not escapes and not isinstance(elem, Vec) and bound is not None and bound * elem.size <= STACK_LIMIT:
                dl.final = StackVec(elem, max(bound, 1))
                self.set_storage(name, dl, "stack", False)
            else:
                dl.final = Vec(elem)
                self.set_storage(name, dl, "heap", escapes)
                if not escapes:
                    self.info.raii_free_lines = sorted(
                        set(self.info.raii_free_lines) | {r.lineno for r, _ in self.returns} | {self.fn.end_lineno})

    def set_storage(self, name: str, dl: DynList, storage: str, escapes: bool) -> None:
        loc = self.info.locals[name]
        loc.storage, loc.escapes = storage, escapes
        loc.note = "Zero-Heap" if storage == "stack" else ("owned by caller" if escapes else "RAII")

    def list_bound(self, name: str):
        state = {"count": 0, "unbounded": False, "escape": False}
        self.scan(self.fn.body, name, 1, state)
        return (None if state["unbounded"] else state["count"]), state["escape"]

    def trip(self, it) -> Optional[int]:
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id in ("range", "parallel"):
            vals = [const_value(a, self.mod.consts) for a in it.args]
            if all(v is not None for v in vals) and vals and len(vals) <= 3:
                return len(range(*vals)) if vals[-1:] != [0] or len(vals) < 3 else None
            return None
        if isinstance(it, ast.Name):
            t = resolve(self.env.get(it.id, UNKNOWN))
            return t.n if isinstance(t, FixedList) else (t.max_n if isinstance(t, StackVec) else None)
        return None

    def scan(self, stmts, name: str, mult: Optional[int], st: dict) -> None:
        for s in stmts:
            self.scan_stmt(s, name, mult, st)

    def scan_stmt(self, s, name: str, mult: Optional[int], st: dict) -> None:
        if isinstance(s, ast.For):
            t = self.trip(s.iter)
            self.scan(s.body, name, None if mult is None or t is None else mult * t, st)
            return
        if isinstance(s, ast.While):
            self.scan(s.body, name, None, st)
            return
        if isinstance(s, ast.If):
            self.scan(s.body, name, mult, st)
            self.scan(s.orelse, name, mult, st)
            return
        if isinstance(s, ast.Expr) and self.is_append(s.value, name):
            if mult is None:
                st["unbounded"] = True
            else:
                st["count"] += mult
            return
        self.scan_uses(s, name, st)

    @staticmethod
    def is_append(v, name: str) -> bool:
        return (isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute) and v.func.attr == "append"
                and isinstance(v.func.value, ast.Name) and v.func.value.id == name)

    def scan_uses(self, s, name: str, st: dict) -> None:
        def mentions(n) -> bool:
            return self.escapes_in(n, name)
        if isinstance(s, ast.Return) and s.value is not None and mentions(s.value):
            st["escape"] = True
        for n in ast.walk(s):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
                if n.func.id == "mut" and any(mentions(a) for a in n.args):
                    st["unbounded"] = True
                if n.func.id in self.mod.structs and any(mentions(a) for a in list(n.args) + [k.value for k in n.keywords]):
                    st["escape"] = True
            if isinstance(n, ast.Assign) and mentions(n.value) and not all(isinstance(t, ast.Name) for t in n.targets):
                st["escape"] = True

    @staticmethod
    def escapes_in(root, name: str) -> bool:
        """True if `name` occurs in root other than as len(name) / name[i] / name.attr reads."""
        def visit(n, safe: bool) -> bool:
            if isinstance(n, ast.Name):
                return n.id == name and not safe
            for child in ast.iter_child_nodes(n):
                child_safe = (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "len") or \
                    (isinstance(n, ast.Subscript) and child is n.value) or \
                    (isinstance(n, ast.Attribute) and child is n.value)
                if visit(child, child_safe):
                    return True
            return False
        return visit(root, False)

    # ---- alloc / span checks ----------------------------------------
    def check_allocs(self) -> None:
        for var, line in self.allocs.items():
            frees = [n for n in ast.walk(self.fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                     and n.func.id == "free" and n.args and isinstance(n.args[0], ast.Name) and n.args[0].id == var]
            returned = any(isinstance(n, ast.Return) and n.value is not None and
                           any(isinstance(x, ast.Name) and x.id == var for x in ast.walk(n.value))
                           for n in ast.walk(self.fn))
            if not frees and not returned:
                self.sink.report("PA_E004", self.fn, f"alloc'd pointer '{var}' is never freed (leak)", line=line,
                                 inferred_context={"variable": var, "type": self.env.get(var, UNKNOWN).fmt()},
                                 causal_chain=[f"'{var}' allocated at line {line}", "no free() on any path"],
                                 patches=[{"line": self.fn.end_lineno, "replacement": f"free({var})"}])
                continue
            if len(frees) > 1:
                self.sink.report("PA_E004", frees[1], f"double free of '{var}'",
                                 causal_chain=[f"free({var}) at lines {[f.lineno for f in frees]}"])
            if frees:
                self.check_free_order(var, line, min(f.lineno for f in frees))

    def check_free_order(self, var: str, alloc_line: int, free_line: int) -> None:
        for n in ast.walk(self.fn):
            if isinstance(n, ast.Return) and alloc_line < n.lineno < free_line and not any(
                    isinstance(x, ast.Name) and x.id == var for x in ast.walk(n)):
                self.sink.report("PA_E004", n, f"return before free({var}) leaks the allocation",
                                 causal_chain=[f"alloc line {alloc_line}", f"early return line {n.lineno}", f"free line {free_line}"])
        for n in ast.walk(self.fn):
            if isinstance(n, ast.Name) and n.id == var and n.lineno > free_line and isinstance(n.ctx, ast.Load):
                self.sink.report("PA_E004", n, f"use after free of '{var}'",
                                 causal_chain=[f"free({var}) at line {free_line}", f"read of '{var}' at line {n.lineno}"])
                return

    def check_span_escape(self) -> None:
        local_names = set(self.info.locals) - set(self.info.params)
        for r, rt in self.returns:
            if r.value is None:
                continue
            rrt = resolve(rt)
            if has_owned_field(rrt):
                if isinstance(r.value, ast.Name) and r.value.id in self.info.params:
                    self.sink.report(
                        "PA_E070", r,
                        f"cannot return borrowed parameter '{r.value.id}' of owned RAII @struct '{rrt.fmt()}' (double-free risk)",
                        inferred_context={"param": r.value.id, "struct": rrt.fmt()},
                        causal_chain=[f"'{r.value.id}' is borrowed from the caller",
                                      "returning it would duplicate ownership of its RAII fields"],
                    )
                    continue
                if isinstance(r.value, ast.Attribute):
                    self.sink.report(
                        "PA_E070", r,
                        f"cannot return owned RAII @struct field '{ast.unparse(r.value)}' (double-free risk)",
                        inferred_context={"expr": ast.unparse(r.value), "struct": rrt.fmt()},
                        causal_chain=["extracting an owned sub-struct from its owner duplicates ownership"],
                    )
                    continue
            if has_view_field(rrt):
                for base in sorted(self._struct_borrow_roots(r.value)):
                    if base in local_names:
                        loc_t = resolve(self.info.locals[base].type)
                        if is_aggregate(loc_t) or isinstance(loc_t, HandleT):
                            self.sink.report(
                                "PA_E040", r,
                                f"returning view @struct '{rrt.fmt()}' borrowing local '{base}' leaves a dangling pointer",
                                inferred_context={"base": base, "struct": rrt.fmt(), "storage": self.info.locals[base].storage},
                                causal_chain=[f"'{base}' is a local owner",
                                              f"returned '{rrt.fmt()}' stores a span/view over '{base}'",
                                              "function return destroys/frees the local"],
                                patches=[{"line": r.lineno, "replacement": "pass caller-owned buffers into the function or return a scalar @struct / Vec"}],
                            )
                            return
                continue
            if not (isinstance(rrt, (Span, HandleT)) or rrt in (STR_VIEW, BYTES_VIEW, UNKNOWN)):
                continue
            broot = self._expr_borrow_root(r.value)
            if broot and broot in local_names:
                loc_t = resolve(self.info.locals[broot].type)
                # Returning a HandleT itself (e.g. `return m`) is a move, not a dangling borrow,
                # UNLESS `r.value` borrows from a DIFFERENT local (e.g. `doc = json_parse(local_str); return doc`).
                is_self_move = isinstance(rrt, HandleT) and isinstance(r.value, ast.Name) and r.value.id == broot
                if not is_self_move and (is_aggregate(loc_t) or isinstance(loc_t, HandleT)):
                    self.sink.report("PA_E040", r, f"returning a view/borrow over local '{broot}' leaves a dangling pointer",
                                     inferred_context={"base": broot, "storage": self.info.locals[broot].storage},
                                     causal_chain=[f"'{broot}' is a local owner", "returned value borrows its memory",
                                                   "function return destroys/frees the local"],
                                     patches=[{"line": r.lineno, "replacement": "return an owned String / Bytes / Vec<T> instead"}])
                    return
            for n in ast.walk(r.value):
                base = None
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "span" and n.args \
                        and isinstance(n.args[0], ast.Name):
                    base = n.args[0].id
                elif isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Slice) and isinstance(n.value, ast.Name):
                    base = n.value.id
                elif isinstance(n, ast.Subscript) and not isinstance(n.slice, ast.Tuple) and isinstance(n.value, ast.Name) \
                        and isinstance(resolve(self.mod.expr_types.get(id(n), UNKNOWN)), Span):
                    base = n.value.id
                elif isinstance(n, ast.Name) and n.id in self.span_locals:
                    base = self.span_locals[n.id]
                if base and base in local_names:
                    loc_t = resolve(self.info.locals[base].type)
                    if is_aggregate(loc_t) or isinstance(loc_t, HandleT):
                        self.sink.report("PA_E040", r, f"returning a span over local '{base}' leaves a dangling pointer",
                                         inferred_context={"base": base, "storage": self.info.locals[base].storage},
                                         causal_chain=[f"'{base}' is a local container", "span borrows its memory",
                                                       "function return destroys/frees the local"],
                                         patches=[{"line": r.lineno, "replacement": "return an owned Vec<T> (copy into a result list)"}])
                        return


# ---------------------------------------------------------------------------
def collect_module(tree: ast.Module, sink: DiagnosticSink, search_dirs=None, paw_paths=None) -> ModuleInfo:
    mod = ModuleInfo()
    for alias, path in (paw_paths or {}).items():
        mod.paw[alias] = load_paw(path)
    for node in tree.body:
        if isinstance(node, ast.Import):
            for a in node.names:
                alias = a.asname or a.name
                if alias in mod.paw:
                    continue
                path = find_paw(a.name, search_dirs or [])
                if path:
                    mod.paw[alias] = load_paw(path)
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            v = eval_const(node.value, mod)
            name = node.targets[0].id
            if isinstance(v, bool):
                mod.fconsts[name] = (v, BOOL)
            elif isinstance(v, int):
                mod.consts[name] = v
            elif isinstance(v, float):
                mod.fconsts[name] = (v, F64)
            elif isinstance(v, str):
                mod.fconsts[name] = (v, STR_VIEW)
            elif isinstance(v, bytes):
                mod.fconsts[name] = (v, BYTES_VIEW)
        elif isinstance(node, ast.ClassDef) and "struct" in _decorators(node):
            fields = []
            for st in node.body:
                if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
                    ft = parse_annotation(st.annotation, mod.structs)
                    rft = resolve(ft)
                    if isinstance(rft, (Vec, FixedList)) and has_owned_field(rft.elem):
                        sink.report("PA_E031", st, f"field '{node.name}.{st.target.id}' cannot be a list/Vec of owned RAII @struct '{rft.elem.fmt()}'",
                                    inferred_context={"struct": node.name, "field": st.target.id, "element": rft.elem.fmt()})
                    fields.append((st.target.id, ft))
            mod.structs[node.name] = StructT(node.name, tuple(fields))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            info = FuncInfo(node.name, node, exported="export" in _decorators(node))
            mod.funcs[node.name] = info
        elif isinstance(node, ast.ClassDef) and "struct" in _decorators(node) and node.name in mod.structs:
            st_ty = mod.structs[node.name]
            for st in node.body:
                if isinstance(st, ast.FunctionDef):
                    mname = f"{node.name}__{st.name}"
                    info = FuncInfo(mname, st, exported=False)
                    mod.funcs[mname] = info
                    mod.callsites.setdefault(mname, {})["self"] = st_ty
    return mod


def initial_params(mod: ModuleInfo, info: FuncInfo) -> dict:
    out = {}
    sites = mod.callsites.get(info.name, {})
    for a in info.node.args.args:
        if info.exported or a.annotation is not None:
            out[a.arg] = parse_annotation(a.annotation, mod.structs)
        else:
            out[a.arg] = sites.get(a.arg, UNKNOWN)
    return out


def analyze(tree: ast.Module, sink: Optional[DiagnosticSink] = None, source: str = "",
            filename: str = "<mem>", search_dirs=None, paw_paths=None) -> ModuleInfo:
    """Infer every function. Call-site types propagate to a fixed point; one final pass reports."""
    sink = sink or DiagnosticSink(source, filename)
    sink.register_sources(getattr(tree, "_pa_sources", None))
    mod = collect_module(tree, sink, search_dirs, paw_paths=paw_paths)
    for fi in mod.funcs.values():
        if fi.node.returns is not None:
            fi.ret = parse_annotation(fi.node.returns, mod.structs)
    def run_pass(cur: DiagnosticSink) -> None:
        for fi in mod.funcs.values():
            fi.params = initial_params(mod, fi)
            fi.locals, fi.raii_free_lines, fi.copy_lines = {}, [], {}
            declared = parse_annotation(fi.node.returns, mod.structs) if fi.node.returns is not None else None
            FuncInferer(mod, fi.node, fi, cur).run()
            if declared is not None:
                check_declared_return(fi, declared, cur)
                fi.ret = declared

    for _ in range(16):
        prev = ({k: dict(v) for k, v in mod.callsites.items()}, {k: f.ret for k, f in mod.funcs.items()})
        run_pass(DiagnosticSink(source, filename))
        nxt = ({k: dict(v) for k, v in mod.callsites.items()}, {k: f.ret for k, f in mod.funcs.items()})
        if nxt == prev:
            break
    run_pass(sink)
    check_undefined_names(mod, tree, sink)
    check_aliases(mod, sink)
    check_span_invalidation(mod, sink)
    check_temp_strings(mod, sink)
    for fi in mod.funcs.values():
        build_hints(fi)
    return mod


def check_undefined_names(mod: ModuleInfo, tree: ast.Module, sink: DiagnosticSink) -> None:
    """PA_E001: catch undefined identifiers / missing constant imports at `pac check` time."""
    imported_names: set[str] = set()
    for st in tree.body:
        if isinstance(st, ast.Import):
            for a in st.names:
                imported_names.add(a.asname or a.name.split(".")[0])
        elif isinstance(st, ast.ImportFrom):
            for a in st.names:
                if a.name == "*":
                    return
                imported_names.add(a.asname or a.name)

    known_globals: set[str] = (
        set(mod.consts)
        | set(mod.fconsts)
        | set(mod.funcs)
        | set(mod.structs)
        | set(mod.paw)
        | set(SCALARS)
        | set(INTRINSICS)
        | set(STDLIB_PRIMITIVES)
        | set(FORBIDDEN_CALLS)
        | set(BUILTINS_OK)
        | imported_names
        | {
            "range", "parallel", "enumerate", "py_call", "dict", "set", "tuple", "Map",
            "True", "False", "None", "void", "String", "Bytes", "str_view",
            "bytes_view", "Vec", "span", "list", "ptr",
        }
    )

    skip_fields = {"annotation", "returns", "decorator_list"}

    def _walk_expr_code(root: ast.AST):
        stack = [root]
        while stack:
            cur = stack.pop()
            yield cur
            for fname, val in ast.iter_fields(cur):
                if fname in skip_fields:
                    continue
                for ch in (val if isinstance(val, list) else [val]):
                    if isinstance(ch, ast.AST):
                        stack.append(ch)

    for fi in mod.funcs.values():
        known_locals: set[str] = set(fi.locals)
        a = fi.node.args
        for p in a.posonlyargs + a.args + a.kwonlyargs:
            known_locals.add(p.arg)
        skip_ids: set[int] = set()
        for n in _walk_expr_code(fi.node):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                known_locals.add(n.id)
            elif n is not fi.node and isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                known_locals.add(n.name)
            elif isinstance(n, ast.Call):
                if isinstance(n.func, ast.Name):
                    skip_ids.add(id(n.func))
                    if n.func.id == "alloc" and n.args and isinstance(n.args[0], ast.Name):
                        skip_ids.add(id(n.args[0]))
        reported: set[tuple[str, int]] = set()
        candidates = sorted(known_locals | set(mod.consts) | set(mod.fconsts))
        for n in _walk_expr_code(fi.node):
            if not (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)):
                continue
            if id(n) in skip_ids or n.id in known_locals or n.id in known_globals:
                continue
            key = (n.id, getattr(n, "lineno", 0))
            if key in reported:
                continue
            reported.add(key)
            close = difflib.get_close_matches(n.id, candidates, n=1, cutoff=0.72)
            if close:
                cand = close[0]
                sink.report(
                    "PA_E001", n,
                    f"undefined name '{n.id}' — did you mean '{cand}'?",
                    inferred_context={"name": n.id, "function": fi.name, "suggestion": cand},
                    strategy=f"Replace `{n.id}` with `{cand}` or import `{n.id}`.",
                    patches=[{"line": getattr(n, "lineno", 1), "original": n.id, "replacement": cand}],
                )
            else:
                sink.report(
                    "PA_E001", n,
                    f"undefined name '{n.id}' (not defined in function '{fi.name}', module constants, or imports)",
                    inferred_context={"name": n.id, "function": fi.name},
                    strategy=f"Define `{n.id}` before reading it or import it from its `.pa` module.",
                )


def annotation_str(t: Type) -> str:
    """Pa annotation spelling of a type (for repair patches)."""
    t = resolve(t)
    if isinstance(t, FixedList):
        return f"list[{annotation_str(t.elem)}, {t.n}]"
    if isinstance(t, StrOwned):
        return "String"
    if isinstance(t, BytesOwned):
        return "Bytes"
    if isinstance(t, HandleT):
        return t.fmt()
    if isinstance(t, (Vec, StackVec)):
        return f"Vec[{annotation_str(t.elem)}]"
    return display(t)


def compatible_return(declared: Type, inferred: Type) -> bool:
    declared, inferred = resolve(declared), resolve(inferred)
    if declared == inferred or inferred == UNKNOWN:
        return True
    if isinstance(inferred, Span) and inferred.elem == UNKNOWN and (isinstance(declared, Span) or declared in (STR_VIEW, BYTES_VIEW)):
        return True
    if is_numeric(declared) and is_numeric(inferred):
        return True                                   # numeric results are coerced to the declared type
    if isinstance(declared, BytesOwned) and isinstance(inferred, (Vec, StackVec)) and inferred.elem == U8:
        return True
    if isinstance(inferred, BytesOwned) and isinstance(declared, (Vec, StackVec)) and declared.elem == U8:
        return True
    if isinstance(declared, (Vec, StackVec)) and isinstance(inferred, (Vec, StackVec)):
        return declared.elem == inferred.elem
    return False


def check_declared_return(fi: FuncInfo, declared: Type, sink: DiagnosticSink) -> None:
    node = fi.node
    if declared == UNKNOWN:
        sink.report("PA_E085", node.returns, f"unknown return type annotation '{ast.unparse(node.returns)}' on '{fi.name}'",
                    inferred_context={"function": fi.name, "inferred": annotation_str(fi.ret)},
                    patches=[{"line": node.lineno, "replacement": f"def {fi.name}(...) -> {annotation_str(fi.ret)}:"}])
        return
    if compatible_return(declared, fi.ret):
        return
    sink.report("PA_E085", node.returns, f"'{fi.name}' is annotated -> {annotation_str(declared)} but its body returns {annotation_str(fi.ret)}",
                inferred_context={"function": fi.name, "declared": annotation_str(declared), "inferred": annotation_str(fi.ret)},
                causal_chain=[f"annotation fixes the output to {annotation_str(declared)}",
                              f"return statements infer to {annotation_str(fi.ret)}"],
                patches=[{"line": node.lineno, "action": "replace_annotation",
                          "replacement": f"-> {annotation_str(fi.ret)}"}])


def _alias_root(e, span_locals: Optional[dict] = None) -> Optional[str]:
    if isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and e.func.id == "span" and e.args:
        return _alias_root(e.args[0], span_locals)
    while isinstance(e, (ast.Attribute, ast.Subscript)):
        e = e.value
    if isinstance(e, ast.Name):
        return span_locals.get(e.id, e.id) if span_locals else e.id
    return None


def check_aliases(mod: ModuleInfo, sink: DiagnosticSink) -> None:
    """PA_E089: same variable passed twice while one occurrence is mut().

    Scalar subscript/attribute reads (e.g. `halfedges[ar]`) are loaded by value before the call
    and do not borrow a pointer, so they are allowed alongside `mut(halfedges)`.
    Also resolves local span variables back to their underlying root container.
    """
    for fi in mod.funcs.values():
        sl = fi.span_locals
        for n in ast.walk(fi.node):
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in mod.funcs):
                continue
            name = n.func.id
            args = list(n.args) + [k.value for k in n.keywords]
            muts, borrows = [], []
            for a in args:
                if isinstance(a, ast.Call) and isinstance(a.func, ast.Name) and a.func.id == "mut" \
                        and a.args and isinstance(a.args[0], ast.Name):
                    root = sl.get(a.args[0].id, a.args[0].id)
                    muts.append(root)
                    borrows.append(root)
                else:
                    r = _alias_root(a, sl)
                    if r is not None:
                        t = resolve(mod.expr_types.get(id(a), UNKNOWN))
                        if is_aggregate(t) or isinstance(t, (Span, HandleT)) or t in (STR_VIEW, BYTES_VIEW, UNKNOWN):
                            borrows.append(r)
            for m in dict.fromkeys(muts):
                if borrows.count(m) > 1:
                    sink.report("PA_E089", n, f"'{m}' is passed to '{name}' more than once and one of them is mut()",
                                inferred_context={"variable": m, "callee": name},
                                causal_chain=[f"{name}() receives '{m}' through two parameters",
                                              "one of them may append/realloc",
                                              "the other view would dangle (use-after-free)"],
                                patches=[{"line": n.lineno,
                                          "replacement": f"copy_of_{m} = {m}\n{name}(... mut({m}) ..., copy_of_{m})"}])


def check_span_invalidation(mod: ModuleInfo, sink: DiagnosticSink) -> None:
    """PA_E041: catch reading a span/str_view after its reallocatable Vec/String/Map/Arena owner was mutated.

    Tracks borrows at `(root_var, field1, ...)` place granularity so mutating a
    disjoint struct field (`b.code`) does not falsely invalidate a view over
    another field (`b.rodata`), while mutating `b.rodata` or whole `mut(b)` does.
    """
    def _place_type(fi: FuncInfo, place: tuple[str, ...]) -> Type:
        loc = fi.locals.get(place[0])
        if loc is None:
            return UNKNOWN
        rt = resolve(loc.type)
        for fname in place[1:]:
            if isinstance(rt, StructT):
                ft = rt.field_type(fname)
                rt = resolve(ft) if ft is not None else UNKNOWN
            else:
                return UNKNOWN
        return rt

    def _is_reallocatable(fi: FuncInfo, place: tuple[str, ...]) -> bool:
        rt = _place_type(fi, place)
        return isinstance(rt, (Vec, StackVec)) or (isinstance(rt, HandleT) and rt.reallocatable) or has_owned_field(rt)

    def _place_overlaps(p1: tuple[str, ...], p2: tuple[str, ...]) -> bool:
        n = min(len(p1), len(p2))
        return n > 0 and p1[:n] == p2[:n]

    def _place_label(place: tuple[str, ...]) -> str:
        return ".".join(place)

    def _unwrap_mut(expr):
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "mut" and expr.args:
            return expr.args[0]
        return expr

    def _place_path(expr) -> Optional[tuple[str, ...]]:
        cur = _unwrap_mut(expr)
        attrs: list[str] = []
        while isinstance(cur, (ast.Attribute, ast.Subscript)):
            if isinstance(cur, ast.Attribute):
                attrs.append(cur.attr)
                cur = cur.value
            else:
                # Subscripting indexes into a container; collapse inner fields to the container place.
                attrs.clear()
                cur = cur.value
        if isinstance(cur, ast.Name):
            return (cur.id, *reversed(attrs))
        return None

    def _resolve_place(place: Optional[tuple[str, ...]], active: dict) -> Optional[tuple[str, ...]]:
        if place is None:
            return None
        if place[0] in active:
            return active[place[0]][0] + place[1:]
        return place

    def _span_source(expr, active: dict, fi: FuncInfo) -> Optional[tuple[str, ...]]:
        expr = _unwrap_mut(expr)
        if isinstance(expr, ast.Attribute):
            return _resolve_place(_place_path(expr), active)
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name):
            fname = expr.func.id
            if fname == "span" and expr.args:
                base = _span_source(expr.args[0], active, fi)
                if base is not None:
                    return base
                return _resolve_place(_place_path(expr.args[0]), active)
            elif fname in STDLIB_PRIMITIVES and STDLIB_PRIMITIVES[fname].borrows_arg is not None:
                bi = STDLIB_PRIMITIVES[fname].borrows_arg
                if bi < len(expr.args):
                    a = _unwrap_mut(expr.args[bi])
                    if isinstance(a, ast.Name):
                        return _resolve_place((a.id,), active)
                    return _span_source(a, active, fi)
            elif fname in mod.funcs and mod.funcs[fname].borrows_param is not None:
                bi = mod.funcs[fname].borrows_param
                if bi < len(expr.args):
                    a = _unwrap_mut(expr.args[bi])
                    if isinstance(a, ast.Name):
                        return _resolve_place((a.id,), active)
                    return _span_source(a, active, fi)
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) \
                and expr.func.attr in ("get", "key_at", "val_at", "view", "strip", "lstrip", "rstrip"):
            bt = resolve(mod.expr_types.get(id(expr.func.value), UNKNOWN))
            if isinstance(bt, MapT) or bt == STR_BUF_T or is_str(bt):
                rt = resolve(mod.expr_types.get(id(expr), UNKNOWN))
                if rt in (STR_VIEW, BYTES_VIEW):
                    return _resolve_place(_place_path(expr.func.value), active)
        if isinstance(expr, ast.Subscript) and isinstance(expr.slice, ast.Slice):
            return _resolve_place(_place_path(expr.value), active)
        if isinstance(expr, ast.Subscript) and not isinstance(expr.slice, ast.Tuple):
            bt = resolve(mod.expr_types.get(id(expr.value), UNKNOWN))
            if is_csr(bt) or (isinstance(bt, MapT) and isinstance(bt.val, StrOwned)):
                return _resolve_place(_place_path(expr.value), active)
        if isinstance(expr, ast.Name) and expr.id in active:
            return active[expr.id][0]
        return None

    def _call_preserves_views(call: ast.Call) -> bool:
        if isinstance(call.func, ast.Name):
            fn = call.func.id
            if fn in STDLIB_PRIMITIVES and STDLIB_PRIMITIVES[fn].preserves_views:
                return True
            if fn in mod.funcs and mod.funcs[fn].preserves_views:
                return True
        return False

    for fi in mod.funcs.values():
        if not fi.span_locals:
            continue
        reported: set = set()

        def check_reads(expr, invalid: dict) -> None:
            if expr is None or not invalid:
                return
            for x in ast.walk(expr):
                if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load) and x.id in invalid:
                    key = (x.id, x.lineno)
                    if key not in reported:
                        reported.add(key)
                        owner, mut_line = invalid[x.id]
                        olabel = _place_label(owner)
                        sink.report(
                            "PA_E041", x,
                            f"span '{x.id}' over '{olabel}' is used after '{olabel}' was mutated at line {mut_line}",
                            inferred_context={"span": x.id, "owner": olabel, "mutation_line": mut_line},
                            causal_chain=[f"'{x.id}' borrows memory from '{olabel}'",
                                          f"'{olabel}' may reallocate at line {mut_line}",
                                          f"reading '{x.id}' at line {x.lineno} risks use-after-free"],
                        )

        def invalidate_owner(owner: tuple[str, ...], line: int, active: dict, invalid: dict) -> None:
            if not _is_reallocatable(fi, owner):
                return
            for sv, (ov, _) in list(active.items()):
                if _place_overlaps(ov, owner):
                    invalid[sv] = (ov, line)

        def check_call_muts(expr, active: dict, invalid: dict) -> None:
            if expr is None:
                return
            skip_mut_ids: set[int] = set()
            for x in ast.walk(expr):
                if isinstance(x, ast.Call) and _call_preserves_views(x):
                    for a in x.args:
                        if isinstance(a, ast.Call) and isinstance(a.func, ast.Name) and a.func.id == "mut":
                            skip_mut_ids.add(id(a))
            for x in ast.walk(expr):
                if isinstance(x, ast.Call):
                    if isinstance(x.func, ast.Attribute) and x.func.attr in (
                        "append", "extend", "pop", "clear", "reserve", "set", "delete", "write",
                        "push", "push_int", "push_f64", "push_byte",
                    ):
                        p = _place_path(x.func.value)
                        if p is not None:
                            invalidate_owner(p, x.lineno, active, invalid)
                    elif isinstance(x.func, ast.Attribute):
                        rt_m = resolve(mod.expr_types.get(id(x.func.value), UNKNOWN))
                        if isinstance(rt_m, StructT):
                            mname = f"{rt_m.name}__{x.func.attr}"
                            mfi = mod.funcs.get(mname)
                            if mfi is not None and not mfi.preserves_views:
                                p = _place_path(x.func.value)
                                if p is not None:
                                    invalidate_owner(p, x.lineno, active, invalid)
                    elif isinstance(x.func, ast.Name) and x.func.id == "mut" and id(x) not in skip_mut_ids and x.args:
                        p = _place_path(x.args[0])
                        if p is not None:
                            invalidate_owner(p, x.lineno, active, invalid)

        def flow(stmts, active: dict, invalid: dict):
            active = dict(active)
            invalid = dict(invalid)
            for s in stmts:
                if isinstance(s, ast.Assign):
                    check_reads(s.value, invalid)
                    check_call_muts(s.value, active, invalid)
                    for raw_t in s.targets:
                        elts = list(raw_t.elts) if isinstance(raw_t, ast.Tuple) else [raw_t]
                        vals = (
                            list(s.value.elts)
                            if (isinstance(raw_t, ast.Tuple) and isinstance(s.value, ast.Tuple) and len(raw_t.elts) == len(s.value.elts))
                            else [s.value] * len(elts)
                        )
                        for t, rv in zip(elts, vals):
                            if isinstance(t, ast.Name):
                                src = _span_source(rv, active, fi)
                                if src is None and isinstance(rv, ast.Name):
                                    t_ty = resolve(_place_type(fi, (t.id,)))
                                    rv_ty = resolve(_place_type(fi, (rv.id,)))
                                    if (t_ty == STR_VIEW and isinstance(rv_ty, StrOwned)) or (
                                        t_ty == BYTES_VIEW and isinstance(rv_ty, BytesOwned)
                                    ):
                                        src = _resolve_place((rv.id,), active)
                                if src is not None and _is_reallocatable(fi, src):
                                    active[t.id] = (src, s.lineno)
                                    invalid.pop(t.id, None)
                                else:
                                    active.pop(t.id, None)
                                    invalid.pop(t.id, None)
                                    invalidate_owner((t.id,), s.lineno, active, invalid)
                            else:
                                check_reads(t, invalid)
                                if isinstance(t, ast.Attribute):
                                    tp = _place_path(t)
                                    if tp is not None:
                                        invalidate_owner(tp, s.lineno, active, invalid)
                                elif isinstance(t, ast.Subscript):
                                    vp = _place_path(t.value)
                                    if vp is not None and isinstance(resolve(_place_type(fi, vp)), MapT):
                                        invalidate_owner(vp, s.lineno, active, invalid)
                elif isinstance(s, ast.AugAssign):
                    check_reads(s.value, invalid)
                    check_call_muts(s.value, active, invalid)
                    if isinstance(s.target, ast.Name):
                        invalidate_owner((s.target.id,), s.lineno, active, invalid)
                    else:
                        check_reads(s.target, invalid)
                        if isinstance(s.target, ast.Attribute):
                            tp = _place_path(s.target)
                            if tp is not None:
                                invalidate_owner(tp, s.lineno, active, invalid)
                elif isinstance(s, ast.Expr):
                    check_reads(s.value, invalid)
                    check_call_muts(s.value, active, invalid)
                elif isinstance(s, ast.Return):
                    check_reads(s.value, invalid)
                    check_call_muts(s.value, active, invalid)
                    return active, invalid
                elif isinstance(s, ast.If):
                    check_reads(s.test, invalid)
                    check_call_muts(s.test, active, invalid)
                    a1, i1 = flow(s.body, active, invalid)
                    a2, i2 = flow(s.orelse, active, invalid)
                    active = {**a1, **a2}
                    invalid = {**i1, **i2}
                elif isinstance(s, (ast.For, ast.While)):
                    hdr = s.iter if isinstance(s, ast.For) else s.test
                    check_reads(hdr, invalid)
                    check_call_muts(hdr, active, invalid)
                    a1, i1 = flow(s.body, active, invalid)
                    # Second pass catches spans defined before the loop and invalidated on the previous iteration
                    a2, i2 = flow(s.body, {**active, **a1}, {**invalid, **i1})
                    active = {**active, **a2}
                    invalid = {**invalid, **i2}
            return active, invalid

        flow(fi.node.body, {}, {})


def check_temp_strings(mod: ModuleInfo, sink: DiagnosticSink) -> None:
    """PA_E072: a fresh owned String / Bytes / HandleT / owned @struct must be assigned, returned, or constructed into a bound owned @struct."""
    def _is_bound_owned_node(node, parents) -> bool:
        par = parents.get(id(node))
        if isinstance(par, ast.Return):
            return True
        if isinstance(par, ast.Assign) and par.value is node and all(isinstance(t, (ast.Name, ast.Attribute)) for t in par.targets):
            return True
        if isinstance(par, ast.Tuple):
            gpar = parents.get(id(par))
            if (
                isinstance(gpar, ast.Assign)
                and gpar.value is par
                and len(gpar.targets) == 1
                and isinstance(gpar.targets[0], ast.Tuple)
                and len(gpar.targets[0].elts) == len(par.elts)
                and all(isinstance(t, (ast.Name, ast.Attribute)) for t in gpar.targets[0].elts)
            ):
                return True
        kw_name = None
        if isinstance(par, ast.keyword) and par.value is node:
            kw_name = par.arg
            par = parents.get(id(par))
        if isinstance(par, ast.Call) and isinstance(par.func, ast.Name) and par.func.id in mod.structs:
            st = mod.structs[par.func.id]
            ft = None
            if kw_name is not None:
                ft = st.field_type(kw_name)
            else:
                for idx, a in enumerate(par.args):
                    if a is node and idx < len(st.fields):
                        ft = st.fields[idx][1]
                        break
            rft = resolve(ft) if ft is not None else UNKNOWN
            if isinstance(rft, (Vec, HandleT)) or has_owned_field(rft):
                return _is_bound_owned_node(par, parents)
        return False

    for fi in mod.funcs.values():
        parents = {}
        for n in ast.walk(fi.node):
            for ch in ast.iter_child_nodes(n):
                parents[id(ch)] = n
        for n in ast.walk(fi.node):
            if not isinstance(n, (ast.BinOp, ast.Call)) or (isinstance(n, ast.BinOp) and not isinstance(n.op, ast.Add)):
                continue
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "mut":
                continue
            nt = resolve(mod.expr_types.get(id(n), UNKNOWN))
            if not (isinstance(nt, (StrOwned, BytesOwned, HandleT)) or has_owned_field(nt)):
                continue
            par = parents.get(id(n))
            fused = isinstance(par, ast.BinOp) and isinstance(par.op, ast.Add) and isinstance(n, ast.BinOp) \
                and isinstance(resolve(mod.expr_types.get(id(par), UNKNOWN)), StrOwned)
            ok = fused or _is_bound_owned_node(n, parents)
            if ok:
                continue
            tlabel = nt.fmt()
            what = "string concatenation" if isinstance(n, ast.BinOp) else f"call '{ast.unparse(n.func)}' returning {tlabel}"
            sink.report("PA_E072", n, f"temporary {tlabel} from {what} is never freed here",
                        inferred_context={"expression": ast.unparse(n), "type": tlabel},
                        causal_chain=[f"the expression allocates an owned heap {tlabel}",
                                      "it is used as an operand/argument, not bound to a local",
                                      "RAII only frees locals, so the resource would leak"],
                        patches=[{"line": n.lineno, "action": "bind_to_local",
                                  "replacement": f"tmp = {ast.unparse(n)}\n# then use `tmp` here"}])


def build_hints(fi: FuncInfo) -> None:
    fi.hints, fi.hints_simple = [], []
    for loc in fi.locals.values():
        if loc.storage == "param":
            continue
        t = loc.type
        if isinstance(t, FixedList):
            text = f": {display(t)} ({t.size}B flat)"
        elif isinstance(t, StackVec):
            text = f": {display(t)} (Zero-Heap)"
        elif isinstance(t, (Vec, HandleT)) or has_owned_field(t):
            text = f": {display(t)} ({'RAII' if not loc.escapes else 'ownership -> caller'})"
        else:
            text = f": {display(t)}"
        fi.hints.append((loc.line, loc.name, text))
        fi.hints_simple.append((loc.line, loc.name, f": {simple_display(t)}"))
    for line, nbytes in fi.copy_lines.items():
        if nbytes:
            fi.hints.append((line, "", f"[memcpy {nbytes}B]"))
