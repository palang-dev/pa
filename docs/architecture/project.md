---
slug: architecture-project
title: Skills, Repo & Roadmap
short_title: Skills & Roadmap
description: Pa Programming Language (palang) AI skills, repository layout and verification, design choices, roadmap, and non-goals.
order: 5
---

## 11 · AI skills {#skills}

> **TL;DR:** Pa ships four bundled `SKILL.md` playbooks (`pac skill --install <agent>`) tailored to greenfield Pa apps, Python hot-loop acceleration, full Python migrations, and C++ modernization.

### Bundled agent skills {#skills-catalog}

:::cards cols=2
- **pa-coder** — New projects: Host-First skeleton, zero-annotation bodies with `-> T`, RAII structs/vecs, selective `@parallel` for heavy loops (`PA_E042`), `zeroize`/`ct_eq`, `.paw` isolation, and JSON self-heal.
- **pa-py** — Python-First 4-tier ladder: prebuilt [libpa](libpa.html) wheels -> `from pa_lang import pa` (`map`/`filter`/`reduce`) -> `loop-template/` -> `py-to-pa`.
- **py-to-pa** — Port full Python modules using a three-colour feasibility gate (green compute / yellow invert control / red keep in Python) + differential verification.
- **cpp-to-pa** — Modernise C++: map `std::vector`, `std::span`, structs, and `Node*` pools into Pa vecs, spans, and index arenas; verify byte-for-byte vs `g++ -O3`.
:::

## 12 · Repository layout & verification {#layout}

> **TL;DR:** The compiler, pure-Python LLVM IR emitter, C runtimes, bundled `libpa` native stdlib, bundled skills, LSP server, VS Code extension, and 330+ differential & hardening tests live in a single monorepo.

### Project directory tree {#layout-tree}

```text title="pa/"
pa/
├── pyproject.toml            package metadata (entry point: pac = pa_lang.cli:main)
├── pa_lang/                  compiler, pure-Python _ir/, toolchain.py, C runtimes, bundled stdlib/libpa/ (17 modules), pa/ fast lane, LSP, bundled skills
├── docs/architecture/        single-source Markdown specification (generates site/architecture*.html, site/spec/*.md, site/llms-full.txt)
├── scripts/                  host-only trimmed LLVM toolchain builder, wheel size guard (< 100 MB), site doc & i18n generators
├── skills/                   pa-coder · pa-py · py-to-pa · cpp-to-pa
├── vscode-pa/                VS Code extension (TextMate grammar, client, tests)
├── site/                     palang.dev (index, quickstart, libpa, architecture, diagnostics, llms.txt, zh/, ja/)
├── examples/
│   ├── pipeline_demo/        Host-First minimal .pa + .paw demo
│   ├── hashlib_pa/           Python port: CRC-32 + SHA-256 (367x vs pure Python)
│   └── raytracer/            C++ port: Ray Tracing in One Weekend (1.24x g++ -O3, 0 diff)
├── tests/                    330+ pytest tests (infer, validator, codegen, libpa stdlib, @parallel, security hardening, fastlane, LSP, doctor, skill, site docs)
└── .github/workflows/        CI (Python 3.10–3.14 + npm test) and PyPI release
```

## 13 · Design choices & roadmap {#roadmap}

> **TL;DR:** Pa deliberately trades Python's dynamic containers (`dict`/`set`/`tuple`, closures, `try/except`) for flat cache-friendly layouts, deterministic RAII, and clean `.paw` boundaries.

### Intentional design choices {#roadmap-choices}

- **Native LLVM targets** for Linux x86-64, macOS (`arm64` / `x86-64`), and Windows x64 with zero GC pauses.
- **Explicit boundary ownership:** `.paw` returns text as RAII-managed `Vec[uint8]` (UTF-8 byte buffer) rather than raw `str`, and structured data crosses as flat SoA arrays instead of opaque structs.
- **Flat, cache-friendly layouts:** Helpers are monomorphic over container layouts (unify mixed stack/heap callers via `span[T]`), ragged 2-D lists lower to flat CSR `Vec[Vec[T]]`, and `@struct` stays flat POD.
- **Predictable compute:** No `dict`/`set`/`tuple`, closures, generators, or `try/except` in `.pa` — keep dynamic Python logic in `.paw`.

### Roadmap & non-goals {#roadmap-next}

- **Bundled `libpa` native stdlib (shipped):** Zero-Python standard library (`libpa.bytes`, `string`, `vec`, `map`, `arena`, `json`, `csv`, `io`, `env`, `cli`, `math`, `stats`, `rand`, `hash`, `time`, `http`, `net`) for standalone native binaries, alongside prebuilt [libpa](libpa.html) ecosystem wheels (`-I` / `PA_PATH` / `pa_lang.libs`).
- **Low priority:** Nested `Vec` fields inside `@struct` with recursive RAII destructors (flat SoA arrays and CSR `Vec[Vec[T]]` are preferred).
- **Non-goal:** Static `libpython` single-file binaries (incompatible with Windows/macOS CPython distributions and third-party `.pyd`/`.so` C extensions; use `pac build --bundle --with-stdlib` instead).
