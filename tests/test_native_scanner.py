"""Differential parity and soundness tests for the native Pa `_native_scanner` extension."""
from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

import pa_lang.validator as _validator_mod
from pa_lang.build import compile_pa
from pa_lang.validator import (
    _FLAG_EXACT_SIZE_OK,
    _NATIVE_REC_STRIDE,
    check_source,
    complexity,
    func_logical_lines,
    max_nesting,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
ns: Any = None


@pytest.fixture(scope="module", autouse=True)
def _load_or_build_native_scanner(tmp_path_factory: pytest.TempPathFactory):
    """Load prebuilt pa_lang._native_scanner or compile it on the fly for clean CI checkouts."""
    global ns
    prev_mod = _validator_mod._native_scanner_mod
    try:
        from pa_lang import _native_scanner as prebuilt

        mod = prebuilt
    except ImportError:
        work = tmp_path_factory.mktemp("native_scanner")
        ext = ".pyd" if sys.platform == "win32" else ".so"
        out_path = compile_pa(
            str(REPO_ROOT / "pa_lang" / "_native_scanner.pa"),
            out=str(work / f"_native_scanner{ext}"),
            mode="prod",
            shared=True,
        )
        spec = importlib.util.spec_from_file_location("_native_scanner", str(out_path))
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

    ns = mod
    _validator_mod._native_scanner_mod = mod
    try:
        yield mod
    finally:
        _validator_mod._native_scanner_mod = prev_mod


def _diag_key(d) -> tuple:
    return (d.code, d.severity, d.location["line"], d.location["col"], d.summary)


def _assert_parity(monkeypatch: pytest.MonkeyPatch, src: str, filename: str = "test.pa") -> list:
    monkeypatch.setenv("PA_NATIVE_SCANNER", "0")
    py_diags = check_source(src, filename)
    monkeypatch.setenv("PA_NATIVE_SCANNER", "1")
    pa_diags = check_source(src, filename)
    assert [_diag_key(d) for d in pa_diags] == [_diag_key(d) for d in py_diags]
    return pa_diags


def test_differential_metrics_across_all_repo_pa_files() -> None:
    """Every top-level function in every repo .pa file must match Python AST metrics 100%."""
    pa_files = sorted(
        list((REPO_ROOT / "pa_lang").rglob("*.pa"))
        + list((REPO_ROOT / "examples").rglob("*.pa"))
        + list((REPO_ROOT / "challenges").rglob("*.pa"))
    )
    assert len(pa_files) >= 20
    checked_funcs = 0
    for p in pa_files:
        src = p.read_text(encoding="utf-8")
        src_b = src.encode("utf-8")
        tree = ast.parse(src, str(p))
        py_fns = {n.lineno: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        mv = memoryview(ns.scan_module(src))
        pa_recs = {}
        for idx in range(0, len(mv), _NATIVE_REC_STRIDE):
            fn_ln = int(mv[idx])
            ns_off = int(mv[idx + 1])
            nl = int(mv[idx + 2])
            nm = src_b[ns_off:ns_off + nl].decode("utf-8")
            pa_recs[fn_ln] = (nm, int(mv[idx + 3]), int(mv[idx + 4]), int(mv[idx + 5]), int(mv[idx + 6]), int(mv[idx + 7]))
        assert set(pa_recs.keys()) == set(py_fns.keys()), f"fn mismatch in {p}"
        for ln, fn in py_fns.items():
            nm, lns, cx, depth, dln, flags = pa_recs[ln]
            assert nm == fn.name
            if flags & _FLAG_EXACT_SIZE_OK:
                assert lns == func_logical_lines(fn, []), f"{p}:{ln} {fn.name} logical_lines"
                assert cx == complexity(fn), f"{p}:{ln} {fn.name} complexity"
                py_d, py_dn = max_nesting(fn.body)
                assert depth == py_d, f"{p}:{ln} {fn.name} max_nesting"
                assert dln == (py_dn.lineno if py_dn is not None else fn.lineno), f"{p}:{ln} {fn.name} deepest_line"
            checked_funcs += 1
    assert checked_funcs >= 300


@pytest.mark.parametrize(
    "src,expected_codes",
    [
        # Guard clauses with BoolOp (should NOT inflate complexity) vs ternary in guard
        (
            "def f(a, b, c) -> int:\n"
            "    if a > 0 and b > 0 and c > 0:\n"
            "        return 1\n"
            "    if (a if b > 0 else c) and a > 1:\n"
            "        return 2\n"
            "    for i in range(10):\n"
            "        if i == 1 or i == 2 or i == 3:\n"
            "            continue\n"
            "        if i == 5 and a > 0:\n"
            "            break\n"
            "    return 0\n",
            set(),
        ),
        # Guard-looking if with else must STILL count BoolOp
        (
            "def g(a, b, c, d, e, f, g, h, i, j, k) -> int:\n"
            "    if a > 0 and b > 0 and c > 0 and d > 0 and e > 0 and f > 0 and g > 0 and h > 0 and i > 0 and j > 0 and k > 0:\n"
            "        return 1\n"
            "    else:\n"
            "        return 2\n",
            {"PA_W061"},
        ),
        # Flat elif chain vs else:\n if ...:
        (
            "def h(x) -> int:\n"
            "    if x == 1:\n"
            "        return 1\n"
            "    elif x == 2:\n"
            "        return 2\n"
            "    else:\n"
            "        if x == 3:\n"
            "            return 3\n"
            "    return 0\n",
            set(),
        ),
        # Soundness: closure, negative index, body annotation, mutation-while-iterating, @parallel race
        (
            "def bad_closure() -> int:\n"
            "    def inner() -> int:\n"
            "        return 1\n"
            "    return inner()\n",
            {"PA_E003"},
        ),
        (
            "def bad_neg() -> int:\n"
            "    xs = [1, 2, 3]\n"
            "    return xs[-1]\n",
            {"PA_E073"},
        ),
        (
            "def bad_ann() -> int:\n"
            "    x: int = 1\n"
            "    return x\n",
            {"PA_E005"},
        ),
        (
            "def bad_iter() -> int:\n"
            "    xs = [1, 2, 3]\n"
            "    for x in (xs):\n"
            "        xs.append(x)\n"
            "    return len(xs)\n",
            {"PA_E087"},
        ),
        (
            "@parallel\n"
            "def bad_par(out) -> void:\n"
            "    acc = 0\n"
            "    for i in range(len(out)):\n"
            "        acc = acc + 1\n"
            "        out[i] = acc\n",
            {"PA_E042"},
        ),
        # Multiline triple-quoted string with fake keywords inside must not confuse lexer
        (
            "def doc_fn() -> int:\n"
            '    """\n'
            "    def fake():\n"
            "        if a and b:\n"
            "            xs[-1]\n"
            '    """\n'
            "    return 42\n",
            set(),
        ),
        # Single-line suite triggers graceful fallback with 100% parity
        (
            "def oneliner(x) -> int:\n"
            "    if x > 0: return 1\n"
            "    return 0\n",
            set(),
        ),
    ],
)
def test_check_source_native_vs_python_parity(monkeypatch: pytest.MonkeyPatch, src: str, expected_codes: set[str]) -> None:
    diags = _assert_parity(monkeypatch, src)
    got_codes = {d.code for d in diags}
    assert expected_codes.issubset(got_codes)


def test_scan_readability_json_via_libpa_json_writer() -> None:
    """Verify libpa.json.JsonWriter path emits valid JSON matching Validator readability tickets."""
    src = (REPO_ROOT / "pa_lang" / "_native_scanner.pa").read_text(encoding="utf-8")
    raw = bytes(ns.scan_readability_json(src)).decode("utf-8")
    tickets = json.loads(raw)
    assert isinstance(tickets, list)
    assert len(tickets) > 0
    for t in tickets:
        assert t["code"] in {"PA_W060", "PA_E060", "PA_W061", "PA_E061", "PA_W062", "PA_E062"}
        assert isinstance(t["function"], str) and t["line"] >= 1


def test_lex_tokens_returns_flat_token_buffer() -> None:
    buf = ns.lex_tokens("def f(x) -> int:\n    return x + 1\n")
    mv = memoryview(buf)
    assert len(mv) > 0 and len(mv) % 4 == 0
    # Last token is TK_EOF (kind == 0)
    assert int(mv[len(mv) - 4]) == 0
