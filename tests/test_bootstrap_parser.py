"""Tests for the Stage 0 Bootstrap pure-Pa Flat-AST parser (`bootstrap/pac_parse.pa`)."""
from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path

from pa_lang.build import compile_pa

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_bootstrap_stage0_parser_self_parses_entire_repo(tmp_path: Path) -> None:
    """Compile bootstrap/pac_parse.pa natively and verify 0-error parity on all repo .pa files."""
    exe = compile_pa(
        str(REPO_ROOT / "bootstrap" / "pac_parse.pa"),
        out=str(tmp_path / "pac_parse"),
        mode="prod",
    )
    pa_files = sorted(
        list((REPO_ROOT / "pa_lang").rglob("*.pa"))
        + list((REPO_ROOT / "examples").rglob("*.pa"))
        + list((REPO_ROOT / "challenges").rglob("*.pa"))
        + list((REPO_ROOT / "bootstrap").rglob("*.pa"))
    )
    assert len(pa_files) >= 30

    res = subprocess.run([str(exe), *(str(p) for p in pa_files)], capture_output=True, text=True, encoding="utf-8", check=True)
    reports = json.loads(res.stdout)
    assert len(reports) == len(pa_files)

    for rep in reports:
        assert rep["ok"] is True, f"parse failed on {rep['file']}: {rep['diagnostics']}"
        assert rep["errors"] == 0
        p = Path(rep["file"])
        tr = ast.parse(p.read_text(encoding="utf-8"), str(p))
        py_defs = []
        py_imps = 0
        for n in tr.body:
            if isinstance(n, ast.FunctionDef):
                py_defs.append(("def", n.name, n.lineno))
            elif isinstance(n, ast.ClassDef):
                py_defs.append(("struct", n.name, n.lineno))
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                py_imps += 1
        pa_defs = [(d["kind"], d["name"], d["line"]) for d in rep["defs"]]
        assert pa_defs == py_defs, f"defs mismatch on {p}"
        assert rep["imports"] == py_imps, f"imports mismatch on {p}"

    # Verify PA_E000 JSON emission on invalid syntax
    bad = tmp_path / "bad_syntax.pa"
    bad.write_text("def broken(a b):\n    return 1\n", encoding="utf-8")
    r_bad = subprocess.run([str(exe), str(bad)], capture_output=True, text=True, encoding="utf-8")
    assert r_bad.returncode == 1
    bad_rep = json.loads(r_bad.stdout)
    assert bad_rep[0]["ok"] is False
    assert bad_rep[0]["diagnostics"][0]["code"] == "PA_E000"
    assert bad_rep[0]["diagnostics"][0]["line"] == 1

    # Verify --bench mode outputs valid metrics JSON
    r_bench = subprocess.run([str(exe), "--bench", "2", str(REPO_ROOT / "bootstrap" / "pa_parse.pa")],
                             capture_output=True, text=True, encoding="utf-8", check=True)
    bm = json.loads(r_bench.stdout)
    assert bm["total_errors"] == 0 and bm["total_nodes"] > 500 and bm["mb_per_sec"] > 0.0
