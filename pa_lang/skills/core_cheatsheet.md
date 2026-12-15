# Pa Core Cheatsheet (Static Prefix)

## Workflow
Draft flat `.pa` directly: thin `@export`, helpers (<90L/cx18). Run `pac check --fix --ai-diagnostic --compact <f>` (autofixes `import math`, PA_E005/085/072, `a[-k]`, `mut`). Patch via SEARCH/REPLACE. MUST inspect APIs/codebases via `INDEX.pai` or `pac sig --pai <dir|mod>` first (read only cited `Lstart-Lend` ranges; add `--include-private` for internal `_` helpers); open `skills/rules/<RULE>.md` only if cited.

## Built-ins & Bans
- No `import math`. Built-ins: trig/hyp, sqrt, exp, log, log1p, hypot, fma, floor, ceil, pow, abs, min, max, isfinite/isnan/isinf, SIMD dot/l2_sq.
- `libpa.*`: bytes string vec map arena compress json csv table nn io path process env cli math stats rand hash time http net.
- Bans: lambda, closures, nested def, try/except, yield, async, *args/**kwargs, dict, set, tuple, 3rd-party imports (use `.paw`).

## Types, Memory & Syntax
- Scalars: int/i64, uint/u64, float/f64, bool; casts u8/u32/u64/i32/f32.
- Strings/Bytes: f-strings (`f"{x:.2f}"`), methods (strip/lstrip/rstrip/startswith/endswith/find/rfind/replace, `sub in s`). String/Bytes auto-borrow read-only as str_view/bytes_view; StrBuf/ProcCmd/Bytes methods omit `mut()`.
- Containers: homogeneous `[0]*n`, `x: Vec[T] = []`+append, `enumerate(xs)`. `@struct`: typed fields, static `def m(self,...)`, kw ctor; views hold `span[T]`; RAII owns Vec/handles (move via return/`mut`).
- Borrows: `span(a,start,len)` takes **len** (not end) & traps OOB (unlike clamping `s[a:b]`); no +/.extend/a[-1]; read-only default, mutated args need `mut(x)`; pass `kw=val` for >3 args (`PA_W051`/`PA_E051`, e.g. `libpa.ui_*`).
- Annotations: omit on locals (except `x: Vec[T] = []`) and internal params; add `-> T`; annotate `@export` (`span[u8|f32|float|int]`, scalar `@struct`->tuple). Build: `pac build --shared --mode prod kernel.pa -o kernel.so`. C `%`/`//` on negatives; scalar-only ternary.
