"""Security & memory-safety hardening tests (P0 + P1 + zeroize/ct_eq)."""
from __future__ import annotations

import array
import importlib.util
import os
import subprocess
import sys
import textwrap

import pytest

from pa_lang.build import BuildError, compile_pa
from pa_lang.cli import main as pac_main
from pa_lang import pa
from pa_lang.validator import check_source

SHARED_EXT = ".pyd" if sys.platform == "win32" else ".so"


def _codes(src: str, *, kind: str = "pa", allow_unsafe: bool = False) -> set[str]:
    return {d.code for d in check_source(textwrap.dedent(src), kind=kind, allow_unsafe=allow_unsafe)}


def _load_shared(tmp_path, name: str, src: str, *, mode: str = "prod", abi3: bool = False, bounds_check: bool = False):
    pa_file = tmp_path / f"{name}.pa"
    pa_file.write_text(textwrap.dedent(src), encoding="utf-8")
    so_path = tmp_path / f"{name}{SHARED_EXT}"
    compile_pa(str(pa_file), out=str(so_path), shared=True, mode=mode, abi3=abi3, bounds_check=bounds_check)
    spec = importlib.util.spec_from_file_location(name, str(so_path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_bin(tmp_path, src: str, *, mode: str = "prod", bounds_check: bool = False, allow_unsafe: bool = False):
    pa_file = tmp_path / "main.pa"
    pa_file.write_text(textwrap.dedent(src), encoding="utf-8")
    exe = compile_pa(str(pa_file), out=str(tmp_path / "prog"), mode=mode,
                     bounds_check=bounds_check, allow_unsafe=allow_unsafe)
    return subprocess.run([exe], capture_output=True, text=True, encoding="utf-8", cwd=tmp_path)


# ---------------------------------------------------------------------------
# P0: @export CPython buffer readonly, dtype/format, overlap, narrow-int overflow
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("abi3", [False, True])
def test_export_buffer_readonly_dtype_overlap_and_narrow_int(tmp_path, abi3):
    mod = _load_shared(
        tmp_path,
        f"sec_buf_{'abi3' if abi3 else 'std'}",
        """
        @export
        def write_bytes(buf: span[u8]) -> int:
            for i in range(len(buf)):
                buf[i] = u8(42)
            return len(buf)

        @export
        def read_bytes(buf: span[u8]) -> int:
            s = 0
            for i in range(len(buf)):
                s += int(buf[i])
            return s

        @export
        def sum_f64(buf: span[f64]) -> float:
            s = 0.0
            for i in range(len(buf)):
                s += buf[i]
            return s

        @export
        def add_into(src: span[i64], dst: span[i64]) -> int:
            n = len(src)
            if len(dst) < n:
                n = len(dst)
            for i in range(n):
                dst[i] = src[i] + 1
            return n

        @export
        def take_narrow(a: u8, b: i32, c: u32) -> int:
            return int(a) + int(b) + int(c)
        """,
        mode="prod",
        abi3=abi3,
    )

    # 1. Immutable bytes cannot be passed to a mutating span[u8]
    ro = b"hello"
    with pytest.raises((TypeError, BufferError)):
        mod.write_bytes(ro)
    assert ro == b"hello"

    # Mutable bytearray succeeds; read-only bytes succeeds for read-only span
    rw = bytearray(b"hello")
    assert mod.write_bytes(rw) == 5 and rw == bytearray(b"*****")
    assert mod.read_bytes(b"AB") == 65 + 66

    # 2. Mismatched dtype/itemsize/format rejected
    with pytest.raises(ValueError, match="itemsize|format"):
        mod.sum_f64(array.array("i", [1, 2, 3, 4]))
    with pytest.raises(ValueError, match="itemsize|format"):
        mod.sum_f64(b"12345")
    with pytest.raises(ValueError, match="format"):
        mod.sum_f64(array.array("q", [1, 2]))
    assert mod.sum_f64(array.array("d", [1.5, 2.5])) == 4.0

    # 3. Overlapping / aliased buffers rejected when one is mutated
    arr = array.array("q", [10, 20, 30, 40])
    with pytest.raises(ValueError, match="overlapping|aliased"):
        mod.add_into(arr, arr)
    mv = memoryview(arr)
    with pytest.raises(ValueError, match="overlapping|aliased"):
        mod.add_into(mv[0:3], mv[2:4])
    # Disjoint slices of the same backing array are safe and allowed
    assert mod.add_into(mv[0:2], mv[2:4]) == 2
    assert list(arr) == [10, 20, 11, 21]

    # 4. Narrow integer overflow raises OverflowError (never silent truncation)
    assert mod.take_narrow(255, -2147483648, 4294967295) == 255 - 2147483648 + 4294967295
    with pytest.raises(OverflowError):
        mod.take_narrow(-1, 0, 0)
    with pytest.raises(OverflowError):
        mod.take_narrow(256, 0, 0)
    with pytest.raises(OverflowError):
        mod.take_narrow(0, 2**31, 0)
    with pytest.raises(OverflowError):
        mod.take_narrow(0, 0, -1)
    with pytest.raises(OverflowError):
        mod.take_narrow(0, 0, 2**32)


# ---------------------------------------------------------------------------
# P0: span() and copy() always-on bounds checks + overlap-safe copy
# ---------------------------------------------------------------------------
def test_span_and_copy_checked_even_in_prod(tmp_path):
    mod = _load_shared(
        tmp_path,
        "sec_span_copy",
        """
        @export
        def slice_sum(arr: span[i64], start: int, ln: int) -> int:
            s = span(arr, start, ln)
            tot = 0
            for i in range(len(s)):
                tot += s[i]
            return tot

        @export
        def overlap_shift(arr: span[i64], cnt: int) -> int:
            dst = span(arr, 1, cnt)
            src = span(arr, 0, cnt)
            copy(mut(dst), src, cnt)
            return cnt

        @export
        def bad_copy(dst: span[i64], src: span[i64], cnt: int) -> int:
            copy(mut(dst), src, cnt)
            return cnt
        """,
        mode="prod",
    )

    data = array.array("q", [1, 2, 3, 4, 5])
    assert mod.slice_sum(data, 1, 3) == 9
    for args in [(-1, 2), (1, -1), (6, 0), (3, 3), (1, 9223372036854775807)]:
        with pytest.raises(RuntimeError, match="IndexError"):
            mod.slice_sum(data, *args)

    # Overlap-safe memmove
    buf = array.array("q", [10, 20, 30, 40, 50])
    mod.overlap_shift(buf, 4)
    assert list(buf) == [10, 10, 20, 30, 40]

    dst = array.array("q", [0, 0])
    src = array.array("q", [1, 2, 3])
    with pytest.raises(RuntimeError, match="ValueError"):
        mod.bad_copy(dst, src, -1)
    with pytest.raises(RuntimeError, match="IndexError"):
        mod.bad_copy(dst, src, 3)


# ---------------------------------------------------------------------------
# P0: Checked heap allocation (multiplication overflow trapped)
# ---------------------------------------------------------------------------
def test_heap_repeat_overflow_trapped(tmp_path):
    mod = _load_shared(
        tmp_path,
        "sec_alloc_ovf",
        """
        @export
        def make_huge(n: int) -> int:
            buf = [0] * n
            return len(buf)
        """,
        mode="prod",
    )
    assert mod.make_huge(10) == 10
    with pytest.raises(RuntimeError, match="OverflowError|MemoryError"):
        mod.make_huge(1 << 61)


# ---------------------------------------------------------------------------
# P0: PA_E041 span invalidation & PA_E089 alias via span local & PA_E006
# ---------------------------------------------------------------------------
def test_span_invalidation_and_span_alias_and_raw_alloc_ban():
    # Use span after heap Vec.append -> PA_E041
    bad_inval_heap = """
        def f(n) -> int:
            v = [0] * n
            s = span(v, 0, 2)
            v.append(5)
            return s[0]
    """
    assert "PA_E041" in _codes(bad_inval_heap)

    # Use span after StackVec.append -> PA_E041
    bad_inval_stack = """
        def f() -> int:
            v = []
            v.append(1)
            v.append(2)
            s = span(v, 0, 2)
            v.append(5)
            return s[0]
    """
    assert "PA_E041" in _codes(bad_inval_stack)

    # Re-creating span after Vec.append is valid
    good_recreate = """
        def f(n) -> int:
            v = [0] * n
            s = span(v, 0, 2)
            a = s[0]
            v.append(5)
            s = span(v, 0, 2)
            return a + s[0]
    """
    assert "PA_E041" not in _codes(good_recreate)

    # Alias through local span variable -> PA_E089
    span_alias = """
        def helper(a, b) -> int:
            b.append(1)
            return len(a)

        def f(n) -> int:
            v = [0] * n
            s = span(v, 0, 2)
            return helper(s, mut(v))
    """
    assert "PA_E089" in _codes(span_alias)

    # Raw alloc/free blocked unless allow_unsafe=True
    raw = """
        def f() -> int:
            p = alloc(i32, 4)
            free(p)
            return 0
    """
    assert "PA_E006" in _codes(raw, allow_unsafe=False)
    assert "PA_E006" not in _codes(raw, allow_unsafe=True)


# ---------------------------------------------------------------------------
# P1: --bounds-check in prod, shift UB guard, --shared longjmp RAII unwind
# ---------------------------------------------------------------------------
def test_prod_bounds_check_flag_and_shift_guard(tmp_path):
    src = """
        def pick(xs, idx) -> int:
            return xs[idx]

        def main() -> int:
            a = [10, 20, 30]
            print(pick(a, 5))
            return 0
    """
    r = _run_bin(tmp_path, src, mode="prod", bounds_check=True)
    assert r.returncode == 70 and "IndexError" in r.stderr

    # Compile-time constant shift out-of-range
    bad_const_shift = tmp_path / "bad_shift.pa"
    bad_const_shift.write_text("def main() -> int:\n    x = 1\n    return x << 64\n", encoding="utf-8")
    with pytest.raises(BuildError, match="shift count"):
        compile_pa(str(bad_const_shift), out=str(tmp_path / "bad_shift"), mode="prod")

    # Runtime variable shift out-of-range
    mod = _load_shared(
        tmp_path,
        "sec_shift",
        """
        @export
        def shl64(x: int, s: int) -> int:
            return x << s
        """,
        mode="prod",
    )
    assert mod.shl64(1, 3) == 8
    with pytest.raises(RuntimeError, match="ValueError"):
        mod.shl64(1, 64)
    with pytest.raises(RuntimeError, match="ValueError"):
        mod.shl64(1, -1)


def test_shared_longjmp_raii_unwind_no_crash(tmp_path):
    mod = _load_shared(
        tmp_path,
        "sec_raii_unwind",
        """
        @export
        def alloc_then_fault(n: int, denom: int) -> int:
            buf = [1] * n
            return buf[0] // denom
        """,
        mode="prod",
    )
    assert mod.alloc_then_fault(1024, 1) == 1
    for _ in range(100):
        with pytest.raises(RuntimeError, match="ZeroDivisionError"):
            mod.alloc_then_fault(65536, 0)
    assert mod.alloc_then_fault(1024, 1) == 1


# ---------------------------------------------------------------------------
# P1: .paw static security capability audit (PA_E091 / PA_W002)
# ---------------------------------------------------------------------------
def test_paw_security_audit():
    for bad in [
        "def f(x: i64) -> i64:\n    return eval('1')\n",
        "import os\ndef f(x: i64) -> i64:\n    os.system('echo hi')\n    return x\n",
        "import pickle\ndef f(x: i64) -> i64:\n    pickle.loads(b'')\n    return x\n",
        "import subprocess\ndef f(x: i64) -> i64:\n    subprocess.run('ls', shell=True)\n    return x\n",
        "import yaml\ndef f(x: i64) -> i64:\n    yaml.load('a: 1')\n    return x\n",
    ]:
        assert "PA_E091" in _codes(bad, kind="paw", allow_unsafe=False)
        assert "PA_E091" not in _codes(bad, kind="paw", allow_unsafe=True)

    # Safe YAML and non-shell subprocess
    safe_yaml = "import yaml\ndef f(x: i64) -> i64:\n    yaml.safe_load('a: 1')\n    return x\n"
    assert "PA_E091" not in _codes(safe_yaml, kind="paw")

    sub_no_shell = "import subprocess\ndef f(x: i64) -> i64:\n    subprocess.run(['echo', 'ok'])\n    return x\n"
    diags = check_source(sub_no_shell, kind="paw")
    assert all(d.severity != "error" for d in diags)
    assert any(d.code == "PA_W002" for d in diags)


# ---------------------------------------------------------------------------
# P1: Fast lane cache directory permission & symlink protection
# ---------------------------------------------------------------------------
@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions only")
def test_fastlane_rejects_world_writable_or_symlink_cache(tmp_path):
    unsafe_dir = tmp_path / "public_cache"
    unsafe_dir.mkdir(mode=0o777)
    os.chmod(unsafe_dir, 0o777)
    data = array.array("d", [1.0, 2.0])
    with pytest.raises(PermissionError):
        pa.map(lambda x: x + 1.0, data, cache_dir=unsafe_dir)

    # Private cache works, then swapping the .so for a symlink is rejected
    priv_dir = tmp_path / "private_cache"
    pa.clear_cache(priv_dir)
    out = pa.map(lambda x: x + 3.0, data, cache_dir=priv_dir)
    assert list(out) == [4.0, 5.0]

    so_files = list(priv_dir.glob(f"*{SHARED_EXT}"))
    assert len(so_files) == 1
    real_so = so_files[0]
    moved = tmp_path / "external.so"
    real_so.rename(moved)
    real_so.symlink_to(moved)
    pa.clear_cache(priv_dir, mem_only=True)
    with pytest.raises(PermissionError, match="symlink"):
        pa.map(lambda x: x + 3.0, data, cache_dir=priv_dir)


# ---------------------------------------------------------------------------
# A1: Sensitive data intrinsics zeroize(mut(buf)) & ct_eq(a, b)
# ---------------------------------------------------------------------------
def test_zeroize_and_ct_eq(tmp_path):
    # Static checks: zeroize requires mut() and rejects read-only str_view
    assert "PA_E050" in _codes("""
        def f(a) -> int:
            zeroize(a)
            return 0
    """)
    assert "PA_E050" in _codes("""
        @export
        def f(s: str_view) -> int:
            zeroize(mut(s))
            return 0
    """)

    mod = _load_shared(
        tmp_path,
        "sec_crypto_helpers",
        """
        @export
        def wipe_secret(buf: span[u8]) -> int:
            zeroize(mut(buf))
            return len(buf)

        @export
        def verify_token(a: span[u8], b: span[u8]) -> bool:
            return ct_eq(a, b)

        @export
        def verify_str(a: str_view, b: str_view) -> bool:
            return ct_eq(a, b)
        """,
        mode="prod",
    )

    secret = bytearray(b"super-secret-key")
    assert mod.wipe_secret(secret) == len(secret)
    assert secret == bytearray(len(secret))

    # Passing read-only bytes to wipe_secret is rejected because zeroize marks param mutated
    with pytest.raises((TypeError, BufferError)):
        mod.wipe_secret(b"immutable")

    assert mod.verify_token(b"abc123", b"abc123") is True
    assert mod.verify_token(b"abc123", b"abc124") is False
    assert mod.verify_token(b"abc123", b"abc12") is False
    assert mod.verify_str("tok-xyz", "tok-xyz") is True
    assert mod.verify_str("tok-xyz", "tok-xyZ") is False


def test_cli_flags_bounds_check_and_allow_unsafe(tmp_path):
    f = tmp_path / "raw.pa"
    f.write_text("def main() -> int:\n    p = alloc(i32, 2)\n    free(p)\n    return 0\n", encoding="utf-8")
    assert pac_main(["check", str(f)]) == 1
    assert pac_main(["check", "--allow-unsafe", str(f)]) == 0
    assert pac_main(["run", "--mode", "prod", "--bounds-check", "--allow-unsafe", str(f)]) == 0
