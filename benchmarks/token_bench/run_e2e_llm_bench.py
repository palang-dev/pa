#!/usr/bin/env python3
"""Phase 2: End-to-End LLM Generation + Self-Healing Token Benchmark.

Evaluates an LLM (via `agy --output-format json` + multi-turn `--conversation`)
on all 6 benchmark tasks across:
  - Pa (with official `site/llms.txt` skill prefix + `pac check --ai-diagnostic`)
  - Cython (`kernel.pyx` + `setup.py`)
  - Rust + PyO3 (`Cargo.toml` + `src/lib.rs`)

For each (language, task):
  1. Sends task spec (+ Pa skill for Pa) to an isolated tool-free `agy` turn.
  2. Extracts fenced file blocks into a clean temp sandbox under `/tmp/pa_e2e_bench/`.
  3. Compiles, runs differential verification in a clean child Python process,
     and enforces a >=10x native speedup gate over Pure Python.
  4. On failure, feeds exact compiler/test diagnostics back to the SAME
     `--conversation` (exercising real Prompt Caching!) up to `--max-rounds` (default 5).
  5. Records real `agy` usage (`input_tokens`, `cache_read_tokens`, `output_tokens`,
     `thinking_tokens`), exact `tiktoken` error/code tokens, and computes the
     100%-cache-hit Skill billing model.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import tiktoken

ROOT = Path(__file__).resolve().parent
REPO_ROOT = ROOT.parent.parent
TASKS_DIR = ROOT / "tasks"
RESULTS_DIR = ROOT / "results"
RUNS_DIR = RESULTS_DIR / "e2e_runs"
CARGO_TARGET = ROOT / ".build" / "cargo_target"
EMPTY_CWD = Path("/tmp/pa_e2e_empty_cwd")

ENC_O200K = tiktoken.get_encoding("o200k_base")
CARGO_LOCK = threading.Lock()

STRIP_ANTIGRAVITY_VARS = (
    "ANTIGRAVITY_LS_ADDRESS",
    "ANTIGRAVITY_CSRF_TOKEN",
    "ANTIGRAVITY_CONVERSATION_ID",
    "ANTIGRAVITY_TRAJECTORY_ID",
    "ANTIGRAVITY_SOURCE_METADATA",
    "ANTIGRAVITY_AGENT",
    "ANTIGRAVITY_PROJECT_ID",
    "ANTIGRAVITY_LS_VERSION",
)

VERIFY_CHILD_SCRIPT = r"""
import importlib.util, json, sys
from pathlib import Path

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

task_dir = Path(sys.argv[1])
mod_name = sys.argv[2]
so_path = Path(sys.argv[3])
py_baseline_ms = float(sys.argv[4])

verify_mod = load("verify_mod", task_dir / "verify.py")
ref_mod = load("ref_mod", task_dir / "py" / "kernel.py")
cand_mod = load(mod_name, so_path)

verify_mod.verify(cand_mod, ref_mod)
ms = verify_mod.benchmark(cand_mod, runs=3)
speedup = py_baseline_ms / ms if ms > 0 else 0.0
print("BENCH_JSON:" + json.dumps({"runtime_ms": round(ms, 4), "speedup": round(speedup, 2)}))
"""


def tok_count(text: str) -> int:
    return len(ENC_O200K.encode(text))


def clean_agy_env() -> dict[str, str]:
    env = os.environ.copy()
    for k in STRIP_ANTIGRAVITY_VARS:
        env.pop(k, None)
    return env


def build_env() -> dict[str, str]:
    env = os.environ.copy()
    cargo_bin = str(Path.home() / ".cargo" / "bin")
    venv_bin = str(Path(sys.executable).parent)
    env["PATH"] = f"{cargo_bin}:{venv_bin}:{env.get('PATH', '')}"
    env["PYO3_PYTHON"] = sys.executable
    env["CARGO_TARGET_DIR"] = str(CARGO_TARGET)
    return env


def call_agy(prompt: str, model: str, conversation_id: str | None = None, timeout: int = 240) -> dict:
    EMPTY_CWD.mkdir(parents=True, exist_ok=True)
    cmd = [
        "agy",
        "--dangerously-skip-permissions",
        "--disable-slash-commands",
        "--model",
        model,
        "--output-format",
        "json",
    ]
    if conversation_id:
        cmd.extend(["--conversation", conversation_id])
    cmd.append(f"--print={prompt}")

    t0 = time.perf_counter()
    proc = subprocess.run(
        cmd,
        cwd=str(EMPTY_CWD),
        env=clean_agy_env(),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    wall_s = time.perf_counter() - t0
    if proc.returncode != 0:
        raise RuntimeError(f"agy failed ({proc.returncode}): {proc.stderr[-1500:]}\n{proc.stdout[-1000:]}")

    # Find JSON line in stdout
    data = None
    for line in reversed(proc.stdout.splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                data = json.loads(s)
                break
            except json.JSONDecodeError:
                pass
    if data is None:
        raise RuntimeError(f"Could not parse JSON from agy output:\n{proc.stdout[-1500:]}")
    data["_wall_s"] = round(wall_s, 2)
    return data


def extract_files(response_text: str, expected_files: list[str]) -> tuple[dict[str, str], str | None]:
    """Extract `FILE: <name>` followed by fenced code blocks."""
    files: dict[str, str] = {}
    # Pattern 1: FILE: path\n```lang\n...\n```
    pattern = re.compile(
        r"(?:^|\n)\s*(?:#+\s*)?(?:\*\*)?FILE:\s*`?([^\s`*]+)`?(?:\*\*)?\s*\n```[^\n]*\n(.*?)```",
        re.DOTALL | re.IGNORECASE,
    )
    for m in pattern.finditer(response_text):
        fname = m.group(1).strip().lstrip("./")
        code = m.group(2)
        files[fname] = code

    # Fallback if single expected file and exactly one code block
    if len(expected_files) == 1 and expected_files[0] not in files:
        blocks = re.findall(r"```[^\n]*\n(.*?)```", response_text, re.DOTALL)
        if blocks:
            files[expected_files[0]] = blocks[-1]

    # Normalize basenames if needed (e.g. lib.rs -> src/lib.rs)
    for exp in expected_files:
        if exp not in files:
            base = Path(exp).name
            for k, v in list(files.items()):
                if Path(k).name == base:
                    files[exp] = v
                    break

    missing = [f for f in expected_files if f not in files or not files[f].strip()]
    if missing:
        return files, f"Missing required fenced file block(s): {', '.join(missing)}. Output each file prefixed by `FILE: <path>` followed by a fenced code block."
    return files, None


def make_initial_prompt(lang: str, spec_md: str, pa_skill_text: str) -> str:
    no_tools = (
        "CRITICAL RULES:\n"
        "- Do NOT call any tools, do NOT read or write files, and do NOT run shell commands.\n"
        "- Reply ONLY with the requested file(s), each preceded by `FILE: <relative_path>` and enclosed in a fenced code block.\n"
        "- No explanations or extra prose.\n"
        "- The compiled extension must pass exact functional verification AND achieve >= 10x speedup over Pure Python.\n"
    )
    if lang == "pa":
        lang_rules = (
            "TARGET LANGUAGE: Pa Programming Language (`pac build --shared --mode prod`).\n"
            "OUTPUT FORMAT: Output exactly ONE file:\n"
            "FILE: kernel.pa\n"
            "```pa\n<code here>\n```\n"
            "EXPORT SIGNATURE TYPES: Map `bytes` -> `span[u8]`, `float64` ndarray -> `span[float]`, "
            "`int64` ndarray -> `span[int]`, `uint8` ndarray -> `span[u8]`, scalar int -> `int`. "
            "Decorate the public Python-callable function with `@export`.\n\n"
            "=== PA LANGUAGE SPECIFICATION & SKILL (STATIC REFERENCE) ===\n"
            f"{pa_skill_text}\n"
            "=== END PA SPECIFICATION ===\n"
        )
    elif lang == "cython":
        lang_rules = (
            "TARGET LANGUAGE: High-performance Cython (compiled with `python setup.py build_ext`).\n"
            "OUTPUT FORMAT: Output exactly TWO files:\n"
            "FILE: kernel.pyx\n"
            "```cython\n<code here>\n```\n"
            "FILE: setup.py\n"
            "```python\n<setup.py building Extension('kernel_cy', ['kernel.pyx'], extra_compile_args=['-O3'], libraries=['m'])>\n```\n"
            "MODULE NAME: `kernel_cy`. Use typed memoryviews (`const uint8_t[::1]`, `const double[::1]`, `int64_t[::1]`, etc.), "
            "`boundscheck=False`, `wraparound=False`, `cdivision=True`, and `nogil` for native C speed.\n"
        )
    elif lang == "rust_pyo3":
        lang_rules = (
            "TARGET LANGUAGE: Rust + PyO3 (`cargo build --release`).\n"
            "OUTPUT FORMAT: Output exactly TWO files:\n"
            "FILE: Cargo.toml\n"
            "```toml\n<Cargo.toml with [lib] name = \"kernel_rs\", crate-type = [\"cdylib\"], and pyo3 = { version = \"0.24\", features = [\"extension-module\"] }>\n```\n"
            "FILE: src/lib.rs\n"
            "```rust\n<code here>\n```\n"
            "MODULE NAME: `kernel_rs`. `pyo3 = \"0.24\"` is pre-cached in the build environment. "
            "Accept `bytes` as `&[u8]` and NumPy/memoryview buffers via `pyo3::buffer::PyBuffer<T>` (zero extra crates needed).\n"
        )
    else:
        raise ValueError(f"Unknown lang: {lang}")

    return f"<SUBAGENT_TASK>\n{no_tools}\n{lang_rules}\n=== TASK SPECIFICATION ===\n{spec_md}\n"


def compile_and_verify(
    lang: str,
    task_dir: Path,
    files: dict[str, str],
    sandbox: Path,
    py_baseline_ms: float,
    min_speedup: float = 10.0,
) -> tuple[bool, str, dict]:
    env = build_env()
    out_dir = sandbox / "out"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Write candidate files
    for rel, content in files.items():
        p = sandbox / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    # 1. Build
    if lang == "pa":
        pac_bin = shutil.which("pac", path=env["PATH"])
        src = sandbox / "kernel.pa"
        chk = subprocess.run(
            [pac_bin, "check", "--ai-diagnostic", str(src)],
            cwd=str(sandbox),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if chk.returncode != 0:
            err = (chk.stdout + "\n" + chk.stderr).strip()
            return False, f"STAGE=pac_check_ai_diagnostic\n{err}", {"stage": "compile"}
        so_path = out_dir / "kernel_pa.so"
        bld = subprocess.run(
            [pac_bin, "build", "--shared", "--mode", "prod", str(src), "-o", str(so_path)],
            cwd=str(sandbox),
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
        )
        if bld.returncode != 0:
            err = (bld.stdout + "\n" + bld.stderr).strip()
            return False, f"STAGE=pac_build\n{err}", {"stage": "compile"}
        mod_name = "kernel_pa"

    elif lang == "cython":
        cy_tmp = out_dir / "cy_tmp"
        bld = subprocess.run(
            [
                sys.executable,
                "setup.py",
                "build_ext",
                "--force",
                "--build-lib",
                str(out_dir),
                "--build-temp",
                str(cy_tmp),
            ],
            cwd=str(sandbox),
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if bld.returncode != 0:
            err = (bld.stderr or bld.stdout).strip()
            return False, f"STAGE=cython_build\n{err[-4000:]}", {"stage": "compile"}
        sos = sorted(out_dir.glob("kernel_cy*.so"))
        if not sos:
            return False, "STAGE=cython_build\nBuild succeeded but no kernel_cy*.so was produced. Ensure Extension name is 'kernel_cy'.", {"stage": "compile"}
        so_path = sos[0]
        mod_name = "kernel_cy"

    elif lang == "rust_pyo3":
        # Give each task a unique crate name so parallel builds never overwrite Cargo cache artifacts
        toml_path = sandbox / "Cargo.toml"
        toml_txt = toml_path.read_text(encoding="utf-8")
        # Force unique package name while keeping lib name = kernel_rs
        crate_pkg = f"e2e_{task_dir.name}"
        toml_txt = re.sub(r'(?m)^name\s*=\s*"[^"]+"', f'name = "{crate_pkg}"', toml_txt, count=1)
        toml_path.write_text(toml_txt, encoding="utf-8")

        with CARGO_LOCK:
            bld = subprocess.run(
                ["cargo", "build", "--release", "--manifest-path", str(toml_path)],
                cwd=str(sandbox),
                env=env,
                capture_output=True,
                text=True,
                timeout=180,
            )
            if bld.returncode != 0:
                err = (bld.stderr or bld.stdout).strip()
                return False, f"STAGE=cargo_build\n{err[-4500:]}", {"stage": "compile"}
            built_so = CARGO_TARGET / "release" / "libkernel_rs.so"
            if not built_so.exists():
                return False, "STAGE=cargo_build\nCargo succeeded but libkernel_rs.so not found. Ensure [lib] name = \"kernel_rs\" and crate-type = [\"cdylib\"].", {"stage": "compile"}
            so_path = out_dir / "kernel_rs.so"
            shutil.copy2(built_so, so_path)
        mod_name = "kernel_rs"
    else:
        raise ValueError(lang)

    # 2. Differential Verify + Performance Benchmark in clean child process
    ver = subprocess.run(
        [sys.executable, "-c", VERIFY_CHILD_SCRIPT, str(task_dir), mod_name, str(so_path), str(py_baseline_ms)],
        cwd=str(sandbox),
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    if ver.returncode != 0:
        err = (ver.stderr or ver.stdout).strip()
        return False, f"STAGE=verify_failed\n{err[-2500:]}", {"stage": "verify"}

    bench_info = {}
    for line in ver.stdout.splitlines():
        if line.startswith("BENCH_JSON:"):
            bench_info = json.loads(line[len("BENCH_JSON:") :])
            break
    if not bench_info:
        return False, f"STAGE=verify_failed\nNo benchmark result returned:\n{ver.stdout}", {"stage": "verify"}

    if bench_info["speedup"] < min_speedup:
        return (
            False,
            f"STAGE=perf_failed\nCorrectness passed, but runtime was {bench_info['runtime_ms']:.2f} ms "
            f"({bench_info['speedup']:.1f}x vs Python {py_baseline_ms:.2f} ms), below the required {min_speedup:.0f}x native speedup threshold. Optimize to pure native speed.",
            {"stage": "perf", **bench_info},
        )

    bench_info["so_bytes"] = so_path.stat().st_size
    return True, "", bench_info


def run_single(
    lang: str,
    task_dir: Path,
    model: str,
    max_rounds: int,
    py_baseline_ms: float,
    pa_skill_text: str,
    force: bool = False,
) -> dict:
    task_name = task_dir.name
    run_file = RUNS_DIR / f"{lang}__{task_name}.json"
    if run_file.exists() and not force:
        existing = json.loads(run_file.read_text(encoding="utf-8"))
        if existing.get("model") == model:
            print(f"  [SKIP cached] {lang:9s} | {task_name} -> pass={existing['final_pass']} rounds={existing['rounds_used']}")
            return existing

    expected_files = {
        "pa": ["kernel.pa"],
        "cython": ["kernel.pyx", "setup.py"],
        "rust_pyo3": ["Cargo.toml", "src/lib.rs"],
    }[lang]

    spec_md = (task_dir / "spec.md").read_text(encoding="utf-8")
    init_prompt = make_initial_prompt(lang, spec_md, pa_skill_text)
    skill_tokens = tok_count(pa_skill_text) if lang == "pa" else 0

    sandbox = Path(tempfile.mkdtemp(prefix=f"pa_e2e_{lang}_{task_name}_"))
    conv_id: str | None = None
    prev_usage = {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "cache_read_tokens": 0, "total_tokens": 0}
    rounds_log: list[dict] = []
    cum_error_tokens = 0
    cum_gen_code_tokens = 0
    final_code_tokens = 0
    final_pass = False
    bench_info: dict = {}

    try:
        next_prompt = init_prompt
        for rnd in range(1, max_rounds + 1):
            resp = call_agy(next_prompt, model=model, conversation_id=conv_id)
            conv_id = resp["conversation_id"]
            usage = resp.get("usage", {})
            delta = {k: usage.get(k, 0) - prev_usage.get(k, 0) for k in prev_usage}
            prev_usage = {k: usage.get(k, 0) for k in prev_usage}

            text = resp.get("response", "")
            files, parse_err = extract_files(text, expected_files)
            gen_tok = sum(tok_count(v) for v in files.values()) if files else tok_count(text)
            cum_gen_code_tokens += gen_tok
            final_code_tokens = gen_tok

            if parse_err:
                ok = False
                err_msg = f"STAGE=parse_error\n{parse_err}"
                stage_info = {"stage": "parse"}
            else:
                ok, err_msg, stage_info = compile_and_verify(
                    lang=lang,
                    task_dir=task_dir,
                    files=files,
                    sandbox=sandbox,
                    py_baseline_ms=py_baseline_ms,
                )

            err_tok = tok_count(err_msg) if err_msg else 0
            cum_error_tokens += err_tok

            rounds_log.append(
                {
                    "round": rnd,
                    "ok": ok,
                    "stage": "pass" if ok else stage_info.get("stage", "error"),
                    "wall_s": resp.get("_wall_s", 0.0),
                    "delta_usage": delta,
                    "generated_code_tokens": gen_tok,
                    "error_tokens": err_tok,
                    "error_preview": err_msg[:300] if err_msg else "",
                }
            )
            if ok:
                final_pass = True
                bench_info = stage_info
                break

            # Prepare compact repair prompt for next round
            next_prompt = (
                "The previous submission failed validation:\n\n"
                f"```\n{err_msg}\n```\n\n"
                "Fix the issue and output the COMPLETE updated file(s) using the exact same `FILE: <path>` fenced block format. "
                "Do NOT call any tools. No extra explanation."
            )
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)

    result = {
        "lang": lang,
        "task": task_name,
        "model": model,
        "conversation_id": conv_id,
        "pass_at_1": bool(rounds_log and rounds_log[0]["ok"]),
        "final_pass": final_pass,
        "rounds_used": len(rounds_log),
        "skill_prefix_tokens": skill_tokens,
        "spec_tokens": tok_count(spec_md),
        "cum_error_tokens": cum_error_tokens,
        "cum_generated_code_tokens": cum_gen_code_tokens,
        "final_code_tokens": final_code_tokens,
        "agy_usage": prev_usage,
        "total_wall_s": round(sum(r["wall_s"] for r in rounds_log), 2),
        "bench": bench_info,
        "rounds": rounds_log,
    }
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    run_file.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    status = "PASS" if final_pass else "FAIL"
    spd = f"{bench_info.get('speedup', 0):.1f}x" if final_pass else "-"
    print(
        f"  [{status}] {lang:9s} | {task_name:22s} | rounds={len(rounds_log)} | "
        f"out_tok={prev_usage['output_tokens']:5d} (think={prev_usage['thinking_tokens']:5d}) | "
        f"err_tok={cum_error_tokens:4d} | speedup={spd}"
    )
    return result


def compute_billing_models(runs_by_lang: dict[str, list[dict]], pa_skill_tok: int) -> dict[str, dict]:
    """Compute realistic API billing models incorporating 100% Prompt Cache hit on static Pa skill.

    Weights (standard modern frontier API ratios):
      - Cached Input (Prompt Cache Hit): 0.1x
      - Cache Write (one-time cold prefix): 1.25x
      - Uncached Input (task spec + compiler error logs): 1.0x
      - Output (visible code + thinking tokens, NEVER cacheable): 5.0x
    """
    summary: dict[str, dict] = {}
    for lang, items in runs_by_lang.items():
        n = len(items)
        total_out = sum(r["agy_usage"]["output_tokens"] for r in items)
        total_think = sum(r["agy_usage"]["thinking_tokens"] for r in items)
        total_err = sum(r["cum_error_tokens"] for r in items)
        total_spec = sum(r["spec_tokens"] for r in items)
        total_rounds = sum(r["rounds_used"] for r in items)
        total_gen_code = sum(r["cum_generated_code_tokens"] for r in items)
        final_code = sum(r["final_code_tokens"] for r in items)
        pass1 = sum(1 for r in items if r["pass_at_1"])
        pass_final = sum(1 for r in items if r["final_pass"])
        agy_uncached_in = sum(r["agy_usage"]["input_tokens"] for r in items)
        agy_cache_read = sum(r["agy_usage"]["cache_read_tokens"] for r in items)
        skill_tok = pa_skill_tok if lang == "pa" else 0

        # Protocol-level (excluding agy's fixed 14k IDE harness prompt, identical for all langs):
        # 1) 6-task suite amortized (1x Skill Cache Write on task 1, then 100% Cache Hit across all remaining turns)
        skill_write_w = skill_tok * 1.25 if skill_tok > 0 else 0.0
        skill_read_hits = max(0, total_rounds - 1)
        skill_read_w = skill_tok * 0.1 * skill_read_hits if skill_tok > 0 else 0.0
        # Spec + error logs (uncached when newly sent) + repair-turn history replay (cached 0.1x)
        # Compute exact per-task replay cost across rounds
        dyn_in_w = 0.0
        for r in items:
            # Round 1 sends spec (uncached)
            dyn_in_w += r["spec_tokens"] * 1.0
            # Subsequent repair rounds: previous turns hit cache (0.1x), new compiler error is uncached (1.0x)
            hist_tok = r["spec_tokens"]
            for idx, rnd in enumerate(r["rounds"]):
                if idx > 0:
                    dyn_in_w += hist_tok * 0.1
                    prev_err = r["rounds"][idx - 1]["error_tokens"]
                    dyn_in_w += prev_err * 1.0
                    hist_tok += prev_err
                hist_tok += rnd["generated_code_tokens"]

        out_w = total_out * 5.0
        suite_weighted = out_w + dyn_in_w + skill_write_w + skill_read_w

        # Steady-state (100% Cache Hit on Skill — already warm in session)
        steady_skill_read_w = skill_tok * 0.1 * total_rounds if skill_tok > 0 else 0.0
        steady_weighted = out_w + dyn_in_w + steady_skill_read_w

        # Cold-start independent tasks (no cross-task cache; cache only hits on repair turns within same task)
        cold_skill_w = sum(
            (skill_tok * 1.25 + skill_tok * 0.1 * max(0, r["rounds_used"] - 1)) if skill_tok > 0 else 0.0
            for r in items
        )
        cold_weighted = out_w + dyn_in_w + cold_skill_w

        # USD estimates:
        # Tier A (Claude Sonnet class: $3/1M base input, $15/1M output, 0.1x cache read) -> $3 per 1M weighted tokens
        # Tier B (Gemini Pro class: $1.25/1M base input, $10/1M output) -> exact calc
        usd_sonnet_suite = suite_weighted * 3.0 / 1_000_000.0
        usd_sonnet_steady = steady_weighted * 3.0 / 1_000_000.0

        # Real raw agy cache hit rate on repair turns
        total_agy_in_all = agy_uncached_in + agy_cache_read
        agy_cache_pct = (agy_cache_read / total_agy_in_all * 100.0) if total_agy_in_all > 0 else 0.0

        summary[lang] = {
            "tasks": n,
            "pass_at_1": pass1,
            "final_pass": pass_final,
            "total_rounds": total_rounds,
            "avg_rounds": round(total_rounds / n, 2) if n else 0.0,
            "total_output_tokens": total_out,
            "total_thinking_tokens": total_think,
            "total_visible_output_tokens": total_out - total_think,
            "total_compiler_error_tokens": total_err,
            "total_generated_code_tokens": total_gen_code,
            "final_code_tokens": final_code,
            "agy_uncached_input_tokens": agy_uncached_in,
            "agy_cache_read_tokens": agy_cache_read,
            "agy_cache_hit_pct": round(agy_cache_pct, 1),
            "weighted_output": round(out_w, 1),
            "weighted_dyn_input": round(dyn_in_w, 1),
            "weighted_skill_cold": round(cold_skill_w, 1),
            "weighted_skill_suite": round(skill_write_w + skill_read_w, 1),
            "weighted_skill_steady": round(steady_skill_read_w, 1),
            "total_weighted_cold": round(cold_weighted, 1),
            "total_weighted_suite": round(suite_weighted, 1),
            "total_weighted_steady": round(steady_weighted, 1),
            "usd_sonnet_suite": round(usd_sonnet_suite, 4),
            "usd_sonnet_steady": round(usd_sonnet_steady, 4),
        }
    return summary


def render_e2e_report(model: str, max_rounds: int, runs: list[dict], summary: dict[str, dict], pa_skill_tok: int) -> str:
    lines: list[str] = []
    lines.append("# Phase 2: End-to-End LLM Generation & Self-Healing Token Benchmark")
    lines.append("")
    lines.append(
        f"> Model: `{model}` (via `agy --output-format json`), Max Repair Rounds: `{max_rounds}`, "
        f"Tasks: `6` (`t1`–`t6`), Performance Gate: `>= 10×` speedup vs Pure Python + automated differential verification. "
        f"Pa group provided verbatim `site/llms.txt` (`{pa_skill_tok:,}` tokens) + `pac check --ai-diagnostic`."
    )
    lines.append("")
    lines.append("## 1. Headline Summary (All 6 Tasks Combined)")
    lines.append("")
    lines.append(
        "| Language | Pass@1 | Final Pass (<=5 rds) | Total Rounds | Real Output Tokens (incl. Thinking) | Thinking Tokens | Compiler Error Tokens | Cum. Generated Code | Steady-State Weighted Cost (100% Skill Cache) | vs Rust+PyO3 |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    rs_steady = summary["rust_pyo3"]["total_weighted_steady"]
    for lang, label in [
        ("pa", "**Pa (`llms.txt` + `--ai-diagnostic`)**"),
        ("cython", "Cython (`.pyx + setup.py`)"),
        ("rust_pyo3", "Rust + PyO3 (`lib.rs + Cargo.toml`)"),
    ]:
        s = summary[lang]
        delta = (s["total_weighted_steady"] - rs_steady) / rs_steady * 100.0 if rs_steady else 0.0
        sign = "+" if delta > 0 else ""
        lines.append(
            f"| {label} | {s['pass_at_1']}/{s['tasks']} | {s['final_pass']}/{s['tasks']} | {s['total_rounds']} ({s['avg_rounds']:.2f}/task) "
            f"| **{s['total_output_tokens']:,}** | {s['total_thinking_tokens']:,} | {s['total_compiler_error_tokens']:,} "
            f"| {s['total_generated_code_tokens']:,} | **{s['total_weighted_steady']:,.0f}** | {sign}{delta:.1f}% |"
        )

    lines.append("")
    lines.append("## 2. Prompt Cache (100% Skill Hit) Cost Breakdown")
    lines.append("")
    lines.append(
        "Pricing weights: `Output (code + thinking) = 5.0×` (uncacheable), `Uncached Input (spec + error logs) = 1.0×`, "
        "`Cache Write = 1.25×`, `Prompt Cache Hit = 0.1×` (90% discount, e.g. Claude/Gemini context caching). "
        "USD column uses `$3 / $15` per 1M input/output tokens (`$3` per 1M weighted tokens)."
    )
    lines.append("")
    lines.append(
        "| Language | Output (`5×`) | Dynamic In + Errors | Skill Cost (Cold 6×Write) | Skill Cost (6-Task Amortized) | Skill Cost (100% Warm Cache) | Total Weighted (Amortized) | Total Weighted (100% Warm) | Est. USD (Warm, 6 tasks) |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for lang, label in [
        ("pa", "**Pa**"),
        ("cython", "Cython"),
        ("rust_pyo3", "Rust + PyO3"),
    ]:
        s = summary[lang]
        lines.append(
            f"| {label} | {s['weighted_output']:,.0f} | {s['weighted_dyn_input']:,.0f} "
            f"| {s['weighted_skill_cold']:,.0f} | {s['weighted_skill_suite']:,.0f} | {s['weighted_skill_steady']:,.0f} "
            f"| **{s['total_weighted_suite']:,.0f}** | **{s['total_weighted_steady']:,.0f}** | ${s['usd_sonnet_steady']:.4f} |"
        )

    lines.append("")
    lines.append("## 3. Per-Task Breakdown (Rounds, Real Output Tokens, Error Logs & Speedup)")
    lines.append("")
    lines.append(
        "| Task | Pa (Rds / OutTok / ErrTok / Spd) | Cython (Rds / OutTok / ErrTok / Spd) | Rust+PyO3 (Rds / OutTok / ErrTok / Spd) |"
    )
    lines.append("| --- | --- | --- | --- |")
    tasks_ordered = sorted({r["task"] for r in runs})
    lookup = {(r["lang"], r["task"]): r for r in runs}
    for t in tasks_ordered:
        cells = []
        for lang in ("pa", "cython", "rust_pyo3"):
            r = lookup.get((lang, t))
            if not r:
                cells.append("—")
                continue
            tag = "PASS" if r["final_pass"] else "FAIL"
            spd = f"{r['bench'].get('speedup', 0):.1f}×" if r["final_pass"] else "FAIL"
            cells.append(
                f"{tag} · {r['rounds_used']}rd · {r['agy_usage']['output_tokens']:,} out · {r['cum_error_tokens']:,} err · {spd}"
            )
        lines.append(f"| `{t}` | {cells[0]} | {cells[1]} | {cells[2]} |")

    lines.append("")
    lines.append("## 4. Raw `agy` Session Telemetry (Including Live Repair-Turn Cache Hits)")
    lines.append("")
    lines.append(
        "| Language | `agy` Uncached Input | `agy` Live `cache_read_tokens` | Live Cache Share (incl. repair turns) | Total Wall Time (s) |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: |")
    for lang, label in [("pa", "**Pa**"), ("cython", "Cython"), ("rust_pyo3", "Rust + PyO3")]:
        s = summary[lang]
        wall = sum(r["total_wall_s"] for r in runs if r["lang"] == lang)
        lines.append(
            f"| {label} | {s['agy_uncached_input_tokens']:,} | {s['agy_cache_read_tokens']:,} "
            f"| {s['agy_cache_hit_pct']:.1f}% | {wall:.1f}s |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="gemini-4-neon-medium")
    parser.add_argument("--max-rounds", type=int, default=5)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--langs", default="pa,cython,rust_pyo3")
    parser.add_argument("--tasks", default="all")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args()

    static_json = RESULTS_DIR / "static_results.json"
    if not static_json.exists():
        raise RuntimeError("Run Phase 1 (run_bench.py) first so static_results.json exists.")
    static_data = json.loads(static_json.read_text(encoding="utf-8"))
    py_baselines = {item["task"]: item["runtime_ms"]["python"] for item in static_data["tasks"]}

    pa_skill_text = (REPO_ROOT / "site" / "llms.txt").read_text(encoding="utf-8")
    pa_skill_tok = tok_count(pa_skill_text)

    langs = [x.strip() for x in args.langs.split(",") if x.strip()]
    all_task_dirs = sorted(p for p in TASKS_DIR.iterdir() if p.is_dir() and (p / "verify.py").exists())
    if args.tasks != "all":
        want = {x.strip() for x in args.tasks.split(",")}
        task_dirs = [p for p in all_task_dirs if p.name in want]
    else:
        task_dirs = all_task_dirs

    runs: list[dict] = []
    if args.report_only:
        for lang in langs:
            for td in task_dirs:
                p = RUNS_DIR / f"{lang}__{td.name}.json"
                if p.exists():
                    runs.append(json.loads(p.read_text(encoding="utf-8")))
    else:
        jobs = [(lang, td) for td in task_dirs for lang in langs]
        print(f"Starting Phase 2 E2E LLM Benchmark: {len(jobs)} runs (model={args.model}, max_rounds={args.max_rounds}, workers={args.workers})")
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {
                pool.submit(
                    run_single,
                    lang,
                    td,
                    args.model,
                    args.max_rounds,
                    py_baselines[td.name],
                    pa_skill_text,
                    args.force,
                ): (lang, td.name)
                for lang, td in jobs
            }
            for fut in concurrent.futures.as_completed(futs):
                lang, tname = futs[fut]
                try:
                    runs.append(fut.result())
                except Exception as exc:
                    print(f"  [CRASH] {lang} | {tname}: {exc}")
                    raise

    runs_by_lang = {lang: [r for r in runs if r["lang"] == lang] for lang in langs}
    summary = compute_billing_models(runs_by_lang, pa_skill_tok)

    out_json = RESULTS_DIR / "e2e_results.json"
    out_md = RESULTS_DIR / "e2e_report.md"
    payload = {
        "model": args.model,
        "max_rounds": args.max_rounds,
        "pa_skill_tokens": pa_skill_tok,
        "summary": summary,
        "runs": sorted(runs, key=lambda r: (r["task"], r["lang"])),
    }
    out_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    md = render_e2e_report(args.model, args.max_rounds, runs, summary, pa_skill_tok)
    out_md.write_text(md + "\n", encoding="utf-8")

    print("\n" + "=" * 72)
    print(md)
    print(f"Saved JSON: {out_json}")
    print(f"Saved Markdown: {out_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
