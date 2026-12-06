"""Zero-copy Python buffer inspection, boundary safety checks, and compact output allocation."""
from __future__ import annotations

import array
import math
import sys
from dataclasses import dataclass
from typing import Any

from pa_lang.types import BOOL, F32, F64, I32, I64, SCALARS, U8, U32, U64, Scalar


class PaBoundaryError(ValueError):
    """Raised when an input or output buffer violates zero-copy / boundary safety rules."""


def _find_array_code(kind: str, size: int) -> str:
    for code in ("q", "l", "i", "Q", "L", "I"):
        try:
            a = array.array(code)
        except ValueError:
            continue
        if a.itemsize != size:
            continue
        is_signed = code.islower()
        if (kind == "signed") == is_signed:
            return code
    raise PaBoundaryError(f"No stdlib array.array typecode for {kind} {size}-byte integer")


_SIGNED_CODE_8 = _find_array_code("signed", 8)
_SIGNED_CODE_4 = _find_array_code("signed", 4)
_UNSIGNED_CODE_8 = _find_array_code("unsigned", 8)
_UNSIGNED_CODE_4 = _find_array_code("unsigned", 4)

_PA_TO_ARRAY_CODE: dict[Scalar, str] = {
    F64: "d",
    F32: "f",
    U8: "B",
    I64: _SIGNED_CODE_8,
    I32: _SIGNED_CODE_4,
    U64: _UNSIGNED_CODE_8,
    U32: _UNSIGNED_CODE_4,
}


def _dtype_from_format(fmt: str, itemsize: int) -> Scalar:
    if not fmt:
        raise PaBoundaryError("Input buffer has empty format string")
    endian = fmt[0]
    if endian in ("@", "=", "<", ">", "!"):
        if (endian == ">" and sys.byteorder == "little") or (endian == "<" and sys.byteorder == "big") or endian == "!":
            raise PaBoundaryError(f"Non-native endianness buffer format '{fmt}' is not supported")
        code = fmt[1:]
    else:
        code = fmt

    if code == "d" and itemsize == 8:
        return F64
    if code == "f" and itemsize == 4:
        return F32
    if code == "B" and itemsize == 1:
        return U8
    if code == "?" and itemsize == 1:
        return BOOL
    if code in ("q", "l", "i") and itemsize == 8:
        return I64
    if code in ("i", "l") and itemsize == 4:
        return I32
    if code in ("Q", "L", "I") and itemsize == 8:
        return U64
    if code in ("I", "L") and itemsize == 4:
        return U32
    raise PaBoundaryError(
        f"Unsupported buffer element format '{fmt}' (itemsize={itemsize}). "
        "Supported scalar dtypes: float64, float32, int64, int32, uint8, uint32, uint64, bool."
    )


def resolve_out_dtype(out_dtype: Any) -> Scalar:
    if isinstance(out_dtype, Scalar) and out_dtype in (F64, F32, I64, I32, U8, U32, U64, BOOL):
        return out_dtype
    if isinstance(out_dtype, str):
        key = out_dtype.strip()
        if key in SCALARS and isinstance(SCALARS[key], Scalar):
            return SCALARS[key]
    np_mod = sys.modules.get("numpy")
    if np_mod is not None:
        try:
            dt = np_mod.dtype(out_dtype)
            if dt.name in SCALARS and isinstance(SCALARS[dt.name], Scalar):
                return SCALARS[dt.name]
            if dt.name == "bool":
                return BOOL
        except Exception:
            pass
    raise PaBoundaryError(f"Unsupported out_dtype {out_dtype!r}")


@dataclass
class BufferSpec:
    view: memoryview
    dtype: Scalar
    length: int
    is_numpy: bool
    is_bytes_like: bool
    orig_shape: tuple[int, ...]


def _is_numpy_array(obj: Any) -> bool:
    np_mod = sys.modules.get("numpy")
    return np_mod is not None and isinstance(obj, np_mod.ndarray)


def _adopt_zero_copy_protocol(buf: Any) -> Any | None:
    """Adopt a DLPack or __array_interface__ producer as a zero-copy numpy.ndarray view."""
    has_dl = hasattr(buf, "__dlpack__")
    has_ai = hasattr(buf, "__array_interface__")
    if not (has_dl or has_ai):
        return None
    np_mod = sys.modules.get("numpy")
    if np_mod is None:
        try:
            import numpy as np_mod  # type: ignore[no-redef]
        except ImportError:
            return None
    if has_dl:
        try:
            return np_mod.from_dlpack(buf)
        except Exception as exc:
            raise PaBoundaryError(f"Failed to adopt DLPack buffer zero-copy: {exc}") from exc
    try:
        arr = np_mod.asarray(buf)
        return arr
    except Exception as exc:
        raise PaBoundaryError(f"Failed to adopt __array_interface__ buffer zero-copy: {exc}") from exc


def inspect_buffer(buf: Any, mode: str) -> BufferSpec:
    """Validate C-contiguity, scalar dtype, and (in dev mode) float finiteness without copying."""
    is_np = _is_numpy_array(buf)
    if not is_np:
        try:
            mv = memoryview(buf)
        except TypeError as exc:
            adopted = _adopt_zero_copy_protocol(buf)
            if adopted is None:
                raise PaBoundaryError(
                    f"Expected a contiguous Python buffer (numpy.ndarray, PaBuffer, DLPack, __array_interface__, "
                    f"array.array, bytes, memoryview), got {type(buf).__name__}. "
                    "Convert lists via `array.array(...)` or `np.asarray(...)`."
                ) from exc
            buf = adopted
            is_np = True
            mv = None  # populated in the is_np branch below
    else:
        mv = None

    if is_np:
        if not buf.flags.c_contiguous:
            raise PaBoundaryError(
                "Input numpy.ndarray must be C-contiguous (use `np.ascontiguousarray(arr)` first)."
            )
        orig_shape = tuple(buf.shape)
        flat = buf.ravel(order="C") if buf.ndim > 1 else buf
        try:
            mv = memoryview(flat)
        except (TypeError, BufferError) as exc:
            raise PaBoundaryError(f"Failed to acquire buffer view: {exc}") from exc
    else:
        assert mv is not None
        if mv.ndim > 1 and not mv.c_contiguous:
            raise PaBoundaryError("Input buffer must be C-contiguous.")
        if not mv.c_contiguous:
            raise PaBoundaryError("Input buffer must be C-contiguous.")
        orig_shape = tuple(mv.shape)
        if mv.ndim > 1:
            raise PaBoundaryError("Multi-dimensional non-numpy buffers are not supported; pass a 1D buffer or numpy.ndarray.")

    in_t = _dtype_from_format(mv.format, mv.itemsize)
    length = len(mv)

    if mode == "dev" and in_t in (F32, F64) and length > 0:
        if is_np:
            np_mod = sys.modules["numpy"]
            if not bool(np_mod.isfinite(buf).all()):
                raise PaBoundaryError("Input buffer contains NaN or Inf (caught by dev boundary check).")
        else:
            for val in mv:
                if not math.isfinite(val):
                    raise PaBoundaryError("Input buffer contains NaN or Inf (caught by dev boundary check).")

    return BufferSpec(
        view=mv,
        dtype=in_t,
        length=length,
        is_numpy=is_np,
        is_bytes_like=isinstance(buf, (bytes, bytearray)),
        orig_shape=orig_shape,
    )


def allocate_output(spec: BufferSpec, out_t: Scalar, length: int) -> Any:
    """Allocate a compact contiguous output buffer matching input container family."""
    if spec.is_numpy:
        np_mod = sys.modules["numpy"]
        np_dtype_name = "bool_" if out_t == BOOL else {"i64": "int64", "i32": "int32", "u8": "uint8",
                                                       "u32": "uint32", "u64": "uint64",
                                                       "f32": "float32", "f64": "float64"}[out_t.name]
        return np_mod.empty(length, dtype=getattr(np_mod, np_dtype_name))

    if out_t == BOOL or (out_t == U8 and spec.is_bytes_like):
        return bytearray(length)

    code = _PA_TO_ARRAY_CODE[out_t]
    arr = array.array(code)
    if length > 0:
        arr.frombytes(bytes(length * out_t.size))
    return arr


def check_output_finite(out_buf: Any, out_t: Scalar, mode: str) -> None:
    """Reject NaN/Inf produced inside float outputs when running in dev mode."""
    if mode != "dev" or out_t not in (F32, F64):
        return
    if _is_numpy_array(out_buf):
        np_mod = sys.modules["numpy"]
        if out_buf.size > 0 and not bool(np_mod.isfinite(out_buf).all()):
            raise PaBoundaryError("Output buffer contains NaN or Inf (caught by dev boundary check).")
        return
    for val in out_buf:
        if not math.isfinite(val):
            raise PaBoundaryError("Output buffer contains NaN or Inf (caught by dev boundary check).")
