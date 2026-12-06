"""Bidirectional zero-copy memory interop tests: Buffer Protocol, __array_interface__ v3, and DLPack v0.8/v1.0."""
from __future__ import annotations

import gc
import importlib.util
import sys
import textwrap

import numpy as np
import pytest

from pa_lang import pa
from pa_lang.build import compile_pa
from tests.test_codegen import run_pa

SHARED_EXT = ".pyd" if sys.platform == "win32" else ".so"


def _load_shared(tmp_path, name: str, src: str, *, mode: str = "prod", abi3: bool = False):
    pa_file = tmp_path / f"{name}.pa"
    pa_file.write_text(textwrap.dedent(src), encoding="utf-8")
    so_path = tmp_path / f"{name}{SHARED_EXT}"
    compile_pa(str(pa_file), out=str(so_path), shared=True, mode=mode, abi3=abi3)
    spec = importlib.util.spec_from_file_location(name, str(so_path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _DLPackOnly:
    """Mock AI-framework tensor exposing ONLY __dlpack__ / __dlpack_device__ (no Buffer Protocol)."""

    def __init__(self, arr: np.ndarray, *, device=(1, 0), legacy_only: bool = False):
        self._arr = arr
        self._device = device
        self._legacy_only = legacy_only
        self.calls = 0

    def __dlpack_device__(self):
        return self._device

    def __dlpack__(self, *args, **kwargs):
        self.calls += 1
        if self._legacy_only:
            if kwargs:
                raise TypeError("legacy producer does not accept keyword arguments")
            return self._arr.__dlpack__()
        return self._arr.__dlpack__(*args, **kwargs)


class _ArrayInterfaceOnly:
    """Mock array exposing ONLY __array_interface__ v3 (no Buffer Protocol, no DLPack)."""

    def __init__(self, arr: np.ndarray, *, override: dict | None = None):
        self._arr = arr
        self._override = override or {}

    @property
    def __array_interface__(self):
        d = dict(self._arr.__array_interface__)
        d.update(self._override)
        return d


# ---------------------------------------------------------------------------
# 1. Pa -> NumPy/AI zero-copy export across all 8 scalar dtypes & 3 protocols
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("abi3", [False, True])
def test_pa_to_numpy_all_dtypes_and_three_protocols(tmp_path, abi3):
    mod = _load_shared(
        tmp_path,
        f"zc_export_{'abi3' if abi3 else 'std'}",
        """
        @export
        def make_f64(n: int) -> Vec[f64]:
            out = [0.0] * n
            for i in range(n):
                out[i] = float(i) * 1.5 + 0.25
            return out

        @export
        def make_f32(n: int) -> Vec[f32]:
            out = [f32(0.0)] * n
            for i in range(n):
                out[i] = f32(float(i) + 0.5)
            return out

        @export
        def make_i64(n: int) -> Vec[i64]:
            out = [0] * n
            for i in range(n):
                out[i] = i * 10 - 5
            return out

        @export
        def make_i32(n: int) -> Vec[i32]:
            out = [i32(0)] * n
            for i in range(n):
                out[i] = i32(i * 3 - 2)
            return out

        @export
        def make_u8(n: int) -> Vec[u8]:
            out = [u8(0)] * n
            for i in range(n):
                out[i] = u8(i % 251)
            return out

        @export
        def make_u32(n: int) -> Vec[u32]:
            out = [u32(0)] * n
            for i in range(n):
                out[i] = u32(i * 7)
            return out

        @export
        def make_u64(n: int) -> Vec[u64]:
            out = [u64(0)] * n
            for i in range(n):
                out[i] = u64(i * 11)
            return out

        @export
        def make_bool(n: int) -> Vec[bool]:
            out = [False] * n
            for i in range(n):
                out[i] = (i % 2 == 0)
            return out
        """,
        abi3=abi3,
    )

    cases = [
        ("make_f64", np.float64, "float64", [i * 1.5 + 0.25 for i in range(6)]),
        ("make_f32", np.float32, "float32", [np.float32(i + 0.5) for i in range(6)]),
        ("make_i64", np.int64, "int64", [i * 10 - 5 for i in range(6)]),
        ("make_i32", np.int32, "int32", [i * 3 - 2 for i in range(6)]),
        ("make_u8", np.uint8, "uint8", [i % 251 for i in range(6)]),
        ("make_u32", np.uint32, "uint32", [i * 7 for i in range(6)]),
        ("make_u64", np.uint64, "uint64", [i * 11 for i in range(6)]),
        ("make_bool", np.bool_, "bool", [i % 2 == 0 for i in range(6)]),
    ]

    for fn_name, np_dt, dt_name, expected in cases:
        buf = getattr(mod, fn_name)(6)
        assert isinstance(buf, mod.PaBuffer)
        assert len(buf) == 6
        assert buf.dtype == dt_name
        assert buf.shape == (6,)
        assert buf.itemsize == np.dtype(np_dt).itemsize
        assert buf.nbytes == 6 * buf.itemsize
        assert buf.readonly is False
        assert buf[0] == expected[0]
        assert buf[-1] == expected[-1]
        assert "PaBuffer" in repr(buf)

        # Protocol 1: Python Buffer Protocol (memoryview, np.asarray, np.frombuffer, to_numpy)
        mv = memoryview(buf)
        assert buf.exports == 1
        assert len(mv) == 6
        mv.release()
        assert buf.exports == 0

        arr_bp = np.asarray(buf)
        assert arr_bp.dtype == np.dtype(np_dt)
        assert arr_bp.ctypes.data == buf.ptr
        assert arr_bp.base is buf or getattr(arr_bp.base, "obj", None) is buf
        assert arr_bp.flags.writeable is True
        np.testing.assert_array_equal(arr_bp, np.array(expected, dtype=np_dt))

        arr_fb = np.frombuffer(buf, dtype=np_dt)
        assert arr_fb.ctypes.data == buf.ptr

        arr_2d = buf.to_numpy(shape=(2, 3))
        assert arr_2d.shape == (2, 3)
        assert arr_2d.ctypes.data == buf.ptr

        # Protocol 2: __array_interface__ v3 (verified independently without Buffer Protocol)
        ai = buf.__array_interface__
        assert ai["version"] == 3
        assert ai["shape"] == (6,)
        assert ai["data"] == (buf.ptr, False)
        assert ai["strides"] is None
        assert ai["typestr"] == arr_bp.__array_interface__["typestr"]

        class _PureAI:
            __array_interface__ = ai

        arr_ai = np.asarray(_PureAI())
        assert arr_ai.dtype == np.dtype(np_dt)
        assert arr_ai.ctypes.data == buf.ptr
        np.testing.assert_array_equal(arr_ai, np.array(expected, dtype=np_dt))

        # Protocol 3: DLPack v1.0 & legacy v0.8
        assert buf.__dlpack_device__() == (1, 0)
        arr_dl = np.from_dlpack(buf)
        assert arr_dl.dtype == np.dtype(np_dt)
        assert arr_dl.ctypes.data == buf.ptr
        assert arr_dl.flags.writeable is True
        np.testing.assert_array_equal(arr_dl, np.array(expected, dtype=np_dt))

        # Explicit copy=True produces an independent buffer
        arr_cp = np.from_dlpack(buf, copy=True)
        assert arr_cp.ctypes.data != buf.ptr
        np.testing.assert_array_equal(arr_cp, np.array(expected, dtype=np_dt))

        # Unconsumed capsules (both legacy and versioned) must clean up exports on GC
        del arr_bp, arr_fb, arr_2d, arr_ai, arr_dl, arr_cp
        gc.collect()
        assert buf.exports == 0

        cap_legacy = buf.__dlpack__()
        assert buf.exports == 1
        del cap_legacy
        gc.collect()
        assert buf.exports == 0

        cap_ver = buf.__dlpack__(max_version=(1, 0))
        assert buf.exports == 1
        del cap_ver
        gc.collect()
        assert buf.exports == 0

        # Non-CPU dl_device rejected with BufferError
        with pytest.raises(BufferError):
            buf.__dlpack__(dl_device=(2, 0))

    # Empty Vec[f64] safety across all 3 protocols
    empty = mod.make_f64(0)
    assert len(empty) == 0 and empty.shape == (0,) and empty.nbytes == 0
    assert np.asarray(empty).shape == (0,)
    assert np.from_dlpack(empty).shape == (0,)
    assert empty.__array_interface__["shape"] == (0,)
    assert len(memoryview(empty)) == 0


# ---------------------------------------------------------------------------
# 2. Lifetime safety: views outliving PaBuffer handle (refcount-pinned memory)
# ---------------------------------------------------------------------------
def test_zero_copy_views_keep_pa_memory_alive_after_del(tmp_path):
    mod = _load_shared(
        tmp_path,
        "zc_lifetime",
        """
        @export
        def make_big(n: int) -> Vec[f64]:
            out = [0.0] * n
            for i in range(n):
                out[i] = float(i) * 0.5
            return out
        """,
    )
    n = 50_000
    buf = mod.make_big(n)
    orig_ptr = buf.ptr
    arr_bp = np.asarray(buf)
    arr_dl = np.from_dlpack(buf)
    assert arr_bp.ctypes.data == orig_ptr
    assert arr_dl.ctypes.data == orig_ptr

    # Drop the Python PaBuffer handle while NumPy & DLPack views remain alive
    del buf
    gc.collect()

    # Allocate other buffers to detect any premature free
    noise = [mod.make_big(10_000) for _ in range(4)]
    assert arr_bp[0] == 0.0 and arr_bp[n - 1] == (n - 1) * 0.5
    assert arr_dl[0] == 0.0 and arr_dl[n - 1] == (n - 1) * 0.5

    # Mutation through DLPack view reflects immediately in Buffer Protocol view
    arr_dl[123] = -999.25
    assert arr_bp[123] == -999.25

    del arr_bp, arr_dl, noise
    gc.collect()


# ---------------------------------------------------------------------------
# 3. Flattened CSR Vec[Vec[T]] zero-copy export (PaCSR)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("abi3", [False, True])
def test_pa_csr_zero_copy_export(tmp_path, abi3):
    mod = _load_shared(
        tmp_path,
        f"zc_csr_{'abi3' if abi3 else 'std'}",
        """
        @export
        def build_adj(n: int) -> Vec[Vec[f64]]:
            g = []
            for i in range(n):
                row = []
                for j in range(i):
                    row.append(float(i * 10 + j))
                g.append(row)
            return g
        """,
        abi3=abi3,
    )

    csr = mod.build_adj(5)
    assert isinstance(csr, mod.PaCSR)
    assert len(csr) == 5
    assert "PaCSR" in repr(csr)

    data_buf = csr.data
    offs_buf = csr.offsets
    assert isinstance(data_buf, mod.PaBuffer)
    assert isinstance(offs_buf, mod.PaBuffer)
    assert csr.indptr is offs_buf or csr.indptr.ptr == offs_buf.ptr

    data_np, offs_np = csr.to_numpy()
    assert data_np.ctypes.data == data_buf.ptr
    assert offs_np.ctypes.data == offs_buf.ptr
    assert np.from_dlpack(data_buf).ctypes.data == data_buf.ptr
    assert np.from_dlpack(offs_buf).ctypes.data == offs_buf.ptr

    np.testing.assert_array_equal(offs_np, np.array([0, 0, 1, 3, 6, 10], dtype=np.int64))
    np.testing.assert_array_equal(data_np, np.array([10, 20, 21, 30, 31, 32, 40, 41, 42, 43], dtype=np.float64))

    # Zero-copy row views
    assert list(csr[0]) == []
    assert list(csr[3]) == [30.0, 31.0, 32.0]
    assert list(csr[-1]) == [40.0, 41.0, 42.0, 43.0]
    with pytest.raises(IndexError):
        _ = csr[5]


# ---------------------------------------------------------------------------
# 4. NumPy / DLPack / __array_interface__ -> Pa zero-copy input & in-place takeover
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("abi3", [False, True])
def test_three_protocol_zero_copy_input_and_inplace_mutation(tmp_path, abi3):
    mod = _load_shared(
        tmp_path,
        f"zc_in_{'abi3' if abi3 else 'std'}",
        """
        @export
        def scale_inplace(xs: span[f64], factor: f64) -> void:
            for i in range(len(xs)):
                xs[i] = xs[i] * factor

        @export
        def dot(a: span[f64], b: span[f64]) -> f64:
            n = len(a)
            if len(b) < n:
                n = len(b)
            s = 0.0
            for i in range(n):
                s += a[i] * b[i]
            return s

        @export
        def add_into(src: span[f64], dst: span[f64]) -> void:
            n = len(src)
            if len(dst) < n:
                n = len(dst)
            for i in range(n):
                dst[i] = src[i] + 1.0

        @export
        def double_vec(xs: span[f64]) -> Vec[f64]:
            out = [0.0] * len(xs)
            for i in range(len(xs)):
                out[i] = xs[i] * 2.0
            return out
        """,
        abi3=abi3,
    )

    # A. Direct 1D & 2D C-contiguous numpy.ndarray in-place takeover (Buffer Protocol)
    arr2d = np.array([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]], dtype=np.float64)
    ptr_before = arr2d.ctypes.data
    mod.scale_inplace(arr2d, 10.0)
    assert arr2d.ctypes.data == ptr_before
    np.testing.assert_array_equal(arr2d, np.array([[10.0, 20.0, 30.0], [40.0, 50.0, 60.0]]))

    # Read-only ndarray rejected for mutated span, accepted for read-only span
    ro_np = np.array([1.0, 2.0, 3.0], dtype=np.float64)
    ro_np.flags.writeable = False
    with pytest.raises((BufferError, TypeError, ValueError)):
        mod.scale_inplace(ro_np, 2.0)
    assert mod.dot(ro_np, ro_np) == 14.0

    # Non-contiguous ndarray rejected
    strided = np.arange(10, dtype=np.float64)[::2]
    with pytest.raises((BufferError, ValueError)):
        mod.dot(strided, strided)
    fortran = np.asfortranarray(np.arange(6, dtype=np.float64).reshape(2, 3))
    with pytest.raises((BufferError, ValueError)):
        mod.scale_inplace(fortran, 2.0)

    # B. Pure DLPack-only producer (v1.0 AND legacy v0.8) -> zero-copy read & in-place mutation
    base_dl = np.array([[1.0, 2.0], [3.0, 4.0]], dtype=np.float64)
    dl_v1 = _DLPackOnly(base_dl)
    mod.scale_inplace(dl_v1, 3.0)
    assert dl_v1.calls == 1
    np.testing.assert_array_equal(base_dl, np.array([[3.0, 6.0], [9.0, 12.0]]))

    dl_legacy = _DLPackOnly(base_dl, legacy_only=True)
    assert mod.dot(dl_legacy, dl_legacy) == 3.0**2 + 6.0**2 + 9.0**2 + 12.0**2

    # DLPack error cases: read-only v1.0, non-CPU device, non-contiguous, dtype mismatch
    ro_dl = _DLPackOnly(ro_np)
    with pytest.raises(BufferError, match="read-only"):
        mod.scale_inplace(ro_dl, 2.0)
    assert mod.dot(ro_dl, ro_dl) == 14.0

    gpu_dl = _DLPackOnly(base_dl, device=(2, 0))
    with pytest.raises(ValueError, match="CPU"):
        mod.dot(gpu_dl, gpu_dl)

    with pytest.raises(ValueError, match="C-contiguous"):
        mod.dot(_DLPackOnly(strided), _DLPackOnly(strided))

    with pytest.raises(ValueError, match="dtype"):
        mod.dot(_DLPackOnly(np.array([1.0, 2.0], dtype=np.float32)), _DLPackOnly(base_dl))

    # C. Pure __array_interface__ v3 producer -> zero-copy read & in-place mutation
    base_ai = np.array([2.0, 4.0, 6.0], dtype=np.float64)
    ai_only = _ArrayInterfaceOnly(base_ai)
    mod.scale_inplace(ai_only, 0.5)
    np.testing.assert_array_equal(base_ai, np.array([1.0, 2.0, 3.0]))
    assert mod.dot(ai_only, ai_only) == 14.0

    # __array_interface__ error cases: read-only, non-contiguous, non-native endianness, dtype mismatch
    with pytest.raises(BufferError, match="read-only"):
        mod.scale_inplace(_ArrayInterfaceOnly(ro_np), 2.0)
    with pytest.raises(ValueError, match="C-contiguous"):
        mod.dot(_ArrayInterfaceOnly(strided), _ArrayInterfaceOnly(strided))
    wrong_endian = ">f8" if sys.byteorder == "little" else "<f8"
    with pytest.raises(ValueError, match="endianness"):
        mod.dot(_ArrayInterfaceOnly(base_ai, override={"typestr": wrong_endian}), base_ai)
    with pytest.raises(ValueError, match="typestr"):
        mod.dot(_ArrayInterfaceOnly(np.array([1, 2, 3], dtype=np.int64)), base_ai)

    # D. Cross-protocol aliasing detection (Buffer Protocol + DLPack / __array_interface__ pointing to same array)
    shared_arr = np.array([1.0, 2.0, 3.0], dtype=np.float64)
    with pytest.raises(ValueError, match="overlapping|aliased"):
        mod.add_into(shared_arr, _DLPackOnly(shared_arr))
    with pytest.raises(ValueError, match="overlapping|aliased"):
        mod.add_into(_ArrayInterfaceOnly(shared_arr), shared_arr)

    # E. Full bidirectional zero-copy pipeline: ndarray -> Pa -> PaBuffer -> Pa (in-place) -> DLPack ndarray
    src = np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float64)
    buf = mod.double_vec(src)
    mod.scale_inplace(buf, 5.0)
    out = np.from_dlpack(buf)
    assert out.ctypes.data == buf.ptr
    np.testing.assert_array_equal(out, np.array([10.0, 20.0, 30.0, 40.0]))


# ---------------------------------------------------------------------------
# 5. Fault & multi-branch return RAII safety for @export -> Vec[T]
# ---------------------------------------------------------------------------
def test_vec_export_fault_unwind_and_multi_branch_return(tmp_path):
    mod = _load_shared(
        tmp_path,
        "zc_raii_vec",
        """
        @export
        def pick_branch(flag: bool, n: int) -> Vec[f64]:
            a = [1.0] * n
            b = [2.0] * n
            if flag:
                return a
            return b

        @export
        def maybe_fault(n: int, trigger: bool) -> Vec[f64]:
            out = [3.0] * n
            if trigger:
                x = out[n + 10]
                out[0] = x
            return out
        """,
        mode="dev",
    )

    np.testing.assert_array_equal(np.asarray(mod.pick_branch(True, 5)), np.full(5, 1.0))
    np.testing.assert_array_equal(np.asarray(mod.pick_branch(False, 5)), np.full(5, 2.0))

    np.testing.assert_array_equal(np.asarray(mod.maybe_fault(4, False)), np.full(4, 3.0))
    for _ in range(10):
        with pytest.raises(RuntimeError, match="IndexError"):
            mod.maybe_fault(1024, True)


# ---------------------------------------------------------------------------
# 6. .paw boundary interop: Buffer Protocol + __array_interface__ + DLPack
# ---------------------------------------------------------------------------
def test_paw_zero_copy_buffer_ai_and_dlpack(tmp_path):
    r = run_pa(
        tmp_path,
        """
        import interop_w

        def main() -> int:
            xs = [1.0, 2.0, 3.0, 4.0]
            s = interop_w.check_protocols(xs)
            ys = interop_w.return_dlpack(xs)
            zs = interop_w.return_ai(xs)
            print(s, len(ys), ys[2], len(zs), zs[3])
            return 0
        """,
        paws={
            "interop_w": """
            import numpy as np

            class _DLOnly:
                def __init__(self, a):
                    self._a = a
                def __dlpack_device__(self):
                    return self._a.__dlpack_device__()
                def __dlpack__(self, *args, **kwargs):
                    return self._a.__dlpack__(*args, **kwargs)

            class _AIOnly:
                def __init__(self, a):
                    self._a = a
                @property
                def __array_interface__(self):
                    return self._a.__array_interface__

            def check_protocols(arr: span[f64]) -> f64:
                a_bp = np.asarray(arr)
                a_dl = np.from_dlpack(arr)
                a_fb = np.frombuffer(arr, dtype=np.float64)
                assert a_bp.ctypes.data == arr.ptr
                assert a_dl.ctypes.data == arr.ptr
                assert a_fb.ctypes.data == arr.ptr
                assert arr.__array_interface__["data"] == (arr.ptr, True)
                assert not a_bp.flags.writeable
                assert not a_dl.flags.writeable
                return float(np.sum(a_dl))

            def return_dlpack(arr: span[f64]) -> Vec[f64]:
                return _DLOnly(np.asarray(arr) * 3.0)

            def return_ai(arr: span[f64]) -> Vec[f64]:
                return _AIOnly(np.asarray(arr) + 10.0)
            """
        },
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "10.0 4 9.0 4 14.0"


# ---------------------------------------------------------------------------
# 7. Fast lane (`import pa`) interoperability with PaBuffer, DLPack, and __array_interface__
# ---------------------------------------------------------------------------
def test_fastlane_accepts_pabuffer_dlpack_and_array_interface(tmp_path):
    mod = _load_shared(
        tmp_path,
        "zc_fl_src",
        """
        @export
        def make_vals(n: int) -> Vec[f64]:
            out = [0.0] * n
            for i in range(n):
                out[i] = float(i + 1)
            return out
        """,
    )
    buf = mod.make_vals(5)  # [1.0, 2.0, 3.0, 4.0, 5.0]
    cache_dir = tmp_path / "fl_cache"

    # PaBuffer directly into pa.map / pa.reduce
    mapped = pa.map(lambda x: x * x, buf, cache_dir=cache_dir)
    assert list(mapped) == [1.0, 4.0, 9.0, 16.0, 25.0]
    assert pa.reduce(lambda a, x: a + x, buf, cache_dir=cache_dir) == 15.0

    # DLPack-only and __array_interface__-only into pa.map / pa.reduce
    arr = np.array([2.0, 4.0, 6.0], dtype=np.float64)
    out_dl = pa.map(lambda x: x + 1.0, _DLPackOnly(arr), cache_dir=cache_dir)
    assert isinstance(out_dl, np.ndarray)
    np.testing.assert_array_equal(out_dl, np.array([3.0, 5.0, 7.0]))

    out_ai = pa.reduce(lambda a, x: a + x, _ArrayInterfaceOnly(arr), cache_dir=cache_dir)
    assert out_ai == 12.0


# ---------------------------------------------------------------------------
# 8. @export @parallel -> Vec[T], dynamic append (len < cap), and contiguous sub-slices
# ---------------------------------------------------------------------------
def test_parallel_vec_export_dynamic_append_and_subslice(tmp_path):
    mod = _load_shared(
        tmp_path,
        "zc_par_dyn",
        """
        @export
        @parallel
        def saxpy_out(a: f64, x: span[f64], y: span[f64]) -> Vec[f64]:
            n = len(x)
            out = [0.0] * n
            for i in range(n):
                out[i] = a * x[i] + y[i]
            return out

        @export
        def filter_pos(xs: span[f64]) -> Vec[f64]:
            out = []
            for i in range(len(xs)):
                if xs[i] > 0.0:
                    out.append(xs[i])
            return out
        """,
    )

    # Multi-core @parallel kernel: zero-copy ndarray inputs -> zero-copy PaBuffer -> DLPack ndarray
    x = np.linspace(0.0, 10.0, 4096, dtype=np.float64)
    y = np.linspace(1.0, 2.0, 4096, dtype=np.float64)
    res = mod.saxpy_out(2.5, x, y)
    arr = np.from_dlpack(res)
    assert arr.ctypes.data == res.ptr
    np.testing.assert_allclose(arr, 2.5 * x + y)

    # Dynamic .append() Vec where cap > len exposes exact logical len across all 3 protocols
    raw = np.array([-3.0, 1.5, -2.0, 4.5, 0.0, 7.25, -1.0], dtype=np.float64)
    pos = mod.filter_pos(raw[1:6])  # contiguous sub-slice via Buffer Protocol
    assert len(pos) == 3
    np.testing.assert_array_equal(np.asarray(pos), np.array([1.5, 4.5, 7.25]))
    np.testing.assert_array_equal(np.from_dlpack(pos), np.array([1.5, 4.5, 7.25]))
    assert pos.__array_interface__["shape"] == (3,)

    # Contiguous sub-slices via DLPack and __array_interface__
    pos_dl = mod.filter_pos(_DLPackOnly(raw[1:6]))
    pos_ai = mod.filter_pos(_ArrayInterfaceOnly(raw[1:6]))
    np.testing.assert_array_equal(np.asarray(pos_dl), np.array([1.5, 4.5, 7.25]))
    np.testing.assert_array_equal(np.asarray(pos_ai), np.array([1.5, 4.5, 7.25]))

