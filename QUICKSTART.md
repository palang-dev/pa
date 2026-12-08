# Pa Quickstart

Go from zero to native LLVM execution (`pac run`), in-place Python acceleration (`from pa_lang import pa`, `libpa`, and `--shared`), and zero-copy `.paw` bridges in five minutes.

> **Platform:** Linux x86-64, macOS (arm64 / x86-64), or Windows x64; CPython 3.10–3.14. Platform wheels bundle a trimmed host-only LLVM toolchain (`clang` + `lld`) for zero-setup compilation (source installs fall back to system `clang`/`gcc`/`cl` + optional `llvmlite`).
> Full specification: <https://palang.dev/architecture.html>.

---

## 1. Install & Verify

Choose the installation mode that fits your environment:

```bash
# 1. Recommended (out-of-the-box): installs `pa-compiler-core` + `pa-toolchain`
#    (trimmed host-only LLVM 19 + prebuilt self-hosted `pac_mini` on POSIX, ~25 MB wheel)
pip install pa-compiler

# 2. Pure-Python, zero-binary install (~350 KB; uses system clang/gcc or optional `[llvmlite]`):
# pip install pa-compiler-core

# 3. Standalone zero-Python POSIX prefix (`bin/pac_mini` + `share/pa/`, from a source checkout):
# python3 scripts/build_standalone_pac.py --output ~/.local

pac doctor
pac skill --install claude     # also: cursor, codex, copilot, antigravity
```

`pac doctor` checks the bundled trimmed LLVM toolchain (or `llvmlite` / system `clang`/`gcc`/`cl`), the default self-hosted `pac_mini` fast path, `Python.h`, and shared `libpython`. If you use `uv`, `uv python install 3.12` provides a CPython build with headers and a shared library out of the box.

---

## 2. Instant Native Execution (`pac run`)

Create `hello.pa`. Every `.pa` file is 100% valid Python syntax (`ast.parse` compatible). Function bodies carry no type annotations—only declare return types (`-> T`):

```python
# hello.pa
def sum_squares(xs) -> float:
    total = 0.0
    for x in xs:
        total = total + x * x
    return total


def main() -> int:
    data = [1.0, 2.0, 3.0, 4.0]
    print(sum_squares(data))
    return 0
```

Run directly in one step (compiles in a temp dir with zero leftover binary artifacts) or build a distributable binary. On POSIX, pure-`.pa` commands (`check`, `run`, `build`, `test`, `sig`, `init`) route through the self-hosted `pac_mini` native backend by default (with automatic Python fallback for `.paw` bridges, `--allow-unsafe`, `--bounds-check`, or `--relocatable`; opt out anytime via `--python-backend` or `PA_NATIVE=0`):

```bash
pac run hello.pa               # dev mode: zero-libc fast native backend (~5 ms compile), auto-cleanup
pac run --mode auto hello.pa   # auto mode: tiered fast / LLVM -O2 routing
pac run --mode prod hello.pa   # prod mode: LLVM -O2 (~1.7 MB peak RSS)
pac test hello.pa              # discover & run `def test_*()` natively (zero LLVM needed in dev)
# Or emit a standalone binary / cross-compile via zero-libc fast backend:
pac build --mode prod hello.pa -o hello && ./hello
pac build --target aarch64-linux hello.pa -o hello_arm64
```

Output:

```text
30.0
```

Because `hello.pa` imports no `.paw` modules, it compiles to pure native machine code and links **zero** `libpython`.

---

## 2.3 Standalone Native Standard Library (`libpa.*`, Zero Python)

For standalone CLI tools, parsers, and data pipelines with **zero `libpython` dependency**, import the 21 bundled `libpa.*` modules directly (no `-I` flags required; inspect any module's signatures with `pac sig libpa.<mod>`):

- **Containers, streams & columnar engine:** `libpa.bytes` (`Bytes`, `bytes_view`, `b"..."`, `ByteReader`), `libpa.string`, `libpa.vec`, `libpa.map` (`Map[K, V]`), `libpa.arena` (`Arena`), `libpa.compress`, `libpa.table` (zero-copy `.pacol` columnar engine)
- **Zero-copy parsing & capability I/O:** `libpa.json`, `libpa.csv`, `libpa.io` (`PA_SANDBOX` / `io_lock_policy()` / `FsDir` / `fs_mmap_ro`), `libpa.path`, `libpa.process`, `libpa.env`, `libpa.cli`
- **Math, stats, RNG, crypto & timers:** LLVM math intrinsics + `libpa.math`, `libpa.stats`, `libpa.rand` (`Xoshiro256**` + OS CSPRNG), `libpa.hash` (SHA-256 / BLAKE3), `libpa.time` (ns clocks)
- **Networking:** `libpa.http` (sync GET/POST via `libcurl` + HTTP/1.1 socket fallback, TLS verification & `PA_ALLOW_NET`), `libpa.net` (`TcpStream` & TCP server/client primitives)

```python
from libpa.io import io_allow_net, io_allow_write, io_lock_policy, fs_write_text
from libpa.http import http_get, http_ok, http_text
from libpa.json import json_parse, json_root, json_get, json_str
from libpa.hash import blake3_hex

def main() -> int:
    io_allow_net("api.example.com:443")
    io_allow_write("./out")
    io_lock_policy()
    resp = http_get("https://api.example.com/status")
    if http_ok(resp):
        body = http_text(resp)
        doc = json_parse(body)
        name = json_str(doc, json_get(doc, json_root(doc), "service"))
        digest = blake3_hex(body)
        line = name + ":" + digest + "\n"
        fs_write_text("./out/digest.txt", line)
    return 0
```

---

## 2.5 In-Place Python Acceleration (`libpa` & `from pa_lang import pa`)

Accelerate existing Python scripts without rewriting your project by climbing the 4-tier **`pa-py`** ladder:

1. **Tier 1 — Prebuilt [`libpa`](https://github.com/palang-dev/libpa) wheels** (no compiler needed):
   ```bash
   pip install levenshtein-pa
   ```
   ```python
   import levenshtein_pa
   dists = levenshtein_pa.levenshtein_batch("kitten", ["sitting", "mitten", "kitchen"])
   ```
2. **Tier 2 — Python Fast Lane (`from pa_lang import pa`)**: compile stateless single-expression non-capturing `lambda` loops over C-contiguous buffers (`np.ndarray`, `array.array`, `bytes`, `memoryview`) into private `0700`-cached `.so`/`.pyd` kernels:
   ```python
   import array
   from pa_lang import pa

   buf = array.array("d", [100.0, 128.0, 160.0, 200.0])
   out = pa.map(lambda x: (x - 128.0) * 0.5, buf)
   hits = pa.filter(lambda x: x > 0.0, out)
   total = pa.reduce(lambda acc, x: acc + x * x, hits, 0.0)
   ```
   > **Guardrails:** `lambda` must be non-capturing (no closures/comprehensions/subscripts — raises `PaLambdaError`); inputs must be C-contiguous (`PaBoundaryError`); pass `mode="dev"` to trap `NaN`/`Inf` at the boundary. Pure `.pa` files still forbid `lambda` (`PA_E003`).
3. **Tier 3 — Custom batch loops (`loop-template/`)**: for stateful, multi-array, or early-exit loops, edit the marked loop body in a `libpa` package's `loop-template/custom_batch.pa` and build with `pac build --shared --mode prod`.
4. **Tier 4 — Whole-module `@export` port**: compile custom `.pa` modules via `pac build --shared` (see Section 6).

---

## 3. Structs, Borrowing & `mut()`

Containers and `@struct` records are passed as zero-copy **read-only borrows** by default. If a function mutates a parameter, the caller must wrap it in `mut(...)`. Calls with more than 2 arguments require keyword arguments (`PA_E051`):

```python
# vec_ops.pa
@struct
class Point:
    x: float
    y: float


def scale_all(pts, factor) -> void:
    for i in range(len(pts)):
        pts[i].x = pts[i].x * factor
        pts[i].y = pts[i].y * factor


def main() -> int:
    pts = [Point(x=1.0, y=2.0), Point(x=3.0, y=4.0)]
    scale_all(mut(pts), 2.5)
    print(pts[0].x, pts[1].y)
    return 0
```

Key memory rules:
- `[0.0] * 16` (constant `N`, total ≤ 64 KB) lives on the **stack** (`[16 x f64]`).
- `[0.0] * n` (runtime `n` or > 64 KB) allocates a contiguous heap `Vec` freed automatically by **RAII** at scope exit.
- `[0] * 0` / `[0.0] * 0` declares a typed empty dynamic `Vec`.
- Assignment `b = a` deep-copies; negative indexes (`a[-1]`) are rejected—use `a[len(a) - 1]`.

---

## 3.5 Multi-Core Data-Parallel Loops (`@parallel`)

For **compute-heavy kernels or large iteration counts**, decorate a function with `@parallel` (stackable with `@export` for Python extensions) to dispatch its top-level `for i in range(...)` loop across a lightweight native `pthread` / Win32 thread pool:

```python
@export
@parallel
def saxpy(a: float, x: span[float], y: span[float], out: span[float]) -> void:
    for i in range(len(out)):
        out[i] = a * x[i] + y[i]
```

Key rules (enforced statically at compile time via `PA_E042`):
- **Use selectively:** prefer the `@parallel` function decorator for readability, and only apply it when computation or loop count is large enough that multi-core speedup outweighs thread-pool dispatch overhead (keep small/trivial loops sequential). Inline `for i in parallel(start, stop):` is also available when parallelizing a single sub-loop.
- **Zero shared mutable state (`PA_E042`):** outer scalars cannot be mutated inside the loop; writes to outer containers must be disjoint and indexed directly by the loop variable (`out[i]`, `out[i].x`, `mat[i, j]`). Read-only inputs may be indexed arbitrarily (e.g. stencils `src[i - 1] + src[i + 1]`).
- **Thread count & fault safety:** defaults to CPU core count (`1..64`, override via `PA_NUM_THREADS=N`). Runtime faults inside worker threads unwind thread-local RAII allocations and propagate cleanly back to the calling thread.

---

## 4. Calling Python Libraries (`.paw` Crossing Zone)

`.pa` files cannot import third-party Python packages (`PA_E001`). Instead, place library calls in a sibling `.paw` file with locked `In -> Out` signatures.

Create `stats.paw`:

```python
# stats.paw — standard Python, locked boundary signatures
import numpy as np


def percentile(arr: span[float], q: float) -> float:
    return float(np.percentile(np.frombuffer(arr, dtype=np.float64), q))
```

Call it from `main.pa` like a normal module:

```python
# main.pa
import stats


def main() -> int:
    values = [10.0, 20.0, 30.0, 40.0, 50.0]
    p90 = stats.percentile(values, 90.0)
    print(p90)
    return 0
```

Build and run:

```bash
pac build main.pa -o app && ./app
```

How the boundary works:
- `span[float]` crosses as a read-only zero-copy `PaBuffer` exposing Python Buffer Protocol, `__array_interface__` v3, and DLPack v1.0 (`np.asarray(arr)`, `np.from_dlpack(arr)`, and `np.frombuffer(arr, dtype=np.float64)` all read Pa memory directly with zero copy).
- **Batching rule (`PA_E002`):** calling a `.paw` function inside a `for`/`while` loop is a compile error. Pack inputs on the Pa side and cross once.
- `.paw` sources are embedded inside the compiled binary at build time. Set `PA_PATH=dir1:dir2` to hot-override them during development.

---

## 5. Dev vs. Prod Modes, Security Hardening & AI Diagnostics

Use `--mode dev` (default) while developing and testing, then build `--mode prod` (or `--mode prod --bounds-check` for untrusted inputs) to ship:

```bash
# Machine-readable JSON repair tickets for AI coding agents
pac check --ai-diagnostic .

# Development build: bounds checks, deep .paw lint, full boundary customs
pac build main.pa --mode dev -o app_dev

# Production build: C-like indexing speed, lean boundary checks, redacted fault snapshots
pac build main.pa --mode prod -o app

# Safe production build: LLVM -O2 + runtime index bounds checks for untrusted inputs
pac build main.pa --mode prod --bounds-check -o app_safe
```

Key safety guarantees enforced by the compiler and runtime:
- **Checked memory primitives:** `span()` and overlap-safe `copy()` are bounds-checked in both `dev` and `prod`; heap `Vec`/`String` allocations guard `count * elem_size` overflow and OOM `NULL`; bit shifts guard out-of-range counts.
- **No raw pointers or dangling spans:** `alloc()`/`free()` are disabled by default (`PA_E006`, opt-in via `--allow-unsafe`); mutating a `Vec` while a `span` borrowing it is live fails statically (`PA_E041`).
- **Sensitive data & `.paw` hygiene:** use `zeroize(mut(buf))` (non-elidable wipe) and `ct_eq(a, b)` (constant-time byte equality) for secrets—never hand-write custom crypto in `.pa`/`.paw`. `.paw` modules are statically audited against `eval`/`exec`/`os.system`/`pickle`/`subprocess(..., shell=True)`/unsafe `yaml.load` (`PA_E091`).
- **Fault snapshots:** boundary violations exit standalone binaries with code `70` and write `pa_boundary_fault.json`. In `dev` mode this includes a full `in_payload_snapshot` for replay; in `prod` mode raw values are redacted by default (`snapshot_redacted: true`) so sensitive inputs do not leak to disk (set `PA_FAULT_SNAPSHOT=1` to opt in).

---

## 6. Shipping & Direct-Import Python Modules

A default `pac build` bakes your machine's CPython paths as fallbacks. To deploy a `.paw`-using binary to another machine:

```bash
pac build main.pa --mode prod --relocatable -o app
pac doctor ./app                         # inspect missing shared libs & Python home
pac bundle ./app --with-stdlib           # copy libpython + trimmed stdlib next to ./app
```

Provide third-party packages (such as `numpy`) at run time via `PA_PYPATH` or an active `VIRTUAL_ENV`.

### Embedding Pa in FastAPI / Python Apps (`--shared` & `--abi3`)

Export functions with `@export` and compile a self-contained direct-import extension module (add `--abi3` for forward-compatible `cp311-abi3` wheels across Python 3.11+):

```bash
pac build lib.pa --shared --mode prod -o lib.so          # or lib.pyd on Windows
pac build lib.pa --shared --abi3 --mode prod -o lib.so   # Python 3.11+ Limited API
```

The generated CPython wrapper (`runtime_interop.h`, both standard and `--abi3`) provides bidirectional zero-copy memory interop via **Python Buffer Protocol**, **`__array_interface__` v3**, and **DLPack v0.8/v1.0**:
- **Inbound (`ndarray` / PyTorch / JAX → Pa `span[T]`):** binds 1D/N-D C-contiguous buffers in-place (read-only or mutable) with writable-buffer checks, strict `dtype`/endianness/C-contiguity checks, cross-protocol overlapping-buffer alias rejection, and narrow-integer `OverflowError` guards.
- **Outbound (Pa `@export -> Vec[T]` & CSR `Vec[Vec[T]]` → NumPy / AI):** moves Pa's flat heap buffer directly into a refcount-pinned `PaBuffer` (or `PaCSR` exposing `.data` and `.offsets`/`.indptr`) so `np.asarray(res)`, `np.from_dlpack(res)`, `torch.from_dlpack(res)`, `memoryview(res)`, and `res.to_numpy(shape=...)` share the exact raw pointer with zero copy. Runtime faults automatically unwind local RAII `Vec`/`String` buffers before `longjmp` and raise Python `RuntimeError`.

---

## 7. Next Steps

- **Run the examples:** [examples/pipeline_demo/](examples/pipeline_demo/), [examples/hashlib_pa/](examples/hashlib_pa/), [examples/raytracer/](examples/raytracer/).
- **Explore prebuilt packages:** [`libpa`](https://github.com/palang-dev/libpa) (`pip install levenshtein-pa`, plus customizable `loop-template/`).
- **AI coding skills:** Install via `pac skill --install <target>` — [pa-coder](skills/pa-coder/SKILL.md) (new `.pa` projects), [pa-py](skills/pa-py/SKILL.md) (4-tier Python-first acceleration), [py-to-pa](skills/py-to-pa/SKILL.md) (whole-module Python port), and [cpp-to-pa](skills/cpp-to-pa/SKILL.md) (C++ migration).
- **VS Code / Cursor / Antigravity extension:** Install **Pa Language** (`palang-dev.pa-lang`) from the [VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=palang-dev.pa-lang) (`code --install-extension palang-dev.pa-lang`) or [Open VSX](https://open-vsx.org/extension/palang-dev/pa-lang) (or build locally from [vscode-pa/](vscode-pa/)) for `pac lsp` diagnostics, hover memory audit cards, and inlay hints.
- **Full specification:** <https://palang.dev/architecture.html>.
