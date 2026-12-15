---
name: py-to-pa
description: Refactor an existing Python repository to Pa for speed, using a three-colour feasibility gate (green/yellow/red) and .paw crossing modules. Use when asked to port or accelerate Python code with Pa.
---

# py-to-pa

> **Static Core Prefix**: Always pair with `../core_cheatsheet.md` (shared cacheable drafting rules & **No Mental Linting**).
> **Scope — Whole-Module Porting**: Use `py-to-pa` when converting an entire Python module or repository to Pa (`--shared` `.so`/`.pyd` or standalone `.pa` + `.paw`). For isolated hot loops in place, use `pa-py` first.

## Output Rule
- **`--shared` (`.so`/`.pyd`) is the default target** for Python acceleration (`pac build --shared --mode prod <mod>.pa -o <mod>.so`, direct `import <mod>` with zero `ctypes`).

## Step 1 — Feasibility Gate
- **GREEN**: Pure computation, no third-party imports -> port directly to `.pa`.
- **YELLOW**: Uses third-party libs/web frameworks -> move library calls into typed `.paw` batch functions or keep a thin `.py` shell calling `@export` `.pa` kernels.
- **RED**: Heavy metaprogramming/dynamic coupling -> stop and answer `STATUS: RED - Keep in .py worker layer + <one-sentence blocker>`.

## Step 2 — Port (No Mental Linting)
0. **Mandatory `.pai` lookup**: Before reading sibling `.pa` modules or `libpa.*` APIs, **MUST** inspect `INDEX.pai` or run `pac sig --pai <dir|libpa.<mod>>` and open only the cited `Lstart-Lend` ranges.
1. Replace classes/dicts/tuples with `@struct` or homogeneous lists; omit local and internal param annotations; add `-> T` on defs and full annotations on `@export` / `.paw`.
2. Remove `import math` (math functions are built-in globals), `try/except`, `lambda`, generators, closures, `*args`.
3. Watch negative `%` / `//` semantics: Pa uses C truncation/remainder toward zero (`r = a % m; if r < 0: r += m`); include negative cases in differential tests.
4. Run `pac check --fix --ai-diagnostic --compact .` immediately. Let `--fix` auto-repair deterministic issues; if any error remains, load only the cited `../rules/<CODE>.md` micro-rule and apply `suggested_patches`.

## Step 3 — Prove It
Compile with `pac build --shared --mode prod <mod>.pa -o <mod>.so` (add `--bounds-check` for untrusted inputs), import directly in Python, and run differential verification + timing comparison against the original Python implementation.
