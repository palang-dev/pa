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


def apply_search_replace_patches(
    response_text: str, current_files: dict[str, str]
) -> tuple[dict[str, str] | None, str | None]:
    """Apply minimal `<<<<<<< SEARCH / ======= / >>>>>>> REPLACE` patches to current_files."""
    blocks = re.findall(
        r"<<<<<<<\s*SEARCH\s*\n(.*?)\n=======\s*\n(.*?)\n>>>>>>>\s*REPLACE",
        response_text,
        re.DOTALL,
    )
    if not blocks:
        return None, None
    updated = dict(current_files)
    # Optional file header before each patch; defaults to sole file (e.g. kernel.pa)
    default_file = next(iter(updated))
    for search_txt, repl_txt in blocks:
        matched_key = None
        for fname, content in updated.items():
            if search_txt in content:
                matched_key = fname
                break
        if matched_key is None:
            return None, f"SEARCH block not found in {default_file}: {search_txt[:120]!r}"
        updated[matched_key] = updated[matched_key].replace(search_txt, repl_txt, 1)
    return updated, None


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


def make_initial_prompt(lang: str, spec_md: str, pa_skill_text: str, rust_skill_text: str = "", cython_skill_text: str = "") -> str:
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
    elif lang == "cython_skill":
        lang_rules = (
            "TARGET LANGUAGE: High-performance Cython (compiled with `python setup.py build_ext`).\n"
            "OUTPUT FORMAT: Output exactly TWO files:\n"
            "FILE: kernel.pyx\n"
            "```cython\n<code here>\n```\n"
            "FILE: setup.py\n"
            "```python\n<setup.py>\n```\n"
            "MODULE NAME: `kernel_cy`.\n\n"
            "=== CYTHON SKILL (STATIC REFERENCE) ===\n"
            f"{cython_skill_text}\n"
            "=== END CYTHON SKILL ===\n"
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
    elif lang == "rust_pyo3_skill":
        lang_rules = (
            "TARGET LANGUAGE: Rust + PyO3 (`cargo build --release`).\n"
            "OUTPUT FORMAT: Output exactly TWO files:\n"
            "FILE: Cargo.toml\n"
            "```toml\n<Cargo.toml>\n```\n"
            "FILE: src/lib.rs\n"
            "```rust\n<code here>\n```\n"
            "MODULE NAME: `kernel_rs`.\n\n"
            "=== RUST + PYO3 SKILL (STATIC REFERENCE) ===\n"
            f"{rust_skill_text}\n"
            "=== END RUST + PYO3 SKILL ===\n"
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

    fix_note = ""
    # 1. Build
    if lang == "pa":
        pac_bin = shutil.which("pac", path=env["PATH"])
        src = sandbox / "kernel.pa"
        pre_fix_lines = src.read_text(encoding="utf-8").splitlines()
        chk = subprocess.run(
            [pac_bin, "check", "--fix", "--ai-diagnostic", "--compact", str(src)],
            cwd=str(sandbox),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        post_fix_lines = src.read_text(encoding="utf-8").splitlines()
        fix_note = ""
        if post_fix_lines != pre_fix_lines:
            changed = []
            for idx, (old_ln, new_ln) in enumerate(zip(pre_fix_lines, post_fix_lines), 1):
                if old_ln != new_ln:
                    changed.append(f"L{idx}: {old_ln.strip()}  ==>  {new_ln.strip()}")
            if len(post_fix_lines) != len(pre_fix_lines):
                changed.append(f"(line count changed {len(pre_fix_lines)} -> {len(post_fix_lines)}; stderr: {chk.stderr.strip().replace(str(sandbox) + '/', '')})")
            if changed:
                fix_note = "\n\nNOTE (`pac check --fix` already updated kernel.pa on disk; match these lines in SEARCH):\n" + "\n".join(changed[:12])

        if chk.returncode != 0:
            err = chk.stdout.strip().replace(str(sandbox) + "/", "")
            # Phase 3 on-demand micro-rule routing: load only cited rule_doc(s)
            micro_rules_txt = ""
            try:
                tickets = json.loads(chk.stdout)
                loaded = set()
                for t in tickets:
                    rd = t.get("rule_doc")
                    if rd and rd not in loaded:
                        rp = REPO_ROOT / rd
                        if rp.is_file():
                            loaded.add(rd)
                            micro_rules_txt += f"\n\n--- ON-DEMAND RULE ({rd}) ---\n{rp.read_text(encoding='utf-8').strip()}"
            except Exception:
                pass
            return False, f"STAGE=pac_check_fix_compact\n{err}{fix_note}{micro_rules_txt}", {"stage": "compile"}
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
            err = (bld.stdout + "\n" + bld.stderr).strip().replace(str(sandbox) + "/", "")
            return False, f"STAGE=pac_build\n{err}{fix_note}", {"stage": "compile"}
        mod_name = "kernel_pa"

    elif lang in ("cython", "cython_skill"):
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

    elif lang in ("rust_pyo3", "rust_pyo3_skill"):
        # Give each task a unique crate name so parallel builds never overwrite Cargo cache artifacts
        toml_path = sandbox / "Cargo.toml"
        toml_txt = toml_path.read_text(encoding="utf-8")
        # Force unique package name while keeping lib name = kernel_rs
        crate_pkg = f"e2e_{lang}_{task_dir.name}"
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
        return False, f"STAGE=verify_failed\n{err[-2500:]}{fix_note}", {"stage": "verify"}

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
    draft_model: str,
    repair_model: str,
    max_rounds: int,
    py_baseline_ms: float,
    pa_skill_text: str,
    rust_skill_text: str,
    cython_skill_text: str,
    runs_dir: Path,
    force: bool = False,
) -> dict:
    task_name = task_dir.name
    run_file = runs_dir / f"{lang}__{task_name}.json"
    model_tag = draft_model if draft_model == repair_model else f"{draft_model}->{repair_model}"
    if run_file.exists() and not force:
        existing = json.loads(run_file.read_text(encoding="utf-8"))
        if existing.get("model") == model_tag:
            print(f"  [SKIP cached] {lang:15s} | {task_name} -> pass={existing['final_pass']} rounds={existing['rounds_used']}")
            return existing

    expected_files = {
        "pa": ["kernel.pa"],
        "cython": ["kernel.pyx", "setup.py"],
        "cython_skill": ["kernel.pyx", "setup.py"],
        "rust_pyo3": ["Cargo.toml", "src/lib.rs"],
        "rust_pyo3_skill": ["Cargo.toml", "src/lib.rs"],
    }[lang]

    spec_md = (task_dir / "spec.md").read_text(encoding="utf-8")
    init_prompt = make_initial_prompt(lang, spec_md, pa_skill_text, rust_skill_text, cython_skill_text)
    skill_tokens = {
        "pa": tok_count(pa_skill_text),
        "rust_pyo3_skill": tok_count(rust_skill_text),
        "cython_skill": tok_count(cython_skill_text),
    }.get(lang, 0)

    sandbox = Path(tempfile.mkdtemp(prefix=f"pa_e2e_{lang}_{task_name}_"))
    conv_id: str | None = None
    prev_usage = {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "cache_read_tokens": 0, "total_tokens": 0}
    rounds_log: list[dict] = []
    cum_error_tokens = 0
    cum_gen_code_tokens = 0
    final_code_tokens = 0
    final_pass = False
    bench_info: dict = {}
    current_files: dict[str, str] = {}

    try:
        next_prompt = init_prompt
        for rnd in range(1, max_rounds + 1):
            cur_model = draft_model if rnd == 1 else repair_model
            resp = call_agy(next_prompt, model=cur_model, conversation_id=conv_id)
            conv_id = resp["conversation_id"]
            usage = resp.get("usage", {})
            delta = {k: usage.get(k, 0) - prev_usage.get(k, 0) for k in prev_usage}
            prev_usage = {k: usage.get(k, 0) for k in prev_usage}

            text = resp.get("response", "")
            files: dict[str, str] = {}
            parse_err: str | None = None
            if rnd > 1 and current_files:
                patched, patch_err = apply_search_replace_patches(text, current_files)
                if patched is not None:
                    files = patched
                    gen_tok = tok_count(text)  # only the tiny diff tokens emitted!
                elif patch_err is not None:
                    parse_err = patch_err
                    gen_tok = tok_count(text)
                else:
                    files, parse_err = extract_files(text, expected_files)
                    gen_tok = sum(tok_count(v) for v in files.values()) if files else tok_count(text)
            else:
                files, parse_err = extract_files(text, expected_files)
                gen_tok = sum(tok_count(v) for v in files.values()) if files else tok_count(text)

            cum_gen_code_tokens += gen_tok
            if files and not parse_err:
                current_files = files
                final_code_tokens = sum(tok_count(v) for v in files.values())
            else:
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
                # Refresh current_files from sandbox in case `pac check --fix` mutated kernel.pa in place
                if lang == "pa" and (sandbox / "kernel.pa").is_file():
                    current_files["kernel.pa"] = (sandbox / "kernel.pa").read_text(encoding="utf-8")
                    final_code_tokens = tok_count(current_files["kernel.pa"])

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

            # Prepare compact repair prompt: enforce minimal SEARCH/REPLACE diff patches for skill-assisted groups
            if lang in ("pa", "rust_pyo3_skill", "cython_skill"):
                target_hint = (
                    "kernel.pa" if lang == "pa"
                    else ("kernel.pyx or setup.py" if lang == "cython_skill" else "src/lib.rs or Cargo.toml")
                )
                next_prompt = (
                    "The previous submission failed validation:\n\n"
                    f"```\n{err_msg}\n```\n\n"
                    "Do NOT rewrite the whole file. Output ONLY minimal SEARCH/REPLACE patch block(s):\n"
                    f"<<<<<<< SEARCH\n<exact lines from {target_hint}>\n=======\n<replacement lines>\n>>>>>>> REPLACE\n"
                    "Do NOT call any tools. No extra explanation."
                )
            else:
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
        "model": model_tag,
        "draft_model": draft_model,
        "repair_model": repair_model,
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
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_file.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    status = "PASS" if final_pass else "FAIL"
    spd = f"{bench_info.get('speedup', 0):.1f}x" if final_pass else "-"
    print(
        f"  [{status}] {lang:9s} | {task_name:22s} | rounds={len(rounds_log)} | "
        f"out_tok={prev_usage['output_tokens']:5d} (think={prev_usage['thinking_tokens']:5d}) | "
        f"err_tok={cum_error_tokens:4d} | speedup={spd}"
    )
    return result


def compute_billing_models(runs_by_lang: dict[str, list[dict]], skill_tok_map: dict[str, int]) -> dict[str, dict]:
    """Compute realistic API billing models incorporating 100% Prompt Cache hit on static skills.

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
        skill_tok = skill_tok_map.get(lang, 0)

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


def render_e2e_report(model: str, max_rounds: int, runs: list[dict], summary: dict[str, dict], pa_skill_tok: int, pa_prefix_label: str = "skills/core_cheatsheet.md") -> str:
    lines: list[str] = []
    lines.append("# Phase 2: End-to-End LLM Generation & Self-Healing Token Benchmark")
    lines.append("")
    lines.append(
        f"> Model: `{model}` (via `agy --output-format json`), Max Repair Rounds: `{max_rounds}`, "
        f"Tasks: `6` (`t1`–`t6`), Performance Gate: `>= 10×` speedup vs Pure Python + automated differential verification. "
        f"Pa group provided `{pa_prefix_label}` (`{pa_skill_tok:,}` tokens) + `pac check --fix --ai-diagnostic --compact` + on-demand `skills/rules/*.md`."
    )
    lines.append("")
    lines.append("## 1. Headline Summary (All 6 Tasks Combined)")
    lines.append("")
    lines.append(
        "| Language | Pass@1 | Final Pass (<=5 rds) | Total Rounds | Real Output Tokens (incl. Thinking) | Thinking Tokens | Compiler Error Tokens | Cum. Generated Code | Steady-State Weighted Cost (100% Skill Cache) | vs Rust+PyO3 |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    lang_labels = {
        "pa": "**Pa (`core_cheatsheet` + `--fix --compact`)**",
        "rust_pyo3_skill": "Rust + PyO3 (**Skill-Assisted**, `rust_pyo3_fast.md`)",
        "cython_skill": "Cython (**Skill-Assisted**, `cython_fast.md`)",
        "rust_pyo3": "Rust + PyO3 (Bare 0-shot)",
        "cython": "Cython (Bare 0-shot)",
    }
    ordered_langs = [l for l in ("pa", "rust_pyo3_skill", "cython_skill", "rust_pyo3", "cython") if l in summary]
    rs_steady = summary.get("rust_pyo3", summary[ordered_langs[0]])["total_weighted_steady"]
    for lang in ordered_langs:
        label = lang_labels.get(lang, lang)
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
    for lang in ordered_langs:
        label = lang_labels.get(lang, lang)
        s = summary[lang]
        lines.append(
            f"| {label} | {s['weighted_output']:,.0f} | {s['weighted_dyn_input']:,.0f} "
            f"| {s['weighted_skill_cold']:,.0f} | {s['weighted_skill_suite']:,.0f} | {s['weighted_skill_steady']:,.0f} "
            f"| **{s['total_weighted_suite']:,.0f}** | **{s['total_weighted_steady']:,.0f}** | ${s['usd_sonnet_steady']:.4f} |"
        )

    lines.append("")
    lines.append("## 3. Per-Task Breakdown (Rounds, Real Output Tokens, Error Logs & Speedup)")
    lines.append("")
    hdr = " | ".join(f"{l} (Rds / Out / Err / Spd)" for l in ordered_langs)
    sep = " | ".join("---" for _ in ordered_langs)
    lines.append(f"| Task | {hdr} |")
    lines.append(f"| --- | {sep} |")
    tasks_ordered = sorted({r["task"] for r in runs})
    lookup = {(r["lang"], r["task"]): r for r in runs}
    for t in tasks_ordered:
        cells = []
        for lang in ordered_langs:
            r = lookup.get((lang, t))
            if not r:
                cells.append("—")
                continue
            tag = "PASS" if r["final_pass"] else "FAIL"
            spd = f"{r['bench'].get('speedup', 0):.1f}×" if r["final_pass"] else "FAIL"
            cells.append(
                f"{tag} · {r['rounds_used']}rd · {r['agy_usage']['output_tokens']:,} out · {r['cum_error_tokens']:,} err · {spd}"
            )
        lines.append(f"| `{t}` | " + " | ".join(cells) + " |")

    lines.append("")
    lines.append("## 4. Raw `agy` Session Telemetry (Including Live Repair-Turn Cache Hits)")
    lines.append("")
    lines.append(
        "| Language | `agy` Uncached Input | `agy` Live `cache_read_tokens` | Live Cache Share (incl. repair turns) | Total Wall Time (s) |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: |")
    for lang in ordered_langs:
        label = lang_labels.get(lang, lang)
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
    parser.add_argument("--draft-model", default=None, help="optional lower-thinking model for Round 1 drafting")
    parser.add_argument("--repair-model", default=None, help="optional stronger model for Round 2+ micro-surgery")
    parser.add_argument("--out-tag", default="", help="optional tag for separate results dir/files (e.g. v4_tiered)")
    parser.add_argument("--max-rounds", type=int, default=5)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--langs", default="pa,cython,rust_pyo3")
    parser.add_argument("--tasks", default="all")
    parser.add_argument("--pa-prefix", choices=("core", "llms"), default="core")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args()

    draft_model = args.draft_model or args.model
    repair_model = args.repair_model or args.model
    model_tag = draft_model if draft_model == repair_model else f"{draft_model}->{repair_model}"
    runs_dir = (RESULTS_DIR / f"e2e_runs_{args.out_tag}") if args.out_tag else RUNS_DIR

    static_json = RESULTS_DIR / "static_results.json"
    if not static_json.exists():
        raise RuntimeError("Run Phase 1 (run_bench.py) first so static_results.json exists.")
    static_data = json.loads(static_json.read_text(encoding="utf-8"))
    py_baselines = {item["task"]: item["runtime_ms"]["python"] for item in static_data["tasks"]}

    pa_prefix_rel = "skills/core_cheatsheet.md" if args.pa_prefix == "core" else "site/llms.txt"
    pa_skill_text = (REPO_ROOT / pa_prefix_rel).read_text(encoding="utf-8")
    pa_skill_tok = tok_count(pa_skill_text)
    rust_skill_path = ROOT / "skills" / "rust_pyo3_fast.md"
    rust_skill_text = rust_skill_path.read_text(encoding="utf-8") if rust_skill_path.is_file() else ""
    rust_skill_tok = tok_count(rust_skill_text) if rust_skill_text else 0
    cython_skill_path = ROOT / "skills" / "cython_fast.md"
    cython_skill_text = cython_skill_path.read_text(encoding="utf-8") if cython_skill_path.is_file() else ""
    cython_skill_tok = tok_count(cython_skill_text) if cython_skill_text else 0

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
                p = runs_dir / f"{lang}__{td.name}.json"
                if p.exists():
                    runs.append(json.loads(p.read_text(encoding="utf-8")))
    else:
        jobs = [(lang, td) for td in task_dirs for lang in langs]
        print(f"Starting Phase 2 E2E LLM Benchmark: {len(jobs)} runs (model={model_tag}, max_rounds={args.max_rounds}, workers={args.workers})")
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {
                pool.submit(
                    run_single,
                    lang,
                    td,
                    draft_model,
                    repair_model,
                    args.max_rounds,
                    py_baselines[td.name],
                    pa_skill_text,
                    rust_skill_text,
                    cython_skill_text,
                    runs_dir,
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
    summary = compute_billing_models(
        runs_by_lang, {"pa": pa_skill_tok, "rust_pyo3_skill": rust_skill_tok, "cython_skill": cython_skill_tok}
    )

    suffix = f"_{args.out_tag}" if args.out_tag else ""
    out_json = RESULTS_DIR / f"e2e_results{suffix}.json"
    out_md = RESULTS_DIR / f"e2e_report{suffix}.md"
    payload = {
        "model": model_tag,
        "draft_model": draft_model,
        "repair_model": repair_model,
        "max_rounds": args.max_rounds,
        "pa_prefix": pa_prefix_rel,
        "pa_skill_tokens": pa_skill_tok,
        "summary": summary,
        "runs": sorted(runs, key=lambda r: (r["task"], r["lang"])),
    }
    out_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    md = render_e2e_report(model_tag, args.max_rounds, runs, summary, pa_skill_tok, pa_prefix_label=pa_prefix_rel)
    out_md.write_text(md + "\n", encoding="utf-8")

    print("\n" + "=" * 72)
    print(md)
    print(f"Saved JSON: {out_json}")
    print(f"Saved Markdown: {out_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
