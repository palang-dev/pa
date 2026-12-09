# Pa Core Cheatsheet (Static Prefix)

## Workflow (No Mental Linting)
Draft natural `.pa`: thin `@export`, split helpers (<90L/cx18). Run `pac check --fix --ai-diagnostic --compact <file>` (autofixes `import math`, `PA_E005`, `a[-k]`, `mut`, `PA_E085`, `PA_E072`; `--native` uses `pac_mini`). Patch via SEARCH/REPLACE. Query APIs via `pac sig libpa.<mod>`; open `skills/rules/<RULE>.md` only if cited.

## Built-ins, Stdlib & Bans
- No `import math`. Built-ins: trig/hyperbolic, sqrt, exp, log, log1p, hypot, fma, floor, ceil, pow, abs, min, max, isfinite/isnan/isinf, SIMD `dot`/`l2_sq`.
- `libpa.*`: bytes string vec map arena compress json csv table nn io path process env cli math stats rand hash time http net.
- Forbidden: lambda, closures, nested def, try/except, yield, async, *args/**kwargs, dict, set, tuple, third-party imports (use `.paw`).

## Types, Strings & Memory
- Scalars: int/i64, uint/u64, float/f64, bool; casts u8/u32/u64/i32/f32.
- Strings & Methods: f-strings `f"x={v}"`/`f"{p:.2f}"` & `sb.push(f"...")`; `.strip()`/`.lstrip()`/`.rstrip()`/`.startswith()`/`.endswith()`/`.find()`/`.rfind()`/`.replace()`, `sub in s`; `String` auto-borrows as `str_view`; `StrBuf`/`ProcCmd`/`Bytes` methods (`sb.push`/`view`/`to_str`, `cmd.arg`/`run`, `b.write`) omit `mut()`.
- Containers: homogeneous lists `[0]*n`, `x: Vec[T] = []`+`.append()`, `for i, x in enumerate(xs[, start]):`; `@struct` (annotated fields + static `def m(self,...)` methods, kw ctor; view holds `span[T]`; RAII owns `Vec`/handles, move-out `return`/`mut(x)`).
- Views/Borrows: `span(arr,start,len)` (no list slice/`+`/`.extend()`/`a[-1]`); read-only default, mutated args need `mut(x)`.
- Annotations: omit on locals (except `x: Vec[T] = []`) and internal params; add `-> T`; annotate `@export` (`span[u8|f32|float|int]`, scalar `@struct`->tuple). Build: `pac build --shared --mode prod kernel.pa -o kernel.so`.
- Traps: C `%`/`//` on negatives; ternary is scalar-only.
