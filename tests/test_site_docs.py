"""Static-site integrity: split architecture pages, diagnostics reference, sitemap and llms.txt stay consistent."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from pa_lang.diagnostics import CATALOG

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
ARCH_PAGES = ["architecture-language.html", "architecture-memory.html", "architecture-paw.html",
              "architecture-compiler.html", "architecture-project.html"]


def _read(name: str) -> str:
    return (SITE / name).read_text(encoding="utf-8")


def test_internal_links_and_anchors_resolve():
    pages = {p.name: p.read_text(encoding="utf-8") for p in SITE.glob("*.html")}
    ids = {n: set(re.findall(r'\bid="([^"]+)"', t)) for n, t in pages.items()}
    bad = []
    for name, text in pages.items():
        for m in re.finditer(r'href="([^"#:]*)(?:#([^"]*))?"', text):
            target, anchor = m.group(1) or name, m.group(2)
            if "${" in target:  # JS template literal, not a real link
                continue
            if target.endswith(".html"):
                if target not in pages:
                    bad.append((name, target))
                elif anchor and anchor not in ids[target]:
                    bad.append((name, f"{target}#{anchor}"))
            elif target and not (SITE / target).exists():
                bad.append((name, target))
    assert not bad, bad


def test_every_architecture_section_lives_on_exactly_one_page():
    expected = {"principles", "zones", "subset", "types", "memory", "runtime", "paw", "compiler",
                "diagnostics", "tooling", "skills", "layout", "roadmap"}
    seen: dict[str, str] = {}
    for page in ARCH_PAGES:
        for sid in re.findall(r'<section id="([^"]+)"', _read(page)):
            assert sid not in seen, f"{sid} duplicated in {page} and {seen[sid]}"
            seen[sid] = page
    assert set(seen) == expected
    hub = _read("architecture.html")
    for sid, page in seen.items():          # hub redirects legacy single-page anchors
        assert f'"{sid}": "{page}"' in hub
    assert max(len(_read(p).splitlines()) for p in ARCH_PAGES) < 520


def test_diagnostics_page_has_an_anchor_and_json_entry_for_every_code():
    page, data = _read("diagnostics.html"), json.loads(_read("diagnostics.json"))
    assert {r["code"] for r in data["codes"]} == set(CATALOG) and data["count"] == len(CATALOG)
    for code in CATALOG:
        assert f'<section id="{code}"' in page, code
        assert f"/diagnostics.html#{code}" in page, f"{code} missing from FAQ JSON-LD"
    rec = next(r for r in data["codes"] if r["code"] == "PA_E050")
    assert "mut(" in rec["fix_strategy"] and rec["bad"] and rec["fix"]


def test_generated_diagnostics_files_are_up_to_date():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "build_diagnostics_page.py"), "--check"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_generated_architecture_files_are_up_to_date():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "build_architecture_pages.py"), "--check"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_architecture_markdown_corpus_and_alternates():
    llms = _read("llms.txt")
    llms_full = _read("llms-full.txt")
    assert "https://palang.dev/llms-full.txt" in llms
    for num in range(1, 14):
        assert f"## {num:02d} · " in llms_full, f"section {num:02d} missing from llms-full.txt"
    for html_name in ["architecture.html", *ARCH_PAGES]:
        html = _read(html_name)
        md_rel = f"spec/{html_name[:-5]}.md"
        assert f'<link rel="alternate" type="text/markdown" href="{md_rel}"' in html, html_name
        assert (SITE / md_rel).exists(), md_rel
        assert f"https://palang.dev/{md_rel}" in llms, md_rel
        md_text = (SITE / md_rel).read_text(encoding="utf-8")
        assert "<div" not in md_text and "<section" not in md_text and "<table" not in md_text, md_rel
    assert '<link rel="alternate" type="application/json" href="diagnostics.json"' in _read("diagnostics.html")
    assert 'href="diagnostics.html#PA_E050"' in _read("architecture-memory.html")
    assert 'href="diagnostics.html#PA_E042"' in _read("architecture-memory.html")
    assert 'href="diagnostics.html#PA_E091"' in _read("architecture-paw.html")


def test_architecture_code_examples_pass_compiler(tmp_path):
    from pa_lang.validator import check_source

    docs = ROOT / "docs" / "architecture"
    blocks = []
    for p in sorted(docs.glob("*.md")):
        for m in re.finditer(r'```(pa|paw)(?: title="([^"]+)")?\n(.*?)```', p.read_text(encoding="utf-8"), re.S):
            blocks.append((p.name, m.group(1), m.group(2) or "", m.group(3)))
    assert len(blocks) >= 4
    for _, lang, title, code in blocks:
        if lang == "paw" and "data_fetcher" in title:
            (tmp_path / "data_fetcher.paw").write_text(code, encoding="utf-8")
    for fname, lang, title, code in blocks:
        f = tmp_path / ("example.paw" if lang == "paw" else "example.pa")
        f.write_text(code, encoding="utf-8")
        diags = check_source(code, str(f), kind=lang, search_dirs=[str(tmp_path)])
        assert not diags, f"{fname} ({title}): {[(d.code, d.message) for d in diags]}"


def test_sitemap_and_llms_list_every_page():
    sitemap, llms = _read("sitemap.xml"), _read("llms.txt")
    for p in SITE.glob("*.html"):
        loc = "https://palang.dev/" + ("" if p.name == "index.html" else p.name)
        assert f"<loc>{loc}</loc>" in sitemap, p.name
        if p.name != "index.html":
            assert f"https://palang.dev/{p.name}" in llms, p.name
    assert "https://palang.dev/diagnostics.json" in llms
