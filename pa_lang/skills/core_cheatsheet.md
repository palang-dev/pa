# Pa Core Cheatsheet (Static Prefix)

## Workflow (No Mental Linting)
Draft natural `.pa`: keep `@export` thin, split steps into helpers (cap 90L/cx18; do NOT count manually). Run `pac check --fix --ai-diagnostic --compact <file>` (autofix: import math, a[-k], mut; 1 ticket). On repairs, emit ONLY SEARCH/REPLACE patches. Use `pac sig <mod>` for APIs; open `skills/rules/<RULE>.md` only if cited.

## Bans & Built-ins
- NEVER import math (PA_E001). Built-ins: sin, cos, tan, sqrt, atan, atan2, exp, log, floor, ceil, pow, abs, min, max.
- Forbidden in `.pa`: lambda, closures, nested def, try/except, yield, async, *args/**kwargs, dict, set, tuple, third-party imports (use `<tool>.paw`).

## Types, Memory & @export
- Scalars: int/i64, uint/u64, float/f64, bool; casts: u8, u32, u64, i32, f32.
- Containers: homogeneous lists (`[0]*n`, `[0.0]*0`+`append`); records: `@struct` (annotated fields; keyword ctor `Vec3(x=1, y=2, z=3)`).
- Views/Borrows: `span(arr, start, len)` (no slices, `+`, `.extend()`, a[-1]). Read-only default; mutated args need `mut(x)`.
- Annotations: omit on locals/internal params; add `-> T`; annotate `@export` (bytes/u8->span[u8], f64->span[float], i64->span[int]). Build: `pac build --shared --mode prod kernel.pa -o kernel.so`.
- Traps: `%`/`//` use C remainder on negatives (`r = a % m; if r < 0: r += m`); ternary is scalar-only (if/else for `@struct`).
