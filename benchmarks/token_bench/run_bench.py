#!/usr/bin/env python3
"""Static Token Efficiency & Native Delivery Benchmark Runner.

Builds, differentially verifies, benchmarks, and token-counts all 6 tasks across:
  - Pure Python (baseline)
  - Pa (--shared --mode prod)
  - Cython (-O3, nogil, setup.py)
  - Rust + PyO3 (release cdylib, Cargo.toml + src/lib.rs)
"""

from __future__ import annotations

import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

import tiktoken

ROOT = Path(__file__).resolve().parent
TASKS_DIR = ROOT / "tasks"
BUILD_DIR = ROOT / ".build"
RESULTS_DIR = ROOT / "results"
CARGO_TARGET = BUILD_DIR / "cargo_target"

ENC_O200K = tiktoken.get_encoding("o200k_base")
ENC_CL100K = tiktoken.get_encoding("cl100k_base")


def strip_comments_and_blanks(text: str, lang: str) -> str:
    lines = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if lang in ("py", "pa", "cython") and s.startswith("#") and not s.startswith("# cython:"):
            continue
        if lang == "rust" and s.startswith("//"):
            continue
        lines.append(raw)
    return "\n".join(lines) + ("\n" if lines else "")


def count_tokens(text: str) -> dict[str, int]:
    return {
        "o200k": len(ENC_O200K.encode(text)),
        "cl100k": len(ENC_CL100K.encode(text)),
        "bytes": len(text.encode("utf-8")),
        "sloc": sum(1 for ln in text.splitlines() if ln.strip()),
    }


def extract_rust_algo_only(lib_rs: str) -> str:
    head = lib_rs.split("// --- PYO3 BINDING ---", 1)[0]
    lines = [ln for ln in head.splitlines() if not ln.strip().startswith("use pyo3::")]
    return "\n".join(lines).strip() + "\n"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load module {name} from {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def tool_env() -> dict[str, str]:
    env = os.environ.copy()
    cargo_bin = str(Path.home() / ".cargo" / "bin")
    venv_bin = str(Path(sys.executable).parent)
    env["PATH"] = f"{cargo_bin}:{venv_bin}:{env.get('PATH', '')}"
    env["PYO3_PYTHON"] = sys.executable
    env["CARGO_TARGET_DIR"] = str(CARGO_TARGET)
    return env


def run_cmd(cmd: list[str], cwd: Path, env: dict[str, str]) -> float:
    t0 = time.perf_counter()
    res = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True)
    dt = time.perf_counter() - t0
    if res.returncode != 0:
        raise RuntimeError(
            f"Command failed ({res.returncode}): {' '.join(cmd)}\n"
            f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        )
    return dt


def build_task(task_dir: Path, env: dict[str, str]) -> dict[str, dict]:
    task_name = task_dir.name
    out_dir = BUILD_DIR / task_name
    out_dir.mkdir(parents=True, exist_ok=True)
    artifacts: dict[str, dict] = {}

    # 1. Pure Python (no build)
    py_path = task_dir / "py" / "kernel.py"
    artifacts["python"] = {"so_path": py_path, "build_s": 0.0, "so_bytes": 0}

    # 2. Pa (--shared --mode prod)
    pa_src = task_dir / "pa" / "kernel.pa"
    pa_so = out_dir / "kernel_pa.so"
    pac_bin = shutil.which("pac", path=env["PATH"])
    if not pac_bin:
        raise RuntimeError("pac binary not found on PATH")
    pa_build_s = run_cmd(
        [pac_bin, "build", "--shared", "--mode", "prod", str(pa_src), "-o", str(pa_so)],
        cwd=task_dir / "pa",
        env=env,
    )
    artifacts["pa"] = {"so_path": pa_so, "build_s": pa_build_s, "so_bytes": pa_so.stat().st_size}

    # 3. Cython (setup.py build_ext)
    cy_dir = task_dir / "cython"
    cy_tmp = out_dir / "cy_tmp"
    cy_build_s = run_cmd(
        [
            sys.executable,
            "setup.py",
            "build_ext",
            "--force",
            "--build-lib",
            str(out_dir),
            "--build-temp",
            str(cy_tmp),
            "-q",
        ],
        cwd=cy_dir,
        env=env,
    )
    cy_sos = sorted(out_dir.glob("kernel_cy*.so"))
    if not cy_sos:
        raise RuntimeError(f"Cython .so not found in {out_dir}")
    cy_so = cy_sos[0]
    artifacts["cython"] = {"so_path": cy_so, "build_s": cy_build_s, "so_bytes": cy_so.stat().st_size}

    # 4. Rust + PyO3 (cargo build --release)
    rs_manifest = task_dir / "rust_pyo3" / "Cargo.toml"
    rs_build_s = run_cmd(
        ["cargo", "build", "--release", "--manifest-path", str(rs_manifest)],
        cwd=task_dir / "rust_pyo3",
        env=env,
    )
    built_rs = CARGO_TARGET / "release" / "libkernel_rs.so"
    rs_so = out_dir / "kernel_rs.so"
    shutil.copy2(built_rs, rs_so)
    artifacts["rust_pyo3"] = {"so_path": rs_so, "build_s": rs_build_s, "so_bytes": rs_so.stat().st_size}

    return artifacts


def measure_tokens(task_dir: Path) -> dict[str, dict]:
    py_text = (task_dir / "py" / "kernel.py").read_text(encoding="utf-8")
    pa_text = (task_dir / "pa" / "kernel.pa").read_text(encoding="utf-8")
    cy_pyx = (task_dir / "cython" / "kernel.pyx").read_text(encoding="utf-8")
    cy_setup = (task_dir / "cython" / "setup.py").read_text(encoding="utf-8")
    rs_lib = (task_dir / "rust_pyo3" / "src" / "lib.rs").read_text(encoding="utf-8")
    rs_toml = (task_dir / "rust_pyo3" / "Cargo.toml").read_text(encoding="utf-8")
    rs_algo = extract_rust_algo_only(rs_lib)

    return {
        "python": {
            "deliverable": count_tokens(py_text),
            "source_only": count_tokens(py_text),
            "code_only": count_tokens(strip_comments_and_blanks(py_text, "py")),
            "files": ["py/kernel.py"],
        },
        "pa": {
            "deliverable": count_tokens(pa_text),
            "source_only": count_tokens(pa_text),
            "code_only": count_tokens(strip_comments_and_blanks(pa_text, "pa")),
            "files": ["pa/kernel.pa"],
        },
        "cython": {
            "deliverable": count_tokens(cy_pyx + "\n" + cy_setup),
            "source_only": count_tokens(cy_pyx),
            "code_only": count_tokens(strip_comments_and_blanks(cy_pyx, "cython")),
            "files": ["cython/kernel.pyx", "cython/setup.py"],
        },
        "rust_pyo3": {
            "deliverable": count_tokens(rs_lib + "\n" + rs_toml),
            "source_only": count_tokens(rs_lib),
            "code_only": count_tokens(strip_comments_and_blanks(rs_lib, "rust")),
            "algo_only": count_tokens(strip_comments_and_blanks(rs_algo, "rust")),
            "files": ["rust_pyo3/src/lib.rs", "rust_pyo3/Cargo.toml"],
        },
    }


def render_markdown(report: dict) -> str:
    tasks = report["tasks"]
    totals = report["totals"]
    lines: list[str] = []
    lines.append("# Static Token Efficiency & Native Delivery Benchmark (Phase 1)")
    lines.append("")
    lines.append(
        f"> Environment: `{report['env']['platform']}`, Python `{report['env']['python']}`, "
        f"`{report['env']['pac']}`, `{report['env']['rustc']}`, Cython `{report['env']['cython']}`, "
        f"`tiktoken` (`o200k_base` & `cl100k_base`). Every implementation passed automated differential verification."
    )
    lines.append("")
    lines.append("## 1. Headline Summary (Sum Across All 6 Tasks)")
    lines.append("")
    lines.append(
        "| Implementation | Deliverable Tokens (`o200k`) | vs Pa | Deliverable (`cl100k`) | Source-Only (`o200k`) | Code-Only (`o200k`) | Total SLOC | Median Speedup vs Python | Avg `.so` Size |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    pa_deliv = totals["pa"]["deliverable_o200k"]
    for key, label in [
        ("python", "Pure Python (Baseline)"),
        ("pa", "**Pa (`--shared --mode prod`)**"),
        ("cython", "Cython (`-O3`, `.pyx + setup.py`)"),
        ("rust_pyo3", "Rust + PyO3 (`lib.rs + Cargo.toml`)"),
        ("rust_algo", "Rust (Algorithm-Only, no PyO3/Cargo)"),
    ]:
        t = totals[key]
        ratio = t["deliverable_o200k"] / pa_deliv
        ratio_str = "1.00×" if key == "pa" else f"{ratio:.2f}×"
        spd = "1.0×" if key == "python" else ("—" if key == "rust_algo" else f"{t['geo_mean_speedup']:.1f}× (geomean)")
        so_kb = "—" if t["avg_so_kb"] == 0 else f"{t['avg_so_kb']:.1f} KB"
        lines.append(
            f"| {label} | {t['deliverable_o200k']:,} | {ratio_str} | {t['deliverable_cl100k']:,} "
            f"| {t['source_only_o200k']:,} | {t['code_only_o200k']:,} | {t['sloc']:,} | {spd} | {so_kb} |"
        )

    lines.append("")
    lines.append("## 2. Per-Task Deliverable Tokens (`o200k_base`)")
    lines.append("")
    lines.append(
        "| Task | Python | **Pa** | Cython (`.pyx+setup.py`) | Rust+PyO3 (`lib.rs+Cargo`) | Rust Algo-Only | Cython / Pa | Rust+PyO3 / Pa |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for item in tasks:
        tk = item["tokens"]
        py_t = tk["python"]["deliverable"]["o200k"]
        pa_t = tk["pa"]["deliverable"]["o200k"]
        cy_t = tk["cython"]["deliverable"]["o200k"]
        rs_t = tk["rust_pyo3"]["deliverable"]["o200k"]
        ra_t = tk["rust_pyo3"]["algo_only"]["o200k"]
        lines.append(
            f"| `{item['task']}` | {py_t:,} | **{pa_t:,}** | {cy_t:,} | {rs_t:,} | {ra_t:,} "
            f"| {cy_t / pa_t:.2f}× | {rs_t / pa_t:.2f}× |"
        )

    lines.append("")
    lines.append("## 3. Per-Task Runtime (ms, 3× median) & Speedup vs Pure Python")
    lines.append("")
    lines.append("| Task | Python (ms) | **Pa (ms)** | Cython (ms) | Rust+PyO3 (ms) | Pa Speedup | Cython Speedup | Rust Speedup |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for item in tasks:
        rt = item["runtime_ms"]
        py_ms = rt["python"]
        pa_ms = rt["pa"]
        cy_ms = rt["cython"]
        rs_ms = rt["rust_pyo3"]
        lines.append(
            f"| `{item['task']}` | {py_ms:.2f} | **{pa_ms:.2f}** | {cy_ms:.2f} | {rs_ms:.2f} "
            f"| **{py_ms / pa_ms:.1f}×** | {py_ms / cy_ms:.1f}× | {py_ms / rs_ms:.1f}× |"
        )

    lines.append("")
    lines.append("## 4. Native Delivery Footprint & Build Time")
    lines.append("")
    lines.append("| Task | Pa `.so` (KB) | Cython `.so` (KB) | Rust+PyO3 `.so` (KB) | Pa Build (s) | Cython Build (s) | Rust Build (s) |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for item in tasks:
        b = item["build"]
        lines.append(
            f"| `{item['task']}` | **{b['pa']['so_bytes'] / 1024:.1f}** "
            f"| {b['cython']['so_bytes'] / 1024:.1f} | {b['rust_pyo3']['so_bytes'] / 1024:.1f} "
            f"| {b['pa']['build_s']:.2f} | {b['cython']['build_s']:.2f} | {b['rust_pyo3']['build_s']:.2f} |"
        )

    lines.append("")
    lines.append("## 5. Prompt Cache (100% Hit) & Effective Billing Token Model")
    lines.append("")
    lines.append(
        "Static Pa skill/spec prefixes (`SKILL.md` / `llms.txt`) remain byte-identical across turns and tasks, "
        "achieving **100% Prompt Cache hits** after the first turn. Meanwhile, extra generated code and retry turns "
        "are billed as **uncacheable Output Tokens** (typically **4×–5×** base input price, i.e. **40×–50×** cached input price)."
    )
    lines.append("")
    lines.append("### 5.1 Pa Skill / Spec Prefix Sizes (`o200k_base`)")
    lines.append("")
    lines.append("| Skill / Spec File | Bytes | Tokens (`o200k`) | Steady-State Cached Read Cost (`0.1×` weight) | Equivalent Output Tokens (`5×` weight) |")
    lines.append("| --- | ---: | ---: | ---: | ---: |")
    skill_metrics = report.get("skills", {})
    for rel_path, info in skill_metrics.items():
        tk = info["o200k"]
        lines.append(
            f"| `{rel_path}` | {info['bytes']:,} | {tk:,} | {tk * 0.1:,.1f} weighted | {tk * 0.1 / 5.0:,.1f} output tok |"
        )

    lines.append("")
    lines.append(
        "### 5.2 Single-Shot Effective Billing Tokens (6 Tasks, Zero Retries Assumed)"
    )
    lines.append("")
    lines.append(
        "Using standard API pricing weights (`Cached Input = 0.1×`, `Cache Write = 1.25×` once on Task 1, `Output = 5.0×`):"
    )
    lines.append("")
    lines.append(
        "| Scenario (6 Tasks) | Output Tokens (`5.0×`) | Skill Cache Write (1×) | Skill Cache Read (100% Hit) | Total Weighted Tokens | vs Rust+PyO3 | Steady-State Per-Task Avg |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    pa_out = totals["pa"]["deliverable_o200k"]
    cy_out = totals["cython"]["deliverable_o200k"]
    rs_out = totals["rust_pyo3"]["deliverable_o200k"]
    rs_total_w = rs_out * 5.0

    def add_row(name: str, out_tok: int, skill_tok: int):
        w_out = out_tok * 5.0
        w_write = skill_tok * 1.25 if skill_tok > 0 else 0.0
        w_read = skill_tok * 0.1 * (len(tasks) - 1) if skill_tok > 0 else 0.0
        w_tot = w_out + w_write + w_read
        steady_per_task = (out_tok / len(tasks)) * 5.0 + skill_tok * 0.1
        delta_pct = (w_tot - rs_total_w) / rs_total_w * 100.0
        sign = "+" if delta_pct > 0 else ""
        lines.append(
            f"| {name} | {w_out:,.0f} | {w_write:,.0f} | {w_read:,.0f} | **{w_tot:,.0f}** | {sign}{delta_pct:.1f}% | {steady_per_task:,.0f} |"
        )

    llms_tok = skill_metrics.get("site/llms.txt", {}).get("o200k", 0)
    papy_tok = skill_metrics.get("skills/pa-py/SKILL.md", {}).get("o200k", 0)
    py2pa_tok = skill_metrics.get("skills/py-to-pa/SKILL.md", {}).get("o200k", 0)

    add_row("**Pa + `pa-py` Skill (100% Cache)**", pa_out, papy_tok)
    add_row("**Pa + `py-to-pa` Skill (100% Cache)**", pa_out, py2pa_tok)
    add_row("**Pa + full `llms.txt` (100% Cache)**", pa_out, llms_tok)
    add_row("Cython (0-shot, `.pyx + setup.py`)", cy_out, 0)
    add_row("Rust + PyO3 (0-shot, `lib.rs + Cargo.toml`)", rs_out, 0)

    lines.append("")
    if llms_tok > 0:
        per_task_saving_vs_rs = ((rs_out - pa_out) / len(tasks)) * 5.0 - llms_tok * 0.1
        per_task_saving_vs_cy = ((cy_out - pa_out) / len(tasks)) * 5.0 - llms_tok * 0.1
        be_rs = (llms_tok * 1.25) / per_task_saving_vs_rs if per_task_saving_vs_rs > 0 else float("inf")
        be_cy = (llms_tok * 1.25) / per_task_saving_vs_cy if per_task_saving_vs_cy > 0 else float("inf")
        lines.append(
            f"- **Break-even vs Rust+PyO3 (even with ZERO Rust compile retries)**: "
            f"steady-state Pa saves **{per_task_saving_vs_rs:,.0f}** weighted tokens/task (full `llms.txt` cached), "
            f"paying off the one-time cache write in **~{be_rs:.1f} tasks** (or **< 1 task** with `pa-py` Skill)."
        )
        lines.append(
            f"- **Break-even vs Cython (with ZERO Cython compile retries)**: "
            f"steady-state Pa saves **{per_task_saving_vs_cy:,.0f}** weighted tokens/task with full `llms.txt` cached (~**{be_cy:.1f} tasks** break-even; "
            f"with `pa-py` Skill: **{((cy_out - pa_out) / len(tasks)) * 5.0 - papy_tok * 0.1:,.0f}** saved/task, ~**{(papy_tok * 1.25) / (((cy_out - pa_out) / len(tasks)) * 5.0 - papy_tok * 0.1):.1f} tasks**)."
        )
        lines.append(
            "- **Phase 2 Amplification**: Any real compile/borrow-checker/nogil retry round adds uncached error logs + an entire extra `5.0×` Output turn, which further widens Pa's net cost advantage."
        )
    lines.append("")
    return "\n".join(lines)


def collect_skills_info() -> dict[str, dict]:
    repo_root = ROOT.parent.parent
    skill_paths = [
        "skills/core_cheatsheet.md",
        "skills/pa-py/SKILL.md",
        "skills/py-to-pa/SKILL.md",
        "site/llms.txt",
        "skills/pa-coder/SKILL.md",
    ]
    skills_info: dict[str, dict] = {}
    for rel in skill_paths:
        p = repo_root / rel
        if p.exists():
            skills_info[rel] = count_tokens(p.read_text(encoding="utf-8"))
    return skills_info


def main() -> int:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    json_path = RESULTS_DIR / "static_results.json"
    md_path = RESULTS_DIR / "static_report.md"

    if "--report-only" in sys.argv and json_path.exists():
        report = json.loads(json_path.read_text(encoding="utf-8"))
        report["skills"] = collect_skills_info()
        json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        md_text = render_markdown(report)
        md_path.write_text(md_text + "\n", encoding="utf-8")
        print(md_text)
        return 0

    env = tool_env()
    BUILD_DIR.mkdir(parents=True, exist_ok=True)

    task_dirs = sorted(p for p in TASKS_DIR.iterdir() if p.is_dir() and (p / "verify.py").exists())
    results: list[dict] = []

    for task_dir in task_dirs:
        tname = task_dir.name
        print(f"\n==> [{tname}] Building...")
        artifacts = build_task(task_dir, env)

        verify_mod = load_module(f"{tname}_verify", task_dir / "verify.py")
        py_mod = load_module(f"{tname}_py", artifacts["python"]["so_path"])
        pa_mod = load_module("kernel_pa", artifacts["pa"]["so_path"])
        cy_mod = load_module("kernel_cy", artifacts["cython"]["so_path"])
        rs_mod = load_module("kernel_rs", artifacts["rust_pyo3"]["so_path"])

        print(f"==> [{tname}] Verifying differential correctness...")
        for lang, mod in [("pa", pa_mod), ("cython", cy_mod), ("rust_pyo3", rs_mod)]:
            verify_mod.verify(mod, py_mod)
            print(f"    OK: {lang}")

        print(f"==> [{tname}] Benchmarking runtime...")
        runtimes = {}
        for lang, mod in [("python", py_mod), ("pa", pa_mod), ("cython", cy_mod), ("rust_pyo3", rs_mod)]:
            ms = verify_mod.benchmark(mod, runs=3)
            runtimes[lang] = round(ms, 4)
            print(f"    {lang:10s}: {ms:8.2f} ms")

        tokens = measure_tokens(task_dir)
        results.append(
            {
                "task": tname,
                "tokens": tokens,
                "runtime_ms": runtimes,
                "build": {
                    k: {"build_s": round(v["build_s"], 3), "so_bytes": v["so_bytes"]}
                    for k, v in artifacts.items()
                },
            }
        )

    # Aggregate totals
    import math

    totals: dict[str, dict] = {}
    for lang in ("python", "pa", "cython", "rust_pyo3"):
        deliv_o = sum(r["tokens"][lang]["deliverable"]["o200k"] for r in results)
        deliv_c = sum(r["tokens"][lang]["deliverable"]["cl100k"] for r in results)
        src_o = sum(r["tokens"][lang]["source_only"]["o200k"] for r in results)
        code_o = sum(r["tokens"][lang]["code_only"]["o200k"] for r in results)
        sloc = sum(r["tokens"][lang]["deliverable"]["sloc"] for r in results)
        so_kb = sum(r["build"][lang]["so_bytes"] for r in results) / len(results) / 1024.0
        speedups = [r["runtime_ms"]["python"] / r["runtime_ms"][lang] for r in results]
        geomean = math.exp(sum(math.log(s) for s in speedups) / len(speedups))
        totals[lang] = {
            "deliverable_o200k": deliv_o,
            "deliverable_cl100k": deliv_c,
            "source_only_o200k": src_o,
            "code_only_o200k": code_o,
            "sloc": sloc,
            "avg_so_kb": round(so_kb, 2),
            "geo_mean_speedup": round(geomean, 2),
        }

    # Add Rust algo-only aggregate row
    totals["rust_algo"] = {
        "deliverable_o200k": sum(r["tokens"]["rust_pyo3"]["algo_only"]["o200k"] for r in results),
        "deliverable_cl100k": sum(r["tokens"]["rust_pyo3"]["algo_only"]["cl100k"] for r in results),
        "source_only_o200k": sum(r["tokens"]["rust_pyo3"]["algo_only"]["o200k"] for r in results),
        "code_only_o200k": sum(r["tokens"]["rust_pyo3"]["algo_only"]["o200k"] for r in results),
        "sloc": sum(r["tokens"]["rust_pyo3"]["algo_only"]["sloc"] for r in results),
        "avg_so_kb": 0.0,
        "geo_mean_speedup": 0.0,
    }

    def version_str(cmd: list[str]) -> str:
        return subprocess.check_output(cmd, env=env, text=True).strip()

    import cython as cython_pkg

    report = {
        "env": {
            "platform": f"{platform.system()} {platform.machine()}",
            "python": platform.python_version(),
            "pac": version_str([shutil.which("pac", path=env["PATH"]), "--version"]),
            "rustc": version_str(["rustc", "--version"]),
            "cython": cython_pkg.__version__,
        },
        "skills": collect_skills_info(),
        "tasks": results,
        "totals": totals,
    }

    json_path = RESULTS_DIR / "static_results.json"
    md_path = RESULTS_DIR / "static_report.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_text = render_markdown(report)
    md_path.write_text(md_text + "\n", encoding="utf-8")

    print("\n" + "=" * 72)
    print(md_text)
    print(f"Saved JSON: {json_path}")
    print(f"Saved Markdown: {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
