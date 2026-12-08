<p align="center">
  <a href="https://github.com/palang-dev/pa/blob/main/README.md"><strong>English</strong></a> |
  <a href="https://github.com/palang-dev/pa/blob/main/README.zh-CN.md">简体中文</a> |
  <a href="https://github.com/palang-dev/pa/blob/main/README.ja.md">日本語</a>
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/palang-dev/pa/main/site/pa-icon-128.png" alt="Pa Programming Language (palang) logo" width="72" height="72" />
</p>

<h1 align="center">Pa — The AI-Native Systems Language</h1>

<p align="center">
  <strong>Python syntax. Native LLVM speed. Zero-copy Python interop.</strong><br/>
  <strong>Pa Programming Language (<code>palang</code>)</strong> ships as a self-contained <strong>~25 MB</strong> wheel with sub-second AOT compilation, zero-dependency <code>.so</code>/<code>.pyd</code> Python extensions, and standalone native binaries.
</p>

<p align="center">
  <a href="https://pypi.org/project/pa-compiler/"><img src="https://img.shields.io/pypi/v/pa-compiler?style=flat-square&color=C4B5FD&labelColor=111113" alt="PyPI version" /></a>
  <a href="https://marketplace.visualstudio.com/items?itemName=palang-dev.pa-lang"><img src="https://img.shields.io/visual-studio-marketplace/v/palang-dev.pa-lang?style=flat-square&label=VS%20Code&color=C4B5FD&labelColor=111113" alt="VS Code Marketplace" /></a>
  <a href="https://open-vsx.org/extension/palang-dev/pa-lang"><img src="https://img.shields.io/open-vsx/v/palang-dev/pa-lang?style=flat-square&label=Open%20VSX&color=52525B&labelColor=111113" alt="Open VSX" /></a>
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

## Is Pa for You?

### Good Fit

1. **Writing core or low-level logic with AI agents** — Built-in agent skills, AST auto-fixes (`pac check --fix`), and structured JSON diagnostics cut down multi-turn compiler retry loops.
2. **Fast review of AI-generated native code** — Compatible with standard Python syntax (`ast.parse`) and zero type annotations inside function bodies. Control flow stays immediately readable; hover via VS Code LSP whenever you want to inspect memory layout or RAII lifetimes.
3. **Latency-, cold-start-, and memory-sensitive workloads** — Flat contiguous memory layout, zero-copy Python interop, and AOT LLVM `-O2` compilation—no GC pauses, no JIT warmup, and ~50 KB `.so` extensions.
4. **Memory safety and boundary hygiene by default** — Static type inference, deterministic RAII cleanup, and compile-time race-free `@parallel`, paired with `zeroize`, `ct_eq`, redacted prod fault logs, and `0700`-isolated local cache.
5. **Keeping the toolchain lightweight** — Skip multi-GB native SDKs; a single ~25 MB `pip install` builds standalone binaries and native Python extensions.

### Not a Good Fit

1. **Pure hand-written low-level authoring** — Pa is designed around an *AI-generates, human-reviews* workflow; its strict static guardrails and disabled dynamic features feel restrictive when coding freely by hand.
2. **Typical Web or I/O-bound backend services** — Routing, auth, and database I/O belong in FastAPI, Node.js, or Go; bring in Pa only when a compute-heavy hot loop becomes a bottleneck.

> Want the full numbers? Reproducible speed, Peak RSS, and zero-copy benchmarks live in [benchmarks](https://github.com/palang-dev/pa/tree/main/benchmarks) and on [palang.dev](https://palang.dev/).

### Where Pa Fits in the Python Stack

| Tool | Primary Design Focus | Best-Fit Workload |
| --- | --- | --- |
| **Cython** | Direct CPython C-API access and gradual `cdef` typing | Wrapping existing C/C++ libraries or manipulating CPython internals directly |
| **Numba** | Runtime LLVM JIT compilation tightly integrated with NumPy | Array-centric numerical computing where JIT warmup is acceptable |
| **Rust (PyO3)** | Full systems language with explicit ownership, lifetimes, and Cargo | Large-scale native infrastructure maintained by systems-programming teams |
| **Pa** | 100% standard Python syntax, zero body annotations, deterministic RAII, AOT LLVM `-O2`, and structured JSON diagnostics | AI-native workflows, branch-heavy hot loops, string/byte kernels, and lightweight zero-dependency extensions or CLI binaries |

---

## Quick Start

Requires Linux x86-64, macOS (arm64 / x86-64), or Windows x64 with CPython 3.10–3.14. One **~25 MB** wheel installs the self-contained trimmed LLVM toolchain (`clang` + `lld`), `pac` CLI, and LSP server.

### 1. Install & Verify

```bash
pip install pa-compiler          # out-of-the-box: installs pa-compiler-core + pa-toolchain (bundled LLVM 19)
# or, for zero native binaries (~350 KB pure Python using system clang/gcc or [llvmlite]):
# pip install pa-compiler-core
pac doctor
```

### 2. Write `hello.pa`

Every `.pa` file is plain Python syntax—only declare return types (`-> T`), with zero annotations inside function bodies:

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

### 3. Run Natively

```bash
pac run hello.pa               # dev mode: self-hosted pac_mini zero-libc fast path (~5 ms compile), auto-cleanup
pac run --mode auto hello.pa   # auto mode: tiered fast / LLVM -O2 routing
pac run --mode prod hello.pa   # prod mode: AOT LLVM -O2
```

### 4. Next Steps (Optional)

- **Accelerate Python in-place** (`from pa_lang import pa` over NumPy / `array` / `memoryview`):
  ```python
  from pa_lang import pa

  total = pa.reduce(lambda acc, x: acc + x * x, buf, 0.0)
  ```
- **Build a zero-dependency `.so`/`.pyd` extension**:
  ```bash
  pac build --shared --mode prod kernel.pa -o pa_kernel.so
  ```
- **Build standalone zero-Python tools with the bundled [`libpa.*` native stdlib](https://palang.dev/libpa.html#stdlib)** (21 modules: `bytes`, `string`, `vec`, `map`, `arena`, `compress`, `table`, `json`, `csv`, `io`, `path`, `process`, `env`, `cli`, `math`, `stats`, `rand`, `hash`, `time`, `http`, `net` — inspect via `pac sig libpa.json`).
- **Zero-Python self-hosted compiler backend (`bootstrap/pac_mini.pa`, 3-generation bit-for-bit fixed-point, `< 100 MB` Peak RSS)** — enabled by default on POSIX for pure-Pa `check`/`run`/`build`/`test`/`sig`/`init` (with bundled `pa-toolchain` LLVM integration, zero-libc `--backend fast` / `--target` cross-compilation, automatic fallback for `.paw` bridges, or opt out via `--python-backend` / `PA_NATIVE=0`; build a standalone zero-Python POSIX prefix via `scripts/build_standalone_pac.py`):
  ```bash
  pac init my_app && pac test my_app/main.pa
  pac check hello.pa && pac build --mode auto hello.pa -o hello
  pac build --target aarch64-linux hello.pa -o hello_arm64
  ```
- **Enable AI coding skills & structured self-healing**:
  ```bash
  pac skill --install claude     # also: cursor, codex, copilot, antigravity
  pac check --fix hello.pa && pac check --ai-diagnostic --compact hello.pa
  ```
- **Install the editor extension** ([VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=palang-dev.pa-lang) · [Open VSX](https://open-vsx.org/extension/palang-dev/pa-lang) for Cursor / Antigravity / VSCodium):
  ```bash
  code --install-extension palang-dev.pa-lang
  ```

For `.paw` Python bridges, prebuilt [`libpa`](https://github.com/palang-dev/libpa) wheels, `@parallel` multi-core loops, and `--bundle` distribution, see the full [Quickstart Guide](https://palang.dev/quickstart.html).

<p align="center">
  <img src="https://raw.githubusercontent.com/palang-dev/pa/main/site/lsp-hover.png" alt="VS Code showing a tiny Pa program with a hover memory-audit card for a 16-element float array: LLVM layout, 128 B size, 8 B element stride, stack storage, and cyclomatic complexity" width="760" />
</p>

---

## Repository Layout

```text
pa/
├── pa_lang/
│   ├── types.py, validator.py, infer.py   # Front-end: subset checks, @parallel PA_E042, inference, escape analysis
│   ├── paw.py, diagnostics.py, autofix.py # .paw linter, AI JSON repair tickets & AST --fix passes
│   ├── codegen.py, build.py, toolchain.py # Pure-Python LLVM IR (_ir/), bundled host LLVM / llvmlite, @export
│   ├── runtime_core.c, runtime_bridge.c   # RAII fault/print core, pthread/Win32 pool & embedded CPython .paw bridge
│   ├── runtime_interop.h                  # Bidirectional zero-copy Buffer Protocol, __array_interface__ v3 & DLPack (PaBuffer/PaCSR)
│   ├── runtime_stdlib.c, stdlib/libpa/    # Bundled zero-Python native stdlib (20 .pa modules + runtime/std_*.c)
│   ├── cli.py, native_backend.py          # `pac` CLI (build/run/check/test/sig/init/doctor/bundle/skill) & `--native` bridge
│   ├── doctor.py, skills_cmd.py           # Environment diagnostics, bundling, and AI skill installer
│   ├── lsp_server.py                      # Auto-reloading LSP server (inlay hints, hover memory audit cards)
│   ├── pa/                                # Python fast lane (`from pa_lang import pa`: map/filter/reduce + 0700 cache)
│   └── skills/                            # Bundled SKILL.md assets shipped inside the wheel
├── bootstrap/                             # Pure-Pa self-hosting compiler (`pac_mini.pa`, 3-gen bit-for-bit fixed-point)
├── scripts/                               # Trimmed LLVM toolchain builder, wheel size guard, site/diagnostics builders
├── skills/                                # Source AI skills (pa-coder, pa-py, py-to-pa, cpp-to-pa, core_cheatsheet, rules/)
├── vscode-pa/                             # VS Code extension (TextMate grammar, LSP client, grammar tests)
├── examples/                              # pipeline_demo, hashlib_pa (Python port), raytracer (C++ port)
├── benchmarks/                            # Reproducible speed, zero-copy boundary, Peak RSS, and token benchmarks
├── site/                                  # palang.dev static site (index, quickstart, libpa, split architecture-*.html, diagnostics)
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

**Current (`v0.2.0` alpha + `main`):**
- **Supported:** Linux x86-64 / ARM64, macOS (arm64 / x86-64), Windows x64, CPython 3.10–3.14; platform wheels ship `pa-toolchain` (trimmed host-only LLVM 19 `clang` + `lld` + prebuilt self-hosted `pac_mini` on POSIX) with automatic fallback to `llvmlite` / system `clang` / `gcc` / MSVC `cl`.
- **Included:** zero-annotation `.pa` compiler (`int`/`uint`/`float`/`bool`, explicit widths `int32`/`uint8`/`uint32`/`uint64`/`float32` + short aliases `i32`/`u8`/`u32`/`u64`/`f32`, `**`, zero-copy `str_view` slicing, `@struct`, stack/RAII `Vec`, flat CSR `Vec[Vec[T]]`, `String`, `libm`, `@parallel` / `parallel()` data-parallel loops with compile-time race check `PA_E042` & native pthread/Win32 thread pool, `zeroize(mut(buf))`, `ct_eq(a, b)`, multi-file `.pa` module imports via local dirs / `-I` / `PA_PATH` / pip packages), Python fast lane (`from pa_lang import pa`: `map`/`filter`/`reduce`), `.paw` zero-copy CPython bridge with two-way customs & static security audit (`PA_E091`), bidirectional zero-copy `--shared` / `--abi3` NumPy/AI interop (Python Buffer Protocol, `__array_interface__` v3, DLPack v0.8/v1.0, `PaBuffer` / `PaCSR`, in-place contiguous `ndarray` takeover), `--bounds-check` / `--allow-unsafe`, `pac check --fix` / `--ai-diagnostic --compact`, `pac sig`, `pac doctor` / `pac bundle` (ELF / Mach-O / PE), `pac skill`, `pac lsp`, and VS Code extension.

**Planned:**
- Growing the [`libpa`](https://github.com/palang-dev/libpa) ecosystem (`levenshtein-pa`, `utm-pa`, `kdtree-pa`, `bm25-pa`) for pre-compiled Python acceleration wheels and pure `.pa` libraries.
- *(Low priority)* Nested `Vec` fields inside `@struct` with recursive RAII destructors (Pa recommends flat SoA arrays or CSR `Vec[Vec[T]]`).

**Non-goals (won't do):**
- Static `libpython` linking for single-file self-contained binaries — standard Python distributions do not ship portable `libpython.a` (especially on Windows/macOS), and third-party Python C extensions (`.pyd`/`.so` such as NumPy) require dynamic `libpython`. Use `pac build --bundle --with-stdlib` for self-contained directory distribution.

---

## License

MIT — see [LICENSE](https://github.com/palang-dev/pa/blob/main/LICENSE). Release process: [RELEASING.md](https://github.com/palang-dev/pa/blob/main/RELEASING.md).
