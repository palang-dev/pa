"""Host-boundary isolation, batching, borrow, and readability iron laws."""
from __future__ import annotations

import ast
import os
from typing import Iterator, Optional

from .diagnostics import Diagnostic, DiagnosticSink
from .infer import _decorators, analyze
from .modules import STDLIB_DIR, is_pa_import_node, link_modules
from .paw import find_paw, parse_paw
from .stdlib_spec import STDLIB_PRIMITIVES
from .types import ALLOWED_IMPORT_ROOTS, FORBIDDEN_CALLS, INTRINSICS, LIST_MUTATORS

WARN_FUNC_LINES = 50
MAX_FUNC_LINES = 90
WARN_COMPLEXITY = 10
MAX_COMPLEXITY = 18
WARN_NESTING = 3
MAX_NESTING = 5
WARN_POS_ARGS = 3
MAX_POS_ARGS = 5
READABILITY_WARNINGS = {"PA_W051", "PA_W060", "PA_W061", "PA_W062"}
BAD_ANN_NAMES = {"Any", "Union", "Optional"}
LOOPS = (ast.For, ast.While)
SKIP_FIELDS = {"annotation", "returns", "decorator_list"}

# Native Pa scanner bitmask constants (matching pa_lang/_native_scanner.pa)
_FLAG_NESTED_DEF_CLASS = 1
_FLAG_NEG_INDEX = 2
_FLAG_BODY_ANN = 4
_FLAG_PARALLEL_LOOP = 8
_FLAG_FOR_ITER_NAME = 16
_FLAG_HAS_LOOP = 32
_FLAG_EXACT_SIZE_OK = 64
_ALL_GUARD_FLAGS = 0x3F
_NATIVE_REC_STRIDE = 8

try:
    from . import _native_scanner as _native_scanner_mod
except Exception:
    _native_scanner_mod = None


def _native_scan_functions(source: str) -> dict[int, tuple[int, int, int, int, int]]:
    """Run native Pa `_native_scanner.scan_module` once and index records by fn_line."""
    if _native_scanner_mod is None or not source or os.environ.get("PA_NATIVE_SCANNER") == "0":
        return {}
    try:
        buf = _native_scanner_mod.scan_module(source)
        mv = memoryview(buf)
        n = len(mv)
        out: dict[int, tuple[int, int, int, int, int]] = {}
        for idx in range(0, n - _NATIVE_REC_STRIDE + 1, _NATIVE_REC_STRIDE):
            out[int(mv[idx])] = (
                int(mv[idx + 3]),
                int(mv[idx + 4]),
                int(mv[idx + 5]),
                int(mv[idx + 6]),
                int(mv[idx + 7]),
            )
        return out
    except Exception:
        return {}


def walk_code(node) -> Iterator[ast.AST]:
    """ast.walk that skips annotation/decorator subtrees."""
    stack = [node]
    while stack:
        n = stack.pop()
        yield n
        for name, value in ast.iter_fields(n):
            if name in SKIP_FIELDS:
                continue
            for c in (value if isinstance(value, list) else [value]):
                if isinstance(c, ast.AST):
                    stack.append(c)


def _is_guard_stmt(stmt: ast.AST, allow_loop_ctrl: bool = False) -> bool:
    """True for flat guard clauses (`if <cond>: return ...`, or in loops `continue`/`break`)."""
    ok_types = (ast.Return, ast.Continue, ast.Break) if allow_loop_ctrl else (ast.Return,)
    return (
        isinstance(stmt, ast.If)
        and not stmt.orelse
        and len(stmt.body) == 1
        and isinstance(stmt.body[0], ok_types)
    )


def _is_flat_if_body(stmts: list[ast.stmt]) -> bool:
    """True when a branch body contains no nested control-flow statements."""
    return not any(isinstance(s, (ast.If, ast.For, ast.While)) for s in stmts)


def complexity(fn: ast.FunctionDef) -> int:
    """Compute cyclomatic complexity, exempting flat `if/elif/else` dispatch branches.

    Flat `if`/`elif` branches (not nested inside another `if`/`else` and containing
    no nested `if`/`for`/`while`) do not increase structural complexity and add +0.
    Nested branches, loops, ternaries, comprehensions, and non-guard boolean ops still count.
    """
    c = 1
    guard_boolops: set[int] = set()
    for stmt in fn.body:
        if _is_guard_stmt(stmt, allow_loop_ctrl=False):
            for sub in ast.walk(stmt.test):
                if isinstance(sub, ast.BoolOp):
                    guard_boolops.add(id(sub))
    for n in walk_code(fn):
        if isinstance(n, (ast.For, ast.While)):
            for stmt in n.body:
                if _is_guard_stmt(stmt, allow_loop_ctrl=True):
                    for sub in ast.walk(stmt.test):
                        if isinstance(sub, ast.BoolOp):
                            guard_boolops.add(id(sub))

    def _walk_stmts(stmts: list[ast.stmt], if_depth: int) -> None:
        nonlocal c
        for s in stmts:
            if isinstance(s, ast.If):
                if if_depth > 0 or not _is_flat_if_body(s.body):
                    c += 1
                _walk_stmts(s.body, if_depth + 1)
                if s.orelse:
                    if len(s.orelse) == 1 and isinstance(s.orelse[0], ast.If):
                        _walk_stmts(s.orelse, if_depth)
                    else:
                        _walk_stmts(s.orelse, if_depth + 1)
            elif isinstance(s, (ast.For, ast.While)):
                c += 1
                _walk_stmts(s.body, if_depth)
                if s.orelse:
                    _walk_stmts(s.orelse, if_depth)

    _walk_stmts(fn.body, 0)
    for n in walk_code(fn):
        if isinstance(n, (ast.IfExp, ast.comprehension)):
            c += 1
        elif isinstance(n, ast.BoolOp) and id(n) not in guard_boolops:
            c += len(n.values) - 1
    return c


def func_logical_lines(fn: ast.FunctionDef, source_lines: list[str]) -> int:
    """Count logical statements inside a function (1 for def + each AST stmt; wrapped calls count as 1)."""
    return 1 + sum(1 for n in walk_code(fn) if isinstance(n, ast.stmt) and n is not fn)


def max_nesting(stmts, depth: int = 0) -> tuple:
    """Return (deepest level, node at that level). Flat elif chains keep the same depth."""
    best = (depth, None)
    for s in stmts:
        if isinstance(s, (ast.If, ast.For, ast.While)):
            cand = max_nesting(s.body, depth + 1)
            if cand[0] > best[0]:
                best = (cand[0], s if cand[1] is None else cand[1])
            orelse = getattr(s, "orelse", [])
            if orelse:
                if isinstance(s, ast.If) and len(orelse) == 1 and isinstance(orelse[0], ast.If):
                    cand = max_nesting(orelse, depth)
                else:
                    cand = max_nesting(orelse, depth + 1)
                if cand[0] > best[0]:
                    best = (cand[0], s if cand[1] is None else cand[1])
            if depth + 1 > best[0]:
                best = (depth + 1, s)
    return best


def _is_parallel_assign(n: ast.AST) -> bool:
    """True for balanced parallel assignment `a, b = x, y` (scalars/subscripts/attrs, no starred)."""
    if not (isinstance(n, ast.Assign) and len(n.targets) == 1):
        return False
    lhs, rhs = n.targets[0], n.value
    if not (isinstance(lhs, ast.Tuple) and isinstance(rhs, ast.Tuple)):
        return False
    if len(lhs.elts) != len(rhs.elts) or len(lhs.elts) < 2:
        return False
    if not all(isinstance(t, (ast.Name, ast.Subscript, ast.Attribute)) for t in lhs.elts):
        return False
    return not any(isinstance(v, ast.Starred) for v in rhs.elts)


def _is_enumerate_for(n: ast.AST) -> bool:
    """Return True for `for i, x in enumerate(xs)` or `enumerate(xs, start)`."""
    return (
        isinstance(n, ast.For)
        and isinstance(n.target, ast.Tuple)
        and len(n.target.elts) == 2
        and all(isinstance(e, ast.Name) for e in n.target.elts)
        and isinstance(n.iter, ast.Call)
        and isinstance(n.iter.func, ast.Name)
        and n.iter.func.id == "enumerate"
        and len(n.iter.args) in (1, 2)
        and not n.iter.keywords
    )


# ---------------------------------------------------------------------------
class Validator:
    def __init__(self, tree: ast.Module, sink: DiagnosticSink, search_dirs=None, allow_unsafe: bool = False,
                 extra_paw_aliases=None):
        self.tree, self.sink = tree, sink
        self.search_dirs = search_dirs or []
        self.allow_unsafe = allow_unsafe
        self.paw_aliases = self.collect_paw_aliases()
        if extra_paw_aliases:
            self.paw_aliases |= set(extra_paw_aliases)
        self.funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        self.struct_methods: dict[str, list[str]] = {}
        for n in tree.body:
            if isinstance(n, ast.ClassDef) and "struct" in _decorators(n):
                for st in n.body:
                    if isinstance(st, ast.FunctionDef):
                        mkey = f"{n.name}__{st.name}"
                        self.funcs[mkey] = st
                        self.struct_methods.setdefault(st.name, []).append(mkey)
        for n in ast.walk(tree):
            if isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Tuple):
                n.slice._in_subscript = True
            elif _is_parallel_assign(n):
                n.targets[0]._in_parallel_assign = True
                n.value._in_parallel_assign = True
            elif _is_enumerate_for(n):
                n.target._in_enumerate = True
        self.mutated = self.compute_mutated()
        self.boundary_funcs = self.compute_pycalling()
        self._native_fn_info: dict[int, tuple[int, int, int, int, int]] = {}

    def run(self) -> None:
        self._native_fn_info = _native_scan_functions(self.sink.source)
        self.check_imports()
        self.check_module_consts()
        for n in walk_code(self.tree):
            self.check_syntax_node(n)
        for fn in self.funcs.values():
            self.check_function(fn)
        for n in self.tree.body:
            if isinstance(n, ast.ClassDef):
                self.check_class(n)

    # ---- module-level constants ---------------------------------------
    _CONST_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
                     ast.LShift, ast.RShift, ast.BitAnd, ast.BitOr, ast.BitXor)

    def _mod_const_kind(self, n, kinds: dict, imported: set, star: bool) -> str:
        """'num' / 'str' / 'any' (imported; resolved after module merge) or '' if not a compile-time constant.

        Mirrors pac_mini `pa_validate._mod_const_kind` exactly (native/Python parity)."""
        if isinstance(n, ast.Constant):
            v = n.value
            return "num" if isinstance(v, (bool, int, float)) else ("str" if isinstance(v, (str, bytes)) else "")
        if isinstance(n, ast.Name):
            if n.id in kinds:
                return kinds[n.id]
            return "any" if (star or n.id in imported) else ""
        num = lambda k: k in ("num", "any")
        if isinstance(n, ast.UnaryOp):
            ok = isinstance(n.op, (ast.USub, ast.UAdd, ast.Invert)) and num(self._mod_const_kind(n.operand, kinds, imported, star))
            return "num" if ok else ""
        if isinstance(n, ast.BinOp):
            ok = (isinstance(n.op, self._CONST_BINOPS) and num(self._mod_const_kind(n.left, kinds, imported, star))
                  and num(self._mod_const_kind(n.right, kinds, imported, star)))
            return "num" if ok else ""
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "float"
                and len(n.args) == 1 and not n.keywords):
            return "num" if num(self._mod_const_kind(n.args[0], kinds, imported, star)) else ""
        return ""

    def check_module_consts(self) -> None:
        """PA_E003: module-level `NAME = expr` must be a compile-time int/float/bool/str/bytes constant."""
        imported: set = set()
        star = False
        for n in self.tree.body:
            if isinstance(n, ast.ImportFrom):
                for a in n.names:
                    if a.name == "*":
                        star = True
                    imported.add(a.asname or a.name)
        kinds: dict = {}
        for n in self.tree.body:
            if isinstance(n, ast.AugAssign):
                self.sink.report("PA_E003", n.target, "module-level augmented assignment is outside the clean Pa subset",
                                 inferred_context={"construct": "module-level augmented assignment"},
                                 causal_chain=["module-level names are compile-time constants, not mutable globals"])
            elif isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                k = self._mod_const_kind(n.value, kinds, imported, star)
                if not k:
                    name = n.targets[0].id
                    self.sink.report("PA_E003", n.targets[0],
                                     f"module-level '{name}' is not a compile-time constant (int/float/bool/str/bytes literal or constant arithmetic)",
                                     inferred_context={"construct": "module-level non-constant assignment", "name": name},
                                     causal_chain=["module-level names are folded at compile time; anything else would silently become 0",
                                                   "build the value inside a function (e.g. `def name() -> str:`) instead"])
                else:
                    kinds[n.targets[0].id] = k

    # ---- imports -----------------------------------------------------
    def collect_paw_aliases(self) -> set:
        out = set()
        for n in self.tree.body:
            if isinstance(n, ast.Import):
                out |= {a.asname or a.name for a in n.names if find_paw(a.name, self.search_dirs)}
        return out

    def check_imports(self) -> None:
        for n in ast.walk(self.tree):
            if not isinstance(n, (ast.Import, ast.ImportFrom)):
                continue
            if is_pa_import_node(n, self.search_dirs):
                continue
            mods = []
            if isinstance(n, ast.Import):
                mods = [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom):
                mods = [n.module or ""] if n.level == 0 else ["."]
            for m in mods:
                root = m.split(".")[0]
                if root in ALLOWED_IMPORT_ROOTS:
                    continue
                if isinstance(n, ast.Import) and find_paw(m, self.search_dirs):
                    continue
                if root == "math":
                    self.sink.report(
                        "PA_E001", n,
                        "'math' import is unnecessary and forbidden in .pa: sin, cos, tan, sqrt, atan, atan2, exp, log, floor, ceil, pow are built-in globals",
                        inferred_context={"module": m},
                        causal_chain=["Pa provides libm math functions as built-in globals without imports"],
                        strategy="Remove `import math` and call `sin(x)`, `cos(x)`, `sqrt(x)`, etc. directly.",
                        patches=[{"line": n.lineno, "replacement": "# remove `import math`; call sin/cos/tan/sqrt/exp/log/floor directly"}],
                    )
                    continue
                self.sink.report("PA_E001", n, f"'{m}' import is forbidden in a .pa module (only pa, pa_lang, .pa and .paw modules)",
                                 inferred_context={"module": m},
                                 causal_chain=[f"{m} is a dynamic Python library",
                                               ".pa modules must compile to pure native code",
                                               "only .paw modules may import third-party libs"],
                                 patches=[{"action": "create_file", "path": f"{root}_ops.paw",
                                           "replacement": f"import {m}\n\ndef run(batch: span[f64]) -> f64:\n    ...\n"},
                                          {"line": n.lineno, "replacement": f"import {root}_ops"}])

    # ---- node-level syntax ------------------------------------------
    def check_syntax_node(self, n) -> None:
        ban = {ast.Try: "try/except", ast.Lambda: "lambda", ast.Yield: "yield", ast.YieldFrom: "yield from",
               ast.With: "with", ast.Await: "await", ast.Global: "global", ast.Nonlocal: "nonlocal",
               ast.Delete: "del"}
        if hasattr(ast, "TryStar"):
            ban[ast.TryStar] = "try/except*"
        for t, label in ban.items():
            if isinstance(n, t):
                self.sink.report("PA_E003", n, f"'{label}' is outside the clean Pa subset",
                                 inferred_context={"construct": label},
                                 causal_chain=[f"{label} needs a runtime/GC model Pa does not have"])
        if isinstance(n, ast.Starred):
            self.sink.report("PA_E003", n, "'*args' unpacking is outside the clean Pa subset",
                             inferred_context={"construct": "starred"})
        if isinstance(n, ast.Call):
            self.check_call(n)
        if isinstance(n, (ast.Dict, ast.Set, ast.Tuple, ast.DictComp, ast.SetComp)):
            self.check_data_literal(n)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "extend":
            self.sink.report("PA_E071", n, ".extend() performs an implicit heap re-allocation",
                             causal_chain=["extend() grows a list from another list with hidden realloc (for Bytes buffers use b.write(view))"],
                             patches=[{"line": n.lineno, "replacement": "for x in src:\n    dst.append(x)  # or dst.write(src) for Bytes"}])

    def check_data_literal(self, n) -> None:
        if isinstance(n, ast.Tuple) and (
            getattr(n, "_in_subscript", False)
            or getattr(n, "_in_parallel_assign", False)
            or getattr(n, "_in_enumerate", False)
        ):
            return
        label = type(n).__name__.lower()
        self.sink.report("PA_E031", n, f"{label} is not an allowed Pa data type",
                         inferred_context={"construct": label},
                         causal_chain=[f"{label} requires heterogeneous/dynamic storage"])

    def check_call(self, n: ast.Call) -> None:
        if isinstance(n.func, ast.Name):
            name = n.func.id
            if name == "py_call":
                self.sink.report("PA_E003", n, "py_call() does not exist: cross the boundary with a .paw module",
                                 inferred_context={"construct": "py_call"},
                                 patches=[{"action": "create_file", "path": "tool.paw",
                                           "replacement": "def fn(batch: span[f64]) -> f64:\n    ..."},
                                          {"line": n.lineno, "replacement": "import tool\n... tool.fn(batch)"}])
            if name in FORBIDDEN_CALLS:
                self.sink.report("PA_E003", n, f"'{name}()' (eval/reflection) is forbidden",
                                 inferred_context={"construct": name})
            if name in ("alloc", "free") and not self.allow_unsafe:
                self.sink.report("PA_E006", n, f"raw pointer intrinsic '{name}()' is disabled by default (pass --allow-unsafe to enable)",
                                 inferred_context={"construct": name},
                                 causal_chain=[f"'{name}()' bypasses RAII and bounds checks",
                                               "use RAII Vec ([0] * n) and span(...) instead"])
            if name == "zeroize" and n.args and not self.is_mut_call(n.args[0]):
                self.sink.report("PA_E050", n, "'zeroize' mutates its buffer in place; wrap the argument in mut(...)",
                                 inferred_context={"callee": "zeroize"},
                                 patches=[{"line": n.lineno, "original": ast.unparse(n.args[0]),
                                           "replacement": f"mut({ast.unparse(n.args[0])})"}])
            if name in STDLIB_PRIMITIVES:
                for midx in STDLIB_PRIMITIVES[name].mut_args:
                    if midx < len(n.args) and not self.is_mut_call(n.args[midx]):
                        self.sink.report(
                            "PA_E050", n,
                            f"'{name}' mutates argument {midx} in place; wrap it in mut(...)",
                            inferred_context={"callee": name, "arg_index": midx},
                            patches=[{"line": n.lineno, "original": ast.unparse(n.args[midx]),
                                      "replacement": f"mut({ast.unparse(n.args[midx])})"}],
                        )
            if name in ("dict", "set", "tuple"):
                self.sink.report("PA_E031", n, f"{name}() is not an allowed Pa data type",
                                 inferred_context={"construct": name})
            if name not in INTRINSICS and name in self.funcs:
                if len(n.args) > MAX_POS_ARGS:
                    self.sink.report("PA_E051", n,
                                     f"call to '{name}' passes {len(n.args)} positional arguments (hard cap {MAX_POS_ARGS})",
                                     inferred_context={"callee": name, "positional_args": len(n.args)})
                elif len(n.args) > WARN_POS_ARGS:
                    self.sink.report("PA_W051", n,
                                     f"call to '{name}' passes {len(n.args)} positional arguments (recommended <= {WARN_POS_ARGS}; hard cap {MAX_POS_ARGS})",
                                     inferred_context={"callee": name, "positional_args": len(n.args)})
            if name in self.funcs:
                self.check_mut_args(n, name)

    def check_mut_args(self, n: ast.Call, name: str) -> None:
        params = [a.arg for a in self.funcs[name].args.args]
        bound = list(zip(params, n.args)) + [(k.arg, k.value) for k in n.keywords]
        for p, arg in bound:
            if p in self.mutated.get(name, set()) and not self.is_mut_call(arg):
                self.sink.report("PA_E050", n, f"'{name}' mutates parameter '{p}' but the call passes it read-only",
                                 inferred_context={"callee": name, "param": p},
                                 causal_chain=[f"{name}() writes to '{p}'", "default container borrow is const T&"],
                                 patches=[{"line": n.lineno, "original": ast.unparse(arg),
                                           "replacement": f"mut({ast.unparse(arg)})"}])

    @staticmethod
    def root_name(e) -> Optional[str]:
        while isinstance(e, (ast.Attribute, ast.Subscript)):
            e = e.value
        return e.id if isinstance(e, ast.Name) else None

    def check_alias(self, n: ast.Call, name: str) -> None:
        """PA_E089: the same variable passed twice while one occurrence is mut(...)."""
        args = list(n.args) + [k.value for k in n.keywords]
        muts = [self.root_name(a.args[0]) for a in args if self.is_mut_call(a) and a.args]
        muts = [m for m in muts if m]
        roots = [self.root_name(a.args[0]) if self.is_mut_call(a) and a.args else self.root_name(a)
                 for a in args]
        for m in dict.fromkeys(muts):
            if roots.count(m) > 1:
                self.sink.report("PA_E089", n, f"'{m}' is passed to '{name}' more than once and one of them is mut()",
                                 inferred_context={"variable": m, "callee": name},
                                 causal_chain=[f"{name}() receives '{m}' through two parameters", "one of them may append/realloc",
                                               "the other view would dangle (use-after-free)"],
                                 patches=[{"line": n.lineno, "replacement": f"copy_of_{m} = {m}\n{name}(... mut({m}) ..., copy_of_{m})"}])

    def check_negative_index(self, fn) -> None:
        for n in walk_code(fn):
            if not isinstance(n, ast.Subscript) or isinstance(n.slice, ast.Slice):
                continue
            idxs = n.slice.elts if isinstance(n.slice, ast.Tuple) else [n.slice]
            for ix in idxs:
                if isinstance(ix, ast.UnaryOp) and isinstance(ix.op, ast.USub) and isinstance(ix.operand, ast.Constant) \
                        and isinstance(ix.operand.value, (int, float)):
                    self.sink.report("PA_E073", n, f"negative index -{ix.operand.value} is out of range in Pa",
                                     causal_chain=["Pa does not fold negative indexes into len + i"],
                                     patches=[{"line": n.lineno, "replacement":
                                               f"{ast.unparse(n.value)}[len({ast.unparse(n.value)}) - {ix.operand.value}]"}])

    def check_mutation_while_iterating(self, fn) -> None:
        for loop in (n for n in walk_code(fn) if isinstance(n, ast.For)):
            if isinstance(loop.iter, ast.Name):
                name = loop.iter.id
            elif _is_enumerate_for(loop) and isinstance(loop.iter.args[0], ast.Name):
                name = loop.iter.args[0].id
            else:
                continue
            for st in loop.body:
                for n in walk_code(st):
                    why = None
                    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in LIST_MUTATORS \
                            and isinstance(n.func.value, ast.Name) and n.func.value.id == name:
                        why = f".{n.func.attr}() on"
                    elif isinstance(n, ast.Call) and self.is_mut_call(n) and n.args and isinstance(n.args[0], ast.Name) \
                            and n.args[0].id == name:
                        why = "mut(...) of"
                    elif isinstance(n, (ast.Assign, ast.AugAssign)) and any(
                            isinstance(t, ast.Name) and t.id == name
                            for t in (n.targets if isinstance(n, ast.Assign) else [n.target])):
                        why = "rebinding"
                    if why:
                        self.sink.report("PA_E087", n, f"{why} '{name}' inside 'for ... in {name}' (iteration can dangle)",
                                         inferred_context={"list": name, "loop_line": loop.lineno},
                                         causal_chain=[f"loop over '{name}' at line {loop.lineno} caches its data pointer",
                                                       "growing or replacing the list reallocates it"])

    # ---- definite assignment (PA_E088) -----------------------------------
    def check_definite_assignment(self, fn) -> None:
        local = set()
        for n in walk_code(fn):
            if isinstance(n, ast.Assign):
                local |= {t.id for t in n.targets if isinstance(t, ast.Name)}
            elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
                local.add(n.target.id)
            elif isinstance(n, ast.For):
                local |= self._target_names(n.target)
        params = {a.arg for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs}
        reported = set()

        def use(expr, A) -> None:
            for x in walk_code(expr):
                if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load) and x.id in local \
                        and x.id not in params and x.id not in A and (x.id, x.lineno) not in reported:
                    reported.add((x.id, x.lineno))
                    self.sink.report("PA_E088", x, f"'{x.id}' may be used before it is assigned",
                                     inferred_context={"variable": x.id},
                                     causal_chain=[f"'{x.id}' is only assigned inside a branch or loop body (or later)",
                                                   "another path reaches this use with it uninitialised"],
                                     patches=[{"line": fn.lineno + 1, "replacement": f"{x.id} = 0  # initialise before the branch/loop"}])

        def flow(stmts, A):
            A = set(A)
            for s in stmts:
                if isinstance(s, ast.Assign):
                    use(s.value, A)
                    for t in s.targets:
                        if isinstance(t, ast.Name):
                            A.add(t.id)
                        else:
                            use(t, A)
                elif isinstance(s, ast.AugAssign):
                    use(s.value, A)
                    use(s.target if not isinstance(s.target, ast.Name) else ast.Name(s.target.id, ast.Load(), lineno=s.lineno, col_offset=s.col_offset), A)
                elif isinstance(s, ast.Expr):
                    use(s.value, A)
                elif isinstance(s, ast.Return):
                    if s.value is not None:
                        use(s.value, A)
                    return A, True
                elif isinstance(s, (ast.Break, ast.Continue)):
                    return A, True
                elif isinstance(s, ast.If):
                    use(s.test, A)
                    a1, t1 = flow(s.body, A)
                    a2, t2 = flow(s.orelse, A)
                    if t1 and t2:
                        return A, True
                    A = a2 if t1 else a1 if t2 else (a1 & a2)
                elif isinstance(s, ast.While):
                    use(s.test, A)
                    flow(s.body, A)
                elif isinstance(s, ast.For):
                    use(s.iter, A)
                    flow(s.body, A | self._target_names(s.target))
            return A, False

        flow(fn.body, set(params))

    @staticmethod
    def is_mut_call(e) -> bool:
        return isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and e.func.id == "mut"

    # ---- per-function ------------------------------------------------
    def check_function(self, fn: ast.FunctionDef) -> None:
        info = self._native_fn_info.get(fn.lineno)
        flags = info[4] if info is not None else _ALL_GUARD_FLAGS
        if flags & _FLAG_NEG_INDEX:
            self.check_negative_index(fn)
        if flags & _FLAG_FOR_ITER_NAME:
            self.check_mutation_while_iterating(fn)
        self.check_definite_assignment(fn)
        if flags & _FLAG_PARALLEL_LOOP:
            self.check_parallel_loops(fn)
        self.check_signature(fn)
        if flags & _FLAG_BODY_ANN:
            self.check_body_annotations(fn)
        self.check_size(fn, info)
        if flags & _FLAG_HAS_LOOP:
            self.check_boundary_calls_in_loops(fn)
        if flags & _FLAG_NESTED_DEF_CLASS:
            self.check_closures(fn)

    @staticmethod
    def _is_parallel_call(it) -> bool:
        return isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "parallel"

    @staticmethod
    def _is_range_call(it) -> bool:
        return isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "range"

    @staticmethod
    def _target_names(t) -> set[str]:
        if isinstance(t, ast.Name):
            return {t.id}
        if isinstance(t, (ast.Tuple, ast.List)):
            out: set[str] = set()
            for elt in t.elts:
                out |= Validator._target_names(elt)
            return out
        return set()

    @staticmethod
    def _collect_assigned_names(stmts, *, skip_ids: set[int] | None = None) -> set[str]:
        out: set[str] = set()
        skip = skip_ids or set()
        for s in stmts:
            if id(s) in skip:
                continue
            if isinstance(s, ast.Assign):
                for t in s.targets:
                    out |= Validator._target_names(t)
            elif isinstance(s, ast.AnnAssign):
                out |= Validator._target_names(s.target)
            elif isinstance(s, ast.AugAssign):
                out |= Validator._target_names(s.target)
            elif isinstance(s, ast.For):
                out |= Validator._target_names(s.target)
                out |= Validator._collect_assigned_names(s.body, skip_ids=skip)
                out |= Validator._collect_assigned_names(s.orelse, skip_ids=skip)
            elif isinstance(s, ast.While):
                out |= Validator._collect_assigned_names(s.body, skip_ids=skip)
                out |= Validator._collect_assigned_names(s.orelse, skip_ids=skip)
            elif isinstance(s, ast.If):
                out |= Validator._collect_assigned_names(s.body, skip_ids=skip)
                out |= Validator._collect_assigned_names(s.orelse, skip_ids=skip)
        return out

    @staticmethod
    def _primary_root_subscript(target):
        """Given `out[i]`, `out[i].x`, or `mat[i, j]`, return (root_name, primary_index_expr) or (root_name, None)."""
        chain = []
        cur = target
        while isinstance(cur, (ast.Attribute, ast.Subscript)):
            chain.append(cur)
            cur = cur.value
        if not isinstance(cur, ast.Name):
            return None, None
        # Outermost subscript directly indexing `cur` is the last element of `chain`
        if not chain or not isinstance(chain[-1], ast.Subscript):
            return cur.id, None
        sub = chain[-1]
        if isinstance(sub.slice, ast.Tuple):
            return cur.id, (sub.slice.elts[0] if sub.slice.elts else None)
        return cur.id, sub.slice

    def check_parallel_loops(self, fn: ast.FunctionDef) -> None:
        """PA_E042: enforce zero shared mutable state across iterations in @parallel / parallel() loops."""
        fn_is_par = "parallel" in _decorators(fn)
        par_loops: list[ast.For] = []
        top_par_found = False

        for s in fn.body:
            if isinstance(s, ast.For) and (self._is_parallel_call(s.iter) or (fn_is_par and self._is_range_call(s.iter))):
                par_loops.append(s)
                top_par_found = True

        # Also find any nested `for i in parallel(...)` inside if/else/etc.
        seen_ids = {id(lp) for lp in par_loops}
        for n in walk_code(fn):
            if isinstance(n, ast.For) and self._is_parallel_call(n.iter) and id(n) not in seen_ids:
                par_loops.append(n)
                seen_ids.add(id(n))

        if fn_is_par and not top_par_found:
            self.sink.report(
                "PA_E042", fn,
                f"@parallel function '{fn.name}' must contain a top-level 'for i in range(...)' or 'for i in parallel(...)' loop",
                inferred_context={"function": fn.name},
            )
            return

        params = {a.arg for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs}
        for lp in par_loops:
            self._check_one_parallel_loop(fn, lp, params, seen_ids)

    def _check_one_parallel_loop(self, fn: ast.FunctionDef, lp: ast.For, params: set[str],
                                 par_loop_ids: set[int]) -> None:
        if not isinstance(lp.target, ast.Name):
            self.sink.report("PA_E042", lp, "parallel loop target must be a simple variable name")
            return
        iv = lp.target.id
        it = lp.iter
        if isinstance(it, ast.Call) and (len(it.args) not in (1, 2) or it.keywords):
            self.sink.report("PA_E042", lp, "parallel loop range accepts 1 or 2 positional arguments: parallel(stop) or parallel(start, stop)")
            return

        outer_names = params | self._collect_assigned_names(fn.body, skip_ids=par_loop_ids)
        written_outer: set[str] = set()

        def walk_stmts(stmts, in_inner_loop: bool) -> None:
            for s in stmts:
                if isinstance(s, ast.Return):
                    self.sink.report("PA_E042", s, "return is forbidden inside a parallel loop")
                elif isinstance(s, ast.Break) and not in_inner_loop:
                    self.sink.report("PA_E042", s, "break is forbidden on a parallel loop (use continue for per-iteration skip)")
                elif isinstance(s, ast.For):
                    if self._is_parallel_call(s.iter):
                        self.sink.report("PA_E042", s, "nested parallel() loops are forbidden (keep inner loops sequential)")
                    walk_expr(s.iter)
                    walk_stmts(s.body, True)
                    walk_stmts(s.orelse, in_inner_loop)
                elif isinstance(s, ast.While):
                    walk_expr(s.test)
                    walk_stmts(s.body, True)
                    walk_stmts(s.orelse, in_inner_loop)
                elif isinstance(s, ast.If):
                    walk_expr(s.test)
                    walk_stmts(s.body, in_inner_loop)
                    walk_stmts(s.orelse, in_inner_loop)
                elif isinstance(s, ast.Assign):
                    walk_expr(s.value)
                    for t in s.targets:
                        check_write_target(t, s)
                elif isinstance(s, ast.AnnAssign):
                    walk_expr(s.value)
                    check_write_target(s.target, s)
                elif isinstance(s, ast.AugAssign):
                    walk_expr(s.value)
                    check_write_target(s.target, s)
                elif isinstance(s, ast.Expr):
                    walk_expr(s.value)

        def check_write_target(t, node) -> None:
            if isinstance(t, (ast.Tuple, ast.List)):
                for elt in t.elts:
                    check_write_target(elt, node)
                return
            if isinstance(t, ast.Name):
                if t.id in outer_names or t.id == iv:
                    self.sink.report(
                        "PA_E042", node,
                        f"cannot mutate outer variable '{t.id}' inside a parallel loop (shared mutable state across iterations)",
                        inferred_context={"variable": t.id, "loop_var": iv},
                    )
            elif isinstance(t, (ast.Subscript, ast.Attribute)):
                root, idx = self._primary_root_subscript(t)
                if root in outer_names:
                    if not (isinstance(idx, ast.Name) and idx.id == iv):
                        self.sink.report(
                            "PA_E042", node,
                            f"write to outer container '{root}' inside a parallel loop must be indexed directly by '{iv}' (got {ast.unparse(t)})",
                            inferred_context={"container": root, "loop_var": iv},
                        )
                    else:
                        written_outer.add(root)
                # Still inspect any expressions inside index subscripts
                for sub in walk_code(t):
                    if isinstance(sub, ast.Call):
                        walk_expr(sub)

        def walk_expr(expr) -> None:
            if expr is None:
                return
            for n in walk_code(expr):
                if isinstance(n, ast.Call):
                    if isinstance(n.func, ast.Name):
                        fname = n.func.id
                        if fname == "print":
                            self.sink.report("PA_E042", n, "print() is forbidden inside a parallel loop (non-deterministic interleaved I/O)")
                        elif fname == "mut" and n.args and isinstance(n.args[0], ast.Name) and n.args[0].id in outer_names:
                            self.sink.report(
                                "PA_E042", n,
                                f"cannot pass outer variable '{n.args[0].id}' as mut() inside a parallel loop",
                                inferred_context={"variable": n.args[0].id},
                            )
                        elif fname in ("copy", "zeroize") and n.args:
                            a0 = n.args[0].args[0] if self.is_mut_call(n.args[0]) and n.args[0].args else n.args[0]
                            r = self.root_name(a0)
                            if r in outer_names:
                                self.sink.report("PA_E042", n, f"cannot {fname}() outer container '{r}' inside a parallel loop")
                        elif fname in STDLIB_PRIMITIVES and STDLIB_PRIMITIVES[fname].mut_args:
                            for midx in STDLIB_PRIMITIVES[fname].mut_args:
                                if midx < len(n.args):
                                    am = n.args[midx].args[0] if self.is_mut_call(n.args[midx]) and n.args[midx].args else n.args[midx]
                                    r = self.root_name(am)
                                    if r in outer_names:
                                        self.sink.report("PA_E042", n, f"cannot mutate outer '{r}' via '{fname}()' inside a parallel loop")
                    elif isinstance(n.func, ast.Attribute) and n.func.attr in LIST_MUTATORS:
                        r = self.root_name(n.func.value)
                        if r in outer_names:
                            self.sink.report(
                                "PA_E042", n,
                                f"cannot call '{r}.{n.func.attr}()' on outer container inside a parallel loop (race/realloc)",
                                inferred_context={"container": r, "method": n.func.attr},
                            )

        walk_stmts(lp.body, False)

        # Second pass: reject cross-iteration reads of any outer container that is written in this loop
        if written_outer:
            for n in walk_code(lp):
                if n is lp.iter:
                    continue
                if isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Load):
                    root, idx = self._primary_root_subscript(n)
                    if root in written_outer and not (isinstance(idx, ast.Name) and idx.id == iv):
                        self.sink.report(
                            "PA_E042", n,
                            f"cannot read written outer container '{root}' at index other than '{iv}' (cross-iteration data race)",
                            inferred_context={"container": root, "loop_var": iv},
                        )
                elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id != "len":
                    for a in list(n.args) + [k.value for k in n.keywords]:
                        if isinstance(a, ast.Name) and a.id in written_outer:
                            self.sink.report(
                                "PA_E042", n,
                                f"cannot pass written outer container '{a.id}' to '{n.func.id}()' inside a parallel loop",
                                inferred_context={"container": a.id, "callee": n.func.id},
                            )

    def check_signature(self, fn) -> None:
        exported = "export" in _decorators(fn)
        a = fn.args
        if a.vararg or a.kwarg:
            self.sink.report("PA_E003", fn, "*args/**kwargs are outside the clean Pa subset",
                             inferred_context={"function": fn.name})
        params = a.posonlyargs + a.args + a.kwonlyargs
        if exported:
            if any(p.annotation is None for p in params) or fn.returns is None:
                self.sink.report("PA_E081", fn, f"@export '{fn.name}' needs full parameter/return annotations",
                                 inferred_context={"function": fn.name})
            self.check_ann_nodes([p.annotation for p in params] + [fn.returns], fn)
        else:
            for p in params:
                if p.annotation is not None:
                    self.sink.report("PA_E005", p, f"parameter '{p.arg}' of non-export '{fn.name}' is annotated",
                                     inferred_context={"function": fn.name},
                                     patches=[{"line": p.lineno, "replacement": p.arg}])
            # a return annotation (the function's "Out") is allowed everywhere and checked against inference
            self.check_ann_nodes([fn.returns], fn)

    def check_ann_nodes(self, anns, fn) -> None:
        for ann in anns:
            if ann is None:
                continue
            for x in ast.walk(ann):
                bad = (isinstance(x, ast.Name) and x.id in BAD_ANN_NAMES) or \
                      (isinstance(x, ast.BinOp) and isinstance(x.op, ast.BitOr))
                if bad:
                    self.sink.report("PA_E005", x, "Any/Union/Optional is not allowed in annotations",
                                     inferred_context={"function": fn.name})

    @staticmethod
    def _is_empty_vec_ann(n: ast.AnnAssign) -> bool:
        """True for PEP 526 empty-list type hint `x: Vec[T] = []` (T3)."""
        return (
            isinstance(n.target, ast.Name)
            and isinstance(n.value, ast.List)
            and len(n.value.elts) == 0
            and isinstance(n.annotation, ast.Subscript)
            and isinstance(n.annotation.value, ast.Name)
            and n.annotation.value.id == "Vec"
        )

    def check_body_annotations(self, fn) -> None:
        for n in walk_code(fn):
            if isinstance(n, ast.AnnAssign):
                if self._is_empty_vec_ann(n):
                    self.check_ann_nodes([n.annotation], fn)
                    continue
                self.sink.report("PA_E005", n, "annotation inside a function body is redundant noise",
                                 inferred_context={"target": ast.unparse(n.target), "annotation": ast.unparse(n.annotation)},
                                 causal_chain=["types in bodies are statically inferred"],
                                 patches=[{"line": n.lineno, "replacement":
                                           f"{ast.unparse(n.target)} = {ast.unparse(n.value)}" if n.value else "# removed"}])

    def check_size(self, fn, native_info: Optional[tuple[int, int, int, int, int]] = None) -> None:
        if native_info is not None and (native_info[4] & _FLAG_EXACT_SIZE_OK):
            lines, cx, depth, _deep_line, _flags = native_info
            node = max_nesting(fn.body)[1] if depth > WARN_NESTING else None
        else:
            lines = func_logical_lines(fn, self.sink.lines)
            cx = complexity(fn)
            depth, node = max_nesting(fn.body)
        if lines > MAX_FUNC_LINES:
            self.sink.report("PA_E060", fn,
                             f"function '{fn.name}' is {lines} logical lines (hard cap {MAX_FUNC_LINES})",
                             inferred_context={"lines": lines})
        elif lines > WARN_FUNC_LINES:
            self.sink.report("PA_W060", fn,
                             f"function '{fn.name}' is {lines} logical lines (recommended <= {WARN_FUNC_LINES}; hard cap {MAX_FUNC_LINES})",
                             inferred_context={"lines": lines})
        if cx > MAX_COMPLEXITY:
            self.sink.report("PA_E061", fn,
                             f"function '{fn.name}' has cyclomatic complexity {cx} (hard cap {MAX_COMPLEXITY})",
                             inferred_context={"complexity": cx})
        elif cx > WARN_COMPLEXITY:
            self.sink.report("PA_W061", fn,
                             f"function '{fn.name}' has cyclomatic complexity {cx} (recommended <= {WARN_COMPLEXITY}; hard cap {MAX_COMPLEXITY})",
                             inferred_context={"complexity": cx})
        if depth > MAX_NESTING:
            self.sink.report("PA_E062", node or fn,
                             f"function '{fn.name}' nests {depth} levels (hard cap {MAX_NESTING})",
                             inferred_context={"depth": depth})
        elif depth > WARN_NESTING:
            self.sink.report("PA_W062", node or fn,
                             f"function '{fn.name}' nests {depth} levels (recommended <= {WARN_NESTING}; hard cap {MAX_NESTING})",
                             inferred_context={"depth": depth})

    def check_closures(self, fn) -> None:
        for n in ast.walk(fn):
            if n is not fn and isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.sink.report("PA_E003", n, f"nested function '{n.name}' (closure) is forbidden",
                                 inferred_context={"outer": fn.name})
            if isinstance(n, ast.ClassDef):
                self.sink.report("PA_E003", n, "class definition inside a function is forbidden")

    def check_class(self, c: ast.ClassDef) -> None:
        for kw in c.keywords:
            self.sink.report("PA_E003", c, f"class keyword '{kw.arg}=' (metaclass) is forbidden")
        if "struct" not in _decorators(c):
            self.sink.report("PA_E003", c, f"class '{c.name}' must be a @struct (no inheritance)")
            return
        if c.bases:
            self.sink.report("PA_E003", c, f"@struct '{c.name}' cannot inherit from base classes")
        for st in c.body:
            if isinstance(st, ast.AnnAssign) or (isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant)):
                continue
            if isinstance(st, ast.FunctionDef):
                if "export" in _decorators(st):
                    self.sink.report("PA_E003", st, f"@struct method '{c.name}.{st.name}' cannot be @export")
                if not st.args.args or st.args.args[0].arg != "self":
                    self.sink.report("PA_E003", st, f"@struct method '{c.name}.{st.name}' must take 'self' as first parameter")
                continue
            self.sink.report("PA_E003", st, "@struct bodies may contain only annotated fields and methods")
        self.check_ann_nodes([s.annotation for s in c.body if isinstance(s, ast.AnnAssign)], c)

    # ---- batching rule -----------------------------------------------
    def compute_pycalling(self) -> set:
        if not self.paw_aliases:
            return set()
        direct = {n for n, f in self.funcs.items() if any(self.is_boundary_call(x) for x in walk_code(f))}
        changed = True
        while changed:
            changed = False
            for n, f in self.funcs.items():
                if n in direct:
                    continue
                if any(isinstance(x, ast.Call) and isinstance(x.func, ast.Name) and x.func.id in direct
                       for x in walk_code(f)):
                    direct.add(n)
                    changed = True
        return direct

    def is_boundary_call(self, n) -> bool:
        """A boundary crossing: a call into an imported .paw module (`tool.fn(...)`)."""
        if not isinstance(n, ast.Call):
            return False
        f = n.func
        return isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in self.paw_aliases

    def check_boundary_calls_in_loops(self, fn) -> None:
        for loop in (n for n in walk_code(fn) if isinstance(n, LOOPS + (ast.ListComp,))):
            for n in walk_code(loop):
                if not isinstance(n, ast.Call):
                    continue
                if self.is_boundary_call(n) or (isinstance(n.func, ast.Name) and n.func.id in self.boundary_funcs):
                    via = "" if self.is_boundary_call(n) else f" (via '{n.func.id}')"
                    self.sink.report("PA_E002", n, f"boundary call (.paw) inside a loop{via} in '{fn.name}'",
                                     inferred_context={"function": fn.name, "loop_line": loop.lineno},
                                     causal_chain=[f"loop at line {loop.lineno}", f".paw call at line {n.lineno}{via}",
                                                   "each iteration crosses the Pa<->Python boundary"],
                                     patches=[{"line": loop.lineno, "replacement":
                                               "batch = [...]  # pack inputs first\nresult = tool.fn(batch)  # one .paw crossing"}])
                    break

    # ---- mutation analysis ------------------------------------------
    def compute_mutated(self) -> dict:
        direct = {n: self.direct_mutations(f) for n, f in self.funcs.items()}
        changed = True
        while changed:
            changed = False
            for n, f in self.funcs.items():
                for c in walk_code(f):
                    if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id in direct:
                        params = [a.arg for a in self.funcs[c.func.id].args.args]
                        for p, arg in list(zip(params, c.args)) + [(k.arg, k.value) for k in c.keywords]:
                            if p in direct[c.func.id] and self.is_mut_call(arg) and arg.args:
                                base = self.root_name(arg.args[0])
                                if base and base in {a.arg for a in f.args.args} and base not in direct[n]:
                                    direct[n].add(base)
                                    changed = True
                    elif isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr in self.struct_methods:
                        if any("self" in direct.get(mk, ()) for mk in self.struct_methods[c.func.attr]):
                            base = self.root_name(c.func.value)
                            if base and base in {a.arg for a in f.args.args} and base not in direct[n]:
                                direct[n].add(base)
                                changed = True
        return direct

    @staticmethod
    def direct_mutations(fn) -> set:
        params = {a.arg for a in fn.args.args}
        out = set()
        for n in walk_code(fn):
            tgt = []
            if isinstance(n, ast.Assign):
                for raw_t in n.targets:
                    if isinstance(raw_t, ast.Tuple):
                        tgt.extend(raw_t.elts)
                    else:
                        tgt.append(raw_t)
            elif isinstance(n, ast.AugAssign):
                tgt = [n.target]
            for t in tgt:
                if isinstance(t, (ast.Subscript, ast.Attribute)):
                    r = Validator.root_name(t)
                    if r in params:
                        out.add(r)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in LIST_MUTATORS:
                r = Validator.root_name(n.func.value)
                if r in params:
                    out.add(r)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("zeroize", "copy") and n.args:
                arg0 = n.args[0]
                if Validator.is_mut_call(arg0) and arg0.args:
                    arg0 = arg0.args[0]
                r = Validator.root_name(arg0)
                if r in params:
                    out.add(r)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in STDLIB_PRIMITIVES:
                for midx in STDLIB_PRIMITIVES[n.func.id].mut_args:
                    if midx < len(n.args):
                        argm = n.args[midx]
                        if Validator.is_mut_call(argm) and argm.args:
                            argm = argm.args[0]
                        r = Validator.root_name(argm)
                        if r in params:
                            out.add(r)
        return out


# ---------------------------------------------------------------------------
def default_search_dirs(filename: str) -> list:
    import os
    d = os.path.dirname(os.path.abspath(filename)) if filename and not filename.startswith("<") else os.getcwd()
    return [d]


_STDLIB_VAL_CACHE: dict[tuple, list] = {}


def _validate_dep_pa(dep_path: str, dirs: list, allow_unsafe: bool, strict: bool) -> list:
    abs_dep = os.path.abspath(dep_path)
    in_stdlib = abs_dep.startswith(STDLIB_DIR + os.sep)
    cache_key = None
    if in_stdlib:
        try:
            st = os.stat(abs_dep)
            cache_key = (abs_dep, st.st_mtime_ns, st.st_size, allow_unsafe, strict)
            cached = _STDLIB_VAL_CACHE.get(cache_key)
            if cached is not None:
                return list(cached)
        except OSError:
            pass
    with open(dep_path, encoding="utf-8") as df:
        dep_src = df.read()
    dep_sink = DiagnosticSink(dep_src, dep_path)
    try:
        dep_tree = ast.parse(dep_src, dep_path)
    except SyntaxError as e:
        dep_sink.report("PA_E000", None, f"syntax error: {e.msg}", line=e.lineno or 1)
    else:
        dep_dirs = [os.path.dirname(abs_dep)] + [d for d in dirs if d != os.path.dirname(abs_dep)]
        Validator(dep_tree, dep_sink, dep_dirs, allow_unsafe=allow_unsafe).run()
    items = list(dep_sink.items) if strict else [d for d in dep_sink.items if d.code not in READABILITY_WARNINGS]
    if cache_key is not None:
        _STDLIB_VAL_CACHE[cache_key] = items
    return list(items)


def check_source(source: str, filename: str = "<mem>", kind: Optional[str] = None, search_dirs=None,
                 mode: str = "dev", allow_unsafe: bool = False, strict: bool = False) -> list:
    """Run all front-end checks. kind: 'pa' (default) or 'paw' (inferred from *.paw).

    mode 'dev' additionally runs the deep static In -> Out lint of .paw bodies; 'prod' only checks signatures.
    """
    sink = DiagnosticSink(source, filename)
    try:
        tree = ast.parse(source, filename)
    except SyntaxError as e:
        sink.report("PA_E000", None, f"syntax error: {e.msg}", line=e.lineno or 1)
        return sink.items
    kind = kind or ("paw" if filename.endswith(".paw") else "pa")
    if kind == "paw":
        parse_paw(source, filename, sink, lint=(mode == "dev"), allow_unsafe=allow_unsafe)
    else:
        dirs = search_dirs if search_dirs is not None else default_search_dirs(filename)
        Validator(tree, sink, dirs, allow_unsafe=allow_unsafe).run()
        linked_tree, imported_pa, paw_paths = link_modules(tree, filename, dirs, sink)
        extra_diags = []
        for dep_path in imported_pa:
            extra_diags.extend(_validate_dep_pa(dep_path, dirs, allow_unsafe, strict))
        if imported_pa:
            # Cross-module checks (mut() requirements, .paw calls in loops, >2 positional args) on entry functions
            lv = Validator(linked_tree, sink, dirs, allow_unsafe=allow_unsafe, extra_paw_aliases=paw_paths.keys())
            entry_fns = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
            for fname in entry_fns:
                fn = lv.funcs.get(fname)
                if fn is None:
                    continue
                for n in walk_code(fn):
                    if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id.startswith("__pa_m"):
                        if n.func.id in lv.funcs:
                            if len(n.args) > MAX_POS_ARGS:
                                sink.report("PA_E051", n,
                                            f"call to imported function passes {len(n.args)} positional arguments (hard cap {MAX_POS_ARGS})",
                                            inferred_context={"callee": n.func.id, "positional_args": len(n.args)})
                            elif len(n.args) > WARN_POS_ARGS:
                                sink.report("PA_W051", n,
                                            f"call to imported function passes {len(n.args)} positional arguments (recommended <= {WARN_POS_ARGS}; hard cap {MAX_POS_ARGS})",
                                            inferred_context={"callee": n.func.id, "positional_args": len(n.args)})
                            lv.check_mut_args(n, n.func.id)
                lv.check_boundary_calls_in_loops(fn)
        analyze(linked_tree, sink, source, filename, dirs, paw_paths=paw_paths)
        sink.items.extend(extra_diags)
    if strict:
        for d in sink.items:
            if d.code in READABILITY_WARNINGS:
                d.severity = "error"
    sink.items.sort(key=lambda d: (d.location["file"], d.location["line"], d.code))
    return sink.items


def check_file(path: str, mode: str = "dev", include_dirs=None, allow_unsafe: bool = False, strict: bool = False) -> list:
    with open(path, encoding="utf-8") as f:
        dirs = default_search_dirs(path) + list(include_dirs or [])
        return check_source(f.read(), path, search_dirs=dirs, mode=mode, allow_unsafe=allow_unsafe, strict=strict)
