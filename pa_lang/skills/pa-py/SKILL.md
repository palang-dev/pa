---
name: pa-py
description: Python-First in-place acceleration for existing .py scripts without rewriting the project. Follows a 4-tier ladder: prebuilt libpa wheels -> from pa_lang import pa fast lane (pa.map/filter/reduce with non-capturing lambda) -> loop-template/ custom .so/.pyd -> full module migration with py-to-pa.
---

# pa-py

> **Static Core Prefix**: Always pair with `../core_cheatsheet.md` (shared cacheable drafting rules & **No Mental Linting**).
> **Scope — Python-First (`.py` host)**: Use `pa-py` when the user wants to keep their existing Python codebase and accelerate slow `for` loops or numeric kernels in place. For 0-to-1 `.pa`-led projects, use `pa-coder`. For diagnostics during Tier 3 compilation, run `pac check --fix --ai-diagnostic --compact` and load `../rules/<CODE>.md` only on demand.

## 4-Tier Acceleration Ladder (lightest to heaviest)

Choose the lightest tier that cleanly covers the hot loop:

### Tier 1 (Prefer First): Prebuilt `libpa` Wheels (`<name>-pa`)
- If an existing `libpa` package covers the algorithm (e.g., `levenshtein-pa`, `utm-pa`, `kdtree-pa`, `bm25-pa`), install and import it directly — zero compiler setup needed:
  ```python
  import levenshtein_pa
  dists = levenshtein_pa.levenshtein_batch(query, candidates)
  ```

### Tier 2 (Default Fast Lane): `from pa_lang import pa` (`pa.map` / `pa.filter` / `pa.reduce`)
- For **stateless, single-expression element-wise** transforms, predicates, or reductions over contiguous buffers (`np.ndarray`, `array.array`, `bytes`, `memoryview`):
  ```python
  from pa_lang import pa
  out = pa.map(lambda x: (x - 128.0) * 0.5, buf)          # compiles & caches .so/.pyd on first call
  hits = pa.filter(lambda x: x > 0.0, buf)
  total = pa.reduce(lambda acc, x: acc + x * x, buf, 0.0)
  ```
- **Guardrails**:
  - `lambda` **must be non-capturing** (only parameters, finite int/float/bool constants, module-level scalar constants, scalar casts, `abs`/`min`/`max`, and `math.*`). Closures, comprehensions, subscripts, or external objects raise `PaLambdaError`.
  - Input must be C-contiguous (`np.ascontiguousarray(arr)` if sliced, or `array.array` instead of a Python `list`), or `PaBoundaryError` is raised.
  - Use `mode="dev"` during testing to trap `NaN`/`Inf` at the boundary; default `mode="prod"` runs unboxed at full LLVM `-O2` speed and caches under a private `0700` directory `~/.cache/pa/` (override with `PA_CACHE_DIR` — group/world-writable or symlinked cache paths are rejected).
  - Note: pure `.pa` source files still forbid `lambda` (`PA_E003`); `pa` translates the single expression into a standard `.pa` loop behind the scenes.

### Tier 3 (Complex Batch Loops): `loop-template/` Custom `.so` / `.pyd`
- Escalate to `loop-template/` whenever the loop involves **any** of:
  - multi-variable state machines, prefix/window/cross-element indexing, or multiple correlated arrays;
  - early-exit / pruning (`break` / `continue` across candidates) or `@struct` records;
  - `PaLambdaError` (closure capture, multi-statement logic, or > 6 branches).
- Clone/copy the package's `loop-template/custom_batch.pa`, edit **only** the `# === BEGIN USER LOOP BODY ===` section (zero-copy `span[...]` In/Out buffers are already wired), and compile a direct-import native module:
  ```bash
  pac build --shared --mode prod -I ../pa custom_batch.pa -o custom_batch.so   # add --bounds-check for untrusted inputs
  ```
- When referencing existing `.pa` helpers or `libpa.*` APIs, **MUST** inspect `INDEX.pai` or run `pac sig --pai <dir|libpa.<mod>>` first and read only the cited `Lstart-Lend` range.
- **Multi-core & Boundary Guardrails**:
  - For independent per-index batch kernels with **heavy computation or large iteration counts**, prefer stacking the **`@parallel` function decorator** with `@export` (better readability; native pthread/Win32 pool, compile-time data-race check `PA_E042`, override threads via `PA_NUM_THREADS`). Use your judgment — keep small or lightweight loops sequential so thread-pool dispatch overhead does not outweigh the compute.
  - `@export` CPython wrappers enforce writable buffer checks (`PyBUF_WRITABLE` on mutated `span` params), strict `dtype`/`itemsize` format validation, overlapping-buffer alias rejection, and narrow-integer `OverflowError` checks.
  - Never hand-write custom crypto in `.pa`; wipe sensitive mutable buffers with `zeroize(mut(buf))` and compare secrets with `ct_eq(a, b)`.
- **Never** emit a standalone `.exe` / executable for Python acceleration — always use `--shared`.

### Tier 4 (Whole-Module Port): Switch to `py-to-pa`
- If you are refactoring an entire Python module, pipeline, or service to `.pa` (not just isolated hot loops), switch to the **`py-to-pa`** skill.
