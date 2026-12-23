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
    html_files = sorted(SITE.rglob("*.html"))
    pages = {p.relative_to(SITE).as_posix(): p.read_text(encoding="utf-8") for p in html_files}
    ids = {rel: set(re.findall(r'\bid="([^"]+)"', t)) for rel, t in pages.items()}
    bad = []
    for p in html_files:
        rel = p.relative_to(SITE).as_posix()
        text = pages[rel]
        for m in re.finditer(r'href="([^"#:]*)(?:#([^"]*))?"', text):
            raw_target, anchor = m.group(1), m.group(2)
            if "${" in raw_target:  # JS template literal, not a real link
                continue
            resolved = (p.parent / raw_target).resolve() if raw_target else p.resolve()
            try:
                target_rel = resolved.relative_to(SITE.resolve()).as_posix()
            except ValueError:
                bad.append((rel, raw_target))
                continue
            if target_rel.endswith(".html"):
                if target_rel not in pages:
                    bad.append((rel, raw_target))
                elif anchor and anchor not in ids[target_rel]:
                    bad.append((rel, f"{raw_target}#{anchor}"))
            elif raw_target and not resolved.exists():
                bad.append((rel, raw_target))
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
    split_re = re.compile(r"https://palang\.dev/(?:(?:zh|ja)/)?(?:quickstart|libpa|architecture(?:-[a-z]+)?|diagnostics)(?:[^.\w-]|$)")
    targets = [
        *SITE.rglob("*.html"),
        SITE / "sitemap.xml",
        SITE / "llms.txt",
        SITE / "llms-full.txt",
        ROOT / "README.md",
        ROOT / "README.zh-CN.md",
        ROOT / "README.ja.md",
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


def test_i18n_pages_are_up_to_date_and_preserve_code_and_taglines():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "build_i18n_pages.py"), "--check"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr

    taglines = {
        "en": "Less code means lower bills.",
        "zh": "更少的代码意味着更少的账单。",
        "ja": "コードが少ないほど、APIコストも下がる。",
    }
    assert taglines["en"] in _read("index.html")
    sitemap = _read("sitemap.xml")

    for locale, html_lang, og_loc in (("zh", "zh-CN", "zh_CN"), ("ja", "ja", "ja_JP")):
        for page in ("index.html", "quickstart.html", "libpa.html"):
            en_txt = _read(page)
            loc_txt = (SITE / locale / page).read_text(encoding="utf-8")
            assert f'<html lang="{html_lang}"' in loc_txt, (locale, page)
            assert f'<meta property="og:locale" content="{og_loc}"' in loc_txt, (locale, page)
            expected_url = f"https://palang.dev/{locale}/" + ("" if page == "index.html" else page)
            assert f'<link rel="canonical" href="{expected_url}"' in loc_txt, (locale, page)
            assert f"<loc>{expected_url}</loc>" in sitemap, (locale, page)
            assert 'hreflang="en"' in loc_txt and 'hreflang="zh-Hans"' in loc_txt and 'hreflang="ja"' in loc_txt
            assert "Pa Programming Language" in loc_txt and "palang" in loc_txt
            # Every non-localizable <pre> block and data-copy payload must remain byte-for-byte identical
            loc_pres = re.findall(r"<pre\b[^>]*>.*?</pre>", loc_txt, re.S)
            en_pres = re.findall(r"<pre\b[^>]*>.*?</pre>", en_txt, re.S)
            assert len(loc_pres) == len(en_pres), (locale, page)
            assert [p for p in loc_pres if "data-i18n-localizable" not in p] == [
                p for p in en_pres if "data-i18n-localizable" not in p
            ], (locale, page)
            assert re.findall(r'data-copy="[^"]*"', loc_txt) == re.findall(r'data-copy="[^"]*"', en_txt), (locale, page)
        assert taglines[locale] in (SITE / locale / "index.html").read_text(encoding="utf-8")

    # Hero pseudocode localization: retain Python/Pa keywords + valid Unicode identifiers
    for locale, expected_conds, expected_fallback in (
        ("zh", ["适合AI书写", "适合人类阅读", "高速执行", "高安全性", "乐于尝鲜"], '"视情况而定..."'),
        ("ja", ["AIが書きやすい", "人間が読みやすい", "実行速度が速い", "安全性が高い", "新しいものが好き"], '"ケースバイケース..."'),
    ):
        loc_index = (SITE / locale / "index.html").read_text(encoding="utf-8")
        hero_pre = re.search(r"<pre\b[^>]*data-i18n-localizable[^>]*>.*?</pre>", loc_index, re.S)
        assert hero_pre is not None, locale
        block = hero_pre.group(0)
        assert '<span class="tok-kw">if</span>' in block and '<span class="tok-kw">and</span>' in block
        assert '<span class="tok-kw">return</span> <span class="hero-pa-str">"Pa"</span>' in block
        assert expected_fallback in block
        conds = re.findall(r'<span class="hero-cond">([^<]+)</span>', block)
        assert conds == expected_conds, (locale, conds)
        assert all(c.isidentifier() for c in conds), (locale, conds)
        assert "ai_friendly" not in block and "it depends..." not in block

    # Chinese & Japanese typography and anti-translationese invariants
    zh_index = (SITE / "zh" / "index.html").read_text(encoding="utf-8")
    assert '"Noto Sans SC"' in zh_index and "AI 原生系统语言" in zh_index
    for page in ("index.html", "quickstart.html", "libpa.html"):
        zh_txt = (SITE / "zh" / page).read_text(encoding="utf-8")
        for cliché in ("经由", "彻底终结", "想要", "吗？"):
            assert cliché not in zh_txt, (page, cliché)

    ja_index = (SITE / "ja" / "index.html").read_text(encoding="utf-8")
    assert '"Noto Sans JP"' in ja_index and 'font-feature-settings: "palt"' in ja_index
    assert "word-break: keep-all;" in ja_index and "overflow-wrap: anywhere;" in ja_index
    assert "clamp(1.65rem, 5.5vw," in ja_index
    for page in ("index.html", "quickstart.html", "libpa.html"):
        ja_txt = (SITE / "ja" / page).read_text(encoding="utf-8")
        for cliché in ("実現します", "提供します", "お探しですか"):
            assert cliché not in ja_txt, (page, cliché)


def test_trilingual_readmes_exist_and_cross_link():
    for fname in ("README.md", "README.zh-CN.md", "README.ja.md"):
        txt = (ROOT / fname).read_text(encoding="utf-8")
        assert "README.md" in txt and "README.zh-CN.md" in txt and "README.ja.md" in txt, fname
    assert "更少的代码意味着更少的账单。" in (ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
    assert "コードが少ないほど、APIコストも下がる。" in (ROOT / "README.ja.md").read_text(encoding="utf-8")


def test_language_choice_persists_across_page_navigation():
    for page in ("index.html", "quickstart.html", "libpa.html"):
        en_txt = _read(page)
        assert "localStorage.getItem('pa_lang')" in en_txt, page
        assert "back_forward" in en_txt, page
        assert 'data-set-lang="zh"' in en_txt and 'data-set-lang="ja"' in en_txt, page
        for locale in ("zh", "ja"):
            loc_txt = (SITE / locale / page).read_text(encoding="utf-8")
            assert f"localStorage.setItem('pa_lang','{locale}')" in loc_txt, (locale, page)
            assert 'data-set-lang="en"' in loc_txt, (locale, page)
    for doc_page in ("architecture.html", *ARCH_PAGES, "diagnostics.html"):
        txt = _read(doc_page)
        assert "syncLangLinks" in txt and "localStorage.getItem('pa_lang')" in txt, doc_page
        assert "pageshow" in txt, doc_page


def _strip_jsonc_line_comments(text: str) -> str:
    """Drop `//` line comments that live outside JSON string literals."""
    out: list[str] = []
    for line in text.splitlines():
        buf: list[str] = []
        in_str = False
        escaped = False
        i = 0
        while i < len(line):
            ch = line[i]
            if in_str:
                buf.append(ch)
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
                i += 1
                continue
            if ch == '"':
                in_str = True
                buf.append(ch)
                i += 1
                continue
            if ch == "/" and line[i:i + 2] == "//":
                break
            buf.append(ch)
            i += 1
        out.append("".join(buf))
    return "\n".join(out)


def _load_wrangler_jsonc(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8")
    direct = json.loads(raw)
    stripped = json.loads(_strip_jsonc_line_comments(raw))
    assert stripped == direct, "parsed JSONC should match direct JSON"
    return direct


def _rule_prefix(rule: str) -> str:
    return rule[:-1] if rule.endswith("*") else rule


def _matches_any(path: str, patterns: list[str]) -> bool:
    for pattern in patterns:
        regex = "^" + ".*".join(re.escape(part) for part in pattern.split("*")) + "$"
        if re.match(regex, path):
            return True
    return False


def test_cloudflare_workers_honeypot_and_wrangler_config():
    """Cloudflare Workers with Static Assets: wrangler.jsonc + run_worker_first route only scanner paths."""
    cfg_path = ROOT / "wrangler.jsonc"
    assert cfg_path.exists(), cfg_path
    cfg = _load_wrangler_jsonc(cfg_path)

    assert cfg["name"] == "pasite", cfg.get("name")
    assert cfg["main"] == "site/_worker.js", cfg.get("main")
    assert cfg["compatibility_date"] == "2026-12-01", cfg.get("compatibility_date")

    assets = cfg["assets"]
    assert assets["directory"] == "./site", assets.get("directory")
    assert assets["binding"] == "ASSETS", assets.get("binding")

    rules = assets["run_worker_first"]
    assert isinstance(rules, list) and rules, rules
    for required in ("/.env*", "/.git/*", "/wp-admin*", "/wp-login.php*"):
        assert required in rules, required
    for rule in rules:
        assert isinstance(rule, str) and rule.startswith("/"), rule

    stems = [(rule, _rule_prefix(rule)) for rule in rules]
    for i, (rule_a, stem_a) in enumerate(stems):
        for rule_b, stem_b in stems[i + 1:]:
            assert not (stem_a.startswith(stem_b) or stem_b.startswith(stem_a)), (rule_a, rule_b)

    for path in ("/", "/index.html", "/styles.css", "/architecture.html", "/zh/index.html"):
        assert not _matches_any(path, rules), path

    for path in ("/.env", "/.env.production", "/.git/config", "/wp-admin",
                 "/wp-admin/index.php", "/wp-login.php"):
        assert _matches_any(path, rules), path

    assert not (SITE / "_routes.json").exists(), "legacy Pages _routes.json should be removed"

    assetsignore = SITE / ".assetsignore"
    assert assetsignore.exists(), assetsignore
    assert "_worker.js" in [ln.strip() for ln in assetsignore.read_text(encoding="utf-8").splitlines()]

    worker = _read("_worker.js")
    for needle in ("export default", "env.ASSETS.fetch(request)", "FAKE_ENV_GRABBED",
                   "FAKE_GIT_GRABBED", "FAKE_WP_SUBMIT", "FAKE_WP_VIEW", "418",
                   "stressed-edge-worker", "noindex, nofollow", "no-store",
                   "Totally Real WordPress", "isSubmit ?"):
        assert needle in worker, needle
    assert not re.search(r"[\u4e00-\u9fff]", worker), "site/_worker.js should not contain Chinese comments"
