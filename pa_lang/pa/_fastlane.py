"""Python-side fast lane: pa.map, pa.filter, and pa.reduce over contiguous buffers."""
from __future__ import annotations

import ast
import math
import os
from typing import Any

from pa_lang.types import BOOL, F32, F64, I32, I64, Scalar, U8, U32, U64

from ._buffer import (
    PaBoundaryError,
    allocate_output,
    check_output_finite,
    inspect_buffer,
    resolve_out_dtype,
)
from ._cache import get_or_compile
from ._lambda import (
    PaLambdaError,
    extract_and_validate_lambda,
    infer_expr_type,
    synth_filter_pa,
    synth_map_pa,
    synth_reduce_pa,
)


def _check_mode(mode: str) -> str:
    if mode not in ("dev", "prod"):
        raise ValueError(f"Unknown mode {mode!r} (expected 'dev' or 'prod')")
    return mode


def _default_scalar(t: Scalar, init: Any) -> int | float | bool:
    if init is not None:
        if t in (F32, F64):
            val = float(init)
            if not math.isfinite(val):
                raise PaBoundaryError("Initial reduce value must be finite in dev/prod fast lane")
            return val
        if t == BOOL:
            return bool(init)
        return int(init)
    if t in (F32, F64):
        return 0.0
    if t == BOOL:
        return False
    return 0


def map(
    fn: Any,
    buf: Any,
    *,
    mode: str = "prod",
    out_dtype: Any = None,
    cache_dir: str | os.PathLike | None = None,
) -> Any:
    """Apply a stateless single-expression lambda element-wise over a contiguous buffer."""
    _check_mode(mode)
    body, (p0,) = extract_and_validate_lambda(fn, expected_arity=1)
    spec = inspect_buffer(buf, mode=mode)
    expr_t = infer_expr_type(body, {p0: spec.dtype})
    out_t = resolve_out_dtype(out_dtype) if out_dtype is not None else expr_t
    expr_src = ast.unparse(body)

    pa_source = synth_map_pa(expr_src, spec.dtype, out_t, expr_t)
    mod = get_or_compile(
        op="map",
        mode=mode,
        in_t=spec.dtype,
        out_t=out_t,
        canonical_expr=expr_src,
        pa_source=pa_source,
        cache_dir=cache_dir,
    )

    out_buf = allocate_output(spec, out_t, spec.length)
    if spec.length > 0:
        rc = mod.pa_fast_map(spec.view, out_buf)
        if rc < 0:
            raise PaBoundaryError("Input/output buffer length mismatch in pa.map()")
        check_output_finite(out_buf, out_t, mode)

    if spec.is_numpy and len(spec.orig_shape) > 1:
        return out_buf.reshape(spec.orig_shape)
    return out_buf


def filter(
    fn: Any,
    buf: Any,
    *,
    mode: str = "prod",
    cache_dir: str | os.PathLike | None = None,
) -> Any:
    """Select elements matching a stateless predicate lambda from a contiguous buffer."""
    _check_mode(mode)
    body, (p0,) = extract_and_validate_lambda(fn, expected_arity=1)
    spec = inspect_buffer(buf, mode=mode)
    if spec.is_numpy and len(spec.orig_shape) > 1:
        raise PaBoundaryError("pa.filter() requires a 1D contiguous buffer")
    expr_t = infer_expr_type(body, {p0: spec.dtype})
    if expr_t != BOOL:
        expr_src = f"bool({ast.unparse(body)})"
    else:
        expr_src = ast.unparse(body)

    pa_source = synth_filter_pa(expr_src, spec.dtype)
    mod = get_or_compile(
        op="filter",
        mode=mode,
        in_t=spec.dtype,
        out_t=spec.dtype,
        canonical_expr=expr_src,
        pa_source=pa_source,
        cache_dir=cache_dir,
    )

    out_buf = allocate_output(spec, spec.dtype, spec.length)
    if spec.length == 0:
        return out_buf
    hits = mod.pa_fast_filter(spec.view, out_buf)
    if hits < 0:
        raise PaBoundaryError("Input/output buffer length mismatch in pa.filter()")
    return out_buf[:hits]


def reduce(
    fn: Any,
    buf: Any,
    init: Any = None,
    *,
    mode: str = "prod",
    cache_dir: str | os.PathLike | None = None,
) -> int | float | bool:
    """Reduce a contiguous buffer left-to-right with a stateless 2-argument lambda."""
    _check_mode(mode)
    body, (p_acc, p_x) = extract_and_validate_lambda(fn, expected_arity=2)
    spec = inspect_buffer(buf, mode=mode)
    if spec.length == 0 and init is None:
        raise ValueError("pa.reduce() of empty buffer with no initial value")

    init_t = spec.dtype
    if init is not None:
        if isinstance(init, bool):
            init_t = BOOL
        elif isinstance(init, float):
            init_t = F64
        elif isinstance(init, int):
            init_t = I64 if spec.dtype in (I64, I32, U8, U32, U64, BOOL) else spec.dtype
        else:
            raise PaLambdaError(f"Initial reduce value must be int/float/bool, got {type(init).__name__}")

    # Fixed point: if expression widens accumulator (e.g. int acc + float x -> float), promote acc_t once.
    acc_t = init_t
    expr_t = infer_expr_type(body, {p_acc: acc_t, p_x: spec.dtype})
    if expr_t != acc_t:
        acc_t = expr_t
        expr_t = infer_expr_type(body, {p_acc: acc_t, p_x: spec.dtype})

    expr_src = ast.unparse(body)
    pa_source = synth_reduce_pa(expr_src, spec.dtype, acc_t, expr_t)
    mod = get_or_compile(
        op="reduce",
        mode=mode,
        in_t=spec.dtype,
        out_t=acc_t,
        canonical_expr=expr_src,
        pa_source=pa_source,
        cache_dir=cache_dir,
    )

    has_init = init is not None
    init_val = _default_scalar(acc_t, init)
    if spec.length == 0:
        return init_val
    res = mod.pa_fast_reduce(spec.view, init_val, has_init)
    if mode == "dev" and acc_t in (F32, F64) and not math.isfinite(float(res)):
        raise PaBoundaryError("pa.reduce() produced NaN or Inf (caught by dev boundary check)")
    return res
