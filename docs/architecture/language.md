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
| `*.pa` | Native zone (LLVM) | 100% compiled to native machine code. May import `pa`, `pa_lang`, bundled `libpa.*` stdlib, project `.pa`, and `.paw` modules (`PA_E001` otherwise). |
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
| Data | Scalars, `str`, `bytes` (`b"..."`), homogeneous lists, `@struct`, balanced parallel assignment (`a, b = b, a`, `xs[i], xs[j] = xs[j], xs[i]`), RAII `libpa` handles (`Map`, `Arena`, `JsonDoc`, `CsvDoc`, `FsDir`, `HttpResponse`, `TcpStream`) | Heterogeneous lists (`PA_E030`), Python `dict` / `set` / standalone `tuple` literals (`PA_E031`) |
| Control flow | `if/elif/else`, `for … in range/list`, `while`, `break`, `continue`, guard returns | `try/except`, `with`, `yield`, `await`, `global`, `nonlocal`, `del` (`PA_E003`) |
| Module scope | `NAME = <compile-time constant>`: int/float/bool/`str`/`bytes` literals (incl. triple-quoted, `r"..."`), arithmetic/bitwise over constants, `float(...)`, aliases of earlier or imported constants | Lists, calls, f-strings, `str` concatenation/repetition, `None`, `+=` at module scope (`PA_E003`); build such values inside a function instead |
| Functions | Top-level functions, keyword calls, LLVM-intrinsic & `libm` math builtins (`sin`, `cos`, `sqrt`, `fma`, `log2`, `hypot`, `isnan`, `isfinite`, …) | Closures, `lambda`, nested functions, `*args/**kwargs`, `eval/exec`, reflection (`PA_E003`) |
| Views & slicing | `s[i]`, `s[a:b]`, `b[a:b]`, `span(arr, start, len)` | List slices `arr[1:5]`, list `a + b`, `.extend()` (`PA_E071`) |

### Static readability & safety guardrails {#subset-limits}

Readability rules use a **two-tier soft warning / hard cap** policy (flat `elif` chains stay at the same nesting depth; top-level early-return guard clauses count as `+1` total without inflating complexity per `or`/`and`; pass `--strict` to promote soft warnings to errors):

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
| `bytes_view` / `Bytes` | `b"..."` / `Bytes` | 16 / 24 B | Zero-copy byte slice (`b[a:b]`) vs RAII-owned mutable byte buffer (`Vec[u8]` layout). |
| `list[T, N]` | `[x] * N` | `N * sizeof(T)` | Flat stack array (<= 64 KB). Nested 2-D arrays flatten and support `m[i, j]`. |
| `StackVec` / `Vec[T]` | `[]`, `[x] * n`, `[0] * 0` | 24 B header | `{T*, len, cap}` with `.append`/`.pop`/`.clear`/`.reserve` — stack if bounded <= 64 KB, else RAII heap. |
| `@struct` | `class S: …` | C layout | Natural alignment, AoS inside `Vec[S]`; supports nested structs, fixed-list fields, borrowed `span`/`str_view` view fields, and RAII-owned `Vec`/`String`/`Map`/handle fields (non-copyable; supports move-out `return`). |
| `Map[K, V]` / RAII handles | `libpa.*` | 8 B handle | Deterministic-RAII opaque handles (`Map`, `Arena`, `StrBuf`, `JsonDoc`, `JsonWriter`, `CsvDoc`, `CsvWriter`, `FsDir`, `File`, `DirList`, `HttpResponse`, `TcpStream`); non-copyable (`PA_E070`). |
| `span[T]` / `ptr[T]` | `span(a, s, n)` / `alloc` | 16 / 8 B | Zero-copy borrowed view vs manual FFI pointer (`alloc`/`free`). |

### Bundled `libpa` native standard library {#types-stdlib}

Standalone `.pa` programs can import the bundled zero-Python standard library (`from libpa.<mod> import ...`, inspectable via `pac sig libpa.<mod>`) with zero `-I` flags and zero `libpython` linkage:

- **Containers, codecs & byte streams:** `libpa.bytes` (`Bytes`, `ByteReader`, endian I/O, UTF-8/Hex/Base64/Base64URL/URL codecs), `libpa.string` (zero-copy split/trim + RAII `StrBuf`), `libpa.vec`, `libpa.map` (HashDoS-resistant compact `Map[K, V]`), `libpa.arena` (chained-chunk bump allocator), `libpa.compress` (gzip/zlib via runtime `libz` with zip-bomb `max_bytes` guard).
- **Zero-copy parsing, serialization & capability I/O:** `libpa.json` (RFC 8259 tape + `JsonWriter`), `libpa.csv` (RFC 4180 + `CsvWriter`), `libpa.io` (sandboxed whole & streaming `File`, sorted `DirList`, atomic `fs_rename`, scoped `FsDir`), `libpa.path` (`path_join`/`basename`/`dirname`/`ext`/`glob_match`), `libpa.process` (cross-platform RAII `ProcCmd`/`ProcResult` subprocess execution, timeout/output caps, `proc_which`, `PA_ALLOW_EXEC` sandbox), `libpa.env`, `libpa.cli`.
- **Math, stats, RNG, crypto & timers:** `libpa.math`, `libpa.stats`, `libpa.rand` (`Xoshiro256**` + OS CSPRNG), `libpa.hash` (SHA-256, HMAC-SHA256, BLAKE3, FNV-1a), `libpa.time` (monotonic/UTC ns + pure-UTC ISO-8601 / RFC 3339 & `DateTime`).
- **Simulation & graphics (zero-libc, allocation-free, `--backend fast` x86-64 + AArch64):** `libpa.trig` (`fsin`/`fcos`/`fsincos`/`fatan2`/`facos`/`fexp`/`flog`/`fpow`/`fhypot`, no libm, <= 1-3 ulp against libm), `libpa.math3d` (`Vec4`, column-major `Mat3`/`Mat4` laid out for OpenGL/WebGPU, `Quat` with `slerp` and Euler/matrix conversion, `mat3_inverse_checked`/`mat4_inverse_checked`, `perspective`/`ortho`/`look_at`/`mat4_trs`), `libpa.ode` (RK4, Dormand-Prince RK45 and symplectic Euler / velocity Verlet as stage helpers on flat `Vec[float]`, so the caller's dynamics stays inlined in the same native loop), `libpa.rigidbody` (variable-mass CG/inertia, ISA 1976 seven-layer atmosphere, drag/lift and TVC wrenches, SAT OBB, GL and WebGPU-depth frustum culling), `libpa.noise` (Perlin/Simplex/fBm, turbulent wind, heightmaps), `libpa.mesh` (parametric VBO/IBO terrain, lathe bodies, spheres, boxes, gimballed nozzles and fins, f32/u32 packers for zero-copy `.paw` upload) and `libpa.particle` (uniform-grid spatial hash and SPH kernels with serial and `parallel(n)` density/force passes; about 2.1-2.3x on an i7-5500U with 2 physical cores / 4 threads, see `benchmarks/sph_scaling/`).
- **Networking:** `libpa.http` (sync GET/POST over `dlopen` `libcurl` + HTTP/1.1 socket fallback with TLS verification, `url_encode`/`url_decode` & `PA_ALLOW_NET` sandbox), `libpa.net` (`TcpStream`).

### Bidirectional fixed-point inference {#types-inference}

Type inference runs per function and iterates to a fixed point across call sites. Empty lists infer their element type from the first `.append()` or a single-level `mut()` callee; use `[0] * 0`, `[0.0] * 0`, or `[Node(...)] * 0` for typed empty heap vecs. Module-level scalar and string constants fold at compile time.
