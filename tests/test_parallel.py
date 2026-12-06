"""Tests for @parallel / parallel() data-parallel loop primitive."""
from __future__ import annotations

import array
import importlib.util
import json
import math
import os
import subprocess
import sys
import textwrap
import time

import pytest

from pa_lang.build import compile_pa
from pa_lang.validator import check_source

SHARED_EXT = ".pyd" if sys.platform == "win32" else ".so"


def _codes(src: str, *, kind: str = "pa", allow_unsafe: bool = False) -> set[str]:
    return {d.code for d in check_source(textwrap.dedent(src), kind=kind, allow_unsafe=allow_unsafe)}


def _run_bin(tmp_path, src: str, *, mode: str = "prod", bounds_check: bool = False,
             env: dict[str, str] | None = None):
    pa_file = tmp_path / "main.pa"
    pa_file.write_text(textwrap.dedent(src), encoding="utf-8")
    exe = compile_pa(str(pa_file), out=str(tmp_path / "prog"), mode=mode, bounds_check=bounds_check)
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    return subprocess.run([exe], capture_output=True, text=True, encoding="utf-8",
                          cwd=tmp_path, env=run_env)


def _load_shared(tmp_path, name: str, src: str, *, mode: str = "prod", bounds_check: bool = False):
    pa_file = tmp_path / f"{name}.pa"
    pa_file.write_text(textwrap.dedent(src), encoding="utf-8")
    so_path = tmp_path / f"{name}{SHARED_EXT}"
    compile_pa(str(pa_file), out=str(so_path), shared=True, mode=mode, bounds_check=bounds_check)
    spec = importlib.util.spec_from_file_location(name, str(so_path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# 1. Compile-time data-race & safety checks (PA_E042)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("case,src", [
    ("outer_scalar_augassign", """
        def f(a: span[float]) -> float:
            acc = 0.0
            for i in parallel(len(a)):
                acc += a[i]
            return acc
    """),
    ("outer_scalar_assign", """
        def f(n: int) -> int:
            last = 0
            for i in parallel(n):
                last = i
            return last
    """),
    ("reassign_loop_var", """
        def f(out: span[int]):
            for i in parallel(len(out)):
                i = i + 1
                out[i] = 1
    """),
    ("non_disjoint_const_index", """
        def f(out: span[int]):
            for i in parallel(len(out)):
                out[0] = i
    """),
    ("non_disjoint_shifted_index", """
        def f(out: span[int]):
            for i in parallel(len(out) - 1):
                out[i + 1] = i
    """),
    ("non_disjoint_computed_index", """
        def f(out: span[int]):
            for i in parallel(len(out)):
                k = i
                out[k] = i
    """),
    ("cross_iter_read_of_written_container", """
        def f(out: span[float]):
            for i in parallel(1, len(out)):
                out[i] = out[i - 1] + 1.0
    """),
    ("cross_iter_read_const_of_written_container", """
        def f(out: span[float]):
            for i in parallel(len(out)):
                out[i] = out[0] + float(i)
    """),
    ("outer_vec_append_unannotated", """
        def f(n) -> list[int]:
            res = []
            for i in parallel(n):
                res.append(i)
            return res
    """),
    ("outer_vec_append", """
        def f(n: int) -> list[int]:
            res: list[int] = []
            for i in parallel(n):
                res.append(i)
            return res
    """),
    ("outer_zeroize", """
        def f(out):
            for i in parallel(len(out)):
                zeroize(mut(out))
    """),
    ("outer_mut_call", """
        def helper(buf: span[int]):
            buf[0] = 1

        def f(out: span[int]):
            for i in parallel(len(out)):
                helper(mut(out))
    """),
    ("return_in_parallel", """
        def f(out: span[int]) -> int:
            for i in parallel(len(out)):
                if i == 5:
                    return i
                out[i] = i
            return 0
    """),
    ("break_parallel_loop", """
        def f(out: span[int]):
            for i in parallel(len(out)):
                if i == 5:
                    break
                out[i] = i
    """),
    ("nested_parallel", """
        def f(out: span[int]):
            for i in parallel(len(out)):
                for j in parallel(4):
                    out[i] = j
    """),
    ("print_in_parallel", """
        def f(n: int):
            for i in parallel(n):
                print(i)
    """),
    ("decorator_without_top_for", """
        @parallel
        def f(x: int) -> int:
            return x + 1
    """),
    ("parallel_three_args", """
        def f(out: span[int]):
            for i in parallel(0, len(out), 2):
                out[i] = i
    """),
])
def test_parallel_compile_time_rejections(case, src):
    codes = _codes(src)
    assert "PA_E042" in codes, f"Expected PA_E042 for {case}, got {codes}"


def test_parallel_valid_patterns_pass_validator():
    src = """
        def stencil(a, out):
            for i in parallel(1, len(a) - 1):
                # Cross-iteration reads of READ-ONLY `a` are safe
                out[i] = 0.25 * a[i - 1] + 0.5 * a[i] + 0.25 * a[i + 1]

        @parallel
        def scale_and_clamp(out, factor):
            for i in range(len(out)):
                # Reading & writing own element out[i] is safe
                v = out[i] * factor
                for j in range(4):
                    if v > 100.0:
                        break
                    v = v + 1.0
                out[i] = v

        def two_stages(a, b, c):
            # Two parallel loops in one function reusing thread-private local `v`
            for i in parallel(len(a)):
                v = a[i] * 2.0
                b[i] = v
            for i in parallel(len(a)):
                v = b[i] + 1.0
                c[i] = v
    """
    assert _codes(src) == set()


# ---------------------------------------------------------------------------
# 2. Runtime correctness: parallel(n), parallel(start, stop), @parallel
# ---------------------------------------------------------------------------
def test_parallel_binary_exact_parity_and_edge_cases(tmp_path):
    src = """
        @struct
        class Point:
            x: float
            y: float

        @parallel
        def saxpy(a, x, y, out):
            for i in range(len(out)):
                out[i] = a * x[i] + y[i]

        def stencil(src, dst):
            n = len(src)
            dst[0] = src[0]
            dst[n - 1] = src[n - 1]
            for i in parallel(1, n - 1):
                dst[i] = 0.25 * src[i - 1] + 0.5 * src[i] + 0.25 * src[i + 1]

        def init_points(pts):
            for i in parallel(len(pts)):
                pts[i].x = float(i) * 1.5
                pts[i].y = float(i) * -0.5

        def verify_arrays(x, y, out, st) -> int:
            n = len(x)
            bad = 0
            for i in range(n):
                if out[i] != 2.5 * x[i] + y[i]:
                    bad += 1
            for i in range(1, n - 1):
                exp = 0.25 * out[i - 1] + 0.5 * out[i] + 0.25 * out[i + 1]
                if st[i] != exp:
                    bad += 1
            return bad

        def verify_structs() -> int:
            bad = 0
            pts = [Point(0.0, 0.0)] * 256
            init_points(mut(pts))
            for i in range(256):
                if pts[i].x != float(i) * 1.5 or pts[i].y != float(i) * -0.5:
                    bad += 1
            return bad

        def verify_edges() -> int:
            tiny = [7] * 3
            for i in parallel(0):
                tiny[i] = 99
            for i in parallel(2, 2):
                tiny[i] = 99
            for i in parallel(3, 1):
                tiny[i] = 99
            for i in parallel(1):
                tiny[i] = 11
            for i in parallel(1, 3):
                tiny[i] = i * 10
            return abs(tiny[0] - 11) + abs(tiny[1] - 10) + abs(tiny[2] - 20)

        def main() -> int:
            n = 20000
            x = [0.0] * n
            y = [0.0] * n
            out = [0.0] * n
            st = [0.0] * n
            for i in parallel(n):
                v = float(i % 97) * 0.25
                x[i] = v
            for i in parallel(n):
                v = float(i % 53) * 0.5
                y[i] = v
            saxpy(a=2.5, x=x, y=y, out=mut(out))
            stencil(out, mut(st))
            bad = verify_arrays(x=x, y=y, out=out, st=st) + verify_structs() + verify_edges()
            print(bad)
            return 0
    """
    for threads in ("1", "4"):
        res = _run_bin(tmp_path, src, mode="prod", env={"PA_NUM_THREADS": threads})
        assert res.returncode == 0, f"threads={threads} stderr={res.stderr}"
        assert res.stdout.strip() == "0"


def test_parallel_private_heap_locals_and_inner_loops(tmp_path):
    """Per-iteration thread-private Vec/String and inner sequential loops with break/continue."""
    src = """
        def main() -> int:
            n = 4096
            out = [0] * n
            for i in parallel(n):
                # Thread-private heap Vec allocated & freed each iteration
                buf = [0] * 16
                s = 0
                for j in range(16):
                    if j == 13:
                        break
                    if j % 2 == 0:
                        continue
                    buf[j] = (i + 1) * j
                    s += buf[j]
                out[i] = s

            # Expected sum of odd j in [0..12]: 1 + 3 + 5 + 7 + 9 + 11 = 36
            bad = 0
            for i in range(n):
                if out[i] != (i + 1) * 36:
                    bad += 1
            print(bad)
            return 0
    """
    res = _run_bin(tmp_path, src, mode="dev", env={"PA_NUM_THREADS": "4"})
    assert res.returncode == 0, f"stderr={res.stderr}"
    assert res.stdout.strip() == "0"


# ---------------------------------------------------------------------------
# 3. @export + @parallel / parallel() in Python C extension (--shared)
# ---------------------------------------------------------------------------
def test_parallel_shared_extension_and_readonly_enforcement(tmp_path):
    mod = _load_shared(
        tmp_path,
        "par_ext",
        """
        @export
        @parallel
        def mul_add(a: span[f64], b: span[f64], out: span[f64]) -> int:
            n = len(out)
            for i in range(n):
                out[i] = a[i] * 3.0 + b[i]
            return n

        @export
        def fill_u8(buf: span[u8], val: u8) -> int:
            for i in parallel(len(buf)):
                buf[i] = val
            return len(buf)
        """,
        mode="prod",
    )

    n = 10000
    a = array.array("d", (float(i) for i in range(n)))
    b = array.array("d", (float(i % 17) for i in range(n)))
    out = array.array("d", [0.0] * n)
    assert mod.mul_add(a, b, out) == n
    for i in range(n):
        assert out[i] == a[i] * 3.0 + b[i]

    # Mutating parallel span must still reject immutable bytes (PyBUF_WRITABLE)
    ro = b"abcdef"
    with pytest.raises((TypeError, BufferError)):
        mod.fill_u8(ro, 65)
    assert ro == b"abcdef"

    rw = bytearray(b"abcdef")
    assert mod.fill_u8(rw, 65) == 6
    assert rw == bytearray(b"AAAAAA")


# ---------------------------------------------------------------------------
# 4. Worker fault propagation (standalone binary & --shared extension)
# ---------------------------------------------------------------------------
def test_parallel_worker_fault_in_binary(tmp_path):
    src = """
        def main() -> int:
            n = 1000
            out = [0] * n
            for i in parallel(n):
                d = 1
                if i == 777:
                    d = 0
                out[i] = 100 // d
            print(out[0])
            return 0
    """
    res = _run_bin(tmp_path, src, mode="dev", env={"PA_NUM_THREADS": "4"})
    assert res.returncode == 70
    fault_file = tmp_path / "pa_runtime_fault.json"
    assert fault_file.exists()
    data = json.loads(fault_file.read_text(encoding="utf-8"))
    assert data["kind"] == "ZeroDivisionError"


def test_parallel_worker_bounds_check_fault_in_prod(tmp_path):
    src = """
        def main() -> int:
            a = [1, 2, 3, 4]
            out = [0] * 100
            for i in parallel(100):
                idx = i % 4
                if i == 83:
                    idx = 99
                out[i] = a[idx]
            print(out[0])
            return 0
    """
    res = _run_bin(tmp_path, src, mode="prod", bounds_check=True, env={"PA_NUM_THREADS": "4"})
    assert res.returncode == 70
    fault_file = tmp_path / "pa_runtime_fault.json"
    assert fault_file.exists()
    data = json.loads(fault_file.read_text(encoding="utf-8"))
    assert data["kind"] == "IndexError"


def test_parallel_worker_fault_in_shared_extension_recovers(tmp_path):
    """A runtime fault inside a worker thread must raise RuntimeError cleanly
    and leave the thread pool healthy for subsequent valid calls."""
    mod = _load_shared(
        tmp_path,
        "par_fault",
        """
        @export
        def compute(out: span[i64], bad_idx: int) -> int:
            for i in parallel(len(out)):
                # Allocate a local Vec to verify TLS RAII cleanup on fault
                tmp = [0] * 8
                d = 1
                if i == bad_idx:
                    d = 0
                tmp[0] = 42 // d
                out[i] = tmp[0] + i
            return len(out)
        """,
        mode="dev",
    )

    buf = array.array("q", [0] * 4096)
    with pytest.raises(RuntimeError, match="ZeroDivisionError"):
        mod.compute(buf, 3111)

    # Subsequent valid call must succeed on the same pool!
    buf2 = array.array("q", [0] * 4096)
    assert mod.compute(buf2, -1) == 4096
    assert buf2[0] == 42 and buf2[3111] == 42 + 3111


# ---------------------------------------------------------------------------
# 5. Multi-core speedup sanity check (when host has >= 2 cores)
# ---------------------------------------------------------------------------
def test_parallel_multicore_execution(tmp_path):
    src = """
        def main() -> int:
            n = 20000
            out = [0.0] * n
            for i in parallel(n):
                x = float(i) * 0.0001
                acc = 0.0
                for j in range(600):
                    acc = acc + sin(x + float(j) * 0.01) * cos(x - float(j) * 0.01)
                out[i] = acc
            # Deterministic checksum
            total = 0.0
            for i in range(n):
                total += out[i]
            print(int(total * 1000.0))
            return 0
    """
    pa_file = tmp_path / "bench.pa"
    pa_file.write_text(textwrap.dedent(src), encoding="utf-8")
    exe = compile_pa(str(pa_file), out=str(tmp_path / "bench"), mode="prod")

    def _run_best(threads: str, trials: int = 2) -> tuple[float, str]:
        env = os.environ.copy()
        env["PA_NUM_THREADS"] = threads
        best = float("inf")
        out = ""
        for _ in range(trials):
            t0 = time.perf_counter()
            r = subprocess.run([exe], capture_output=True, text=True, encoding="utf-8", env=env, check=True)
            best = min(best, time.perf_counter() - t0)
            out = r.stdout.strip()
        return best, out

    dt1, out1 = _run_best("1")
    dt4, out4 = _run_best("4")

    # Bit-identical result between 1 thread and 4 threads
    assert out1 == out4
    if (os.cpu_count() or 1) >= 2:
        assert dt4 < dt1, f"Expected parallel speedup: 1T={dt1:.3f}s vs 4T={dt4:.3f}s"
