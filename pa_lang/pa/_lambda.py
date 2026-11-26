"""Controlled Python lambda extraction, validation, canonicalization, and .pa synthesis."""
from __future__ import annotations

import ast
import inspect
import linecache
import math
import textwrap
from functools import reduce as _py_reduce
from typing import Any

from pa_lang.types import (
    BOOL,
    F32,
    F64,
    I32,
    I64,
    MATH_BINARY,
    MATH_UNARY,
    SCALARS,
    U8,
    U32,
    U64,
    Scalar,
    promote,
)

_LOOP_HINT = (
    "Use `loop-template/` (custom_batch.pa) or write a standard `.pa` module with `@export` "
    "for stateful, multi-array, closure-capturing, or complex batch loops."
)

_CAST_NAMES = frozenset(
    {
        "bool",
        "int",
        "uint",
        "float",
        "int32",
        "int64",
        "uint8",
        "uint32",
        "uint64",
        "float32",
        "float64",
        "i32",
        "i64",
        "u8",
        "u32",
        "u64",
        "f32",
        "f64",
    }
)
_MATH_NAMES = frozenset((*MATH_UNARY, *MATH_BINARY))
_VALUE_BUILTINS = frozenset({"abs", "min", "max"})
_ALLOWED_CALLS = _CAST_NAMES | _MATH_NAMES | _VALUE_BUILTINS

_ALLOWED_BINOPS = (
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.Pow,
    ast.BitAnd,
    ast.BitOr,
    ast.BitXor,
    ast.LShift,
    ast.RShift,
)
_ALLOWED_UNARYOPS = (ast.UAdd, ast.USub, ast.Not, ast.Invert)
_ALLOWED_CMPOPS = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE)

_MAX_BODY_COMPLEXITY = 6


class PaLambdaError(TypeError):
    """Raised when a lambda cannot be safely lowered to the pure single-expression Pa fast lane."""


def _is_scalar_const(val: Any) -> bool:
    if type(val) not in (int, float, bool):
        return False
    if isinstance(val, float) and not math.isfinite(val):
        return False
    return True


def _locate_lambda_node(fn: Any, param_names: tuple[str, ...]) -> ast.Lambda:
    code = fn.__code__
    src_file = inspect.getsourcefile(fn)
    lineno = code.co_firstlineno
    col_offset: int | None = None
    if hasattr(code, "co_positions"):
        positions = list(code.co_positions())
        # First instruction after RESUME usually starts at the lambda body or lambda col; collect candidate cols.
        cols = {pos[2] for pos in positions if pos[0] == lineno and pos[2] is not None}
        if cols:
            col_offset = min(cols)

    if src_file:
        lines = linecache.getlines(src_file)
        if lines:
            try:
                mod = ast.parse("".join(lines), filename=src_file)
                matches = [
                    n
                    for n in ast.walk(mod)
                    if isinstance(n, ast.Lambda)
                    and n.lineno == lineno
                    and tuple(a.arg for a in n.args.args) == param_names
                    and not n.args.posonlyargs
                    and not n.args.kwonlyargs
                    and n.args.vararg is None
                    and n.args.kwarg is None
                ]
                if len(matches) == 1:
                    return matches[0]
                if len(matches) > 1 and col_offset is not None:
                    # Pick the lambda whose span contains or starts closest to the bytecode col_offset.
                    containing = [
                        n
                        for n in matches
                        if n.col_offset <= col_offset <= (n.end_col_offset or col_offset)
                    ]
                    if len(containing) == 1:
                        return containing[0]
                    matches.sort(key=lambda n: abs(n.col_offset - col_offset))
                    return matches[0]
                if matches:
                    raise PaLambdaError(
                        "Multiple lambdas with identical arguments appear on the same line; "
                        f"put the lambda on its own line or extract it. {_LOOP_HINT}"
                    )
            except SyntaxError:
                pass

    # Fallback: inspect.getsource (e.g. if linecache missed)
    try:
        src = textwrap.dedent(inspect.getsource(fn))
        tree = ast.parse(src)
    except (OSError, TypeError, SyntaxError) as exc:
        raise PaLambdaError(
            f"Cannot extract source AST for lambda ({exc}). "
            f"Define the lambda in a `.py` file (not an interactive `<string>`). {_LOOP_HINT}"
        ) from exc

    found = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Lambda) and tuple(a.arg for a in n.args.args) == param_names
    ]
    if len(found) == 1:
        return found[0]
    raise PaLambdaError(f"Could not uniquely locate lambda AST. {_LOOP_HINT}")


def _body_complexity(node: ast.AST) -> int:
    c = 1
    for n in ast.walk(node):
        if isinstance(n, ast.IfExp):
            c += 1
        elif isinstance(n, ast.BoolOp):
            c += len(n.values) - 1
    return c


class _Normalizer(ast.NodeTransformer):
    def __init__(self, rename: dict[str, str], globals_dict: dict[str, Any]):
        self.rename = rename
        self.globals = globals_dict
        self._in_call_func = False

    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        if not _is_scalar_const(node.value):
            raise PaLambdaError(
                f"Unsupported constant {node.value!r} ({type(node.value).__name__}) in pa fast lane; "
                f"only finite int/float/bool scalars are allowed. {_LOOP_HINT}"
            )
        return node

    def visit_Name(self, node: ast.Name) -> ast.AST:
        if node.id in self.rename:
            return ast.Name(id=self.rename[node.id], ctx=ast.Load())
        if self._in_call_func and node.id in _ALLOWED_CALLS:
            # Disallow custom shadowing in globals unless it resolves to the stdlib builtin/math fn.
            if node.id in self.globals:
                gval = self.globals[node.id]
                if node.id in _MATH_NAMES and gval is getattr(math, node.id, None):
                    return ast.Name(id=node.id, ctx=ast.Load())
                raise PaLambdaError(
                    f"Global '{node.id}' shadows a builtin inside lambda. {_LOOP_HINT}"
                )
            return ast.Name(id=node.id, ctx=ast.Load())
        if node.id in self.globals:
            gval = self.globals[node.id]
            if _is_scalar_const(gval):
                return ast.Constant(value=gval)
            raise PaLambdaError(
                f"Lambda references non-scalar global '{node.id}' ({type(gval).__name__}); "
                f"capturing external Python objects is forbidden in the fast lane. {_LOOP_HINT}"
            )
        raise PaLambdaError(
            f"Lambda references unknown or disallowed name '{node.id}'. {_LOOP_HINT}"
        )

    def visit_BinOp(self, node: ast.BinOp) -> ast.AST:
        if not isinstance(node.op, _ALLOWED_BINOPS):
            raise PaLambdaError(
                f"Operator {type(node.op).__name__} is not supported in pa fast lane. {_LOOP_HINT}"
            )
        return self.generic_visit(node)

    def visit_UnaryOp(self, node: ast.UnaryOp) -> ast.AST:
        if not isinstance(node.op, _ALLOWED_UNARYOPS):
            raise PaLambdaError(
                f"Unary operator {type(node.op).__name__} is not supported in pa fast lane. {_LOOP_HINT}"
            )
        return self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> ast.AST:
        if not isinstance(node.op, (ast.And, ast.Or)):
            raise PaLambdaError(f"Unsupported BoolOp {type(node.op).__name__}. {_LOOP_HINT}")
        return self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> ast.AST:
        for op in node.ops:
            if not isinstance(op, _ALLOWED_CMPOPS):
                raise PaLambdaError(
                    f"Comparison '{type(op).__name__}' is not supported in pa fast lane (`in`/`is` are rejected). "
                    f"{_LOOP_HINT}"
                )
        left = self.visit(node.left)
        comparators = [self.visit(c) for c in node.comparators]
        if len(node.ops) == 1:
            return ast.Compare(left=left, ops=node.ops, comparators=comparators)
        # Desugar chained comparison `a < b < c` -> `(a < b) and (b < c)` cleanly.
        parts = []
        cur_left = left
        for op, comp in zip(node.ops, comparators):
            parts.append(ast.Compare(left=cur_left, ops=[op], comparators=[comp]))
            cur_left = comp
        return ast.BoolOp(op=ast.And(), values=parts)

    def visit_IfExp(self, node: ast.IfExp) -> ast.AST:
        return self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> ast.AST:
        if node.keywords or any(isinstance(a, ast.Starred) for a in node.args):
            raise PaLambdaError(
                f"Keyword arguments and *args are not supported inside pa fast-lane lambdas. {_LOOP_HINT}"
            )
        args = [self.visit(a) for a in node.args]

        func = node.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            mod_name = func.value.id
            if self.globals.get(mod_name) is math and func.attr in _MATH_NAMES:
                self._check_math_arity(func.attr, len(args))
                return ast.Call(func=ast.Name(id=func.attr, ctx=ast.Load()), args=args, keywords=[])
            raise PaLambdaError(
                f"Attribute call '{mod_name}.{func.attr}()' is not supported in pa fast lane. {_LOOP_HINT}"
            )

        if isinstance(func, ast.Name):
            name = func.id
            # Direct math import (`from math import sqrt`)
            if name in self.globals:
                gval = self.globals[name]
                for mname in _MATH_NAMES:
                    if gval is getattr(math, mname, None):
                        self._check_math_arity(mname, len(args))
                        return ast.Call(func=ast.Name(id=mname, ctx=ast.Load()), args=args, keywords=[])
            if name in _ALLOWED_CALLS and name not in self.globals:
                if name in MATH_UNARY and len(args) != 1:
                    raise PaLambdaError(f"'{name}()' takes exactly 1 argument.")
                if name in MATH_BINARY and len(args) != 2:
                    raise PaLambdaError(f"'{name}()' takes exactly 2 arguments.")
                if name in (_CAST_NAMES | {"abs"}) and len(args) != 1:
                    raise PaLambdaError(f"'{name}()' takes exactly 1 argument.")
                if name in ("min", "max"):
                    if len(args) < 2:
                        raise PaLambdaError(f"'{name}()' requires at least 2 scalar arguments.")
                    cur = ast.Call(func=ast.Name(id=name, ctx=ast.Load()), args=args[:2], keywords=[])
                    for extra in args[2:]:
                        cur = ast.Call(func=ast.Name(id=name, ctx=ast.Load()), args=[cur, extra], keywords=[])
                    return cur
                return ast.Call(func=ast.Name(id=name, ctx=ast.Load()), args=args, keywords=[])

        raise PaLambdaError(
            f"Unsupported call '{ast.unparse(func)}()' inside lambda; only scalar casts, abs/min/max, "
            f"and math.* intrinsics are supported. {_LOOP_HINT}"
        )

    @staticmethod
    def _check_math_arity(name: str, nargs: int) -> None:
        want = 2 if name in MATH_BINARY else 1
        if nargs != want:
            raise PaLambdaError(f"math.{name}() expects {want} argument(s), got {nargs}.")

    def generic_visit(self, node: ast.AST) -> ast.AST:
        allowed = (
            ast.Expression,
            ast.BinOp,
            ast.UnaryOp,
            ast.BoolOp,
            ast.Compare,
            ast.IfExp,
            ast.operator,
            ast.unaryop,
            ast.boolop,
            ast.cmpop,
        )
        if not isinstance(node, allowed):
            raise PaLambdaError(
                f"Expression construct '{type(node).__name__}' is outside the single-expression pa fast lane. "
                f"{_LOOP_HINT}"
            )
        return super().generic_visit(node)


def extract_and_validate_lambda(fn: Any, expected_arity: int) -> tuple[ast.AST, tuple[str, ...]]:
    """Validate a stateless Python lambda and return (normalized_body_ast, canonical_param_names)."""
    if not inspect.isfunction(fn) or fn.__name__ != "<lambda>":
        raise PaLambdaError(
            f"Expected a Python lambda expression, got {type(fn).__name__} ({getattr(fn, '__name__', fn)!r}). "
            f"{_LOOP_HINT}"
        )

    code = fn.__code__
    if fn.__closure__ or code.co_freevars:
        captured = ", ".join(code.co_freevars) or "local variables"
        raise PaLambdaError(
            f"Lambda captures closure variable(s) ({captured}); "
            f"only non-capturing pure scalar lambdas are allowed in the fast lane. {_LOOP_HINT}"
        )

    if (code.co_flags & inspect.CO_VARARGS) or (code.co_flags & inspect.CO_VARKEYWORDS):
        raise PaLambdaError(f"*args/**kwargs are forbidden in fast-lane lambdas. {_LOOP_HINT}")
    if code.co_kwonlyargcount != 0 or fn.__defaults__ or fn.__kwdefaults__:
        raise PaLambdaError(
            f"Keyword-only parameters and default arguments are not supported in fast-lane lambdas. {_LOOP_HINT}"
        )
    if code.co_argcount != expected_arity:
        raise PaLambdaError(
            f"Expected a {expected_arity}-argument lambda, got {code.co_argcount} argument(s)."
        )

    orig_params = tuple(code.co_varnames[:expected_arity])
    canonical_params = ("_x",) if expected_arity == 1 else ("_acc", "_x")
    rename = dict(zip(orig_params, canonical_params))

    lam_node = _locate_lambda_node(fn, orig_params)
    normalized = _Normalizer(rename, fn.__globals__).visit(lam_node.body)
    ast.fix_missing_locations(normalized)

    if _body_complexity(normalized) > _MAX_BODY_COMPLEXITY:
        raise PaLambdaError(
            f"Lambda body is too complex (cyclomatic branches exceed limit {_MAX_BODY_COMPLEXITY}). {_LOOP_HINT}"
        )
    return normalized, canonical_params


def infer_expr_type(node: ast.AST, env: dict[str, Scalar]) -> Scalar:
    """Infer the Pa Scalar result type of a normalized scalar expression."""
    if isinstance(node, ast.Constant):
        v = node.value
        if isinstance(v, bool):
            return BOOL
        if isinstance(v, int):
            return I64
        if isinstance(v, float):
            return F64
    if isinstance(node, ast.Name):
        return env[node.id]
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.Not):
            return BOOL
        return infer_expr_type(node.operand, env)
    if isinstance(node, (ast.BoolOp, ast.Compare)):
        return BOOL
    if isinstance(node, ast.BinOp):
        if isinstance(node.op, ast.Div):
            return F64
        return promote(infer_expr_type(node.left, env), infer_expr_type(node.right, env))
    if isinstance(node, ast.IfExp):
        bt = infer_expr_type(node.body, env)
        ot = infer_expr_type(node.orelse, env)
        if bt == BOOL and ot == BOOL:
            return BOOL
        return promote(bt, ot)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        name = node.func.id
        if name in _MATH_NAMES:
            return F64
        if name in ("min", "max", "abs"):
            arg_ts = [infer_expr_type(a, env) for a in node.args]
            return _py_reduce(promote, arg_ts)
        if name in SCALARS:
            t = SCALARS[name]
            if isinstance(t, Scalar):
                return t
        if name == "bool":
            return BOOL
    raise PaLambdaError(f"Could not infer scalar type for expression `{ast.unparse(node)}`.")


def _coerce_expr(expr_src: str, expr_t: Scalar, target_t: Scalar) -> str:
    if expr_t == target_t:
        return expr_src
    if target_t == BOOL:
        return f"bool({expr_src})"
    return f"{target_t.name}({expr_src})"


def synth_map_pa(expr_src: str, in_t: Scalar, out_t: Scalar, expr_t: Scalar) -> str:
    rhs = _coerce_expr(expr_src, expr_t, out_t)
    return (
        "@export\n"
        f"def pa_fast_map(inp: span[{in_t.name}], out: span[{out_t.name}]) -> int:\n"
        "    n = len(inp)\n"
        "    if len(out) != n:\n"
        "        return -1\n"
        "    for i in range(n):\n"
        "        _x = inp[i]\n"
        f"        out[i] = {rhs}\n"
        "    return n\n"
    )


def synth_filter_pa(expr_src: str, in_t: Scalar) -> str:
    return (
        "@export\n"
        f"def pa_fast_filter(inp: span[{in_t.name}], out: span[{in_t.name}]) -> int:\n"
        "    n = len(inp)\n"
        "    if len(out) != n:\n"
        "        return -1\n"
        "    hits = 0\n"
        "    for i in range(n):\n"
        "        _x = inp[i]\n"
        f"        if {expr_src}:\n"
        "            out[hits] = _x\n"
        "            hits += 1\n"
        "    return hits\n"
    )


def synth_reduce_pa(expr_src: str, in_t: Scalar, acc_t: Scalar, expr_t: Scalar) -> str:
    rhs = _coerce_expr(expr_src, expr_t, acc_t)
    first_val = _coerce_expr("inp[0]", in_t, acc_t)
    return (
        "@export\n"
        f"def pa_fast_reduce(inp: span[{in_t.name}], init: {acc_t.name}, has_init: bool) -> {acc_t.name}:\n"
        "    n = len(inp)\n"
        "    if n == 0:\n"
        "        return init\n"
        "    acc = init\n"
        "    start = 0\n"
        "    if not has_init:\n"
        f"        acc = {first_val}\n"
        "        start = 1\n"
        "    for i in range(start, n):\n"
        "        _acc = acc\n"
        "        _x = inp[i]\n"
        f"        acc = {rhs}\n"
        "    return acc\n"
    )
