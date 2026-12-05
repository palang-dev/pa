"""Docs drift guard: every diagnostic example must really trigger its code, and its fix must clear it."""
from __future__ import annotations

import pytest

from pa_lang.diagnostic_examples import EXAMPLES
from pa_lang.diagnostics import CATALOG
from pa_lang.validator import check_source


def _codes(src, tmp_path, ex, key):
    kind = ex.get("kind", "pa")
    paw = ex.get("paw")
    if paw is not None:
        (tmp_path / f"{ex['paw_name']}.paw").write_text(paw, encoding="utf-8")
    name = "main.paw" if kind == "paw" else "main.pa"
    f = tmp_path / name
    f.write_text(src, encoding="utf-8")
    diags = check_source(src, str(f), kind=kind, search_dirs=[str(tmp_path)],
                         allow_unsafe=bool(ex.get("allow_unsafe")))
    return {d.code for d in diags}


def test_every_catalog_code_has_a_documented_example():
    assert set(EXAMPLES) == set(CATALOG), set(EXAMPLES) ^ set(CATALOG)
    for code, ex in EXAMPLES.items():
        assert ex["cause"] and ex["bad"] and ex["fix"], code


@pytest.mark.parametrize("code", sorted(EXAMPLES))
def test_example_triggers_and_fix_clears(code, tmp_path):
    ex = EXAMPLES[code]
    if ex.get("verified") is False:
        pytest.skip("trigger needs context beyond a tiny snippet; documented only")
    bad = _codes(ex["bad"], tmp_path / "bad", ex, "bad") if (tmp_path / "bad").mkdir() is None else set()
    assert code in bad, f"{code} did not fire for its bad example (got {sorted(bad)})"
    (tmp_path / "fix").mkdir()
    fixed = _codes(ex["fix"], tmp_path / "fix", ex, "fix")
    assert code not in fixed, f"{code} still fires for its fix example"
