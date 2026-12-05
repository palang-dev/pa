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
    robots = _read("robots.txt")
    assert "User-agent: *" in robots and "Allow: /" in robots
    assert "Sitemap: https://palang.dev/sitemap.xml" in robots


def test_brand_disambiguation_canonical_and_social_meta():
    required_og = (
        "og:type", "og:locale", "og:site_name", "og:title", "og:description",
        "og:url", "og:image", "og:image:width", "og:image:height", "og:image:alt",
    )
    required_tw = ("twitter:card", "twitter:title", "twitter:description", "twitter:image", "twitter:image:alt")
    for p in sorted(SITE.glob("*.html")):
        txt = p.read_text(encoding="utf-8")
        expected_url = "https://palang.dev/" + ("" if p.name == "index.html" else p.name)
        title_m = re.search(r"<title>(.*?)</title>", txt, re.S)
        desc_m = re.search(r'<meta\s+name="description"\s+content="([^"]*)"', txt, re.S)
        canon_m = re.search(r'<link\s+rel="canonical"\s+href="([^"]*)"', txt)
        main_m = re.search(r"<main[^>]*>(.*?)</main>", txt, re.S)
        assert title_m and "Pa Programming Language" in title_m.group(1) and "palang" in title_m.group(1), p.name
        assert desc_m and "Pa Programming Language" in desc_m.group(1) and "palang" in desc_m.group(1), p.name
        assert canon_m and canon_m.group(1) == expected_url, p.name
        assert main_m and "Pa Programming Language" in main_m.group(1) and "palang" in main_m.group(1), p.name
        for prop in required_og:
            assert re.search(rf'<meta\s+property="{re.escape(prop)}"\s+content="[^"]+"', txt), (p.name, prop)
        assert f'<meta property="og:url" content="{expected_url}"' in txt, p.name
        for name in required_tw:
            assert re.search(rf'<meta\s+name="{re.escape(name)}"\s+content="[^"]+"', txt), (p.name, name)


def test_no_split_extensionless_urls():
    split_re = re.compile(r"https://palang\.dev/(?:quickstart|libpa|architecture(?:-[a-z]+)?|diagnostics)(?:[^.\w-]|$)")
    targets = [
        *SITE.glob("*.html"),
        SITE / "sitemap.xml",
        SITE / "llms.txt",
        SITE / "llms-full.txt",
        ROOT / "README.md",
        ROOT / "QUICKSTART.md",
        ROOT / "pyproject.toml",
    ]
    bad = [str(p.relative_to(ROOT)) for p in targets if split_re.search(p.read_text(encoding="utf-8"))]
    assert not bad, f"extensionless palang.dev URLs found in: {bad}"


def test_homepage_has_software_source_code_json_ld():
    txt = _read("index.html")
    ld_m = re.search(r'<script type="application/ld\+json">(.*?)</script>', txt, re.S)
    assert ld_m
    graph = json.loads(ld_m.group(1))["@graph"]
    src = next((n for n in graph if n.get("@type") == "SoftwareSourceCode"), None)
    assert src is not None, "index.html missing SoftwareSourceCode JSON-LD"
    assert "Pa Programming Language" in src["name"] and "palang" in src["name"]
    assert src["codeRepository"] == "https://github.com/palang-dev/pa"
    assert src["license"] and src["programmingLanguage"]


def test_llms_txt_has_syntax_invariants_and_all_diagnostic_codes():
    llms = _read("llms.txt")
    assert "Pa Programming Language" in llms and "palang" in llms
    assert "## Language & Syntax Invariants" in llms
    assert "## Diagnostic Codes Quick Reference" in llms
    for code in sorted(CATALOG):
        assert f"`{code}`" in llms and f"https://palang.dev/diagnostics.html#{code}" in llms, code
