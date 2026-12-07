# Pa Core Cheatsheet (Static Prefix)

## Workflow (No Mental Linting)
Draft natural `.pa`: thin `@export`, split helpers (cap 90L/cx18; never count manually). Run `pac check --fix --ai-diagnostic --compact <file>` (autofix: import math, a[-k], mut; 1 ticket; add `--native` or `PA_NATIVE=1` for the self-hosted backend). Scaffold/test with `pac init` / `pac test <file>`. Repair via SEARCH/REPLACE patches only. Always run `pac sig libpa.<mod>` for stdlib APIs (never guess names); open `skills/rules/<RULE>.md` only if cited.

## Bans, Built-ins & Stdlib
- NEVER import math (PA_E001). Built-ins: sin cos tan asin acos atan atan2 sinh cosh tanh sqrt exp log log1p hypot fma floor ceil pow abs min max isfinite isnan isinf; SIMD vector reductions: `dot(a, b)`, `l2_sq(a, b)`.
- Bundled `libpa.*` (zero-Python): bytes string vec map arena compress json csv io path process env cli math stats rand hash time http net.
- Forbidden: lambda, closures, nested def, try/except, yield, async, *args/**kwargs, dict, set, tuple, third-party imports (use `<tool>.paw`).

## Types, Memory & @export
- Scalars: int/i64, uint/u64, float/f64, bool; casts: u8 u32 u64 i32 f32.
- Containers: homogeneous lists (`[0]*n`, `[0.0]*0`+`append`); `@struct` (annotated fields; keyword ctor `Vec3(x=1, y=2, z=3)`; view `@struct` may hold `span[T]`; RAII `@struct` may own `Vec`/handle fields, non-copyable, move-out `return` or `mut(ctx)`).
- Views/Borrows: `span(arr, start, len)` (no slices, `+`, `.extend()`, a[-1]); mixed FixedList/Vec/Span callsites auto-lower to `Span`. Read-only default; mutated args need `mut(x)`.
- Annotations: omit on locals/internal params; add `-> T`; annotate `@export` (u8->span[u8], f32->span[f32], f64->span[float], i64->span[int]; scalar `@struct` return -> Python `tuple`). Build: `pac build --shared --mode prod kernel.pa -o kernel.so`.
- Traps: `%`/`//` use C remainder on negatives (`r = a % m; if r < 0: r += m`); ternary is scalar-only (if/else for `@struct`).
