---
name: pa-coder
description: Write new Pa (.pa) projects from scratch with Host-First architecture, zero-annotation bodies, contiguous-memory data layout and .paw crossing modules for the Python ecosystem. Use when creating or extending Pa code.
---

# pa-coder

> **Static Core Prefix**: Always pair with `../core_cheatsheet.md` (shared cacheable drafting rules & **No Mental Linting**).
> **Scope — Host-First (`.pa`-led) only**: Use `pa-coder` for `.pa`-led programs (`main.pa` + `.paw` isolation wall) or pure `.pa` libraries. For in-place hot-loop acceleration inside an existing `.py` script, use `pa-py`.

## 3-Phase AI Workflow (Zero-Overthinking)
0. **Step 0 — Mandatory `.pai`-First Navigation (Zero Full-File Scanning)**:
   - Before reading, editing, or calling existing `.pa` modules or `libpa.*` APIs, **MUST** inspect the directory's `INDEX.pai` (if present) or run `pac sig --pai <dir|file|libpa.<mod>>` (pass `--include-private` when editing `_`-prefixed internal helpers) to obtain module `deps:`, `@struct` fields, function signatures, and exact `Lstart-Lend` line ranges.
   - Never read full `.pa` files blindly when a `.pai` summary is available — read only the targeted `Lstart-Lend` line slice.
   - After adding, removing, or changing public structs, signatures, or imports in a directory with an `INDEX.pai`, refresh it with `pac sig --pai -o <dir>/INDEX.pai <dir>`.
1. **Phase 1 — Draft Directly**: Write natural Python-subset `.pa` code (`main.pa` + domain `.pa` modules, `-> T` on defs, `@export` for Python entry points, `<tool>.paw` for third-party Python libs). Do **not** mentally count lines/complexity/nesting while drafting.
2. **Phase 2 — Zero-Token Auto-Fix & Compact Check**: Run `pac check --fix --ai-diagnostic --compact <dir>`. Deterministic issues (`import math`, non-aliasing missing `mut(...)`) are rewritten locally at zero token cost.
3. **Phase 3 — On-Demand Micro-Rule Surgery**: Only if a diagnostic remains, open the `rule_doc` cited in the JSON ticket (`../rules/<CODE>.md`) and apply `suggested_patches` in one mechanical pass.

## Architecture Essentials
- **Host-First & `.paw` boundary**: Hot loops live in `.pa`. Python libs (`numpy`, `requests`, `PIL`, `cryptography`) live in stateless `<tool>.paw` with typed `In -> Out` headers (never resolve output paths via `os.path.dirname(__file__)` inside embedded `.paw`; pass paths from `.pa`). Never call `.paw` inside loops (`PA_E002` -> `../rules/PA_E002_paw_batching.md`).
- **Zero-Python native stdlib (`libpa.*`)**: For standalone native apps without Python, import bundled modules directly (`libpa.bytes`, `string`, `vec`, `map`, `arena`, `compress`, `json`, `csv`, `io`, `path`, `process`, `env`, `cli`, `math`, `stats`, `rand`, `hash`, `time`, `http`, `net`, `ui_*`) and inspect signatures via `INDEX.pai` / `UI_INDEX.pai` or `pac sig --pai libpa.<mod>`. Pass keyword arguments (`kw=val`) when calling functions with >3 parameters (especially `libpa.ui_*` components; >3 warns `PA_W051`, >5 errors `PA_E051`).
- **Slice vs `span` safety**: `span(s, start, length)` takes a **length** (not an end offset) and traps on out-of-bounds (`start + length > len(s)`), unlike clamping slice indexing `s[start:end]`. Always pass `end - start` as the third argument to `span(...)`.
- **Contiguous layouts**: Prefer `[0.0] * N` (stack if <= 64 KB), `[0.0] * n` (RAII `Vec`), `[0] * 0` + `.append()`, 1-level ragged `Vec[Vec[T]]` (CSR), and `@struct` records.
- **Data-parallel loops (`@parallel`)**: Stack `@parallel` with `@export` only for compute-heavy, independent per-index loops writing disjoint `out[i]` (`PA_E042` -> `../rules/PA_E042_parallel_race.md`).
- **Security**: Never roll custom crypto; wipe sensitive buffers with `zeroize(mut(buf))` and compare secrets with `ct_eq(a, b)`. Keep `.paw` free of `eval`/`exec`/`pickle`/`shell=True` (`PA_E091`).
- **Run & Deploy**: Use `pac run main.pa` (`--mode dev` first, then `--mode prod`) for standalone programs, or `pac build --shared --mode prod kernel.pa -o kernel.so` (add `--bounds-check` for untrusted inputs) for direct-import Python extensions.
- **On-demand micro-rules**: `PA_E001_host_isolation.md`, `PA_E002_paw_batching.md`, `PA_E030_struct_surgery.md`, `PA_E040_E041_span_lifetime.md`, `PA_E042_parallel_race.md`, `PA_E050_E089_borrow_mut.md`, `PA_E060_complexity_split.md`, `PA_E071_E073_memory_layout.md`.
