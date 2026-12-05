#!/usr/bin/env python3
"""Generate site/diagnostics.html and site/diagnostics.json from the compiler's diagnostic catalogue.

Sources of truth:
  * pa_lang/diagnostics.py            CATALOG (code, category, severity, skill rule, fix strategy, anti-patterns)
  * pa_lang/diagnostic_examples.py    TITLES / cause / minimal bad+fix snippets (verified by tests/test_diagnostics_docs.py)

Usage:  python scripts/build_diagnostics_page.py          (rewrite the generated files)
        python scripts/build_diagnostics_page.py --check  (exit 1 if the committed files are stale)
"""
from __future__ import annotations

import argparse
import html as H
import json
import re
import sys
from collections import OrderedDict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pa_lang.diagnostic_examples import EXAMPLES, TITLES  # noqa: E402
from pa_lang.diagnostics import CATALOG  # noqa: E402

SITE = ROOT / "site"
BASE = "https://palang.dev"
URL = f"{BASE}/diagnostics.html"
SKILL_URL = "https://github.com/palang-dev/pa/blob/main/skills/pa-coder/SKILL.md"

CATEGORY_LABELS = OrderedDict([
    ("syntax", "Syntax"), ("syntax-subset", "Clean subset"), ("data-type", "Data types"),
    ("annotations", "Annotations"), ("inference", "Type inference"), ("layout", "Memory layout"),
    ("memory-safety", "Memory safety"), ("borrow", "Borrowing & mut()"),
    ("concurrency-safety", "Concurrency safety"), ("definite-assignment", "Definite assignment"),
    ("host-isolation", ".pa / .paw isolation"), ("batching", "Boundary batching"),
    ("boundary", ".paw boundary types"), ("security", "Security"),
    ("readability", "Readability limits"), ("performance", "Performance"),
])


def _e(s: str) -> str:
    return H.escape(s, quote=False)


def _attr(s: str) -> str:
    return H.escape(s, quote=True)


def _chrome() -> tuple[str, str]:
    src = (SITE / "architecture.html").read_text(encoding="utf-8")
    head = src[: src.index("<!-- DOCS LAYOUT -->")]
    if "extra.css" not in head:
        head = head.replace('<link rel="stylesheet" href="styles.css" />',
                            '<link rel="stylesheet" href="styles.css" />\n  <link rel="stylesheet" href="extra.css" />', 1)
    foot = src[src.index("<!-- FOOTER -->"):]
    # navbar: Diagnostics is the active entry on this page
    def _swap(m: "re.Match[str]") -> str:
        a = m.group(0)
        if 'href="architecture.html"' in a:
            return a.replace("text-ink-primary", "hover:text-ink-primary transition-colors")
        if 'href="diagnostics.html"' in a:
            return a.replace("hover:text-ink-primary transition-colors", "text-ink-primary")
        return a
    head = re.sub(r'<a\s+href="(?:architecture|diagnostics)\.html"[^>]*>\s*(?:Architecture|Diagnostics)\s*</a>', _swap, head)
    return head, foot


def _records() -> list[dict]:
    recs = []
    for code in sorted(CATALOG):
        cat, sev, rule, strategy, avoid = CATALOG[code]
        ex = EXAMPLES[code]
        recs.append({
            "code": code,
            "title": TITLES[code],
            "severity": sev,
            "category": cat,
            "cause": ex["cause"],
            "fix_strategy": strategy,
            "anti_patterns": list(avoid),
            "skill_rule_ref": rule,
            "url": f"{URL}#{code}",
            "bad": ex.get("shown_bad", ex["bad"]),
            "fix": ex["fix"],
            "example_kind": ex.get("kind", "pa"),
            "example_verified": ex.get("verified", True) is not False,
        })
    return recs


def _code_block(label: str, tone: str, text: str, kind: str) -> str:
    ext = {"pa": "main.pa", "paw": "tool.paw"}[kind]
    color = "text-red-400" if tone == "bad" else "text-[#5EEAD4]"
    return f"""            <div class="bg-canvas border hairline rounded-md overflow-hidden">
              <div class="px-3.5 py-2 border-b hairline flex items-center justify-between font-mono text-[11px] text-ink-muted">
                <span class="{color} font-semibold">{label}</span><span>{ext}</span>
              </div>
              <pre class="p-3.5 font-mono text-xs leading-relaxed overflow-x-auto"><code>{_e(text.rstrip())}</code></pre>
            </div>"""


def _section(r: dict) -> str:
    ex = EXAMPLES[r["code"]]
    kind = ex.get("kind", "pa")
    sev_cls = "text-red-400 border-red-400/30 bg-red-400/10" if r["severity"] == "error" else "text-amber-300 border-amber-300/30 bg-amber-300/10"
    avoid = "".join(f"<li>{_e(a)}</li>" for a in r["anti_patterns"])
    avoid_html = f"""
          <div>
            <div class="font-mono text-[11px] uppercase tracking-wider text-ink-muted mb-1">Avoid</div>
            <ul class="text-xs leading-relaxed text-ink-secondary list-disc pl-5 space-y-1">{avoid}</ul>
          </div>""" if avoid else ""
    paw_note = ""
    if ex.get("paw") and kind == "pa":
        paw_note = f'\n          <p class="text-[11px] text-ink-muted">Uses a sibling <code class="ic">{_e(ex["paw_name"])}.paw</code> bridge with <code class="ic">{_e(ex["paw"].splitlines()[0])}</code> …</p>'
    unsafe_note = '\n          <p class="text-[11px] text-ink-muted">Only reachable with <code class="ic">--allow-unsafe</code>.</p>' if ex.get("allow_unsafe") else ""
    return f"""        <section id="{r['code']}" class="diag-entry scroll-mt-20 space-y-4 pt-8 border-t hairline" data-code="{r['code']}" data-severity="{r['severity']}" data-category="{r['category']}" data-search="{_attr((r['code'] + ' ' + r['title'] + ' ' + r['category'] + ' ' + r['cause']).lower())}">
          <div class="flex flex-wrap items-center gap-3">
            <h2 class="text-xl font-semibold tracking-tight text-ink-primary"><a href="#{r['code']}" class="hover:text-accent"><span class="font-mono text-accent">{r['code']}</span> — {_e(r['title'])}</a></h2>
            <span class="font-mono text-[10px] uppercase border {sev_cls} px-1.5 py-0.5 rounded">{r['severity']}</span>
            <span class="font-mono text-[10px] text-ink-secondary border hairline bg-surface px-1.5 py-0.5 rounded">{_e(CATEGORY_LABELS.get(r['category'], r['category']))}</span>
          </div>
          <div>
            <div class="font-mono text-[11px] uppercase tracking-wider text-ink-muted mb-1">Why it happens</div>
            <p class="text-sm leading-relaxed text-ink-secondary">{_e(r['cause'])}</p>
          </div>
          <div>
            <div class="font-mono text-[11px] uppercase tracking-wider text-ink-muted mb-1">How to fix</div>
            <p class="text-sm leading-relaxed text-ink-primary">{_e(r['fix_strategy'])}</p>
          </div>{avoid_html}
          <div class="grid grid-cols-1 lg:grid-cols-2 gap-3">
{_code_block("Triggers " + r['code'], "bad", r['bad'], kind)}
{_code_block("Fixed", "fix", r['fix'], kind)}
          </div>{paw_note}{unsafe_note}
          <p class="text-[11px] text-ink-muted font-mono">skill rule: <a href="{SKILL_URL}" class="hover:text-ink-primary underline" target="_blank" rel="noopener noreferrer">{_e(r['skill_rule_ref'])}</a> · <code>pac check --ai-diagnostic file.pa</code> returns this code with a repair ticket</p>
        </section>"""


def _head(recs: list[dict]) -> str:
    head, _ = _chrome()
    title = "Diagnostics Reference (PA_E*** / PA_W***) — Pa Programming Language (palang)"
    desc = (f"All {len(recs)} Pa Programming Language (palang) compiler errors and warnings (PA_E000–PA_E091, PA_W001–PA_W002) with cause, fix and a "
            "minimal bad/fixed example each. Searchable by code, e.g. PA_E050 missing mut(), PA_E042 parallel data race.")
    head = re.sub(r"<title>.*?</title>", f"<title>{_e(title)}</title>", head, flags=re.S)
    head = re.sub(r'(<meta\s+name="description"\s+content=")[^"]*(")', lambda m: m.group(1) + _attr(desc) + m.group(2), head, flags=re.S)
    head = re.sub(r'(<link rel="canonical" href=")[^"]*(")', lambda m: m.group(1) + URL + m.group(2), head)
    head = re.sub(r'\n?\s*<link rel="alternate"[^>]*/>', "", head)
    head = head.replace(
        f'<link rel="canonical" href="{URL}" />',
        f'<link rel="canonical" href="{URL}" />\n  <link rel="alternate" type="application/json" href="diagnostics.json" title="Diagnostics Reference (JSON)" />',
        1,
    )
    for prop in ("og:title", "twitter:title", "og:image:alt", "twitter:image:alt"):
        head = re.sub(rf'(<meta (?:property|name)="{prop}" content=")[^"]*(")', lambda m: m.group(1) + _attr(title) + m.group(2), head)
    for prop in ("og:description", "twitter:description"):
        head = re.sub(rf'(<meta (?:property|name)="{prop}" content=")[^"]*(")', lambda m: m.group(1) + _attr(desc) + m.group(2), head, flags=re.S)
    head = re.sub(r'(<meta property="og:url" content=")[^"]*(")', lambda m: m.group(1) + URL + m.group(2), head)
    ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "TechArticle", "headline": title, "description": desc, "url": URL,
         "image": f"{BASE}/og-image.png",
         "author": {"@type": "Organization", "name": "Pa Authors", "url": f"{BASE}/"}},
        {"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Pa Programming Language (palang)", "item": f"{BASE}/"},
            {"@type": "ListItem", "position": 2, "name": "Architecture Specification", "item": f"{BASE}/architecture.html"},
            {"@type": "ListItem", "position": 3, "name": "Diagnostics Reference", "item": URL}]},
        {"@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "url": r["url"], "name": f"What does Pa Programming Language (palang) compiler {r['code']} ({r['title']}) mean and how do I fix it?",
             "acceptedAnswer": {"@type": "Answer", "text": f"{r['cause']} Fix: {r['fix_strategy']}"}} for r in recs]},
    ]}
    block = '<script type="application/ld+json">\n    ' + json.dumps(ld, indent=2, ensure_ascii=False).replace("\n", "\n    ").replace("</", "<\\/") + "\n  </script>"
    return re.sub(r'<script type="application/ld\+json">.*?</script>', lambda m: block, head, flags=re.S)


def build() -> tuple[str, str]:
    recs = _records()
    _, foot = _chrome()
    groups: OrderedDict[str, list[dict]] = OrderedDict((c, []) for c in CATEGORY_LABELS)
    for r in recs:
        groups.setdefault(r["category"], []).append(r)

    rows = "\n".join(
        f"""              <tr class="diag-row" data-code="{r['code']}" data-category="{r['category']}" data-search="{_attr((r['code'] + ' ' + r['title'] + ' ' + r['category']).lower())}"><td class="font-mono"><a href="#{r['code']}" class="text-accent hover:underline">{r['code']}</a></td><td>{_e(r['title'])}</td><td class="font-mono text-xs">{r['severity']}</td><td class="font-mono text-xs">{_e(CATEGORY_LABELS.get(r['category'], r['category']))}</td></tr>"""
        for r in recs)

    chips = "\n".join(
        f"""          <button type="button" class="diag-chip font-mono text-[11px] px-2.5 py-1 rounded border hairline bg-surface text-ink-secondary hover:text-ink-primary transition-colors" data-category="{c}">{_e(lbl)}</button>"""
        for c, lbl in CATEGORY_LABELS.items() if groups.get(c))

    toc_groups = "\n".join(
        f"""          <div class="pt-2"><div class="font-mono text-[10px] uppercase tracking-wider text-ink-muted pl-3.5 py-1">{_e(CATEGORY_LABELS.get(c, c))}</div>
""" + "\n".join(f'          <a href="#{r["code"]}" class="toc-link block pl-3.5 py-0.5 font-mono text-[11px] text-ink-secondary hover:text-ink-primary border-l border-transparent -ml-px transition-colors">{r["code"]}</a>' for r in rs) + "\n          </div>"
        for c, rs in groups.items() if rs)

    sections = "\n\n".join(_section(r) for r in recs)
    n_err = sum(1 for r in recs if r["severity"] == "error")
    n_warn = len(recs) - n_err

    body = f"""<!-- DOCS LAYOUT -->
  <div class="max-w-6xl mx-auto px-6 py-12 lg:py-16">
    <div class="grid grid-cols-1 lg:grid-cols-12 gap-10 lg:gap-12 items-start">

      <aside class="lg:col-span-3 lg:sticky lg:top-20 lg:max-h-[calc(100vh-6rem)] lg:overflow-y-auto">
        <p class="font-mono text-[11px] uppercase tracking-wider text-ink-muted mb-3">Diagnostic codes</p>
        <nav aria-label="Diagnostic codes" class="border-l hairline text-xs">
{toc_groups}
        </nav>
      </aside>

      <main class="lg:col-span-9 min-w-0 space-y-10">
        <div class="pb-8 border-b hairline">
          <nav aria-label="Breadcrumb" class="font-mono text-[11px] text-ink-muted mb-4">
            <a href="architecture.html" class="hover:text-ink-primary">Architecture</a> / <span class="text-ink-secondary">Diagnostics</span>
          </nav>
          <h1 class="text-3xl sm:text-4xl font-semibold tracking-tight leading-tight text-ink-primary">Diagnostics Reference</h1>
          <p class="mt-3 text-[15px] leading-relaxed text-ink-secondary max-w-2xl">
            Every error (<code class="ic">PA_E***</code>) and warning (<code class="ic">PA_W***</code>) emitted by the <strong class="text-ink-primary font-medium">Pa Programming Language (palang)</strong> compiler (<code class="ic">pac</code>) — {n_err} errors, {n_warn} warnings — with why it fires, how to fix it, and a minimal example that triggers it.
            Each code has a stable anchor such as <a href="#PA_E050" class="text-accent hover:underline"><code class="ic">#PA_E050</code></a>; the same data is available as
            <a href="diagnostics.json" class="text-accent hover:underline">diagnostics.json</a> for AI agents.
          </p>
          <div class="mt-5 bg-canvas border hairline rounded-md overflow-hidden max-w-2xl">
            <div class="px-3.5 py-2 border-b hairline font-mono text-[11px] text-ink-muted">terminal</div>
            <pre class="p-3.5 font-mono text-xs leading-relaxed overflow-x-auto"><code>$ pac check --ai-diagnostic main.pa    # JSON repair tickets: code, causal_chain, suggested_patches
$ pac check main.pa                    # human-readable: file:line:col: error PA_E050: ...</code></pre>
          </div>
        </div>

        <div class="space-y-3">
          <label for="diag-filter" class="font-mono text-[11px] uppercase tracking-wider text-ink-muted">Filter</label>
          <input id="diag-filter" type="search" placeholder="Search a code or keyword: PA_E050, mut, parallel, span…" autocomplete="off"
                 class="w-full max-w-xl bg-surface border hairline rounded-md px-3.5 py-2 font-mono text-xs text-ink-primary placeholder:text-ink-muted focus:outline-none focus:border-accent/60" />
          <div class="flex flex-wrap gap-2">
{chips}
          </div>
          <p id="diag-count" class="font-mono text-[11px] text-ink-muted" aria-live="polite"></p>
        </div>

        <div class="bg-surface border hairline rounded-md overflow-hidden overflow-x-auto">
          <table class="spec-table">
            <thead><tr><th>Code</th><th>Meaning</th><th>Severity</th><th>Category</th></tr></thead>
            <tbody id="diag-table">
{rows}
            </tbody>
          </table>
        </div>

{sections}

        <div class="pt-6 border-t hairline flex flex-wrap items-center justify-between gap-3">
          <a href="architecture-compiler.html#diagnostics" class="font-mono text-xs text-ink-secondary hover:text-ink-primary">&larr; How diagnostics work</a>
          <a href="{SKILL_URL}" class="font-mono text-xs text-accent hover:underline" target="_blank" rel="noopener noreferrer">pa-coder skill rules &rarr;</a>
        </div>
      </main>
    </div>
  </div>

  <script>
    (function () {{
      var input = document.getElementById('diag-filter');
      var entries = Array.prototype.slice.call(document.querySelectorAll('.diag-entry'));
      var rows = Array.prototype.slice.call(document.querySelectorAll('.diag-row'));
      var chips = Array.prototype.slice.call(document.querySelectorAll('.diag-chip'));
      var count = document.getElementById('diag-count');
      var cat = '';
      function apply() {{
        var q = (input.value || '').trim().toLowerCase();
        var shown = 0;
        function ok(el) {{
          return (!q || el.getAttribute('data-search').indexOf(q) !== -1) && (!cat || el.getAttribute('data-category') === cat);
        }}
        rows.forEach(function (r) {{ r.style.display = ok(r) ? '' : 'none'; }});
        entries.forEach(function (e) {{ var v = ok(e); e.style.display = v ? '' : 'none'; if (v) shown++; }});
        count.textContent = (q || cat) ? (shown + ' of ' + entries.length + ' codes') : '';
      }}
      input.addEventListener('input', apply);
      chips.forEach(function (c) {{
        c.addEventListener('click', function () {{
          var on = c.getAttribute('data-category') === cat;
          cat = on ? '' : c.getAttribute('data-category');
          chips.forEach(function (x) {{
            var act = x.getAttribute('data-category') === cat;
            x.classList.toggle('text-accent', act); x.classList.toggle('border-accent/50', act);
          }});
          apply();
        }});
      }});
    }})();
  </script>

  """
    page = _head(recs) + body + foot
    data = json.dumps({"version": 1, "source": "pa_lang/diagnostics.py", "page": URL, "count": len(recs), "codes": recs},
                      indent=2, ensure_ascii=False) + "\n"
    return page, data


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="fail if generated files are out of date")
    args = ap.parse_args()
    page, data = build()
    targets = {SITE / "diagnostics.html": page, SITE / "diagnostics.json": data}
    if args.check:
        stale = [p.name for p, t in targets.items() if not p.exists() or p.read_text(encoding="utf-8") != t]
        if stale:
            print("stale generated files:", ", ".join(stale), "- run: python scripts/build_diagnostics_page.py")
            return 1
        print("diagnostics page is up to date")
        return 0
    for p, t in targets.items():
        p.write_text(t, encoding="utf-8")
        print("wrote", p.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
