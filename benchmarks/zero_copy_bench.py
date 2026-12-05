#!/usr/bin/env python3
"""Zero-Copy Boundary & High-Frequency Cross-Boundary Call Benchmark.

Reproducible benchmark comparing Pa (`--shared --mode prod`, LLVM -O2) against
conventional cross-boundary copying, NumPy, and Pure Python:

  1. 10M-Float Cross-Boundary Zero-Copy Scan:
     - Pa (`--shared`, `span[float]` via CPython Buffer Protocol / `PyBUF_READ` view):
       0 B inbound copy, direct pointer + length binding.
     - Sequence Unbox + Copy baseline (C `-O2` extension simulating `list[float]` /
       `Vec<f64>` cross-boundary deep copy via per-element unboxing into `malloc`):
       76.29 MiB (`10,000,000 * 8 B`) inbound copy.
     - Pure Python (iterating the same 10M-float contiguous `memoryview`).
     Metrics: total latency (ms), isolated process Peak RSS (MB), and Boundary Copy.

  2. 100k x 128-Float High-Frequency Stateful Calls:
     - 100,000 cross-boundary calls, each passing 128 `float64` samples through a
       stateful `if`/`elif`/`else` soft-clipping + running-drawdown filter.
     - Compares Pa (`--shared`) vs NumPy (vectorized `np.where` + `np.cumsum` +
       `np.maximum.accumulate`) vs Pure Python (`list[float]`).
     Metrics: total time (ms) and mean latency per call (`ns/call`).

Usage:
  python benchmarks/zero_copy_bench.py --mode prod --runs 3
"""

from __future__ import annotations

import argparse
import array
import importlib.util
import json
import math
import os
import platform
import resource
import shutil
import statistics
import subprocess
import sys
import sysconfig
import tempfile
import time
from pathlib import Path

N_SCAN = 10_000_000
SCAN_THRESH = 0.25
SCAN_BYTES = N_SCAN * 8
SCAN_MIB = SCAN_BYTES / (1024 * 1024)

HF_CALLS = 100_000
HF_LEN = 128
HF_LO = -0.35
HF_HI = 0.35

PA_KERNEL_SRC = """\
@export
def scan_threshold(xs: span[float], thresh: float) -> float:
    acc = 0.0
    state = 0.0
    for i in range(len(xs)):
        x = xs[i]
        if x > thresh:
            state = 0.75 * state + x
            acc += state
        elif x < -thresh:
            state = 0.5 * state - x
            acc -= 0.25 * state
        else:
            state = 0.9 * state
    return acc

@export
def stateful_filter(xs: span[float], lo: float, hi: float) -> float:
    acc = 0.0
    peak = 0.0
    max_dd = 0.0
    for i in range(len(xs)):
        x = xs[i]
        if x > hi:
            v = hi + 0.25 * (x - hi)
        elif x < lo:
            v = lo + 0.25 * (x - lo)
        else:
            v = x
        acc += v
        if acc > peak:
            peak = acc
        dd = peak - acc
        if dd > max_dd:
            max_dd = dd
    return max_dd
"""

# Conventional FFI baseline (-O2 C extension): simulates `list[float]` / `Vec<f64>`
# boundary extraction that allocates a fresh `double[n]` heap buffer (76.29 MiB)
# and unboxes each Python element via `PyObject_GetIter` + `PyFloat_AsDouble`
# before running the exact same native `-O2` loop.
COPY_BASELINE_C = r"""
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdlib.h>

static double run_scan_loop(const double *xs, Py_ssize_t n, double thresh) {
    double acc = 0.0;
    double state = 0.0;
    for (Py_ssize_t i = 0; i < n; i++) {
        double x = xs[i];
        if (x > thresh) {
            state = 0.75 * state + x;
            acc += state;
        } else if (x < -thresh) {
            state = 0.5 * state - x;
            acc -= 0.25 * state;
        } else {
            state = 0.9 * state;
        }
    }
    return acc;
}

static PyObject *py_scan_unbox_copy(PyObject *self, PyObject *args) {
    PyObject *seq = NULL;
    double thresh = 0.0;
    if (!PyArg_ParseTuple(args, "Od", &seq, &thresh)) {
        return NULL;
    }

    Py_ssize_t n = PyObject_Length(seq);
    if (n < 0) {
        return NULL;
    }

    double *buf = (double *)malloc((size_t)n * sizeof(double));
    if (!buf) {
        return PyErr_NoMemory();
    }

    if (PyList_CheckExact(seq)) {
        for (Py_ssize_t i = 0; i < n; i++) {
            double v = PyFloat_AsDouble(PyList_GET_ITEM(seq, i));
            if (v == -1.0 && PyErr_Occurred()) {
                free(buf);
                return NULL;
            }
            buf[i] = v;
        }
    } else {
        PyObject *it = PyObject_GetIter(seq);
        if (!it) {
            free(buf);
            return NULL;
        }
        Py_ssize_t idx = 0;
        PyObject *item = NULL;
        while ((item = PyIter_Next(it)) != NULL) {
            double v = PyFloat_AsDouble(item);
            Py_DECREF(item);
            if (v == -1.0 && PyErr_Occurred()) {
                Py_DECREF(it);
                free(buf);
                return NULL;
            }
            if (idx < n) {
                buf[idx++] = v;
            }
        }
        Py_DECREF(it);
        if (PyErr_Occurred()) {
            free(buf);
            return NULL;
        }
        n = idx;
    }

    double res = run_scan_loop(buf, n, thresh);
    free(buf);
    return PyFloat_FromDouble(res);
}

static PyMethodDef CopyMethods[] = {
    {"scan_threshold_copy", py_scan_unbox_copy, METH_VARARGS,
     "Per-element unboxing copy into malloc(n * 8) + native -O2 scan."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef copymodule = {
    PyModuleDef_HEAD_INIT,
    "copy_baseline",
    NULL,
    -1,
    CopyMethods
};

PyMODINIT_FUNC PyInit_copy_baseline(void) {
    return PyModule_Create(&copymodule);
}
"""


def load_ext(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to load extension {name} from {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def scan_threshold_python(xs, thresh: float) -> float:
    acc = 0.0
    state = 0.0
    neg_thresh = -thresh
    for x in xs:
        if x > thresh:
            state = 0.75 * state + x
            acc += state
        elif x < neg_thresh:
            state = 0.5 * state - x
            acc -= 0.25 * state
        else:
            state = 0.9 * state
    return acc


def stateful_filter_python(xs, lo: float, hi: float) -> float:
    acc = 0.0
    peak = 0.0
    max_dd = 0.0
    for x in xs:
        if x > hi:
            v = hi + 0.25 * (x - hi)
        elif x < lo:
            v = lo + 0.25 * (x - lo)
        else:
            v = x
        acc += v
        if acc > peak:
            peak = acc
        dd = peak - acc
        if dd > max_dd:
            max_dd = dd
    return max_dd


def stateful_filter_numpy(np_mod, xs, lo: float, hi: float) -> float:
    v = np_mod.where(
        xs > hi,
        hi + 0.25 * (xs - hi),
        np_mod.where(xs < lo, lo + 0.25 * (xs - lo), xs),
    )
    cs = np_mod.cumsum(v)
    peak = np_mod.maximum.accumulate(np_mod.maximum(cs, 0.0))
    return float(np_mod.max(peak - cs))


def generate_scan_fixture(path: Path, n: int) -> None:
    """Write deterministic float64 test data (sin/cos wave) to a raw binary file."""
    import numpy as np

    idx = np.arange(n, dtype=np.float64)
    data = np.sin(idx * 0.0013) * 0.65 + np.cos(idx * 0.0007) * 0.35
    data = np.ascontiguousarray(data, dtype=np.float64)
    data.tofile(str(path))


def build_artifacts(build_dir: Path, mode: str) -> tuple[Path, Path]:
    pa_src = build_dir / "zc_kernel.pa"
    pa_src.write_text(PA_KERNEL_SRC, encoding="utf-8")
    pa_so = build_dir / "zc_kernel.so"

    venv_bin = str(Path(sys.executable).parent)
    env = os.environ.copy()
    env["PATH"] = f"{venv_bin}:{env.get('PATH', '')}"
    pac_bin = shutil.which("pac", path=env["PATH"])
    if not pac_bin:
        raise RuntimeError("`pac` binary not found in PATH")

    subprocess.run(
        [pac_bin, "build", "--shared", "--mode", mode, str(pa_src), "-o", str(pa_so)],
        check=True,
        env=env,
        capture_output=True,
        text=True,
    )

    c_src = build_dir / "copy_baseline.c"
    c_src.write_text(COPY_BASELINE_C, encoding="utf-8")
    copy_so = build_dir / "copy_baseline.so"

    cc = shutil.which("gcc") or shutil.which("clang") or shutil.which("cc")
    if not cc:
        raise RuntimeError("C compiler (gcc/clang) not found for copy baseline")
    inc = sysconfig.get_paths()["include"]
    subprocess.run(
        [cc, "-O2", "-shared", "-fPIC", f"-I{inc}", str(c_src), "-o", str(copy_so)],
        check=True,
        capture_output=True,
        text=True,
    )
    return pa_so, copy_so


def _peak_rss_mb() -> float:
    """Return accurate process Peak RSS (MiB) via VmHWM on Linux, ru_maxrss elsewhere."""
    status = Path("/proc/self/status")
    if status.exists():
        for line in status.read_text(encoding="utf-8").splitlines():
            if line.startswith("VmHWM:"):
                kb = int(line.split()[1])
                return kb / 1024.0
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return rss / (1024.0 * 1024.0)
    return rss / 1024.0


def _load_list_streaming(data_file: Path, n: int) -> list[float]:
    """Load `n` float64s into a Python list in 64k chunks without holding an 80 MB array."""
    out: list[float] = []
    chunk = 65_536
    rem = n
    with open(data_file, "rb") as f:
        while rem > 0:
            take = min(chunk, rem)
            tmp = array.array("d")
            tmp.fromfile(f, take)
            out.extend(tmp)
            rem -= take
    return out


def _load_buffer_zero_temp(data_file: Path, n: int) -> tuple[bytearray, memoryview]:
    """Load `n` float64s into a single contiguous buffer with zero temporary copy."""
    raw = bytearray(n * 8)
    with open(data_file, "rb") as f:
        nread = f.readinto(raw)
        if nread != n * 8:
            raise RuntimeError(f"Short read: expected {n * 8} bytes, got {nread}")
    return raw, memoryview(raw).cast("d")


def run_scan_worker(impl: str, data_file: Path, ext_path: Path | None) -> dict:
    """Executed inside an isolated subprocess to measure clean Peak RSS & latency."""
    if impl == "copy_list":
        assert ext_path is not None
        mod = load_ext("copy_baseline", ext_path)
        xs_list = _load_list_streaming(data_file, N_SCAN)
        t0 = time.perf_counter()
        res = mod.scan_threshold_copy(xs_list, SCAN_THRESH)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
    else:
        _raw, mv = _load_buffer_zero_temp(data_file, N_SCAN)

        if impl == "pa":
            assert ext_path is not None
            mod = load_ext("zc_kernel", ext_path)
            t0 = time.perf_counter()
            res = mod.scan_threshold(mv, SCAN_THRESH)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        elif impl == "copy_seq":
            assert ext_path is not None
            mod = load_ext("copy_baseline", ext_path)
            t0 = time.perf_counter()
            res = mod.scan_threshold_copy(mv, SCAN_THRESH)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        elif impl == "python":
            t0 = time.perf_counter()
            res = scan_threshold_python(mv, SCAN_THRESH)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        else:
            raise ValueError(f"Unknown impl: {impl}")

    return {
        "impl": impl,
        "elapsed_ms": elapsed_ms,
        "peak_rss_mb": _peak_rss_mb(),
        "result": float(res),
    }


def benchmark_scan(
    pa_so: Path,
    copy_so: Path,
    data_file: Path,
    runs: int,
) -> dict:
    script = Path(__file__).resolve()
    specs = [
        ("pa", pa_so, 0.0),
        ("copy_seq", copy_so, SCAN_MIB),
        ("copy_list", copy_so, SCAN_MIB),
        ("python", None, 0.0),
    ]
    out: dict[str, dict] = {}
    ref_result: float | None = None

    for impl, ext_path, copy_mb in specs:
        times: list[float] = []
        rss_vals: list[float] = []
        results: list[float] = []
        for _ in range(runs):
            cmd = [
                sys.executable,
                str(script),
                "--worker",
                impl,
                "--data-file",
                str(data_file),
            ]
            if ext_path is not None:
                cmd.extend(["--ext-path", str(ext_path)])
            proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
            rec = json.loads(proc.stdout.strip())
            times.append(rec["elapsed_ms"])
            rss_vals.append(rec["peak_rss_mb"])
            results.append(rec["result"])

        if ref_result is None:
            ref_result = results[0]
        else:
            diff = abs(results[0] - ref_result)
            rel = diff / max(1.0, abs(ref_result))
            if rel > 1e-9:
                raise AssertionError(
                    f"Differential verification failed for {impl}: "
                    f"got {results[0]!r}, expected {ref_result!r} (rel={rel:.3e})"
                )

        out[impl] = {
            "median_ms": statistics.median(times),
            "all_ms": times,
            "median_peak_rss_mb": statistics.median(rss_vals),
            "all_peak_rss_mb": rss_vals,
            "boundary_copy_mb": copy_mb,
            "result": results[0],
        }
    return out


def benchmark_high_freq(pa_so: Path, runs: int) -> dict:
    import numpy as np

    pa_mod = load_ext("zc_kernel", pa_so)

    # 64 distinct 128-float frames to prevent degenerate branch caching.
    rng = np.random.default_rng(42)
    frames_np = [
        np.ascontiguousarray(rng.normal(0.0, 0.5, size=HF_LEN), dtype=np.float64)
        for _ in range(64)
    ]
    frames_py = [f.tolist() for f in frames_np]

    # Differential verification on all 64 frames before timing.
    for f_np, f_py in zip(frames_np, frames_py):
        r_pa = pa_mod.stateful_filter(f_np, HF_LO, HF_HI)
        r_np = stateful_filter_numpy(np, f_np, HF_LO, HF_HI)
        r_py = stateful_filter_python(f_py, HF_LO, HF_HI)
        if abs(r_pa - r_np) > 1e-9 or abs(r_pa - r_py) > 1e-9:
            raise AssertionError(
                f"High-frequency filter mismatch: pa={r_pa}, np={r_np}, py={r_py}"
            )

    # Warmup
    for i in range(1000):
        idx = i & 63
        pa_mod.stateful_filter(frames_np[idx], HF_LO, HF_HI)
        stateful_filter_numpy(np, frames_np[idx], HF_LO, HF_HI)
        stateful_filter_python(frames_py[idx], HF_LO, HF_HI)

    def run_pa() -> tuple[float, float]:
        fn = pa_mod.stateful_filter
        acc = 0.0
        t0 = time.perf_counter()
        for i in range(HF_CALLS):
            acc += fn(frames_np[i & 63], HF_LO, HF_HI)
        return (time.perf_counter() - t0) * 1000.0, acc

    def run_np() -> tuple[float, float]:
        fn = stateful_filter_numpy
        acc = 0.0
        t0 = time.perf_counter()
        for i in range(HF_CALLS):
            acc += fn(np, frames_np[i & 63], HF_LO, HF_HI)
        return (time.perf_counter() - t0) * 1000.0, acc

    def run_py() -> tuple[float, float]:
        fn = stateful_filter_python
        acc = 0.0
        t0 = time.perf_counter()
        for i in range(HF_CALLS):
            acc += fn(frames_py[i & 63], HF_LO, HF_HI)
        return (time.perf_counter() - t0) * 1000.0, acc

    results: dict[str, dict] = {}
    ref_acc: float | None = None
    for name, runner in [("pa", run_pa), ("numpy", run_np), ("python", run_py)]:
        times: list[float] = []
        acc_val = 0.0
        for _ in range(runs):
            dt_ms, acc_val = runner()
            times.append(dt_ms)
        if ref_acc is None:
            ref_acc = acc_val
        elif abs(acc_val - ref_acc) / max(1.0, abs(ref_acc)) > 1e-9:
            raise AssertionError(
                f"Aggregate checksum mismatch for {name}: {acc_val} vs {ref_acc}"
            )
        med_ms = statistics.median(times)
        ns_per_call = (med_ms * 1_000_000.0) / HF_CALLS
        results[name] = {
            "median_ms": med_ms,
            "all_ms": times,
            "ns_per_call": ns_per_call,
            "checksum": acc_val,
        }
    return results


def print_summary(report: dict) -> None:
    meta = report["meta"]
    scan = report["scan_10m"]
    hf = report["high_freq_100k"]

    print(
        f"Environment: {meta['platform']} | Python {meta['python']} | "
        f"NumPy {meta['numpy']} | mode={meta['mode']} | {meta['runs']}x median"
    )
    print()
    print("=== 1. 10M-Float Cross-Boundary Zero-Copy Scan (80,000,000 B = 76.29 MiB) ===")
    pa_ms = scan["pa"]["median_ms"]
    for label, key in [
        ("Pa (--shared, span[float] zero-copy)", "pa"),
        ("Seq Unbox + Copy (buffer -> malloc 76.29 MB)", "copy_seq"),
        ("List Unbox + Copy (list -> malloc 76.29 MB)", "copy_list"),
        ("Pure Python (for x in memoryview)", "python"),
    ]:
        r = scan[key]
        ratio = r["median_ms"] / pa_ms
        copy_str = "0 B" if r["boundary_copy_mb"] == 0.0 else f"{r['boundary_copy_mb']:.2f} MB"
        print(
            f"  {label:<46} "
            f"{r['median_ms']:8.2f} ms ({ratio:5.1f}x) | "
            f"Peak RSS: {r['median_peak_rss_mb']:6.2f} MB | "
            f"Boundary Copy: {copy_str}"
        )

    print()
    print("=== 2. 100k x 128-Float High-Frequency Stateful Calls (if/elif/else + drawdown) ===")
    pa_hf = hf["pa"]["median_ms"]
    for label, key in [
        ("Pa (--shared, span[float])", "pa"),
        ("NumPy (vectorized np.where + cumsum)", "numpy"),
        ("Pure Python (list[float])", "python"),
    ]:
        r = hf[key]
        ratio = r["median_ms"] / pa_hf
        print(
            f"  {label:<40} "
            f"{r['median_ms']:8.2f} ms ({ratio:5.1f}x) | "
            f"{r['ns_per_call']:9.1f} ns/call"
        )


def main() -> int:
    ap = argparse.ArgumentParser(description="Pa zero-copy boundary & high-frequency call benchmark")
    ap.add_argument("--mode", choices=["dev", "prod"], default="prod")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--json", dest="json_out", type=Path, default=None)
    # Internal worker mode for isolated Peak RSS measurement
    ap.add_argument("--worker", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--gen-fixture", type=Path, default=None, help=argparse.SUPPRESS)
    ap.add_argument("--data-file", type=Path, default=None, help=argparse.SUPPRESS)
    ap.add_argument("--ext-path", type=Path, default=None, help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args.gen_fixture is not None:
        generate_scan_fixture(args.gen_fixture, N_SCAN)
        return 0

    if args.worker is not None:
        assert args.data_file is not None
        rec = run_scan_worker(args.worker, args.data_file, args.ext_path)
        print(json.dumps(rec))
        return 0

    script = Path(__file__).resolve()
    with tempfile.TemporaryDirectory(prefix="pa_zc_bench_") as tmp:
        tmp_path = Path(tmp)
        pa_so, copy_so = build_artifacts(tmp_path, args.mode)
        data_file = tmp_path / "scan_10m.bin"
        # Generate fixture in a subprocess so parent stays lightweight before worker forks
        subprocess.run(
            [sys.executable, str(script), "--gen-fixture", str(data_file)],
            check=True,
        )

        scan = benchmark_scan(pa_so, copy_so, data_file, args.runs)
        hf = benchmark_high_freq(pa_so, args.runs)

    import numpy as np

    report = {
        "meta": {
            "platform": f"{platform.system()} {platform.machine()}",
            "python": platform.python_version(),
            "numpy": np.__version__,
            "mode": args.mode,
            "runs": args.runs,
            "scan_elements": N_SCAN,
            "scan_mib": round(SCAN_MIB, 2),
            "hf_calls": HF_CALLS,
            "hf_elements": HF_LEN,
        },
        "scan_10m": scan,
        "high_freq_100k": hf,
    }
    print_summary(report)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
