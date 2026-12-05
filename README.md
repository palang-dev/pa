<p align="center">
  <img src="https://raw.githubusercontent.com/palang-dev/pa/main/site/pa-icon-128.png" alt="Pa Language logo" width="72" height="72" />
</p>

<h1 align="center">Pa — The AI-Native Systems Language</h1>

<p align="center">
  <strong>Python syntax. Native C++ speed. Zero-copy Python interop.</strong><br/>
  An AI-native LLVM compiler (<strong>~25 MB</strong> self-contained wheel, <strong>sub-second</strong> AOT compile) for ultra-fast, memory-safe Python acceleration (<code>--shared</code> zero-dependency <code>~50 KB</code> <code>.so</code>/<code>.pyd</code> extensions, up to <strong>530&times;</strong> faster) and standalone native binaries (<code>pac run</code>, <strong>1.7 MB</strong> peak RSS).
</p>

<p align="center">
  <a href="https://pypi.org/project/pa-compiler/"><img src="https://img.shields.io/pypi/v/pa-compiler?style=flat-square&color=C4B5FD&labelColor=111113" alt="PyPI version" /></a>
  <a href="https://pypi.org/project/pa-compiler/"><img src="https://img.shields.io/pypi/pyversions/pa-compiler?style=flat-square&color=52525B&labelColor=111113" alt="Python 3.10-3.14" /></a>
  <a href="https://github.com/palang-dev/pa/blob/main/LICENSE"><img src="https://img.shields.io/github/license/palang-dev/pa?style=flat-square&color=52525B&labelColor=111113" alt="MIT License" /></a>
  <a href="https://palang.dev/"><img src="https://img.shields.io/badge/docs-palang.dev-C4B5FD?style=flat-square&labelColor=111113" alt="Documentation" /></a>
</p>

<p align="center">
  <a href="https://palang.dev/">Website</a> ·
  <a href="https://palang.dev/quickstart.html">Quickstart</a> ·
  <a href="https://palang.dev/libpa.html">libpa</a> ·
  <a href="https://palang.dev/architecture.html">Architecture</a> ·
  <a href="https://palang.dev/diagnostics.html">Diagnostics</a> ·
  <a href="https://github.com/palang-dev/pa/blob/main/CHANGELOG.md">Changelog</a>
</p>

---

## Benchmarks (Speed & Peak RSS)

Measured in pure-native `--mode prod` (LLVM `-O2`, 3&times; median, Linux x86-64, `/usr/bin/time -v`, differential-verified against reference implementations):

| Workload | Pa Time | Baseline Time | Speedup | Pa Peak RSS | Baseline RSS | Memory Advantage |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **10k Fuzzy Filter (`--shared` batch)** | **4.78 ms** | 2,532.7 ms (Python) | **530.0&times;** | — | — | Zero-copy `span` |
| **CRC-32 + SHA-256 Hashing** | **35.5 ms** | 9,378.8 ms (CPython 3.12) | **264.4&times;** | **2.67 MB** | 20.33 MB | **7.6&times; smaller** |
| **UTM Geo-Conversion (100k pts)** | **28.9 ms** | 6,085.2 ms (CPython 3.12) | **210.2&times;** | **6.36 MB** | 58.76 MB | **9.2&times; smaller** |
| **Levenshtein / OSA DP (50k pairs)** | **57.8 ms** | 4,704.0 ms (CPython 3.12) | **81.3&times;** | **4.48 MB** | 21.27 MB | **4.7&times; smaller** |
| **5M-Float Sliding Window** | **51.5 ms** | 1,637.4 ms (Python list) | **31.8&times;** | **78.11 MB** | 397.66 MB | **5.1&times; smaller** |
| **Raytracer (400&times;225 &times; 24 SPP)** | **645.7 ms** | 528.0 ms (`g++ -O2`) | **0.82&times; C++** | **2.38 MB** | 4.23 MB (C++) | **1.8&times; smaller** |

Standalone pure-Pa binaries link **zero `libpython`** and start at **1.7 MB Peak RSS** (10.4&times; smaller than CPython's 17.7 MB).

### Zero-Copy Boundary & Call Overhead

> **Zero-Copy Across the Boundary. Zero Boxing Inside the Loop.**
> Zero-copy `PyBUF_READ` pointer binding (`0 B` inbound copy) vs. per-element unboxing & dynamic dispatch overhead.

Reproducible via [`python benchmarks/zero_copy_bench.py --mode prod --runs 3`](benchmarks/README.md) (Linux x86-64, Python 3.12, NumPy 2.5, 3&times; median, isolated `VmHWM` Peak RSS, differential-verified &Delta; &lt; 1e-9):

| Boundary Workload / Runtime | Total Time | vs Pa | Per-Call / Mechanism | Peak RSS | Boundary Copy |
| --- | ---: | ---: | ---: | ---: | ---: |
| **10M-Float Scan — Pa (`--shared`, `span[float]`)** | **19.52 ms** | **1.0&times;** | `PyBUF_READ` ptr + len | **95.07 MB** | **0 B** |
| 10M-Float Scan — List Unbox + Copy (`list[float]` &rarr; `Vec<f64>`) | 108.60 ms | 5.6&times; slower | `PyFloat_AsDouble` unbox | 481.14 MB | 76.29 MB |
| 10M-Float Scan — Seq Unbox + Copy (buffer &rarr; `malloc`) | 273.78 ms | 14.0&times; slower | `PyIter_Next` + copy | 171.35 MB | 76.29 MB |
| 10M-Float Scan — Pure Python 3.12 (`memoryview`) | 866.98 ms | 44.4&times; slower | bytecode loop | 95.04 MB | 0 B |
| **100k &times; 128-Float Stateful Calls — Pa (`--shared`)** | **88.87 ms** | **1.0&times;** | **888.7 ns/call** | — | **0 B** |
| 100k &times; 128-Float Stateful Calls — Pure Python 3.12 (`list`) | 1,584.23 ms | 17.8&times; slower | 15,842.3 ns/call | — | 0 B |
| 100k &times; 128-Float Stateful Calls — NumPy 2.5 (vectorized) | 3,487.19 ms | 39.2&times; slower | 34,871.9 ns/call | — | ~7 temp arrays/call |

### Toolchain & Deployment Footprint

| Dimension | **Pa (`pac`)** | Heavy Compiled Toolchains | Runtime JIT Frameworks |
| :--- | :--- | :--- | :--- |
| **Install Footprint** | **~25 MB wheel** (self-contained trimmed LLVM + CLI + LSP via `pip`) | 500 MB – 2+ GB (separate toolchain manager, SDK & package cache) | 200 MB – 1+ GB (full JIT compiler & LLVM runtime libraries) |
| **Single-Module Compile / Cold Start** | **Sub-second AOT** (milliseconds to <1 s incremental `.so`; 0 runtime warmup) | Several s – 30+ s (dependency graph, macros & LTO link passes) | Seconds of JIT cold start on every cold worker / container |
| **Production Artifact** | **Tens of KB (~50 KB `.so`)** — self-contained C-ABI, zero compiler in prod | Hundreds of KB – MBs (binding glue & runtime unless stripped) | Full JIT compiler & runtime required in production image |
| **Standalone Runtime RAM** | **~1.7 MB Peak RSS** (pure-native RAII, 0 `libpython`, 0 GC) | ~2 – 5 MB Peak RSS | 80 – 250+ MB Peak RSS (interpreter + JIT heap & code cache) |

### Three-Stage Memory Flow Across the Boundary

| Compute Stage | Dynamic Containers / Conventional FFI (`Vec<T>`) | Vectorized & External Array Bridges | **Pa (`.pa` + `.paw` / `@export`)** |
| :--- | :--- | :--- | :--- |
| **1. Inbound** | **Full deep copy & unboxing:** unboxes each `PyObject*` element-by-element and `malloc`s a fresh buffer | **Conditional zero-copy:** non-contiguous slices or string/object lists fall back to copying, with per-call dynamic guard & dispatch overhead | **Zero-copy physical view (`span[T]`):** contiguous buffers bind raw pointer + length via `PyBUF_READ` / `memoryview` (`0 B` copy); jagged data flattens statically to CSR (`Vec[Vec[T]]`) |
| **2. Compute** | **Pointer chasing & object bloat:** every element carries a `PyObject*` header and reference count | **Intermediate array round-trip tax:** branch-heavy `if`/`else` filters or state machines materialize multiple temporary arrays | **In-place register & stack compute:** loop state lives in registers, bounded containers stay on the stack (`[N x T]` / `StackVec`), zero `malloc`, zero GC |
| **3. Outbound** | **Full re-boxing:** allocates new `PyObject*` wrappers per element into a Python list | **Framework wrapper construction:** builds tensor / ndarray metadata wrappers on every return | **Single `memcpy` into an independent RAII buffer:** cleanly isolates Python GC with zero dangling-pointer risk |

- **10M-element contiguous buffers straight into native loops:** `span[float]` binds the underlying buffer pointer with zero inbound copy (`0 B`), feeding data in-place directly into LLVM `-O2` register loops.
- **Branch-heavy and stateful hot loops:** Complex `if`/`else` filters and state machines execute in a single flat stack/register loop with zero intermediate array allocations or dispatch tax.
- **Zero-lifetime borrow contracts:** Parameters borrow read-only by default (`const T&`); in-place mutation only requires explicit `mut(xs)` at the call site (`PA_E050`) — no `'a` lifetimes, GIL tokens, or `unsafe` casts.

## Where Pa Fits in the Python Stack

Different tools optimize for different layers of the Python native stack. Pa is built for **AI-authored native kernels that humans can white-box audit in seconds**, compiled ahead-of-time into lightweight, zero-dependency `.so`/`.pyd` extensions or standalone binaries.

| Tool | Primary Design Focus | Best-Fit Workload |
| --- | --- | --- |
| **Cython** | Direct CPython C-API access and gradual `cdef` typing | Wrapping existing C/C++ libraries or manipulating CPython internals directly |
| **Numba** | Runtime LLVM JIT compilation tightly integrated with NumPy | Array-centric numerical and scientific computing where JIT warmup is acceptable |
| **Rust (PyO3)** | Full systems language with explicit ownership, lifetimes, and Cargo | Large-scale native infrastructure maintained by teams with systems-programming expertise |
| **Pa** | 100% standard Python syntax (`ast.parse`), zero body annotations, deterministic RAII, AOT LLVM `-O2`, and structured JSON diagnostics | AI-native workflows, branch-heavy hot loops, string/byte kernels, and lightweight zero-dependency extensions or CLI binaries |

### Quick Decision Guide — Choose Pa when:

- **Your hot loop resists pure vectorization** — it contains complex `if`/`else` branching, state machines, recursion, or byte/string processing.
- **You want AI-generated speed with human auditability** — coding agents generate and self-heal kernels via `pac check --ai-diagnostic`, while reviewers read plain Python syntax with enforced size/complexity limits.
- **You need minimal footprint and instant cold start** — zero JIT warmup, zero external runtime dependencies, tens-of-KB `.so`/`.pyd` extensions, or ~1.7 MB Peak RSS standalone binaries.

---

## Installation & Quickstart

Requires Linux x86-64, macOS (arm64 / x86-64), or Windows x64, and CPython 3.10–3.14. A single **~25 MB** platform wheel download installs the complete self-contained trimmed LLVM compiler (`clang` + `lld` multicall binary), `pac` CLI, and LSP server—no separate toolchain managers (`rustup`/`cargo`), heavy compiler SDKs, or multi-GB JIT runtimes required (source installs automatically fall back to system `clang` or optional `llvmlite`).

```bash
pip install pa-compiler        # ~25 MB wheel: self-contained trimmed LLVM compiler + CLI + LSP
pac doctor                     # verify bundled/system LLVM, linker, and Python headers
pac skill --install claude     # optional: install AI skills (also: cursor, codex, copilot, antigravity)
```

### 1. Instant Native Execution (`pac run`, zero leftover `.exe` / `.dll`)

Create `hello.pa`:

```python
def sum_squares(n) -> int:
    total = 0
    for i in range(n):
        total += i * i
    return total

def main() -> int:
    print(sum_squares(100000))
    return 0
```

Run directly in one step:

```bash
pac run hello.pa               # dev mode (bounds checks, auto-cleanup)
pac run --mode prod hello.pa   # prod mode (LLVM -O2)
```

### 2. Zero-Copy Python Acceleration (`from pa_lang import pa`, `libpa`, & `pac build --shared`)

Follow the 4-tier **`pa-py`** acceleration ladder from lightest to heaviest:

1. **Prebuilt [`libpa`](https://github.com/palang-dev/libpa) wheels** (`pip install levenshtein-pa`) — zero compiler setup, up to 530&times; faster with `loop-template/`.
2. **In-place Fast Lane (`from pa_lang import pa`)** — for stateless single-expression hot loops over contiguous buffers (`np.ndarray`, `array.array`, `bytes`, `memoryview`), auto-compiling non-capturing `lambda` expressions into private `0700`-cached `.so`/`.pyd` kernels:

```python
from pa_lang import pa

out = pa.map(lambda x: (x - 128.0) * 0.5, buf)           # auto-compiles & caches .so/.pyd
hits = pa.filter(lambda x: x > 0.0, buf)
total = pa.reduce(lambda acc, x: acc + x * x, buf, 0.0)
```

3. **Custom batch loops (`loop-template/`) & `@export` modules** — for stateful, multi-array, or early-exit loops, compile `@export` `.pa` functions with `--shared` (add `--bounds-check` for untrusted production inputs). **Compile in milliseconds on dev, ship a ~50 KB zero-dependency `.so` to prod** — direct `import` in production with zero compiler or JIT runtime needed:

```bash
pac build --shared --mode prod kernel.pa -o pa_kernel.so   # sub-second AOT -> ~50 KB self-contained .so/.pyd
```

For `.paw` Python bridges, `--relocatable` bundles, `pac doctor`, and the full AI workflow, see <https://palang.dev/quickstart.html>.

### 3. Memory, Data & Concurrency Safety Guarantees

- **Hardened Python boundaries (`@export`)**: CPython wrappers enforce `PyBUF_WRITABLE` on mutated `span[T]` params, strict `dtype`/`itemsize`/endianness validation, overlapping-buffer alias rejection, `OverflowError` on narrow ints (`u8`/`i32`/`u32`), and TLS RAII cleanup on `longjmp` fault unwinds.
- **Zero-UB core primitives**: `span()` and overlap-safe `copy()` are bounds-checked in both `dev` and `prod`; heap `Vec`/`String` allocations guard `count * elem_size` overflow and OOM `NULL`; bit shifts guard out-of-range counts; raw `alloc`/`free` pointers are disabled by default (`PA_E006`, opt-in via `--allow-unsafe`); mutating a `Vec` while a `span` borrows it is rejected statically (`PA_E041`).
- **Race-free multi-core `@parallel` loops (`PA_E042`)**: decorate compute-heavy or large-iteration functions with `@parallel` (stackable with `@export`; inline `for i in parallel(start, stop):` also supported) to dispatch independent iterations across a lightweight native `pthread`/Win32 thread pool (`PA_NUM_THREADS=N`). Cross-iteration shared mutable state is rejected at compile time (`PA_E042`), per-iteration heap locals are RAII-freed per thread, and worker faults unwind cleanly back to the caller thread.
- **Sensitive-data & `.paw` hygiene**: built-in `zeroize(mut(buf))` (non-elidable wipe) and `ct_eq(a, b)` (constant-time byte compare); `--mode prod` redacts raw payload values in `pa_boundary_fault.json` by default (`PA_FAULT_SNAPSHOT=1` to opt in); `.paw` static security audit blocks `eval`/`exec`/`os.system`/`pickle`/`subprocess(..., shell=True)`/unsafe `yaml.load` (`PA_E091`).

<p align="center">
  <img src="https://raw.githubusercontent.com/palang-dev/pa/main/site/lsp-hover.png" alt="VS Code showing a tiny Pa program with a hover memory-audit card for a 16-element float array: LLVM layout, 128 B size, 8 B element stride, stack storage, and cyclomatic complexity" width="760" />
</p>

---

## Repository Layout

```text
pa/
├── pa_lang/
│   ├── types.py, validator.py, infer.py   # Front-end: subset checks, @parallel PA_E042, inference, escape analysis
│   ├── paw.py, diagnostics.py             # .paw header parser/linter & AI JSON repair tickets
│   ├── codegen.py, build.py, toolchain.py # Pure-Python LLVM IR (_ir/), bundled host LLVM / llvmlite, @export
│   ├── runtime_core.c, runtime_bridge.c   # RAII fault/print core, pthread/Win32 pool & embedded CPython .paw bridge
│   ├── cli.py, doctor.py, skills_cmd.py   # `pac` CLI: run, check, build, doctor, bundle, skill
│   ├── lsp_server.py                      # Auto-reloading LSP server (inlay hints, hover memory audit cards)
│   ├── pa/                                # Python fast lane (`from pa_lang import pa`: map/filter/reduce + cache)
│   └── skills/                            # Bundled SKILL.md assets shipped inside the wheel
├── scripts/                               # Trimmed LLVM toolchain builder, wheel size guard, diagnostics page generator
├── skills/                                # Source AI skills (pa-coder, pa-py, py-to-pa, cpp-to-pa)
├── vscode-pa/                             # VS Code extension (TextMate grammar, LSP client, grammar tests)
├── examples/                              # pipeline_demo, hashlib_pa (Python port), raytracer (C++ port)
├── site/                                  # palang.dev static site (index, quickstart, libpa, split architecture-*.html, generated diagnostics.html/json)
└── tests/                                 # Pytest suites (front-end, codegen, parallel, hardening, LSP, doctor, skill)
```

---

## Building from Source & Testing

```bash
git clone https://github.com/palang-dev/pa.git && cd pa
uv venv --python 3.12 .venv        # or any CPython 3.10–3.14 with Python.h + shared libpython
source .venv/bin/activate
pip install -e ".[dev]"

pac doctor                         # verify bundled/system LLVM, C linker, Python.h, shared libpython
pac check examples tests           # run Pa front-end checks
pytest -q                          # run full compiler, runtime, parallel, LSP, doctor, and CLI test suite
(cd vscode-pa && npm test)         # run VS Code TextMate grammar tests
```

---

## Status & Roadmap

**Current (`v0.1.2` alpha + `main`):**
- **Supported:** Linux x86-64, macOS (arm64 / x86-64), Windows x64, CPython 3.10–3.14, bundled host-only trimmed LLVM toolchain (`clang` + `lld`) in platform wheels with automatic fallback to `llvmlite` / system `clang` / `gcc` / MSVC `cl`.
- **Included:** zero-annotation `.pa` compiler (`int`/`uint`/`float`/`bool`, explicit widths `int32`/`uint8`/`uint32`/`uint64`/`float32` + short aliases `i32`/`u8`/`u32`/`u64`/`f32`, `**`, zero-copy `str_view` slicing, `@struct`, stack/RAII `Vec`, flat CSR `Vec[Vec[T]]`, `String`, `libm`, `@parallel` / `parallel()` data-parallel loops with compile-time race check `PA_E042` & native pthread/Win32 thread pool, `zeroize(mut(buf))`, `ct_eq(a, b)`, multi-file `.pa` module imports via local dirs / `-I` / `PA_PATH` / pip packages), Python fast lane (`from pa_lang import pa`: `map`/`filter`/`reduce`), `.paw` zero-copy CPython bridge with two-way customs & static security audit (`PA_E091`), hardened `--shared` / `--abi3` C-ABI libraries, `--bounds-check` / `--allow-unsafe`, `pac doctor` / `pac bundle` (ELF / Mach-O / PE), `pac skill`, `pac lsp`, and VS Code extension.

**Planned:**
- Growing the [`libpa`](https://github.com/palang-dev/libpa) ecosystem (`levenshtein-pa`, `utm-pa`, `kdtree-pa`, `bm25-pa`) for pre-compiled Python acceleration wheels and pure `.pa` libraries.
- *(Low priority)* Nested `Vec` fields inside `@struct` with recursive RAII destructors (Pa recommends flat SoA arrays or CSR `Vec[Vec[T]]`).

**Non-goals (won't do):**
- Static `libpython` linking for single-file self-contained binaries — standard Python distributions do not ship portable `libpython.a` (especially on Windows/macOS), and third-party Python C extensions (`.pyd`/`.so` such as NumPy) require dynamic `libpython`. Use `pac build --bundle --with-stdlib` for self-contained directory distribution.

---

## License

MIT — see [LICENSE](https://github.com/palang-dev/pa/blob/main/LICENSE). Release process: [RELEASING.md](https://github.com/palang-dev/pa/blob/main/RELEASING.md).
