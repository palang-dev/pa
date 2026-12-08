#!/usr/bin/env python3
"""Reproducible benchmark for Pa's default self-hosted `pac_mini` CLI fast path.

Measures isolated wall time and Peak RSS (via `/usr/bin/time -f %M` or `resource.getrusage`)
across:
  1. Single-file `hello` compilation:
     - `pac_mini build --backend fast` (direct zero-Python binary)
     - `pac build` (default `--native` fast path via CLI)
     - `pac build --mode prod` (default `--native` -> LLVM `-O2`)
     - `pac build --python-backend --mode dev` (reference Python compiler)
  2. Multi-module self-hosting (`bootstrap/pac_mini.pa`, 49+ `.pa` modules):
     - `pac_mini check` (type + borrow + safety check)
     - `pac_mini build --backend fast` (Gen 2 -> Gen 3 bit-exact fixed-point verification)

Usage:
    python benchmarks/native_cli_bench.py --runs 3
    python benchmarks/native_cli_bench.py --runs 3 --json /tmp/native_cli_bench.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from pa_lang.native_backend import STDLIB_DIR, find_or_build_pac_mini  # noqa: E402

HELLO_SRC = """\
def sum_squares(n) -> int:
    total = 0
    for i in range(n):
        total += i * i
    return total


def main() -> int:
    print(sum_squares(100000))
    return 0
"""


def _measure_cmd(cmd: list[str], *, env: dict[str, str] | None = None) -> tuple[float, float]:
    """Run `cmd` in an isolated subprocess; return (elapsed_ms, peak_rss_mb)."""
    time_bin = shutil.which("/usr/bin/time") or ("/usr/bin/time" if os.path.isfile("/usr/bin/time") else "")
    t0 = time.perf_counter()
    if time_bin:
        r = subprocess.run(
            [time_bin, "-f", "MAXRSS_KB=%M", *cmd],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        dt_ms = (time.perf_counter() - t0) * 1000.0
        if r.returncode != 0:
            raise RuntimeError(f"command failed ({r.returncode}): {cmd}\n{r.stderr}")
        rss_kb = 0
        for line in r.stderr.splitlines():
            if line.startswith("MAXRSS_KB="):
                rss_kb = int(line.split("=", 1)[1].strip())
        return dt_ms, rss_kb / 1024.0
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    dt_ms = (time.perf_counter() - t0) * 1000.0
    if r.returncode != 0:
        raise RuntimeError(f"command failed ({r.returncode}): {cmd}\n{r.stderr}")
    return dt_ms, 0.0


def _median_bench(label: str, cmd: list[str], runs: int, env: dict[str, str] | None = None) -> dict:
    times: list[float] = []
    rsses: list[float] = []
    for _ in range(runs):
        dt, rss = _measure_cmd(cmd, env=env)
        times.append(dt)
        rsses.append(rss)
    med_ms = statistics.median(times)
    med_rss = statistics.median(rsses)
    print(f"{label:44s} | {med_ms:8.1f} ms | Peak RSS {med_rss:6.2f} MB")
    return {"label": label, "median_ms": round(med_ms, 2), "peak_rss_mb": round(med_rss, 2)}


def main() -> int:
    ap = argparse.ArgumentParser(description="Benchmark Pa default --native pac_mini fast path")
    ap.add_argument("--runs", type=int, default=3, help="number of timed runs per workload (median reported)")
    ap.add_argument("--json", dest="json_out", default="", help="optional JSON output path")
    args = ap.parse_args()

    pm = find_or_build_pac_mini()
    if pm is None:
        raise SystemExit("ERROR: self-hosted pac_mini is unavailable on this platform")

    env = dict(os.environ)
    env["PA_NATIVE_BIN"] = str(pm)
    env.pop("PA_NATIVE", None)

    boot_modules = len(list((REPO_ROOT / "bootstrap").glob("*.pa")))
    results: dict = {
        "platform": f"{sys.platform}-{platform.machine()}",
        "python": platform.python_version(),
        "pac_mini_bin": str(pm),
        "pac_mini_kb": round(pm.stat().st_size / 1024.0, 1),
        "bootstrap_modules": boot_modules,
        "runs": args.runs,
        "workloads": [],
    }

    print(f"Host: {results['platform']}, Python {results['python']}, pac_mini: {results['pac_mini_kb']} KB, {boot_modules} bootstrap modules")
    print("-" * 80)

    with tempfile.TemporaryDirectory(prefix="pa_native_bench_") as td:
        tdp = Path(td)
        hello = tdp / "hello.pa"
        hello.write_text(HELLO_SRC, encoding="utf-8")

        # 1. Single-file compile paths
        results["workloads"].append(
            _median_bench(
                "pac_mini build --backend fast (direct)",
                [str(pm), "build", "--backend", "fast", "--stdlib", str(STDLIB_DIR), str(hello), "-o", str(tdp / "h_direct")],
                args.runs,
                env=env,
            )
        )
        results["workloads"].append(
            _median_bench(
                "pac build (default --native -> fast)",
                [sys.executable, "-m", "pa_lang.cli", "build", str(hello), "-o", str(tdp / "h_cli_fast")],
                args.runs,
                env=env,
            )
        )
        results["workloads"].append(
            _median_bench(
                "pac build --mode prod (--native -> LLVM -O2)",
                [sys.executable, "-m", "pa_lang.cli", "build", "--mode", "prod", str(hello), "-o", str(tdp / "h_cli_prod")],
                args.runs,
                env=env,
            )
        )
        results["workloads"].append(
            _median_bench(
                "pac build --python-backend --mode dev",
                [sys.executable, "-m", "pa_lang.cli", "build", "--python-backend", "--mode", "dev", str(hello), "-o", str(tdp / "h_py_dev")],
                args.runs,
                env=env,
            )
        )

        # Verify all compiled outputs match
        expected = subprocess.run([str(tdp / "h_direct")], capture_output=True, text=True, check=True).stdout.strip()
        for name in ("h_cli_fast", "h_cli_prod", "h_py_dev"):
            got = subprocess.run([str(tdp / name)], capture_output=True, text=True, check=True).stdout.strip()
            assert got == expected, f"output mismatch for {name}: {got!r} != {expected!r}"

        # 2. Multi-module self-hosting check & build (Gen 2 == Gen 3)
        boot_entry = str(REPO_ROOT / "bootstrap" / "pac_mini.pa")
        results["workloads"].append(
            _median_bench(
                f"pac_mini check ({boot_modules} bootstrap modules)",
                [str(pm), "check", "--stdlib", str(STDLIB_DIR), boot_entry],
                args.runs,
                env=env,
            )
        )
        g2 = tdp / "pac_mini_g2"
        g3 = tdp / "pac_mini_g3"
        results["workloads"].append(
            _median_bench(
                f"pac_mini self-host build ({boot_modules} mods, fast)",
                [str(pm), "build", "--backend", "fast", "--stdlib", str(STDLIB_DIR), boot_entry, "-o", str(g2)],
                args.runs,
                env=env,
            )
        )
        _measure_cmd([str(g2), "build", "--backend", "fast", "--stdlib", str(STDLIB_DIR), boot_entry, "-o", str(g3)], env=env)
        h2 = hashlib.sha256(g2.read_bytes()).hexdigest()[:16]
        h3 = hashlib.sha256(g3.read_bytes()).hexdigest()[:16]
        results["fixed_point_verified"] = (h2 == h3)
        results["fixed_point_sha256_16"] = h2
        print("-" * 80)
        print(f"Output parity: {expected} | 3-gen fixed point (Gen 2 == Gen 3): {h2 == h3} ({h2})")
        assert h2 == h3, f"self-host fixed point mismatch: {h2} != {h3}"

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote JSON results to {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
