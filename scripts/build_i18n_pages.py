#!/usr/bin/env python3
"""Generate localized static showcase pages (site/zh/*.html, site/ja/*.html) from EN single-source HTML.

Zero external runtime dependencies. Protects all <pre>...</pre> code blocks and data-copy="..."
attributes from general replacements so CLI commands, benchmark repro commands, and code snippets
remain byte-for-byte identical across EN / ZH / JA. Opt-in <pre data-i18n-localizable> blocks (such
as the Hero pseudocode visual) may receive scoped replacements via catalog["localized_pre"].

Usage:
    python3 scripts/build_i18n_pages.py          # build site/zh/*.html and site/ja/*.html
    python3 scripts/build_i18n_pages.py --check  # verify generated files are up to date
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
I18N_DIR = ROOT / "scripts" / "i18n"

PAGES = ("index.html", "quickstart.html", "libpa.html")

LOCALES = {
    "zh": {
        "html_lang": "zh-CN",
        "og_locale": "zh_CN",
        "hreflang": "zh-Hans",
        "font_family": '"Inter", "Noto Sans SC", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", system-ui, -apple-system, sans-serif',
        "extra_css": (
            "\n    /* Chinese typography: clean CJK/Latin balance + compact mobile headings */\n"
            "    :lang(zh-CN) h1 {\n"
            "      font-size: clamp(1.75rem, 5.5vw, 2.5rem);\n"
            "      line-height: 1.22;\n"
            "    }\n"
            "    :lang(zh-CN) h2,\n"
            "    :lang(zh-CN) h3 {\n"
            "      line-height: 1.3;\n"
            "    }"
        ),
        "index_extra_css": (
            "\n    .hero-code-stage pre {\n"
            '      font-family: "JetBrains Mono", ui-monospace, SFMono-Regular, "Noto Sans SC", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", monospace;\n'
            "    }"
        ),
    },
    "ja": {
        "html_lang": "ja",
        "og_locale": "ja_JP",
        "hreflang": "ja",
        "font_family": '"Inter", "Noto Sans JP", "Hiragino Kaku Gothic ProN", "Yu Gothic", sans-serif',
        "google_fonts_extra": "&family=Noto+Sans+JP:wght@400;500;600;700",
        "extra_css": (
            "\n    /* Japanese typography: proportional kerning + clean phrase wrapping */\n"
            "    :lang(ja) body {\n"
            '      font-feature-settings: "palt";\n'
            "      line-break: strict;\n"
            "    }\n"
            "    :lang(ja) h1 {\n"
            "      font-size: clamp(1.65rem, 5.5vw, 2.35rem);\n"
            "      line-height: 1.25;\n"
            "      word-break: keep-all;\n"
            "      overflow-wrap: anywhere;\n"
            "    }\n"
            "    :lang(ja) h2,\n"
            "    :lang(ja) h3 {\n"
            "      line-height: 1.3;\n"
            "      word-break: keep-all;\n"
            "      overflow-wrap: anywhere;\n"
            "    }\n"
            "    :lang(ja) p {\n"
            "      word-break: auto-phrase;\n"
            "      overflow-wrap: anywhere;\n"
            "    }"
        ),
        "index_extra_css": (
            "\n    .hero-code-stage pre {\n"
            '      font-family: "JetBrains Mono", ui-monospace, SFMono-Regular, "Noto Sans JP", "Hiragino Kaku Gothic ProN", "Yu Gothic", monospace;\n'
            "    }"
        ),
    },
}

# Relative paths that live at site/ root and must be prefixed with "../" inside site/{locale}/
ROOT_ONLY_PREFIXES = (
    "styles.css",
    "extra.css",
    "pa-icon-128.png",
    "lsp-hover.webp",
    "lsp-hover.png",
    "llms.txt",
    "llms-full.txt",
    "architecture.html",
    "architecture-language.html",
    "architecture-memory.html",
    "architecture-paw.html",
    "architecture-compiler.html",
    "architecture-project.html",
    "diagnostics.html",
    "diagnostics.json",
)


def _rewrite_lang_switcher(html: str, locale: str, page: str) -> str:
    """Rewrite EN-active language switchers (desktop & mobile) for target locale."""
    en_block = (
        f'<span class="text-accent font-semibold" aria-current="page">EN</span>\n'
        f'          <span class="text-ink-muted select-none">&middot;</span>\n'
        f'          <a href="zh/{page}" data-set-lang="zh" class="text-ink-secondary hover:text-ink-primary transition-colors" hreflang="zh-Hans">中文</a>\n'
        f'          <span class="text-ink-muted select-none">&middot;</span>\n'
        f'          <a href="ja/{page}" data-set-lang="ja" class="text-ink-secondary hover:text-ink-primary transition-colors" hreflang="ja">日本語</a>'
    )
    en_mobile = (
        f'<span class="text-accent font-semibold" aria-current="page">EN</span>\n'
        f'        <span class="text-ink-muted select-none">&middot;</span>\n'
        f'        <a href="zh/{page}" data-set-lang="zh" class="text-ink-secondary hover:text-ink-primary transition-colors" hreflang="zh-Hans">中文</a>\n'
        f'        <span class="text-ink-muted select-none">&middot;</span>\n'
        f'        <a href="ja/{page}" data-set-lang="ja" class="text-ink-secondary hover:text-ink-primary transition-colors" hreflang="ja">日本語</a>'
    )

    def _make_block(indent: str) -> str:
        sep = f'\n{indent}<span class="text-ink-muted select-none">&middot;</span>\n{indent}'
        en_item = f'<a href="../{page}" data-set-lang="en" class="text-ink-secondary hover:text-ink-primary transition-colors" hreflang="en">EN</a>'
        if locale == "zh":
            zh_item = '<span class="text-accent font-semibold" aria-current="page">中文</span>'
            ja_item = f'<a href="../ja/{page}" data-set-lang="ja" class="text-ink-secondary hover:text-ink-primary transition-colors" hreflang="ja">日本語</a>'
        else:
            zh_item = f'<a href="../zh/{page}" data-set-lang="zh" class="text-ink-secondary hover:text-ink-primary transition-colors" hreflang="zh-Hans">中文</a>'
            ja_item = '<span class="text-accent font-semibold" aria-current="page">日本語</span>'
        return sep.join((en_item, zh_item, ja_item))

    if en_block not in html:
        raise RuntimeError(f"{page}: desktop language switcher block not found")
    if en_mobile not in html:
        raise RuntimeError(f"{page}: mobile language switcher block not found")

    html = html.replace(en_block, _make_block("          "), 1)
    html = html.replace(en_mobile, _make_block("        "), 1)
    return html


def _rewrite_root_paths(html: str) -> str:
    """Prefix site-root assets and English-only docs with '../' for subdir pages."""
    for rel in ROOT_ONLY_PREFIXES:
        escaped = re.escape(rel)
        html = re.sub(
            rf'(href|src|srcset)="{escaped}(#[^"]*)?"',
            lambda m, r=rel: f'{m.group(1)}="../{r}{m.group(2) or ""}"',
            html,
        )
    return html


def _rewrite_meta(html: str, locale: str, page: str) -> str:
    cfg = LOCALES[locale]
    html = html.replace('<html lang="en"', f'<html lang="{cfg["html_lang"]}"', 1)
    html = html.replace(
        '<meta property="og:locale" content="en_US" />',
        f'<meta property="og:locale" content="{cfg["og_locale"]}" />',
        1,
    )
    en_url = "https://palang.dev/" + ("" if page == "index.html" else page)
    loc_url = f"https://palang.dev/{locale}/" + ("" if page == "index.html" else page)
    html = html.replace(
        f'<link rel="canonical" href="{en_url}" />',
        f'<link rel="canonical" href="{loc_url}" />',
        1,
    )
    html = html.replace(
        f'<meta property="og:url" content="{en_url}" />',
        f'<meta property="og:url" content="{loc_url}" />',
        1,
    )
    en_guard = (
        "<script>(function(){try{var p=localStorage.getItem('pa_lang');"
        "var n=performance.getEntriesByType&&performance.getEntriesByType('navigation')[0];"
        "if((p==='zh'||p==='ja')&&(!n||n.type!=='back_forward')){"
        f"var f=location.pathname.split('/').pop()||'{page}';"
        "if(!/\\.html$/i.test(f))f+='.html';"
        "location.replace(p+'/'+f+location.search+location.hash);}}catch(e){}})();</script>"
    )
    loc_guard = (
        f"<script>(function(){{try{{localStorage.setItem('pa_lang','{locale}');"
        "if(/^https?:/.test(location.protocol)&&/^\\/(zh|ja)$/.test(location.pathname)){"
        "location.replace(location.pathname+'/'+location.search+location.hash);}}catch(e){}})();</script>"
    )
    if en_guard not in html:
        raise RuntimeError(f"{page}: EN head language-guard script not found")
    html = html.replace(en_guard, loc_guard, 1)

    html = html.replace(
        "font-family: 'Inter', system-ui, -apple-system, sans-serif;",
        f"font-family: {cfg['font_family']};",
        1,
    )
    if cfg.get("google_fonts_extra"):
        html = html.replace(
            "&display=swap",
            f"{cfg['google_fonts_extra']}&display=swap",
            1,
        )
    if cfg.get("extra_css"):
        html = html.replace("\n  </style>", f"{cfg['extra_css']}\n  </style>", 1)
    if page == "index.html" and cfg.get("index_extra_css"):
        html = html.replace("\n  </style>", f"{cfg['index_extra_css']}\n  </style>", 1)
    return html


def _protect_blocks(html: str) -> tuple[str, list[tuple[str, str]]]:
    """Extract <pre>...</pre> and data-copy="..." so code & commands are never touched."""
    saved: list[tuple[str, str]] = []

    def _stash(match: re.Match[str]) -> str:
        token = f"__PA_I18N_KEEP_{len(saved)}__"
        saved.append((token, match.group(0)))
        return token

    html = re.sub(r"<pre\b[^>]*>.*?</pre>", _stash, html, flags=re.S)
    html = re.sub(r'data-copy="[^"]*"', _stash, html)
    return html, saved


def _restore_blocks(html: str, saved: list[tuple[str, str]]) -> str:
    for token, original in reversed(saved):
        if token not in html:
            raise RuntimeError(f"Protected block placeholder {token} was lost during translation")
        html = html.replace(token, original, 1)
    return html


def _apply_replacements(
    html: str,
    replacements: list[list[str]],
    *,
    locale: str,
    page: str,
    require_all: bool,
) -> str:
    missing: list[str] = []
    for pair in replacements:
        src, dst = pair[0], pair[1]
        if src not in html:
            if require_all:
                missing.append(src[:100])
            continue
        html = html.replace(src, dst)
    if missing:
        joined = "\n  - ".join(missing)
        raise RuntimeError(f"{locale}/{page}: {len(missing)} translation key(s) did not match:\n  - {joined}")
    return html


def _apply_localized_pre(
    saved: list[tuple[str, str]],
    replacements: list[list[str]],
    *,
    locale: str,
    page: str,
) -> list[tuple[str, str]]:
    """Apply explicit localized_pre replacements only to <pre data-i18n-localizable> blocks."""
    if not replacements:
        return saved
    matched: set[int] = set()
    updated: list[tuple[str, str]] = []
    for token, original in saved:
        if original.startswith("<pre") and "data-i18n-localizable" in original:
            block = original
            for idx, (src, dst) in enumerate(replacements):
                if src in block:
                    block = block.replace(src, dst)
                    matched.add(idx)
            updated.append((token, block))
        else:
            updated.append((token, original))
    missing = [replacements[i][0][:100] for i in range(len(replacements)) if i not in matched]
    if missing:
        joined = "\n  - ".join(missing)
        raise RuntimeError(
            f"{locale}/{page}: {len(missing)} localized_pre key(s) did not match:\n  - {joined}"
        )
    return updated


def render_localized_page(locale: str, page: str, catalog: dict) -> str:
    src_html = (SITE / page).read_text(encoding="utf-8")
    html = _rewrite_meta(src_html, locale, page)
    html = _rewrite_lang_switcher(html, locale, page)
    html = _rewrite_root_paths(html)

    html, saved = _protect_blocks(html)
    # Apply page-specific replacements first (more specific), then common UI labels
    html = _apply_replacements(
        html, catalog["pages"][page], locale=locale, page=page, require_all=True
    )
    html = _apply_replacements(
        html, catalog["common"], locale=locale, page=page, require_all=False
    )
    pre_rules = catalog.get("localized_pre", {}).get(page, [])
    saved = _apply_localized_pre(saved, pre_rules, locale=locale, page=page)
    html = _restore_blocks(html, saved)
    return html


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build or check ZH/JA localized showcase pages.")
    parser.add_argument("--check", action="store_true", help="Exit non-zero if generated files are stale or missing.")
    args = parser.parse_args(argv)

    stale: list[str] = []
    written = 0
    for locale in LOCALES:
        catalog_path = I18N_DIR / f"{locale}.json"
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        out_dir = SITE / locale
        for page in PAGES:
            rendered = render_localized_page(locale, page, catalog)
            out_path = out_dir / page
            if args.check:
                if not out_path.exists() or out_path.read_text(encoding="utf-8") != rendered:
                    stale.append(str(out_path.relative_to(ROOT)))
            else:
                out_dir.mkdir(parents=True, exist_ok=True)
                out_path.write_text(rendered, encoding="utf-8")
                written += 1

    if args.check:
        if stale:
            print("Stale or missing i18n pages (run `python3 scripts/build_i18n_pages.py`):", file=sys.stderr)
            for s in stale:
                print(f"  - {s}", file=sys.stderr)
            return 1
        print(f"OK: {len(LOCALES) * len(PAGES)} localized pages are up to date.")
        return 0

    print(f"Generated {written} localized pages under site/zh/ and site/ja/.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
