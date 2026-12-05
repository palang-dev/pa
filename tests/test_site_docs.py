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


def test_sitemap_and_llms_list_every_page():
    sitemap, llms = _read("sitemap.xml"), _read("llms.txt")
    for p in SITE.glob("*.html"):
        loc = "https://palang.dev/" + ("" if p.name == "index.html" else p.name)
        assert f"<loc>{loc}</loc>" in sitemap, p.name
        if p.name != "index.html":
            assert f"https://palang.dev/{p.name}" in llms, p.name
    assert "https://palang.dev/diagnostics.json" in llms
