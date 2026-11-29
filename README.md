<p align="center">
  <img src="https://raw.githubusercontent.com/palang-dev/pa/main/site/Pa.png" alt="Pa logo" width="72" />
</p>

<h1 align="center">Pa</h1>

<p align="center">
  AI-native LLVM compiler for ultra-fast, zero-copy Python acceleration (<code>--shared</code> self-contained <code>.so</code>/<code>.pyd</code> modules, up to <strong>530&times;</strong> faster) and effortless standalone execution (<code>pac run</code>, <strong>1.7 MB</strong> peak RSS).<br/>
  <a href="https://palang.dev">Website</a> ·
  <a href="https://palang.dev/quickstart">Quickstart</a> ·
  <a href="https://palang.dev/architecture">Architecture</a> ·
  <a href="https://github.com/palang-dev/pa/blob/main/CHANGELOG.md">Changelog</a>
</p>

---

## Installation & Quickstart

Requires Linux x86-64, macOS, or Windows x64, CPython 3.10–3.14 (headers + shared Python library), and a C compiler (`gcc`, `clang`, or MSVC `cl`).

```bash
pip install pa-compiler        # installs `pac`
pac doctor                     # verify LLVM, C compiler, and Python headers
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

3. **Custom batch loops (`loop-template/`) & `@export` modules** — for stateful, multi-array, or early-exit loops, compile `@export` `.pa` functions with `--shared` (add `--bounds-check` for untrusted production inputs):

```bash
pac build --shared --mode prod kernel.pa -o pa_kernel.so   # or pa_kernel.pyd on Windows
```

For `.paw` Python bridges, `--relocatable` bundles, `pac doctor`, and the full AI workflow, see <https://palang.dev/quickstart>.

### 3. Memory & Data Safety Guarantees

- **Hardened Python boundaries (`@export`)**: CPython wrappers enforce `PyBUF_WRITABLE` on mutated `span[T]` params, strict `dtype`/`itemsize`/endianness validation, overlapping-buffer alias rejection, `OverflowError` on narrow ints (`u8`/`i32`/`u32`), and TLS RAII cleanup on `longjmp` fault unwinds.
- **Zero-UB core primitives**: `span()` and overlap-safe `copy()` are bounds-checked in both `dev` and `prod`; heap `Vec`/`String` allocations guard `count * elem_size` overflow and OOM `NULL`; bit shifts guard out-of-range counts; raw `alloc`/`free` pointers are disabled by default (`PA_E006`, opt-in via `--allow-unsafe`); mutating a `Vec` while a `span` borrows it is rejected statically (`PA_E041`).
- **Sensitive-data & `.paw` hygiene**: built-in `zeroize(mut(buf))` (non-elidable wipe) and `ct_eq(a, b)` (constant-time byte compare); `--mode prod` redacts raw payload values in `pa_boundary_fault.json` by default (`PA_FAULT_SNAPSHOT=1` to opt in); `.paw` static security audit blocks `eval`/`exec`/`os.system`/`pickle`/`subprocess(..., shell=True)`/unsafe `yaml.load` (`PA_E091`).

---

## Repository Layout

```text
pa/
├── pa_lang/
│   ├── types.py, validator.py, infer.py   # Front-end: subset checks, bidirectional inference, escape analysis
│   ├── paw.py, diagnostics.py             # .paw header parser/linter & AI JSON repair tickets
│   ├── codegen.py, build.py               # LLVM IR emission (llvmlite), -O2 object build, gcc link, @export
│   ├── runtime_core.c, runtime_bridge.c   # RAII fault/print core & embedded CPython zero-copy .paw bridge
│   ├── cli.py, doctor.py, skills_cmd.py   # `pac` CLI: run, check, build, doctor, bundle, skill
│   ├── lsp_server.py                      # Auto-reloading LSP server (inlay hints, hover memory audit cards)
│   ├── pa/                                # Python fast lane (`from pa_lang import pa`: map/filter/reduce + cache)
│   └── skills/                            # Bundled SKILL.md assets shipped inside the wheel
├── skills/                                # Source AI skills (pa-coder, pa-py, py-to-pa, cpp-to-pa)
├── vscode-pa/                             # VS Code extension (TextMate grammar, LSP client, grammar tests)
├── examples/                              # pipeline_demo, hashlib_pa (Python port), raytracer (C++ port)
├── site/                                  # palang.dev static site (index, quickstart, architecture)
└── tests/                                 # Pytest suites (front-end, codegen, hardening, LSP, doctor, skill)
```

---

## Building from Source & Testing

```bash
git clone https://github.com/palang-dev/pa.git && cd pa
uv venv --python 3.12 .venv        # or any CPython 3.10–3.14 with Python.h + shared libpython
source .venv/bin/activate
pip install -e ".[dev]"

pac doctor                         # verify gcc, llvmlite, Python.h, shared libpython
pac check examples tests           # run Pa front-end checks
pytest -q                          # run full compiler, runtime, LSP, doctor, and CLI test suite
(cd vscode-pa && npm test)         # run VS Code TextMate grammar tests
```

---

## Status & Roadmap

**Current (`v0.1.1` alpha):**
- **Supported:** Linux x86-64, macOS (arm64 / x86-64), Windows x64, CPython 3.10–3.14, `gcc` / `clang` / MSVC `cl`, LLVM via `llvmlite`.
- **Included:** zero-annotation `.pa` compiler (`int`/`uint`/`float`/`bool`, explicit widths `int32`/`uint8`/`uint32`/`uint64`/`float32` + short aliases `i32`/`u8`/`u32`/`u64`/`f32`, `**`, zero-copy `str_view` slicing, `@struct`, stack/RAII `Vec`, flat CSR `Vec[Vec[T]]`, `String`, `libm`, `zeroize(mut(buf))`, `ct_eq(a, b)`, multi-file `.pa` module imports via local dirs / `-I` / `PA_PATH` / pip packages), Python fast lane (`from pa_lang import pa`: `map`/`filter`/`reduce`), `.paw` zero-copy CPython bridge with two-way customs & static security audit (`PA_E091`), hardened `--shared` / `--abi3` C-ABI libraries, `--bounds-check` / `--allow-unsafe`, `pac doctor` / `pac bundle` (ELF / Mach-O / PE), `pac skill`, `pac lsp`, and VS Code extension.

**Planned:**
- Growing the [`libpa`](https://github.com/palang-dev/libpa) ecosystem (`levenshtein-pa`, `utm-pa`, `kdtree-pa`, `bm25-pa`) for pre-compiled Python acceleration wheels and pure `.pa` libraries.
- *(Low priority)* Nested `Vec` fields inside `@struct` with recursive RAII destructors (Pa recommends flat SoA arrays or CSR `Vec[Vec[T]]`).

**Non-goals (won't do):**
- Static `libpython` linking for single-file self-contained binaries — standard Python distributions do not ship portable `libpython.a` (especially on Windows/macOS), and third-party Python C extensions (`.pyd`/`.so` such as NumPy) require dynamic `libpython`. Use `pac build --bundle --with-stdlib` for self-contained directory distribution.

---

## License

MIT — see [LICENSE](https://github.com/palang-dev/pa/blob/main/LICENSE). Release process: [RELEASING.md](https://github.com/palang-dev/pa/blob/main/RELEASING.md).
