---
slug: architecture-language
title: Language Core
short_title: Language Core
description: Pa Programming Language (palang) core: design principles, the two-zone .pa/.paw model, the clean Python subset, and the static type system.
order: 1
---

## 01 · Design principles {#principles}

> **TL;DR:** Pa keeps Python's readable surface syntax while removing everything that requires a garbage collector, boxed `PyObject*` arrays, or dynamic runtime dispatch.

:::cards cols=2
- **1. Python syntax, zero type noise** — Every `.pa` file parses with standard `ast.parse`. Function bodies carry no type clutter; types come from bidirectional inference.
- **2. Contiguous memory, RAII** — Lists compile to flat arrays (`[N x T]`, `{T*, len, cap}`), never `PyObject*` arrays. Heap memory frees deterministically at scope exit with zero GC.
- **3. Host-first architecture** — Pa owns `main()`, control flow, and compute. Python libraries live behind a locked boundary as a sandboxed toolbox.
- **4. First-class boundary customs** — Every crossing is typed, checked in both directions, and replayable from a JSON fault snapshot — no silent corruption.
- **5. AI-native diagnostics** — `pac check --ai-diagnostic` emits self-contained JSON repair tickets with causal chains and deterministic patches.
- **6. Safe by default, lean on demand** — `--mode dev` bounds-checks and deep-lints; `--mode prod` strips runtime checks for C++/LLVM-class throughput.
:::

## 02 · Source files & the two-zone architecture {#zones}

> **TL;DR:** Keep hot compute in `.pa` (compiled to LLVM), isolate third-party Python libraries in `.paw` (typed stateless adapters), and never cross the boundary inside a loop (`PA_E002`).

```pa title="main.pa (Native zone · compiled to LLVM)"
import data_fetcher                    # sibling data_fetcher.paw

def moving_average(xs) -> Vec[float]:  # zero body annotations
    out = []
    for i in range(len(xs) - 4):
        out.append((xs[i] + xs[i + 1] + xs[i + 2] + xs[i + 3]) / 4.0)
    return out

def main() -> int:
    series = data_fetcher.fetch_series(64, 7)      # cross once (in)
    smooth = moving_average(series)                # pure native compute
    p90 = data_fetcher.percentile(smooth, 90.0)    # cross once (out)
    print(p90)
    return 0
```

### File zones & responsibilities {#zones-table}

| Suffix | Zone | Rules & Role |
| :--- | :--- | :--- |
| `*.pa` | Native zone (LLVM) | 100% compiled to native machine code. May import only `pa`, `pa_lang`, and project-local `.paw` modules (`PA_E001` otherwise). |
| `*.paw` | Crossing zone (CPython) | Standard Python (NumPy, Pandas, PIL, requests, …). Every public function requires a locked static `In -> Out` signature acting like a C header. |
| `*.py` | Thin shell (optional) | For frameworks owning the event loop (FastAPI, Flask, Streamlit). Calls `@export` functions in a compiled `.so`/`.pyd`; holds no business logic. |

### Host-First batching & framework apps {#zones-batching}

- **Host-First & Batching rule:** `.paw` modules are stateless adapters — dynamic objects (`DataFrame`, `PIL.Image`, HTTP responses) are created and consumed inside `.paw`; only scalars, strings, and flat numeric buffers cross. Calling a `.paw` function inside any loop is a compile error (`PA_E002`): pack inputs on the Pa side and cross once.
- **Framework-driven apps:** Compile `@export` entry points with `pac build lib.pa --shared -o lib.so`. Calls are guarded by `setjmp` so faults return an error code via `pa_error_code()` without crashing the host process.

## 03 · The clean Python subset {#subset}

> **TL;DR:** If a Python feature needs heap boxing, dynamic dispatch, or implicit allocation, Pa rejects it at compile time with a deterministic repair code instead of silently slowing down.

### Allowed vs rejected constructs {#subset-rules}

| Aspect | Allowed | Rejected (Diagnostic) |
| :--- | :--- | :--- |
| Annotations | `@struct` fields; `@export` & `.paw` signatures; `-> T` return type on any function | Body or non-export param annotations (`PA_E005`); `Any`/`Union`/`Optional`; return mismatch (`PA_E085`) |
| Data | Scalars, `str`, homogeneous lists, `@struct` | Heterogeneous lists (`PA_E030`), `dict` / `set` / `tuple` (`PA_E031`) |
| Control flow | `if/elif/else`, `for … in range/list`, `while`, `break`, `continue`, guard returns | `try/except`, `with`, `yield`, `await`, `global`, `nonlocal`, `del` (`PA_E003`) |
| Functions | Top-level functions, keyword calls, `libm` math builtins (`sin`, `cos`, `sqrt`, `atan2`, `exp`, `log`, `floor`, `ceil`) | Closures, `lambda`, nested functions, `*args/**kwargs`, `eval/exec`, reflection (`PA_E003`) |
| Views & slicing | `s[i]`, `span(arr, start, len)` | `arr[1:5]`, list `a + b`, `.extend()` (`PA_E071`) |

### Static readability & safety guardrails {#subset-limits}

Readability rules use a **two-tier soft warning / hard cap** policy (flat `elif` chains stay at the same nesting depth; pass `--strict` to promote soft warnings to errors):

:::metrics
- `PA_W060` / `PA_E060` | > 50 warn / > 90 err logical lines
- `PA_W061` / `PA_E061` | > 10 warn / > 18 err complexity
- `PA_W062` / `PA_E062` | > 3 warn / > 5 err nesting
- `PA_W051` / `PA_E051` | > 3 warn / > 5 err pos args
:::

Static safety passes also enforce **definite assignment** (`PA_E088`), **one type per variable** (`PA_E086`), **no mutation while iterating** (`PA_E087`), and compile-time checks on constant indexes (`PA_E073`).

## 04 · Type system {#types}

> **TL;DR:** Every Pa type lowers to a flat C/LLVM value layout with zero object headers. Function bodies stay annotation-free while bidirectional inference resolves concrete types across call sites.

```pa title="types_example.pa"
@struct
class Particle:
    x: float
    y: float
    mass: float32

def total_mass(pts) -> float:          # inferred: span / Vec[Particle]
    acc = 0.0
    for p in pts:
        acc += float(p.mass)
    return acc
```

### Type layout reference {#types-table}

| Pa Type | Python Alias / Cast | Size | Notes |
| :--- | :--- | :--- | :--- |
| `int` / `int64` | `int(x)` (alias: `i64`) | 8 B | Default 64-bit signed integer for literals and `range`. Wraps on 64-bit overflow. |
| `uint` / `uint64` | `uint(x)` (alias: `u64`) | 8 B | Default 64-bit unsigned integer with logical right shift (`lshr`), unsigned `//`, `%`, and unsigned comparisons. |
| `float` / `float64` | `float(x)` (alias: `f64`) | 8 B | Default 64-bit floating-point type. `/` is always float division. |
| `int32`, `float32` | `int32(x)`, `float32(x)` (`i32`, `f32`) | 4 B | Explicit narrow signed/float types for struct packing, big arrays, or C / `.paw` ABI. |
| `uint8`, `uint32` | `uint8(x)`, `uint32(x)` (`u8`, `u32`) | 1 / 4 B | Explicit narrow unsigned integers (matches NumPy `uint8`/`uint32`; short `u8`/`u32` aliases also supported). |
| `bool` | `bool` / `bool(x)` | 1 B | Boolean scalar. |
| `str_view` / `String` | `str` | 16 / 24 B | Read-only `{u8*, len}` view vs RAII-owned `{u8*, len, cap}` string from `+` / `+=`. |
| `list[T, N]` | `[x] * N` | `N * sizeof(T)` | Flat stack array (<= 64 KB). Nested 2-D arrays flatten and support `m[i, j]`. |
| `StackVec` / `Vec[T]` | `[]`, `[x] * n`, `[0] * 0` | 24 B header | `{T*, len, cap}` — stack-backed if bounded & non-escaping (<= 64 KB), else RAII heap. |
| `@struct` | `class S: …` | C layout | Natural alignment, AoS inside `Vec[S]`, supports nested structs & fixed-list fields. |
| `span[T]` / `ptr[T]` | `span(a, s, n)` / `alloc` | 16 / 8 B | Zero-copy borrowed view vs manual FFI pointer (`alloc`/`free`). |

### Bidirectional fixed-point inference {#types-inference}

Type inference runs per function and iterates to a fixed point across call sites. Empty lists infer their element type from the first `.append()` or a single-level `mut()` callee; use `[0] * 0`, `[0.0] * 0`, or `[Node(...)] * 0` for typed empty heap vecs. Module-level scalar and string constants fold at compile time.
