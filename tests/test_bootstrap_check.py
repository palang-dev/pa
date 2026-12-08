"""Differential parity and end-to-end tests for Stage 1 native `bootstrap/pac_check.pa`."""
from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path

import pytest

from pa_lang.build import compile_pa
from pa_lang.diagnostics import DiagnosticSink
from pa_lang.validator import Validator

REPO_ROOT = Path(__file__).resolve().parent.parent

STAGE1_CODES = {
    "PA_E000", "PA_E001", "PA_E003", "PA_E005", "PA_E031",
    "PA_E042", "PA_E050", "PA_W051", "PA_E051",
    "PA_W060", "PA_E060", "PA_W061", "PA_E061", "PA_W062", "PA_E062",
    "PA_E071", "PA_E073", "PA_E081", "PA_E087", "PA_E088", "PA_E089",
}


def test_bootstrap_stage1_pac_check_parity_and_rules(tmp_path: Path) -> None:
    """Compile bootstrap/pac_check.pa natively and verify 100% parity on repo + adversarial cases."""
    exe = compile_pa(
        str(REPO_ROOT / "bootstrap" / "pac_check.pa"),
        out=str(tmp_path / "pac_check"),
        mode="prod",
    )

    # 1. Whole-repo self-check + differential parity against Python Validator
    pa_files = sorted(
        list((REPO_ROOT / "pa_lang").rglob("*.pa"))
        + list((REPO_ROOT / "examples").rglob("*.pa"))
        + list((REPO_ROOT / "challenges").rglob("*.pa"))
        + list((REPO_ROOT / "bootstrap").rglob("*.pa"))
    )
    assert len(pa_files) >= 34

    r = subprocess.run([str(exe), *(str(p) for p in pa_files)], capture_output=True, text=True, encoding="utf-8", check=True)
    tickets = json.loads(r.stdout)
    assert all(t["severity"] != "error" for t in tickets)

    pa_by_file: dict[str, list[tuple[str, int]]] = {}
    for t in tickets:
        pa_by_file.setdefault(t["file"], []).append((t["code"], t["line"]))

    for p in pa_files:
        src = p.read_text(encoding="utf-8")
        sink = DiagnosticSink(src, str(p))
        tr = ast.parse(src, str(p))
        Validator(tr, sink, [str(p.parent)]).run()
        py_set = sorted((d.code, d.location["line"]) for d in sink.items if d.code in STAGE1_CODES)
        pa_set = sorted(pa_by_file.get(str(p), []))
        assert pa_set == py_set, f"differential mismatch on {p}: pa={pa_set} vs py={py_set}"

    # 2. Adversarial rule coverage
    cases = [
        ("e001.pa", "import math\nimport requests\ndef main() -> int:\n    return 0\n", {"PA_E001"}),
        ("e003_cls.pa", "class Bad:\n    x: int\ndef f() -> int:\n    def inner() -> int:\n        return 1\n    return inner()\n", {"PA_E003"}),
        ("e003_ban.pa", "def f() -> int:\n    try:\n        return 1\n    return 0\n", {"PA_E003"}),
        ("e005.pa", "def f(a: int) -> int:\n    x: int = a\n    return x\n", {"PA_E005"}),
        ("e031.pa", "def f() -> int:\n    d = dict()\n    s = {1: 2}\n    return 0\n", {"PA_E031"}),
        ("e050_trans.pa", "def leaf(xs) -> void:\n    xs.append(1)\ndef mid(ys) -> void:\n    leaf(mut(ys))\ndef main() -> int:\n    a = [0] * 0\n    mid(a)\n    return len(a)\n", {"PA_E050"}),
        ("e051.pa", "def g(a, b, c, d, e, f) -> int:\n    return a + b + c + d + e + f\ndef main() -> int:\n    return g(1, 2, 3, 4, 5, 6)\n", {"PA_E051"}),
        ("e071_e073.pa", "def f(xs) -> int:\n    xs.extend(xs)\n    return xs[-1]\n", {"PA_E071", "PA_E073"}),
        ("e081.pa", "@export\ndef bad_exp(x):\n    return x\n", {"PA_E081"}),
        ("e087.pa", "def f() -> int:\n    xs = [1, 2, 3]\n    for x in xs:\n        xs.append(x)\n    return len(xs)\n", {"PA_E087"}),
        ("e088.pa", "def f(flag) -> int:\n    if flag:\n        val = 10\n    return val\n", {"PA_E088"}),
        ("e042_scalar.pa", "@parallel\ndef f(out) -> void:\n    acc = 0\n    for i in range(len(out)):\n        acc = acc + 1\n        out[i] = acc\n", {"PA_E042"}),
        ("e042_raw.pa", "def f(out) -> void:\n    for i in parallel(1, len(out)):\n        out[i] = out[i - 1] + 1\n", {"PA_E042"}),
        ("e089.pa", "def f(a, b) -> int:\n    a.append(1)\n    return len(b)\ndef main() -> int:\n    v = [0] * 0\n    return f(mut(v), v)\n", {"PA_E089"}),
    ]
    for fname, src, want in cases:
        fp = tmp_path / fname
        fp.write_text(src, encoding="utf-8")
        res = subprocess.run([str(exe), str(fp)], capture_output=True, text=True, encoding="utf-8")
        assert res.returncode == 1, f"{fname} expected exit 1"
        got = {t["code"] for t in json.loads(res.stdout)}
        assert want.issubset(got), f"{fname}: expected {want}, got {got}"

    # 3. --strict promotes PA_W061 warning to error; --max-tickets 1 caps output
    w_branches = "\n".join(f"    if x == {i}:\n        if x >= 0:\n            return {i}" for i in range(6))
    wf = tmp_path / "warn_only.pa"
    wf.write_text(f"def noisy(x) -> int:\n{w_branches}\n    return 0\n", encoding="utf-8")
    r_warn = subprocess.run([str(exe), str(wf)], capture_output=True, text=True, encoding="utf-8")
    assert r_warn.returncode == 0
    assert json.loads(r_warn.stdout)[0]["code"] == "PA_W061"
    r_strict = subprocess.run([str(exe), "--strict", "--max-tickets", "1", str(wf)], capture_output=True, text=True, encoding="utf-8")
    assert r_strict.returncode == 1
    st_t = json.loads(r_strict.stdout)
    assert len(st_t) == 1 and st_t[0]["severity"] == "error"

    # 4. --bench mode
    rb = subprocess.run([str(exe), "--bench", "2", str(REPO_ROOT / "bootstrap" / "pa_validate.pa")],
                        capture_output=True, text=True, encoding="utf-8", check=True)
    bm = json.loads(rb.stdout)
    assert bm["total_errors"] == 0 and bm["mb_per_sec"] > 0.0
