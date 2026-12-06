#!/usr/bin/env python3
"""End-to-End .pa -> .paw Benchmark: NumPy Zero-Copy (DLPack / PyBUF_READ) & SQLite Batch Pipeline.

Reproducible benchmark compiled with `pac build --mode prod` (LLVM -O2, PA_DEEP_CHECKS=0):

  1. Workload A — 10M-Float `.pa -> NumPy` Zero-Copy Percentile (`80,000,000 B = 76.29 MiB`):
     - `.pa` natively allocates and fills 10,000,000 `float64` samples, then crosses into `.paw`
       to compute `np.percentile(arr, 95.0)`:
       a) `Pa Zero-Copy (PaBuffer -> np.from_dlpack)`: 0 B cross-boundary copy
          (verified `arr.ctypes.data == xs.ptr` and read-only view).
       b) `Buffer Deep-Copy Baseline (memcpy 76.29 MB)`: `np.from_dlpack(xs, copy=True)`
          simulating a full 76.29 MiB boundary memcpy before percentile.
       c) `Sequence Boxing Baseline (PyList -> np.asarray)`: compiled C `-O2` helper boxing
          the 10M native `double` values into a `PyList` of `PyFloat`s, followed by
          `np.asarray(py_list)` and `np.percentile`.
     - Metrics: total time (ms), extra cross-boundary copy volume, isolated Peak RSS (`VmHWM`).

  2. Workload B — 1M-Record End-to-End Data Pipeline (`.pa` Filter -> NumPy -> SQLite Batch):
     - Follows the `.paw` batching principle (single boundary crossing, never calling `.paw`
       inside a loop): filters and calibrates 1,000,000 stateful telemetry samples, passes the
       filtered `ids: span[i64]` & `scores: span[f64]` zero-copy to `.paw`, computes
       `p50 / p95 / p99` in NumPy via `np.from_dlpack`, and batch-inserts all valid rows into
       an in-memory SQLite database inside a single transaction (`executemany` over `memoryview`).
     - Compares `Pa (.pa + .paw NumPy/SQLite)` vs `Pure Python (list + NumPy + SQLite)` on
       end-to-end total time (ms) and isolated Peak RSS (`VmHWM`).

All implementations are differential-verified (exact counts/sums and `Delta < 1e-9` on floats).

Usage:
  python benchmarks/paw_interop_bench.py --mode prod --runs 3
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import shutil
import sqlite3
import statistics
import subprocess
import sys
import sysconfig
import tempfile
import time
from pathlib import Path

N_WORKLOAD_A = 10_000_000
WORKLOAD_A_BYTES = N_WORKLOAD_A * 8
WORKLOAD_A_MIB = WORKLOAD_A_BYTES / (1024 * 1024)

N_WORKLOAD_B = 1_000_000

# ---------------------------------------------------------------------------
# Compiled C -O2 helper for Workload A Sequence Boxing Baseline:
# fastest possible native double[n] -> PyList[float] conversion.
# ---------------------------------------------------------------------------
BOX_HELPER_C = r"""
#define PY_SSIZE_T_CLEAN
#include <Python.h>

static PyObject *py_box_f64_to_list(PyObject *self, PyObject *arg) {
    Py_buffer view;
    if (PyObject_GetBuffer(arg, &view, PyBUF_SIMPLE) < 0) {
        return NULL;
    }
    Py_ssize_t n = view.len / (Py_ssize_t)sizeof(double);
    const double *src = (const double *)view.buf;
    PyObject *lst = PyList_New(n);
    if (!lst) {
        PyBuffer_Release(&view);
        return NULL;
    }
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *f = PyFloat_FromDouble(src[i]);
        if (!f) {
            Py_DECREF(lst);
            PyBuffer_Release(&view);
            return NULL;
        }
        PyList_SET_ITEM(lst, i, f);
    }
    PyBuffer_Release(&view);
    return lst;
}

static PyMethodDef BoxMethods[] = {
    {"box_f64_to_list", py_box_f64_to_list, METH_O,
     "Box a contiguous float64 buffer into a Python list of floats (C -O2)."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef boxmodule = {
    PyModuleDef_HEAD_INIT,
    "box_helper",
    NULL,
    -1,
    BoxMethods
};

PyMODINIT_FUNC PyInit_box_helper(void) {
    return PyModule_Create(&boxmodule);
}
"""

# ---------------------------------------------------------------------------
# Workload A: .pa + .paw sources (10M-float native fill -> .paw NumPy p95)
# ---------------------------------------------------------------------------
WORKLOAD_A_PA = """\
import paw_a

def fill_samples(xs, n):
    state = 1234567
    inv_m = 1.0 / 2147483647.0
    for i in range(n):
        state = (state * 48271) % 2147483647
        xs[i] = float(state) * inv_m * 1000.0 - 500.0
    return n

def main() -> int:
    n = 10000000
    case_id = paw_a.begin_case()
    xs = [0.0] * n
    fill_samples(mut(xs), n)
    p95 = 0.0
    if case_id == 0:
        p95 = paw_a.p95_dlpack(xs)
    elif case_id == 1:
        p95 = paw_a.p95_deepcopy(xs)
    else:
        p95 = paw_a.p95_pylist(xs)
    paw_a.finish_case(p95)
    return 0
"""

WORKLOAD_A_PAW = """\
import importlib.util
import json
import os
import resource
import sys
import time
from pathlib import Path
import numpy as np

_STATE = {"t0": 0.0, "t_enter": 0.0, "box_mod": None}


def _peak_rss_mb() -> float:
    status = Path("/proc/self/status")
    if status.exists():
        for line in status.read_text(encoding="utf-8").splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) / 1024.0
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return rss / (1024.0 * 1024.0)
    return rss / 1024.0


def begin_case() -> int:
    case_id = int(os.environ.get("PA_BENCH_CASE", "0"))
    # Warm up NumPy percentile dispatch before timing
    _ = float(np.percentile(np.arange(16, dtype=np.float64), 95.0))
    if case_id == 2:
        box_path = os.environ["PA_BOX_HELPER_SO"]
        spec = importlib.util.spec_from_file_location("box_helper", box_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _STATE["box_mod"] = mod
    _STATE["t0"] = time.perf_counter()
    return case_id


def p95_dlpack(xs: span[f64]) -> f64:
    _STATE["t_enter"] = time.perf_counter()
    arr = np.from_dlpack(xs)
    assert arr.ctypes.data == xs.ptr, "Expected zero-copy DLPack pointer match"
    assert not arr.flags.writeable, "Expected read-only PaBuffer DLPack view"
    return float(np.percentile(arr, 95.0))


def p95_deepcopy(xs: span[f64]) -> f64:
    _STATE["t_enter"] = time.perf_counter()
    arr = np.from_dlpack(xs, copy=True)
    assert arr.ctypes.data != xs.ptr, "Expected independent deep-copied buffer"
    return float(np.percentile(arr, 95.0))


def p95_pylist(xs: span[f64]) -> f64:
    _STATE["t_enter"] = time.perf_counter()
    py_list = _STATE["box_mod"].box_f64_to_list(xs)
    arr = np.asarray(py_list, dtype=np.float64)
    return float(np.percentile(arr, 95.0))


def finish_case(p95: f64) -> void:
    t_end = time.perf_counter()
    t0 = _STATE["t0"]
    t_enter = _STATE["t_enter"]
    rec = {
        "elapsed_ms": (t_end - t0) * 1000.0,
        "fill_ms": (t_enter - t0) * 1000.0,
        "cross_and_p95_ms": (t_end - t_enter) * 1000.0,
        "peak_rss_mb": _peak_rss_mb(),
        "p95": float(p95),
    }
    print(json.dumps(rec), flush=True)
"""

# ---------------------------------------------------------------------------
# Workload B: .pa + .paw sources (1M filter -> NumPy quantiles -> SQLite batch)
# ---------------------------------------------------------------------------
WORKLOAD_B_PA = """\
import paw_b

def calibrate(raw, ema):
    delta = raw - ema
    if delta > 120.0:
        return ema + 120.0 + 0.25 * (delta - 120.0)
    if delta < -120.0:
        return ema - 120.0 + 0.25 * (delta + 120.0)
    return raw

def filter_telemetry(n, ids, scores):
    state = 9876543
    ema = 0.0
    inv_m = 1.0 / 2147483647.0
    for i in range(n):
        state = (state * 48271) % 2147483647
        raw = float(state) * inv_m * 1000.0 - 500.0
        ema = 0.85 * ema + 0.15 * raw
        if raw > -180.0 and raw < 420.0:
            score = calibrate(raw, ema)
            if score > 200.0:
                ids.append(i)
                scores.append(score)
    return len(ids)

def main() -> int:
    n = 1000000
    paw_b.begin_pipeline()
    ids = []
    scores = []
    filter_telemetry(n, mut(ids), mut(scores))
    paw_b.aggregate_and_persist(ids, scores)
    return 0
"""

WORKLOAD_B_PAW = """\
import json
import resource
import sqlite3
import sys
import time
from pathlib import Path
import numpy as np

_STATE = {"t0": 0.0}


def _peak_rss_mb() -> float:
    status = Path("/proc/self/status")
    if status.exists():
        for line in status.read_text(encoding="utf-8").splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) / 1024.0
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return rss / (1024.0 * 1024.0)
    return rss / 1024.0


def begin_pipeline() -> void:
    # Warm up NumPy & SQLite before timing
    _ = np.percentile(np.arange(16, dtype=np.float64), [50.0, 95.0, 99.0])
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE _w (x INTEGER)")
    c.close()
    _STATE["t0"] = time.perf_counter()


def aggregate_and_persist(ids: span[i64], scores: span[f64]) -> void:
    t_after_filter = time.perf_counter()

    # 1. Zero-copy PaBuffer -> NumPy DLPack view for percentile aggregation
    arr = np.from_dlpack(scores)
    assert arr.ctypes.data == scores.ptr, "Expected zero-copy DLPack pointer match"
    assert not arr.flags.writeable, "Expected read-only PaBuffer DLPack view"
    q = np.percentile(arr, [50.0, 95.0, 99.0])
    p50, p95, p99 = float(q[0]), float(q[1]), float(q[2])
    t_after_numpy = time.perf_counter()

    # 2. Single-transaction SQLite batch insert via zero-copy memoryview
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA synchronous = OFF")
    conn.execute("PRAGMA journal_mode = MEMORY")
    conn.execute("CREATE TABLE telemetry (rec_id INTEGER NOT NULL, score REAL NOT NULL)")
    conn.execute(
        "CREATE TABLE summary (valid_count INTEGER, p50 REAL, p95 REAL, p99 REAL)"
    )
    mv_ids = memoryview(ids)
    mv_scores = memoryview(scores)
    with conn:
        conn.executemany(
            "INSERT INTO telemetry (rec_id, score) VALUES (?, ?)",
            zip(mv_ids, mv_scores),
        )
        conn.execute(
            "INSERT INTO summary VALUES (?, ?, ?, ?)",
            (len(ids), p50, p95, p99),
        )
    mv_ids.release()
    mv_scores.release()
    t_after_sqlite = time.perf_counter()

    cnt, sum_id, sum_score = conn.execute(
        "SELECT COUNT(*), SUM(rec_id), SUM(score) FROM telemetry"
    ).fetchone()
    conn.close()

    t0 = _STATE["t0"]
    rec = {
        "elapsed_ms": (t_after_sqlite - t0) * 1000.0,
        "filter_ms": (t_after_filter - t0) * 1000.0,
        "numpy_ms": (t_after_numpy - t_after_filter) * 1000.0,
        "sqlite_ms": (t_after_sqlite - t_after_numpy) * 1000.0,
        "peak_rss_mb": _peak_rss_mb(),
        "valid_count": int(cnt),
        "sum_id": int(sum_id),
        "sum_score": float(sum_score),
        "p50": p50,
        "p95": p95,
        "p99": p99,
    }
    print(json.dumps(rec), flush=True)
"""


def _peak_rss_mb() -> float:
    status = Path("/proc/self/status")
    if status.exists():
        for line in status.read_text(encoding="utf-8").splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) / 1024.0
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return rss / (1024.0 * 1024.0)
    return rss / 1024.0


def run_workload_b_python_worker() -> dict:
    """Isolated Pure Python (list + NumPy + SQLite) worker for Workload B."""
    import numpy as np

    # Identical warmup before timing
    _ = np.percentile(np.arange(16, dtype=np.float64), [50.0, 95.0, 99.0])
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE _w (x INTEGER)")
    c.close()

    t0 = time.perf_counter()

    # Stage 1: Pure Python stateful filter & calibration over 1M records
    ids: list[int] = []
    scores: list[float] = []
    state = 9876543
    ema = 0.0
    inv_m = 1.0 / 2147483647.0
    ids_append = ids.append
    scores_append = scores.append
    for i in range(N_WORKLOAD_B):
        state = (state * 48271) % 2147483647
        raw = float(state) * inv_m * 1000.0 - 500.0
        ema = 0.85 * ema + 0.15 * raw
        if -180.0 < raw < 420.0:
            delta = raw - ema
            if delta > 120.0:
                score = ema + 120.0 + 0.25 * (delta - 120.0)
            elif delta < -120.0:
                score = ema - 120.0 + 0.25 * (delta + 120.0)
            else:
                score = raw
            if score > 200.0:
                ids_append(i)
                scores_append(score)

    t_after_filter = time.perf_counter()

    # Stage 2: Python list -> NumPy array + percentile aggregation
    arr = np.asarray(scores, dtype=np.float64)
    q = np.percentile(arr, [50.0, 95.0, 99.0])
    p50, p95, p99 = float(q[0]), float(q[1]), float(q[2])
    t_after_numpy = time.perf_counter()

    # Stage 3: Single-transaction SQLite batch insert
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA synchronous = OFF")
    conn.execute("PRAGMA journal_mode = MEMORY")
    conn.execute("CREATE TABLE telemetry (rec_id INTEGER NOT NULL, score REAL NOT NULL)")
    conn.execute(
        "CREATE TABLE summary (valid_count INTEGER, p50 REAL, p95 REAL, p99 REAL)"
    )
    with conn:
        conn.executemany(
            "INSERT INTO telemetry (rec_id, score) VALUES (?, ?)",
            zip(ids, scores),
        )
        conn.execute(
            "INSERT INTO summary VALUES (?, ?, ?, ?)",
            (len(ids), p50, p95, p99),
        )
    t_after_sqlite = time.perf_counter()

    cnt, sum_id, sum_score = conn.execute(
        "SELECT COUNT(*), SUM(rec_id), SUM(score) FROM telemetry"
    ).fetchone()
    conn.close()

    return {
        "elapsed_ms": (t_after_sqlite - t0) * 1000.0,
        "filter_ms": (t_after_filter - t0) * 1000.0,
        "numpy_ms": (t_after_numpy - t_after_filter) * 1000.0,
        "sqlite_ms": (t_after_sqlite - t_after_numpy) * 1000.0,
        "peak_rss_mb": _peak_rss_mb(),
        "valid_count": int(cnt),
        "sum_id": int(sum_id),
        "sum_score": float(sum_score),
        "p50": p50,
        "p95": p95,
        "p99": p99,
    }


def _find_pac(env: dict[str, str]) -> str:
    pac_bin = shutil.which("pac", path=env["PATH"])
    if not pac_bin:
        raise RuntimeError("`pac` binary not found in PATH")
    return pac_bin


def _run_checked(cmd: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command failed (rc={proc.returncode}): {' '.join(cmd)}\n"
            f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
        )
    return proc


def build_artifacts(build_dir: Path, mode: str) -> tuple[Path, Path, Path]:
    venv_bin = str(Path(sys.executable).parent)
    env = os.environ.copy()
    env["PATH"] = f"{venv_bin}:{env.get('PATH', '')}"
    pac_bin = _find_pac(env)

    # 1. Build Workload A standalone .pa binary + embedded paw_a.paw
    dir_a = build_dir / "wa"
    dir_a.mkdir(parents=True, exist_ok=True)
    (dir_a / "paw_a.paw").write_text(WORKLOAD_A_PAW, encoding="utf-8")
    wa_src = dir_a / "workload_a.pa"
    wa_src.write_text(WORKLOAD_A_PA, encoding="utf-8")
    wa_bin = dir_a / "workload_a"
    _run_checked(
        [pac_bin, "build", "--mode", mode, str(wa_src), "-o", str(wa_bin)],
        env=env,
    )

    # 2. Build Workload B standalone .pa binary + embedded paw_b.paw
    dir_b = build_dir / "wb"
    dir_b.mkdir(parents=True, exist_ok=True)
    (dir_b / "paw_b.paw").write_text(WORKLOAD_B_PAW, encoding="utf-8")
    wb_src = dir_b / "workload_b.pa"
    wb_src.write_text(WORKLOAD_B_PA, encoding="utf-8")
    wb_bin = dir_b / "workload_b"
    _run_checked(
        [pac_bin, "build", "--mode", mode, str(wb_src), "-o", str(wb_bin)],
        env=env,
    )

    # 3. Compile C -O2 helper for Workload A Sequence Boxing Baseline
    c_src = build_dir / "box_helper.c"
    c_src.write_text(BOX_HELPER_C, encoding="utf-8")
    box_so = build_dir / "box_helper.so"
    cc = shutil.which("gcc") or shutil.which("clang") or shutil.which("cc")
    if not cc:
        raise RuntimeError("C compiler (gcc/clang) not found for boxing baseline")
    inc = sysconfig.get_paths()["include"]
    _run_checked(
        [cc, "-O2", "-shared", "-fPIC", f"-I{inc}", str(c_src), "-o", str(box_so)],
    )
    return wa_bin, wb_bin, box_so


def _assert_close(label: str, got: float, expected: float, tol: float = 1e-9) -> None:
    diff = abs(got - expected)
    rel = diff / max(1.0, abs(expected))
    if rel > tol:
        raise AssertionError(
            f"Differential verification failed ({label}): got {got!r}, expected {expected!r} (rel={rel:.3e})"
        )


def benchmark_workload_a(wa_bin: Path, box_so: Path, runs: int) -> dict:
    cases = [
        ("pa_dlpack", 0, "0 B"),
        ("buffer_deepcopy", 1, f"{WORKLOAD_A_MIB:.2f} MB"),
        ("seq_boxing", 2, f"{WORKLOAD_A_MIB:.2f} MB + PyList"),
    ]
    out: dict[str, dict] = {}
    ref_p95: float | None = None

    for key, case_id, copy_label in cases:
        times: list[float] = []
        cross_times: list[float] = []
        fill_times: list[float] = []
        rss_vals: list[float] = []
        p95_vals: list[float] = []

        env = os.environ.copy()
        env["PA_BENCH_CASE"] = str(case_id)
        env["PA_BOX_HELPER_SO"] = str(box_so)

        for _ in range(runs):
            proc = subprocess.run(
                [str(wa_bin)],
                check=True,
                env=env,
                capture_output=True,
                text=True,
            )
            rec = json.loads(proc.stdout.strip().splitlines()[-1])
            times.append(rec["elapsed_ms"])
            cross_times.append(rec["cross_and_p95_ms"])
            fill_times.append(rec["fill_ms"])
            rss_vals.append(rec["peak_rss_mb"])
            p95_vals.append(rec["p95"])

        if ref_p95 is None:
            ref_p95 = p95_vals[0]
        else:
            _assert_close(f"workload_a.{key}.p95", p95_vals[0], ref_p95)

        out[key] = {
            "median_ms": statistics.median(times),
            "all_ms": times,
            "median_fill_ms": statistics.median(fill_times),
            "median_cross_and_p95_ms": statistics.median(cross_times),
            "median_peak_rss_mb": statistics.median(rss_vals),
            "all_peak_rss_mb": rss_vals,
            "boundary_copy": copy_label,
            "p95": p95_vals[0],
        }
    return out


def benchmark_workload_b(wb_bin: Path, runs: int) -> dict:
    script = Path(__file__).resolve()
    specs = [
        ("pa_paw", [str(wb_bin)]),
        ("pure_python", [sys.executable, str(script), "--worker-b-python"]),
    ]
    out: dict[str, dict] = {}
    ref: dict | None = None

    for key, cmd in specs:
        times: list[float] = []
        filter_times: list[float] = []
        numpy_times: list[float] = []
        sqlite_times: list[float] = []
        rss_vals: list[float] = []
        last_rec: dict = {}

        for _ in range(runs):
            proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
            rec = json.loads(proc.stdout.strip().splitlines()[-1])
            times.append(rec["elapsed_ms"])
            filter_times.append(rec["filter_ms"])
            numpy_times.append(rec["numpy_ms"])
            sqlite_times.append(rec["sqlite_ms"])
            rss_vals.append(rec["peak_rss_mb"])
            last_rec = rec

        if ref is None:
            ref = last_rec
        else:
            if last_rec["valid_count"] != ref["valid_count"]:
                raise AssertionError(
                    f"Workload B valid_count mismatch: {last_rec['valid_count']} vs {ref['valid_count']}"
                )
            if last_rec["sum_id"] != ref["sum_id"]:
                raise AssertionError(
                    f"Workload B sum_id mismatch: {last_rec['sum_id']} vs {ref['sum_id']}"
                )
            for field in ("sum_score", "p50", "p95", "p99"):
                _assert_close(f"workload_b.{key}.{field}", last_rec[field], ref[field])

        out[key] = {
            "median_ms": statistics.median(times),
            "all_ms": times,
            "median_filter_ms": statistics.median(filter_times),
            "median_numpy_ms": statistics.median(numpy_times),
            "median_sqlite_ms": statistics.median(sqlite_times),
            "median_peak_rss_mb": statistics.median(rss_vals),
            "all_peak_rss_mb": rss_vals,
            "valid_count": last_rec["valid_count"],
            "p50": last_rec["p50"],
            "p95": last_rec["p95"],
            "p99": last_rec["p99"],
        }
    return out


def print_markdown_summary(report: dict) -> None:
    meta = report["meta"]
    wa = report["workload_a_10m_dlpack"]
    wb = report["workload_b_1m_pipeline"]

    print(
        f"**Environment:** {meta['platform']} | Python {meta['python']} | "
        f"NumPy {meta['numpy']} | SQLite {meta['sqlite']} | "
        f"`--mode {meta['mode']}` | {meta['runs']}× median"
    )
    print()
    print(
        f"### Workload A: 10M-Float `.pa → NumPy` Zero-Copy Percentile "
        f"(`80,000,000 B = {WORKLOAD_A_MIB:.2f} MiB`, `p95 = {wa['pa_dlpack']['p95']:.6f}`)"
    )
    print()
    print("| Implementation | Total Time | vs Pa | Boundary + p95 | Peak RSS (`VmHWM`) | Boundary Extra Copy |")
    print("| :--- | ---: | ---: | ---: | ---: | ---: |")
    pa_a_ms = wa["pa_dlpack"]["median_ms"]
    for label, key in [
        ("**Pa Zero-Copy (`PaBuffer → np.from_dlpack`)**", "pa_dlpack"),
        ("Buffer Deep-Copy Baseline (`memcpy 76.29 MB`)", "buffer_deepcopy"),
        ("Sequence Boxing Baseline (`PyList → np.asarray`)", "seq_boxing"),
    ]:
        r = wa[key]
        ratio = r["median_ms"] / pa_a_ms
        ratio_str = "**1.0×**" if key == "pa_dlpack" else f"{ratio:.1f}× slower"
        time_str = f"**{r['median_ms']:,.2f} ms**" if key == "pa_dlpack" else f"{r['median_ms']:,.2f} ms"
        rss_str = f"**{r['median_peak_rss_mb']:.2f} MB**" if key == "pa_dlpack" else f"{r['median_peak_rss_mb']:.2f} MB"
        copy_str = f"**{r['boundary_copy']}**" if key == "pa_dlpack" else r["boundary_copy"]
        print(
            f"| {label} | {time_str} | {ratio_str} | {r['median_cross_and_p95_ms']:,.2f} ms | "
            f"{rss_str} | {copy_str} |"
        )

    print()
    valid_cnt = wb["pa_paw"]["valid_count"]
    print(
        f"### Workload B: 1M-Record End-to-End Pipeline "
        f"(`.pa` Filter → NumPy Quantiles → SQLite Batch, `{valid_cnt:,}` valid rows)"
    )
    print()
    print("| Implementation | Total Time | vs Pa | Filter/Transform | NumPy Quantiles | SQLite Batch | Peak RSS (`VmHWM`) |")
    print("| :--- | ---: | ---: | ---: | ---: | ---: | ---: |")
    pa_b_ms = wb["pa_paw"]["median_ms"]
    for label, key in [
        ("**Pa (`.pa` + `.paw` NumPy/SQLite)**", "pa_paw"),
        ("Pure Python (`list` + NumPy + SQLite)", "pure_python"),
    ]:
        r = wb[key]
        ratio = r["median_ms"] / pa_b_ms
        ratio_str = "**1.0×**" if key == "pa_paw" else f"{ratio:.1f}× slower"
        time_str = f"**{r['median_ms']:.2f} ms**" if key == "pa_paw" else f"{r['median_ms']:.2f} ms"
        rss_str = f"**{r['median_peak_rss_mb']:.2f} MB**" if key == "pa_paw" else f"{r['median_peak_rss_mb']:.2f} MB"
        print(
            f"| {label} | {time_str} | {ratio_str} | {r['median_filter_ms']:.2f} ms | "
            f"{r['median_numpy_ms']:.2f} ms | {r['median_sqlite_ms']:.2f} ms | {rss_str} |"
        )
    print()
    print(
        f"Differential verification passed: exact row count (`{valid_cnt:,}`), exact ID sum, "
        f"and `Δ < 1e-9` across all quantiles (`p50={wb['pa_paw']['p50']:.6f}`, "
        f"`p95={wb['pa_paw']['p95']:.6f}`, `p99={wb['pa_paw']['p99']:.6f}`)."
    )


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Pa .pa -> .paw NumPy zero-copy & SQLite batch pipeline benchmark"
    )
    ap.add_argument("--mode", choices=["dev", "prod"], default="prod")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--json", dest="json_out", type=Path, default=None)
    ap.add_argument("--worker-b-python", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args.worker_b_python:
        rec = run_workload_b_python_worker()
        print(json.dumps(rec))
        return 0

    with tempfile.TemporaryDirectory(prefix="pa_paw_bench_") as tmp:
        tmp_path = Path(tmp)
        wa_bin, wb_bin, box_so = build_artifacts(tmp_path, args.mode)
        wa = benchmark_workload_a(wa_bin, box_so, args.runs)
        wb = benchmark_workload_b(wb_bin, args.runs)

    import numpy as np

    report = {
        "meta": {
            "platform": f"{platform.system()} {platform.machine()}",
            "python": platform.python_version(),
            "numpy": np.__version__,
            "sqlite": sqlite3.sqlite_version,
            "mode": args.mode,
            "runs": args.runs,
            "workload_a_elements": N_WORKLOAD_A,
            "workload_a_mib": round(WORKLOAD_A_MIB, 2),
            "workload_b_records": N_WORKLOAD_B,
        },
        "workload_a_10m_dlpack": wa,
        "workload_b_1m_pipeline": wb,
    }
    print_markdown_summary(report)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
