#!/usr/bin/env python3
"""Dual-track generator for Pa Architecture documentation.

Single source of truth:
  * docs/architecture/index.md
  * docs/architecture/language.md
  * docs/architecture/memory.md
  * docs/architecture/paw.md
  * docs/architecture/compiler.md
  * docs/architecture/project.md

Outputs:
  1. Human-friendly 3-column HTML pages:
       site/architecture.html
       site/architecture-{language,memory,paw,compiler,project}.html
  2. Clean, zero-noise AI Markdown corpus:
       site/spec/architecture.md
       site/spec/architecture-{language,memory,paw,compiler,project}.md
       site/llms-full.txt

Usage:
  python scripts/build_architecture_pages.py          (rewrite generated files)
  python scripts/build_architecture_pages.py --check  (exit 1 if any output is stale)
"""
from __future__ import annotations

import argparse
import html as H
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs" / "architecture"
SITE = ROOT / "site"
SPEC_DIR = SITE / "spec"
BASE = "https://palang.dev"
VERSION = "0.1.2"

PAGE_FILES = [
    "language.md",
    "memory.md",
    "paw.md",
    "compiler.md",
    "project.md",
]

DIAG_CODE_RE = re.compile(r"^PA_[EW]\d{3}$")
HEADING_ID_RE = re.compile(r"^(.*?)\s*\{#([A-Za-z0-9_-]+)\}\s*$")
SECTION_NUM_RE = re.compile(r"^(\d{2})\s*[·•-]\s*(.+)$")


@dataclass
class SectionMeta:
    id: str
    number: str
    title: str
    page_html: str
    page_title: str


@dataclass
class HeadingItem:
    level: int  # 2 or 3
    id: str
    label: str
    number: str = ""


@dataclass
class PageDoc:
    slug: str
    title: str
    short_title: str
    description: str
    html_file: str
    md_file: str
    body: str
    order: int = 0
    sections: list[SectionMeta] = field(default_factory=list)
    headings: list[HeadingItem] = field(default_factory=list)


def _e(s: str) -> str:
    return H.escape(s, quote=False)


def _attr(s: str) -> str:
    return H.escape(s, quote=True)


def _parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("Missing frontmatter delimiter '---'")
    meta: dict[str, str] = {}
    i = 1
    while i < len(lines) and lines[i].strip() != "---":
        line = lines[i].strip()
        if line and ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
        i += 1
    if i >= len(lines):
        raise ValueError("Unterminated frontmatter")
    body = "\n".join(lines[i + 1 :]).strip() + "\n"
    return meta, body


def _load_doc(path: Path) -> PageDoc:
    meta, body = _parse_frontmatter(path.read_text(encoding="utf-8"))
    slug = meta["slug"]
    html_file = f"{slug}.html"
    md_file = f"spec/{slug}.md"
    doc = PageDoc(
        slug=slug,
        title=meta["title"],
        short_title=meta.get("short_title", meta["title"]),
        description=meta["description"],
        html_file=html_file,
        md_file=md_file,
        body=body,
        order=int(meta.get("order", "0")),
    )
    in_fence = False
    for line in body.splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if line.startswith("## "):
            text, hid = _split_heading_id(line[3:].strip())
            num, clean = _split_section_num(text)
            plain = clean.replace("`", "")
            doc.sections.append(SectionMeta(hid, num, plain, html_file, doc.short_title))
            doc.headings.append(HeadingItem(2, hid, f"{num} · {plain}" if num else plain, num))
        elif line.startswith("### "):
            text, hid = _split_heading_id(line[4:].strip())
            plain = text.replace("`", "")
            doc.headings.append(HeadingItem(3, hid, plain))
    return doc


def _split_heading_id(text: str) -> tuple[str, str]:
    m = HEADING_ID_RE.match(text)
    if m:
        return m.group(1).strip(), m.group(2)
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return text, slug


def _split_section_num(text: str) -> tuple[str, str]:
    m = SECTION_NUM_RE.match(text)
    if m:
        return m.group(1), m.group(2).strip()
    return "", text


# ---------------------------------------------------------------------------
# Diagrams (HTML SVG + AI plain-text ASCII)
# ---------------------------------------------------------------------------

TWO_ZONE_SVG = """<figure class="doc-diagram" aria-label="Pa two-zone architecture diagram">
  <svg viewBox="0 0 820 278" width="100%" role="img" xmlns="http://www.w3.org/2000/svg">
    <title>Pa Two-Zone Architecture: Native .pa LLVM Zone, .paw Customs Boundary, and Python Ecosystem</title>
    <defs>
      <marker id="arr-lav" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
        <path d="M0,1 L9,5 L0,9 z" fill="#C4B5FD"/>
      </marker>
      <marker id="arr-teal" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
        <path d="M0,1 L9,5 L0,9 z" fill="#5EEAD4"/>
      </marker>
      <marker id="arr-muted" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
        <path d="M0,1 L9,5 L0,9 z" fill="#71717A"/>
      </marker>
    </defs>
    <!-- Native Zone -->
    <rect x="12" y="14" width="268" height="200" rx="8" fill="#111113" stroke="rgba(196,181,253,0.45)" stroke-width="1.2"/>
    <rect x="24" y="26" width="98" height="20" rx="4" fill="rgba(196,181,253,0.14)" stroke="rgba(196,181,253,0.35)"/>
    <text x="34" y="40" fill="#C4B5FD" font-family="JetBrains Mono,monospace" font-size="10.5" font-weight="600">NATIVE ZONE</text>
    <text x="132" y="40" fill="#A1A1AA" font-family="JetBrains Mono,monospace" font-size="10.5">*.pa → LLVM -O2</text>
    <text x="24" y="72" fill="#FAFAFA" font-family="Inter,sans-serif" font-size="13.5" font-weight="600">Host Compute &amp; Control Flow</text>
    <text x="24" y="96" fill="#D4D4D8" font-family="JetBrains Mono,monospace" font-size="11">• Zero-annotation Python syntax</text>
    <text x="24" y="116" fill="#D4D4D8" font-family="JetBrains Mono,monospace" font-size="11">• Contiguous Stack / RAII Vec[T]</text>
    <text x="24" y="136" fill="#D4D4D8" font-family="JetBrains Mono,monospace" font-size="11">• Race-free @parallel thread pool</text>
    <text x="24" y="156" fill="#D4D4D8" font-family="JetBrains Mono,monospace" font-size="11">• Zero GC · 2–3 MB pure RSS</text>
    <rect x="24" y="174" width="244" height="26" rx="4" fill="#09090B" stroke="rgba(255,255,255,0.08)"/>
    <text x="34" y="191" fill="#A1A1AA" font-family="JetBrains Mono,monospace" font-size="10.5">mut() · span() · zeroize() · @struct</text>

    <!-- Arrows Native <-> Customs -->
    <line x1="280" y1="86" x2="322" y2="86" stroke="#C4B5FD" stroke-width="1.5" marker-end="url(#arr-lav)"/>
    <line x1="322" y1="142" x2="280" y2="142" stroke="#5EEAD4" stroke-width="1.5" marker-end="url(#arr-teal)"/>

    <!-- Customs Boundary -->
    <rect x="326" y="14" width="212" height="200" rx="8" fill="#111113" stroke="rgba(94,234,212,0.45)" stroke-width="1.2" stroke-dasharray="4 3"/>
    <rect x="338" y="26" width="128" height="20" rx="4" fill="rgba(94,234,212,0.12)" stroke="rgba(94,234,212,0.35)"/>
    <text x="348" y="40" fill="#5EEAD4" font-family="JetBrains Mono,monospace" font-size="10.5" font-weight="600">BOUNDARY CUSTOMS</text>
    <text x="338" y="72" fill="#FAFAFA" font-family="Inter,sans-serif" font-size="13.5" font-weight="600">Typed .paw Bridge</text>
    <text x="338" y="96" fill="#C4B5FD" font-family="JetBrains Mono,monospace" font-size="10.5">IN  → zero-copy memoryview</text>
    <text x="338" y="114" fill="#A1A1AA" font-family="JetBrains Mono,monospace" font-size="10">      NaN/Inf &amp; bounds check</text>
    <text x="338" y="142" fill="#5EEAD4" font-family="JetBrains Mono,monospace" font-size="10.5">OUT ← RAII Vec[T] memcpy</text>
    <text x="338" y="160" fill="#A1A1AA" font-family="JetBrains Mono,monospace" font-size="10">      strict unbox &amp; format check</text>
    <rect x="338" y="174" width="188" height="26" rx="4" fill="#09090B" stroke="rgba(255,255,255,0.08)"/>
    <text x="348" y="191" fill="#A1A1AA" font-family="JetBrains Mono,monospace" font-size="10">PA_E091 audit · JSON fault</text>

    <!-- Arrows Customs <-> Python -->
    <line x1="538" y1="86" x2="580" y2="86" stroke="#C4B5FD" stroke-width="1.5" marker-end="url(#arr-lav)"/>
    <line x1="580" y1="142" x2="538" y2="142" stroke="#5EEAD4" stroke-width="1.5" marker-end="url(#arr-teal)"/>

    <!-- Crossing Zone -->
    <rect x="584" y="14" width="224" height="200" rx="8" fill="#111113" stroke="rgba(255,255,255,0.14)" stroke-width="1.2"/>
    <rect x="596" y="26" width="114" height="20" rx="4" fill="rgba(255,255,255,0.06)" stroke="rgba(255,255,255,0.14)"/>
    <text x="606" y="40" fill="#D4D4D8" font-family="JetBrains Mono,monospace" font-size="10.5" font-weight="600">CROSSING ZONE</text>
    <text x="718" y="40" fill="#A1A1AA" font-family="JetBrains Mono,monospace" font-size="10.5">*.paw</text>
    <text x="596" y="72" fill="#FAFAFA" font-family="Inter,sans-serif" font-size="13.5" font-weight="600">Python Ecosystem</text>
    <text x="596" y="96" fill="#D4D4D8" font-family="JetBrains Mono,monospace" font-size="11">• NumPy · Pandas · SciPy</text>
    <text x="596" y="116" fill="#D4D4D8" font-family="JetBrains Mono,monospace" font-size="11">• Pillow · requests · SQL</text>
    <text x="596" y="136" fill="#D4D4D8" font-family="JetBrains Mono,monospace" font-size="11">• Stateless In -&gt; Out fns</text>
    <text x="596" y="156" fill="#D4D4D8" font-family="JetBrains Mono,monospace" font-size="11">• Batch outside loops (E002)</text>
    <rect x="596" y="174" width="200" height="26" rx="4" fill="#09090B" stroke="rgba(255,255,255,0.08)"/>
    <text x="606" y="191" fill="#A1A1AA" font-family="JetBrains Mono,monospace" font-size="10">Embedded CPython (on demand)</text>

    <!-- Bottom Optional Thin Shell -->
    <rect x="12" y="232" width="796" height="34" rx="6" fill="#09090B" stroke="rgba(255,255,255,0.1)"/>
    <text x="26" y="253" fill="#A1A1AA" font-family="JetBrains Mono,monospace" font-size="11"><tspan fill="#FAFAFA" font-weight="600">Optional Python host (*.py)</tspan>  FastAPI / Flask / Streamlit  →  import compiled <tspan fill="#C4B5FD">@export</tspan> .so / .pyd (<tspan fill="#5EEAD4">--shared --abi3</tspan>, setjmp-guarded)</text>
  </svg>
  <figcaption>Pa separates hot native compute (<code>.pa</code>) from Python libraries (<code>.paw</code>) with a typed, zero-copy-in / RAII-copy-out customs boundary.</figcaption>
</figure>"""

TWO_ZONE_ASCII = """```text
+-------------------------------+      zero-copy memoryview      +---------------------------+      CPython calls      +---------------------------+
| NATIVE ZONE (*.pa -> LLVM -O2)| -----------------------------> | BOUNDARY CUSTOMS (.paw)   | ----------------------> | CROSSING ZONE (*.paw)     |
| • Zero-annotation Python      |                                | • Static In -> Out header |                         | • NumPy, Pandas, PIL, ... |
| • Contiguous Stack / RAII Vec | <----------------------------- | • NaN/Inf & bounds checks | <---------------------- | • Stateless adapters      |
| • @parallel pool · 0 GC       |      RAII-owned Vec memcpy     | • PA_E091 audit · JSON    |     strict unboxing     | • Batch outside loops     |
+-------------------------------+                                +---------------------------+                         +---------------------------+
  Optional thin host (*.py): FastAPI / Flask / Streamlit imports compiled @export .so/.pyd (--shared --abi3, setjmp-guarded)
```"""

PIPELINE_HTML = """<div class="doc-pipeline" role="img" aria-label="Pa compiler pipeline stages">
  <div class="doc-pipe-step"><span>01</span><strong>.pa + .paw</strong><small>Source &amp; headers</small></div>
  <span class="doc-pipe-arrow" aria-hidden="true">&rarr;</span>
  <div class="doc-pipe-step"><span>02</span><strong>ast.parse</strong><small>CPython AST</small></div>
  <span class="doc-pipe-arrow" aria-hidden="true">&rarr;</span>
  <div class="doc-pipe-step accent"><span>03</span><strong>validator.py</strong><small>Subset · @parallel</small></div>
  <span class="doc-pipe-arrow" aria-hidden="true">&rarr;</span>
  <div class="doc-pipe-step accent"><span>04</span><strong>infer.py</strong><small>Fixed-point · RAII</small></div>
  <span class="doc-pipe-arrow" aria-hidden="true">&rarr;</span>
  <div class="doc-pipe-step"><span>05</span><strong>codegen.py</strong><small>Opaque LLVM IR</small></div>
  <span class="doc-pipe-arrow" aria-hidden="true">&rarr;</span>
  <div class="doc-pipe-step"><span>06</span><strong>LLVM -O2</strong><small>Bundled clang+lld</small></div>
  <span class="doc-pipe-arrow" aria-hidden="true">&rarr;</span>
  <div class="doc-pipe-step final"><span>07</span><strong>Native output</strong><small>Binary / .so / .pyd</small></div>
</div>"""

PIPELINE_ASCII = """```text
.pa + .paw headers -> ast.parse -> validator.py -> infer.py (fixed-point) -> codegen.py (LLVM IR) -> bundled LLVM -O2 (.o) -> link (+ runtime C) -> native bin / shared lib
```"""


# ---------------------------------------------------------------------------
# Inline Markdown & lightweight code syntax highlighter
# ---------------------------------------------------------------------------

PA_KEYWORDS = {
    "import", "from", "as", "def", "class", "return", "for", "in", "while",
    "if", "elif", "else", "break", "continue", "and", "or", "not", "True",
    "False", "None", "pass",
}
PA_BUILTINS = {
    "range", "len", "print", "mut", "span", "parallel", "copy", "zeroize",
    "ct_eq", "int", "float", "uint", "bool", "str", "int32", "float32",
    "uint8", "uint32", "i32", "i64", "u8", "u32", "u64", "f32", "f64", "Vec",
}
PA_TOKEN_RE = re.compile(
    r"(?P<cm>#[^\n]*)"
    r"|(?P<dec>@[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<str>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')"
    r"|(?P<num>\b\d+(?:\.\d+)?\b)"
    r"|(?P<id>\b[A-Za-z_][A-Za-z0-9_]*\b)"
)
JSON_TOKEN_RE = re.compile(
    r"(?P<key>\"(?:\\.|[^\"\\])*\"\s*:)"
    r"|(?P<str>\"(?:\\.|[^\"\\])*\")"
    r"|(?P<num>\b-?\d+(?:\.\d+)?\b)"
    r"|(?P<kw>\b(?:true|false|null)\b)"
)


def _highlight_code(code: str, lang: str) -> str:
    if lang in ("pa", "paw", "python", "py"):
        out: list[str] = []
        pos = 0
        for m in PA_TOKEN_RE.finditer(code):
            if m.start() > pos:
                out.append(_e(code[pos : m.start()]))
            kind = m.lastgroup
            tok = m.group(0)
            if kind == "cm":
                out.append(f'<span class="tok-cm">{_e(tok)}</span>')
            elif kind == "dec":
                out.append(f'<span class="tok-dec">{_e(tok)}</span>')
            elif kind == "str":
                out.append(f'<span class="tok-str">{_e(tok)}</span>')
            elif kind == "num":
                out.append(f'<span class="tok-num">{_e(tok)}</span>')
            elif kind == "id":
                if tok in PA_KEYWORDS:
                    out.append(f'<span class="tok-kw">{_e(tok)}</span>')
                elif tok in PA_BUILTINS:
                    out.append(f'<span class="tok-ty">{_e(tok)}</span>')
                else:
                    out.append(_e(tok))
            pos = m.end()
        if pos < len(code):
            out.append(_e(code[pos:]))
        return "".join(out)
    if lang == "json":
        out = []
        pos = 0
        for m in JSON_TOKEN_RE.finditer(code):
            if m.start() > pos:
                out.append(_e(code[pos : m.start()]))
            kind = m.lastgroup
            tok = m.group(0)
            if kind == "key":
                k, colon = tok[:-1], tok[-1]
                out.append(f'<span class="tok-kw">{_e(k)}</span>{_e(colon)}')
            elif kind == "str":
                out.append(f'<span class="tok-str">{_e(tok)}</span>')
            elif kind == "num":
                out.append(f'<span class="tok-num">{_e(tok)}</span>')
            elif kind == "kw":
                out.append(f'<span class="tok-ty">{_e(tok)}</span>')
            pos = m.end()
        if pos < len(code):
            out.append(_e(code[pos:]))
        return "".join(out)
    return _e(code)


INLINE_RE = re.compile(
    r"(`[^`]+`)"
    r"|(\[[^\]]+\]\([^)]+\))"
    r"|(\*\*[^*]+\*\*)"
    r"|(\*[^*]+\*)"
)


def _render_inline(text: str) -> str:
    parts: list[str] = []
    pos = 0
    for m in INLINE_RE.finditer(text):
        if m.start() > pos:
            parts.append(_typographic(_e(text[pos : m.start()])))
        tok = m.group(0)
        if tok.startswith("`"):
            inner = tok[1:-1]
            if DIAG_CODE_RE.match(inner):
                cls = "diag-warn" if inner.startswith("PA_W") else "diag-err"
                parts.append(f'<a href="diagnostics.html#{inner}" class="diag-link {cls}">{inner}</a>')
            else:
                parts.append(f'<code class="ic">{_e(inner)}</code>')
        elif tok.startswith("["):
            lm = re.match(r"^\[([^\]]+)\]\(([^)]+)\)$", tok)
            assert lm
            lbl, href = lm.group(1), lm.group(2)
            ext = ' target="_blank" rel="noopener noreferrer"' if href.startswith("http") else ""
            parts.append(f'<a href="{_attr(href)}" class="doc-link"{ext}>{_render_inline(lbl)}</a>')
        elif tok.startswith("**"):
            parts.append(f'<strong class="text-ink-primary font-semibold">{_render_inline(tok[2:-2])}</strong>')
        elif tok.startswith("*"):
            parts.append(f"<em>{_render_inline(tok[1:-1])}</em>")
        pos = m.end()
    if pos < len(text):
        parts.append(_typographic(_e(text[pos:])))
    return "".join(parts)


def _typographic(s: str) -> str:
    return s.replace(" -&gt; ", " &rarr; ").replace(" &lt;= ", " &le; ").replace(" &gt;= ", " &ge; ").replace(" != ", " &ne; ")


# ---------------------------------------------------------------------------
# Block Markdown -> HTML renderer
# ---------------------------------------------------------------------------

def _split_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _render_markdown_html(md: str, *, wrap_sections: bool = True) -> str:
    lines = md.splitlines()
    out: list[str] = []
    i = 0
    section_open = False

    def close_section() -> None:
        nonlocal section_open
        if section_open:
            out.append("          </section>")
            section_open = False

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        # Section heading (##)
        if line.startswith("## "):
            close_section()
            text, hid = _split_heading_id(line[3:].strip())
            num, clean = _split_section_num(text)
            if wrap_sections:
                out.append(f'          <section id="{_attr(hid)}" class="doc-section scroll-mt-20">')
                section_open = True
                badge = f'<span class="doc-sec-num">{_e(num)}</span>' if num else ""
                out.append(
                    f'            <h2 class="doc-h2">{badge}<span>{_render_inline(clean)}</span>'
                    f'<a href="#{_attr(hid)}" class="doc-anchor" aria-label="Link to {_attr(clean.replace("`", ""))}">#</a></h2>'
                )
            else:
                out.append(f'          <h2 id="{_attr(hid)}" class="doc-h2 scroll-mt-20">{_render_inline(clean)}</h2>')
            i += 1
            continue

        # Subsection heading (###)
        if line.startswith("### "):
            text, hid = _split_heading_id(line[4:].strip())
            out.append(
                f'            <h3 id="{_attr(hid)}" class="doc-h3 scroll-mt-20">'
                f'<span>{_render_inline(text)}</span>'
                f'<a href="#{_attr(hid)}" class="doc-anchor" aria-label="Link to {_attr(text.replace("`", ""))}">#</a></h3>'
            )
            i += 1
            continue

        # Custom directive: :::diagram <name>
        if stripped.startswith(":::diagram "):
            name = stripped.split(None, 1)[1].strip()
            if name == "two-zone":
                out.append(TWO_ZONE_SVG)
            elif name == "pipeline":
                out.append(PIPELINE_HTML)
            else:
                raise ValueError(f"Unknown diagram: {name}")
            i += 1
            continue

        # Custom directive: :::cards cols=N
        if stripped.startswith(":::cards"):
            cm = re.search(r"cols=(\d)", stripped)
            cols = cm.group(1) if cm else "2"
            i += 1
            cards: list[str] = []
            while i < len(lines) and lines[i].strip() != ":::":
                item = lines[i].strip()
                if item.startswith("- "):
                    body_txt = item[2:].strip()
                    parts = body_txt.split(" — ", 1)
                    if len(parts) == 2:
                        t_raw, b_raw = parts
                        t_raw = t_raw.strip()
                        if t_raw.startswith("**") and t_raw.endswith("**"):
                            t_raw = t_raw[2:-2]
                        cards.append(
                            f'<div class="doc-card"><div class="doc-card-title">{_render_inline(t_raw)}</div>'
                            f'<p class="doc-card-body">{_render_inline(b_raw)}</p></div>'
                        )
                    else:
                        cards.append(f'<div class="doc-card"><p class="doc-card-body">{_render_inline(body_txt)}</p></div>')
                i += 1
            i += 1  # consume :::
            out.append(f'            <div class="doc-cards doc-cards-{cols}">' + "".join(cards) + "</div>")
            continue

        # Custom directive: :::metrics
        if stripped == ":::metrics":
            i += 1
            tiles: list[str] = []
            while i < len(lines) and lines[i].strip() != ":::":
                item = lines[i].strip()
                if item.startswith("- ") and "|" in item:
                    code_part, label_part = [p.strip() for p in item[2:].split("|", 1)]
                    tiles.append(
                        f'<div class="doc-metric"><div class="doc-metric-code">{_render_inline(code_part)}</div>'
                        f'<div class="doc-metric-val">{_render_inline(label_part)}</div></div>'
                    )
                i += 1
            i += 1
            out.append('            <div class="doc-metrics">' + "".join(tiles) + "</div>")
            continue

        # Blockquote / Callout
        if stripped.startswith("> "):
            qlines: list[str] = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                qlines.append(lines[i].strip()[1:].lstrip())
                i += 1
            joined = " ".join(qlines)
            out.append(f'            <aside class="doc-callout"><p>{_render_inline(joined)}</p></aside>')
            continue

        # Fenced code block
        if stripped.startswith("```"):
            header = stripped[3:].strip()
            lang = ""
            title = ""
            if header:
                tm = re.search(r'title="([^"]+)"', header)
                if tm:
                    title = tm.group(1)
                    lang = header[: tm.start()].strip()
                else:
                    lang = header.split()[0]
            i += 1
            code_lines: list[str] = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1
            raw_code = "\n".join(code_lines)
            highlighted = _highlight_code(raw_code, lang)
            label = title or lang or "code"
            out.append(
                f'            <div class="doc-code">'
                f'<div class="doc-code-bar"><span>{_e(label)}</span>'
                f'<button type="button" class="copy-trigger doc-copy-btn" data-copy="{_attr(raw_code)}">Copy</button></div>'
                f'<pre><code>{highlighted}</code></pre></div>'
            )
            continue

        # GFM Table
        if stripped.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip()):
            headers = _split_table_row(lines[i])
            i += 2
            rows: list[list[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_split_table_row(lines[i]))
                i += 1
            th_html = "".join(f"<th>{_render_inline(h)}</th>" for h in headers)
            tr_html = "".join(
                "<tr>" + "".join(f"<td>{_render_inline(c)}</td>" for c in r) + "</tr>"
                for r in rows
            )
            out.append(
                f'            <div class="doc-table-wrap"><table class="spec-table">'
                f"<thead><tr>{th_html}</tr></thead><tbody>{tr_html}</tbody></table></div>"
            )
            continue

        # Bullet list
        if stripped.startswith("- "):
            items: list[str] = []
            while i < len(lines) and lines[i].strip().startswith("- "):
                items.append(f"<li>{_render_inline(lines[i].strip()[2:].strip())}</li>")
                i += 1
            out.append('            <ul class="doc-list">' + "".join(items) + "</ul>")
            continue

        # Paragraph
        plines: list[str] = []
        while i < len(lines):
            s = lines[i].strip()
            if (
                not s
                or s.startswith("#")
                or s.startswith(":::")
                or s.startswith(">")
                or s.startswith("```")
                or s.startswith("|")
                or s.startswith("- ")
            ):
                break
            plines.append(s)
            i += 1
        out.append(f'            <p class="doc-p">{_render_inline(" ".join(plines))}</p>')

    close_section()
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Clean AI Markdown renderer (strips custom directives & {#id} syntax)
# ---------------------------------------------------------------------------

def _render_clean_markdown(doc: PageDoc, *, include_header: bool = True) -> str:
    lines = doc.body.splitlines()
    out: list[str] = []
    if include_header:
        out.extend([
            f"# {doc.title}",
            "",
            f"> {doc.description}",
            "",
            f"- Canonical HTML: {BASE}/{doc.html_file}",
            f"- Raw Markdown: {BASE}/{doc.md_file}",
            f"- Version: {VERSION}",
            "",
        ])

    i = 0
    in_fence = False
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```"):
            if not in_fence:
                # Normalize fence language (strip title="...")
                hdr = stripped[3:].strip()
                tm = re.search(r'title="([^"]+)"', hdr)
                if tm:
                    lang = hdr[: tm.start()].strip()
                    out.append(f"**{tm.group(1)}**")
                    out.append("")
                    out.append(f"```{lang}")
                else:
                    out.append(line)
                in_fence = True
            else:
                out.append("```")
                in_fence = False
            i += 1
            continue
        if in_fence:
            out.append(line)
            i += 1
            continue

        if stripped.startswith("## "):
            text, _ = _split_heading_id(stripped[3:].strip())
            out.append(f"## {text}")
            i += 1
            continue
        if stripped.startswith("### "):
            text, _ = _split_heading_id(stripped[4:].strip())
            out.append(f"### {text}")
            i += 1
            continue
        if stripped.startswith(":::diagram "):
            name = stripped.split(None, 1)[1].strip()
            out.append(TWO_ZONE_ASCII if name == "two-zone" else PIPELINE_ASCII)
            i += 1
            continue
        if stripped.startswith(":::cards"):
            i += 1
            while i < len(lines) and lines[i].strip() != ":::":
                out.append(lines[i])
                i += 1
            i += 1
            continue
        if stripped == ":::metrics":
            i += 1
            while i < len(lines) and lines[i].strip() != ":::":
                s = lines[i].strip()
                if s.startswith("- ") and "|" in s:
                    c, lbl = [p.strip() for p in s[2:].split("|", 1)]
                    out.append(f"- {c}: {lbl}")
                i += 1
            i += 1
            continue

        # Rewrite relative HTML links to full URLs for standalone AI readability
        clean_line = re.sub(
            r"\]\(index\.html(#[^)]+)?\)",
            lambda m: f"]({BASE}/{m.group(1) or ''})",
            line,
        )
        clean_line = re.sub(
            r"\]\(((?:diagnostics|libpa|quickstart|architecture[a-z-]*)\.(?:html|json)(?:#[^)]+)?)\)",
            lambda m: f"]({BASE}/{m.group(1)})",
            clean_line,
        )
        out.append(clean_line)
        i += 1

    text = "\n".join(out)
    text = re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"
    return text


# ---------------------------------------------------------------------------
# HTML Chrome & Page Assembly
# ---------------------------------------------------------------------------

def _json_ld(doc: PageDoc, is_hub: bool) -> str:
    url = f"{BASE}/{doc.html_file}"
    crumbs = [
        {"@type": "ListItem", "position": 1, "name": "Pa Programming Language (palang)", "item": f"{BASE}/"},
        {"@type": "ListItem", "position": 2, "name": "Architecture Specification", "item": f"{BASE}/architecture.html"},
    ]
    if not is_hub:
        crumbs.append({"@type": "ListItem", "position": 3, "name": doc.title, "item": url})
    headline = f"{doc.title} — Pa Programming Language (palang)" if is_hub else f"{doc.title} — Pa Programming Language (palang) Architecture"
    ld = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "TechArticle",
                "headline": headline,
                "description": doc.description,
                "url": url,
                "image": f"{BASE}/og-image.png",
                "author": {"@type": "Organization", "name": "Pa Authors", "url": f"{BASE}/"},
            },
            {"@type": "BreadcrumbList", "itemListElement": crumbs},
        ],
    }
    return json.dumps(ld, indent=2, ensure_ascii=False).replace("\n", "\n    ").replace("</", "<\\/")


def _render_head(doc: PageDoc, is_hub: bool) -> str:
    page_title = f"{doc.title} — Pa Programming Language (palang)" if is_hub else f"{doc.title} — Pa Programming Language (palang) Architecture"
    url = f"{BASE}/{doc.html_file}"
    alt_links = f'  <link rel="alternate" type="text/markdown" href="{doc.md_file}" title="{_attr(doc.title)} (Markdown)" />'
    if is_hub:
        alt_links += '\n  <link rel="alternate" type="text/plain" href="llms-full.txt" title="Complete Pa Programming Language (palang) Architecture Specification (Plain Markdown)" />'
    return f"""<!DOCTYPE html>
<html lang="en" class="dark scroll-smooth">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{_e(page_title)}</title>
  <link rel="icon" type="image/png" href="pa-icon-128.png" />
  <link rel="apple-touch-icon" href="pa-icon-128.png" />
  <meta name="theme-color" content="#09090B" />
  <meta name="description" content="{_attr(doc.description)}" />
  <link rel="canonical" href="{url}" />
{alt_links}
  <meta property="og:type" content="article" />
  <meta property="og:locale" content="en_US" />
  <meta property="og:site_name" content="Pa Programming Language (palang)" />
  <meta property="og:title" content="{_attr(page_title)}" />
  <meta property="og:description" content="{_attr(doc.description)}" />
  <meta property="og:url" content="{url}" />
  <meta property="og:image" content="{BASE}/og-image.png" />
  <meta property="og:image:width" content="1200" />
  <meta property="og:image:height" content="630" />
  <meta property="og:image:alt" content="{_attr(page_title)}" />
  <meta name="twitter:card" content="summary_large_image" />
  <meta name="twitter:title" content="{_attr(page_title)}" />
  <meta name="twitter:description" content="{_attr(doc.description)}" />
  <meta name="twitter:image" content="{BASE}/og-image.png" />
  <meta name="twitter:image:alt" content="{_attr(page_title)}" />
  <script type="application/ld+json">
    {_json_ld(doc, is_hub)}
  </script>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet" />
  <link rel="stylesheet" href="styles.css" />
  <link rel="stylesheet" href="extra.css" />
  <script src="https://unpkg.com/lucide@latest/dist/umd/lucide.min.js"></script>
</head>
<body class="bg-canvas text-ink-primary selection:bg-accent selection:text-canvas">

  <!-- NAVBAR -->
  <header class="sticky top-0 z-50 bg-canvas border-b hairline">
    <div class="docs-nav-inner">
      <div class="flex items-center gap-3">
        <a href="index.html" class="font-mono font-semibold text-sm tracking-tight text-ink-primary flex items-center gap-2">
          <img src="pa-icon-128.png" alt="Pa Programming Language (palang) logo" width="28" height="28" decoding="async" class="w-7 h-7 rounded border hairline object-cover" />
        </a>
        <span class="font-mono text-[11px] tabular-nums text-ink-secondary border hairline bg-surface px-1.5 py-0.5 rounded">v{VERSION} · MIT</span>
      </div>

      <nav class="hidden sm:flex items-center gap-6 text-xs font-medium text-ink-secondary">
        <a href="quickstart.html" class="hover:text-ink-primary transition-colors">Quickstart</a>
        <a href="libpa.html" class="hover:text-ink-primary transition-colors">libpa</a>
        <a href="architecture.html" class="text-ink-primary">Architecture</a>
        <a href="diagnostics.html" class="hover:text-ink-primary transition-colors">Diagnostics</a>
        <a href="index.html#benchmarks" class="hover:text-ink-primary transition-colors">Benchmarks</a>
        <a href="https://github.com/palang-dev/pa" target="_blank" rel="noopener noreferrer" class="inline-flex items-center gap-1.5 hover:text-ink-primary transition-colors">
          <i data-lucide="star" class="w-3.5 h-3.5 text-ink-muted"></i><span>GitHub</span>
        </a>
      </nav>

      <button id="mobile-menu-btn" type="button" aria-label="Toggle navigation" aria-expanded="false" aria-controls="mobile-menu" class="sm:hidden inline-flex items-center justify-center w-9 h-9 rounded-md border hairline bg-surface text-ink-secondary hover:text-ink-primary transition-colors">
        <svg id="menu-icon-open" class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="4" y1="7" x2="20" y2="7" /><line x1="4" y1="12" x2="20" y2="12" /><line x1="4" y1="17" x2="20" y2="17" /></svg>
        <svg id="menu-icon-close" class="w-4 h-4 hidden" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="6" y1="6" x2="18" y2="18" /><line x1="18" y1="6" x2="6" y2="18" /></svg>
      </button>
    </div>

    <nav id="mobile-menu" aria-label="Mobile navigation" class="hidden sm:hidden border-t hairline bg-canvas px-6 py-3 space-y-1 text-sm font-medium text-ink-secondary">
      <a href="quickstart.html" class="block py-2 hover:text-ink-primary transition-colors">Quickstart</a>
      <a href="libpa.html" class="block py-2 hover:text-ink-primary transition-colors">libpa</a>
      <a href="architecture.html" class="block py-2 text-ink-primary">Architecture</a>
      <a href="diagnostics.html" class="block py-2 hover:text-ink-primary transition-colors">Diagnostics</a>
      <a href="index.html#benchmarks" class="block py-2 hover:text-ink-primary transition-colors">Benchmarks</a>
      <a href="https://github.com/palang-dev/pa" target="_blank" rel="noopener noreferrer" class="flex items-center gap-1.5 py-2 hover:text-ink-primary transition-colors">
        <i data-lucide="star" class="w-3.5 h-3.5 text-ink-muted"></i><span>GitHub</span>
      </a>
    </nav>
  </header>
"""


def _render_left_tree(pages: list[PageDoc], current_html: str) -> str:
    ov_cls = "doc-tree-page active" if current_html == "architecture.html" else "doc-tree-page"
    groups = [f'<a href="architecture.html" class="{ov_cls}">Overview &amp; Diagram</a>']
    for p in pages:
        active = p.html_file == current_html
        p_cls = "doc-tree-page active" if active else "doc-tree-page"
        sec_links = "".join(
            f'<a href="{"#" + s.id if active else p.html_file + "#" + s.id}" class="doc-tree-sec">'
            f'<span>{_e(s.number)}</span>{_e(s.title)}</a>'
            for s in p.sections
        )
        groups.append(
            f'<div class="doc-tree-group">'
            f'<a href="{p.html_file}" class="{p_cls}">{_e(p.short_title)}</a>'
            f'<div class="doc-tree-secs">{sec_links}</div></div>'
        )
    groups.append(
        '<div class="doc-tree-sep">'
        '<a href="diagnostics.html" class="doc-tree-page">Diagnostics (PA_E / PA_W)</a>'
        '<a href="llms-full.txt" class="doc-tree-page doc-tree-ai">llms-full.txt (AI Markdown)</a>'
        '</div>'
    )
    return "\n".join(groups)


def _render_right_toc(doc: PageDoc) -> str:
    if not doc.headings:
        return ""
    items = []
    for h in doc.headings:
        cls = "toc-link doc-toc-h2" if h.level == 2 else "toc-link doc-toc-h3"
        items.append(f'<a href="#{_attr(h.id)}" class="{cls}">{_e(h.label)}</a>')
    return (
        '      <aside class="docs-right" aria-label="On this page">\n'
        '        <div class="doc-sidebar-label">On this page</div>\n'
        '        <nav class="doc-toc">' + "".join(items) + "</nav>\n"
        "      </aside>"
    )


def _render_footer() -> str:
    return """  <!-- FOOTER -->
  <footer class="bg-canvas border-t hairline">
    <div class="max-w-6xl mx-auto px-6 py-8 flex flex-col sm:flex-row items-center justify-between gap-4 text-xs text-ink-muted">
      <div class="flex items-center gap-2.5 font-mono">
        <img src="pa-icon-128.png" alt="Pa" width="20" height="20" loading="lazy" decoding="async" class="w-5 h-5 rounded border hairline object-cover" />
        <span>&copy; 2026 Pa Authors · MIT License</span>
      </div>
      <div class="flex items-center gap-6 font-mono">
        <a href="index.html" class="hover:text-ink-primary transition-colors">Home</a>
        <a href="quickstart.html" class="hover:text-ink-primary transition-colors">Quickstart</a>
        <a href="llms-full.txt" class="hover:text-ink-primary transition-colors">llms-full.txt</a>
        <a href="https://github.com/palang-dev/pa" target="_blank" rel="noopener noreferrer" class="hover:text-ink-primary transition-colors">GitHub</a>
        <a href="https://github.com/palang-dev/pa/blob/main/CHANGELOG.md" target="_blank" rel="noopener noreferrer" class="hover:text-ink-primary transition-colors">Changelog</a>
      </div>
    </div>
  </footer>

  <script>
    lucide.createIcons();
    const tocLinks = Array.from(document.querySelectorAll('.toc-link'));
    const targets = tocLinks.map((a) => document.querySelector(a.getAttribute('href'))).filter(Boolean);
    if (targets.length) {
      const setActive = (id) => {
        tocLinks.forEach((l) => l.classList.toggle('is-active', l.getAttribute('href') === id));
      };
      const obs = new IntersectionObserver((entries) => {
        entries.forEach((e) => { if (e.isIntersecting) setActive('#' + e.target.id); });
      }, { rootMargin: '-12% 0px -72% 0px' });
      targets.forEach((t) => obs.observe(t));
      setActive('#' + targets[0].id);
    }
    document.querySelectorAll('.copy-trigger').forEach((btn) => {
      btn.addEventListener('click', () => {
        navigator.clipboard.writeText(btn.getAttribute('data-copy') || '').then(() => {
          const prev = btn.textContent;
          btn.textContent = 'Copied';
          setTimeout(() => { btn.textContent = prev; }, 1400);
        });
      });
    });
    const mobileBtn = document.getElementById('mobile-menu-btn');
    const mobileMenu = document.getElementById('mobile-menu');
    const iconOpen = document.getElementById('menu-icon-open');
    const iconClose = document.getElementById('menu-icon-close');
    if (mobileBtn && mobileMenu) {
      const setMenu = (open) => {
        mobileMenu.classList.toggle('hidden', !open);
        iconOpen.classList.toggle('hidden', open);
        iconClose.classList.toggle('hidden', !open);
        mobileBtn.setAttribute('aria-expanded', String(open));
      };
      mobileBtn.addEventListener('click', () => setMenu(mobileMenu.classList.contains('hidden')));
      mobileMenu.querySelectorAll('a').forEach((a) => a.addEventListener('click', () => setMenu(false)));
      document.addEventListener('keydown', (e) => { if (e.key === 'Escape') setMenu(false); });
    }
    const syncLangLinks = () => {
      try {
        const lang = localStorage.getItem('pa_lang');
        document.querySelectorAll('a[href]').forEach((a) => {
          const orig = a.dataset.origHref || a.getAttribute('href');
          if (!/^(index|quickstart|libpa)\\.html(#.*)?$/.test(orig)) return;
          a.dataset.origHref = orig;
          a.setAttribute('href', (lang === 'zh' || lang === 'ja') ? (lang + '/' + orig) : orig);
        });
      } catch {}
    };
    syncLangLinks();
    window.addEventListener('pageshow', syncLangLinks);
  </script>
</body>
</html>
"""


def _render_hub_page(hub: PageDoc, pages: list[PageDoc]) -> str:
    left_tree = _render_left_tree(pages, "architecture.html")
    intro_html = _render_markdown_html(hub.body, wrap_sections=False)

    chapter_cards: list[str] = []
    for idx, p in enumerate(pages, 1):
        pills = "".join(
            f'<a href="{p.html_file}#{s.id}" class="doc-pill"><span>{_e(s.number)}</span> {_e(s.title)}</a>'
            for s in p.sections
        )
        chapter_cards.append(
            f'<div class="doc-chapter-card">'
            f'<div class="doc-chapter-head"><a href="{p.html_file}" class="doc-chapter-title">{idx:02d} · {_e(p.title)} &rarr;</a>'
            f'<a href="{p.md_file}" class="doc-md-badge">.md</a></div>'
            f'<p class="doc-chapter-desc">{_e(p.description)}</p>'
            f'<div class="doc-pill-row">{pills}</div></div>'
        )
    chapter_cards.append(
        '<div class="doc-chapter-card doc-chapter-diag">'
        '<div class="doc-chapter-head"><a href="diagnostics.html" class="doc-chapter-title">Diagnostics Reference · PA_E*** / PA_W*** &rarr;</a>'
        '<a href="diagnostics.json" class="doc-md-badge">.json</a></div>'
        '<p class="doc-chapter-desc">Every compiler error and warning with its own anchor (<code class="ic">#PA_E050</code>), cause, fix strategy and verified bad/fix example.</p>'
        '<div class="doc-pill-row">'
        '<a href="diagnostics.html#PA_E050" class="doc-pill">PA_E050 mut()</a>'
        '<a href="diagnostics.html#PA_E042" class="doc-pill">PA_E042 @parallel</a>'
        '<a href="diagnostics.html#PA_E041" class="doc-pill">PA_E041 span</a>'
        '<a href="diagnostics.html#PA_E091" class="doc-pill">PA_E091 security</a>'
        '</div></div>'
    )

    redirect_map = {s.id: p.html_file for p in pages for s in p.sections}
    redirect_js = json.dumps(redirect_map, indent=6)

    hub_right = (
        '      <aside class="docs-right" aria-label="On this page">\n'
        '        <div class="doc-sidebar-label">On this page</div>\n'
        '        <nav class="doc-toc">'
        '<a href="#system-overview" class="toc-link doc-toc-h2">System architecture</a>'
        '<a href="#mental-model" class="toc-link doc-toc-h2">Mental model</a>'
        '<a href="#memory-flow" class="toc-link doc-toc-h2">Three-stage memory flow</a>'
        '<a href="#chapters" class="toc-link doc-toc-h2">Specification chapters</a>'
        '<a href="#ai-endpoints" class="toc-link doc-toc-h2">AI &amp; Markdown endpoints</a>'
        "</nav>\n      </aside>"
    )

    body = f"""  <!-- DOCS LAYOUT -->
  <div class="docs-shell">
    <aside class="docs-left" aria-label="Architecture navigation">
      <div class="doc-sidebar-label">Architecture Spec</div>
      <nav class="doc-tree">{left_tree}</nav>
      <div class="doc-meta-box">
        <div><span>Version</span><span>{VERSION} (alpha)</span></div>
        <div><span>Platform</span><span>Linux · macOS · Win</span></div>
        <div><span>CPython</span><span>3.10–3.14</span></div>
      </div>
    </aside>

    <main class="docs-main">
      <details class="docs-mobile-nav">
        <summary>Browse Architecture chapters</summary>
        <nav class="doc-tree">{left_tree}</nav>
      </details>

      <header class="doc-hero">
        <div class="doc-hero-top">
          <div class="doc-eyebrow"><span class="doc-dot"></span><span>Pa Programming Language (palang) · Engineering Specification · v{VERSION} · 5 chapters</span></div>
          <div class="doc-hero-actions">
            <a href="{hub.md_file}" class="doc-action-chip">View Markdown</a>
            <a href="llms-full.txt" class="doc-action-chip accent">llms-full.txt</a>
          </div>
        </div>
        <h1 class="doc-h1">{_e(hub.title)}</h1>
      </header>

      <article class="doc-prose">
{intro_html}

        <h3 id="chapters" class="doc-h3 scroll-mt-20"><span>Specification chapters</span><a href="#chapters" class="doc-anchor" aria-label="Link to Specification chapters">#</a></h3>
        <div class="doc-chapter-grid">
          {"".join(chapter_cards)}
        </div>

        <div id="ai-endpoints" class="doc-ai-strip scroll-mt-20">
          <div class="doc-ai-strip-title">Machine-readable &amp; AI endpoints</div>
          <p>Agents can fetch zero-noise Markdown directly instead of parsing HTML:</p>
          <div class="doc-pill-row">
            <a href="llms.txt" class="doc-pill">/llms.txt (index)</a>
            <a href="llms-full.txt" class="doc-pill">/llms-full.txt (full spec)</a>
            <a href="spec/architecture-language.md" class="doc-pill">/spec/*.md (per chapter)</a>
            <a href="diagnostics.json" class="doc-pill">/diagnostics.json (errors)</a>
          </div>
        </div>
      </article>

      <div class="doc-pager">
        <a href="quickstart.html" class="doc-pager-link"><span>Previous</span><strong>&larr; Quickstart</strong></a>
        <a href="architecture-language.html" class="doc-pager-link next"><span>Start reading</span><strong>01 · Language Core &rarr;</strong></a>
      </div>
    </main>

{hub_right}
  </div>

  <script>
    (function () {{
      var map = {redirect_js};
      var id = location.hash.replace('#', '');
      if (id && map[id]) location.replace(map[id] + '#' + id);
    }})();
  </script>

"""
    return _render_head(hub, is_hub=True) + body + _render_footer()


def _render_subpage(doc: PageDoc, pages: list[PageDoc], idx: int) -> str:
    left_tree = _render_left_tree(pages, doc.html_file)
    right_toc = _render_right_toc(doc)
    content_html = _render_markdown_html(doc.body, wrap_sections=True)

    prev_href, prev_label = ("architecture.html", "Overview") if idx == 0 else (pages[idx - 1].html_file, pages[idx - 1].title)
    next_href, next_label = ("diagnostics.html", "Diagnostics Reference") if idx == len(pages) - 1 else (pages[idx + 1].html_file, pages[idx + 1].title)

    body = f"""  <!-- DOCS LAYOUT -->
  <div class="docs-shell">
    <aside class="docs-left" aria-label="Architecture navigation">
      <div class="doc-sidebar-label">Architecture Spec</div>
      <nav class="doc-tree">{left_tree}</nav>
      <div class="doc-meta-box">
        <div><span>Version</span><span>{VERSION} (alpha)</span></div>
        <div><span>Platform</span><span>Linux · macOS · Win</span></div>
        <div><span>CPython</span><span>3.10–3.14</span></div>
      </div>
    </aside>

    <main class="docs-main">
      <details class="docs-mobile-nav">
        <summary>Browse Architecture chapters</summary>
        <nav class="doc-tree">{left_tree}</nav>
      </details>

      <header class="doc-hero">
        <div class="doc-hero-top">
          <nav aria-label="Breadcrumb" class="doc-crumb">
            <a href="architecture.html">Architecture</a><span>/</span><span>{_e(doc.title)}</span>
          </nav>
          <div class="doc-hero-actions">
            <a href="{doc.md_file}" class="doc-action-chip">View Markdown</a>
            <a href="llms-full.txt" class="doc-action-chip accent">llms-full.txt</a>
          </div>
        </div>
        <h1 class="doc-h1">{_e(doc.title)}</h1>
        <p class="doc-lead">{_e(doc.description)}</p>
      </header>

      <article class="doc-prose">
{content_html}
      </article>

      <div class="doc-pager">
        <a href="{prev_href}" class="doc-pager-link"><span>Previous</span><strong>&larr; {_e(prev_label)}</strong></a>
        <a href="{next_href}" class="doc-pager-link next"><span>Next</span><strong>{_e(next_label)} &rarr;</strong></a>
      </div>
    </main>

{right_toc}
  </div>

"""
    return _render_head(doc, is_hub=False) + body + _render_footer()


def build_all() -> dict[Path, str]:
    hub = _load_doc(DOCS / "index.md")
    pages = [_load_doc(DOCS / name) for name in PAGE_FILES]
    pages.sort(key=lambda p: p.order)

    outputs: dict[Path, str] = {}
    outputs[SITE / hub.html_file] = _render_hub_page(hub, pages)
    outputs[SITE / hub.md_file] = _render_clean_markdown(hub)

    for idx, p in enumerate(pages):
        outputs[SITE / p.html_file] = _render_subpage(p, pages, idx)
        outputs[SITE / p.md_file] = _render_clean_markdown(p)

    # Aggregated zero-noise llms-full.txt for single-fetch AI ingestion
    full_parts = [
        f"# Pa Programming Language (palang) — Complete Architecture Specification (v{VERSION})",
        "",
        f"> Canonical index: {BASE}/architecture.html · AI index: {BASE}/llms.txt · Diagnostics JSON: {BASE}/diagnostics.json",
        "",
        _render_clean_markdown(hub, include_header=False).strip(),
    ]
    for p in pages:
        full_parts.extend([
            "",
            "---",
            "",
            f"# {p.title}",
            "",
            f"> Source page: {BASE}/{p.html_file} · Chapter Markdown: {BASE}/{p.md_file}",
            "",
            _render_clean_markdown(p, include_header=False).strip(),
        ])
    full_parts.extend([
        "",
        "---",
        "",
        "## Machine-Readable Diagnostics",
        "",
        f"Every `PA_E***` and `PA_W***` compiler diagnostic (cause, fix strategy, anti-patterns, and verified bad/fix code examples) is published as JSON at {BASE}/diagnostics.json and as anchored HTML at {BASE}/diagnostics.html.",
        "",
    ])
    outputs[SITE / "llms-full.txt"] = "\n".join(full_parts)
    return outputs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="fail if generated architecture files are out of date")
    args = ap.parse_args()
    outputs = build_all()
    if args.check:
        stale = [
            str(p.relative_to(ROOT))
            for p, content in outputs.items()
            if not p.exists() or p.read_text(encoding="utf-8") != content
        ]
        if stale:
            print("stale generated architecture files:", ", ".join(stale), "- run: python scripts/build_architecture_pages.py")
            return 1
        print("architecture pages and markdown corpus are up to date")
        return 0
    for p, content in outputs.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        print("wrote", p.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
