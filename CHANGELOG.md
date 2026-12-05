# Changelog

All notable changes to this project are documented here. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
versioning: [SemVer](https://semver.org/) (`0.x` = alpha, the language and ABI may still change).

## [0.1.2] - 2026-12-06

### Added
- **Python Fast Lane (`from pa_lang import pa`)**: compile stateless single-expression non-capturing `lambda` loops (`pa.map`, `pa.filter`, `pa.reduce`) over contiguous Python buffers (`np.ndarray`, `array.array`, `bytes`, `memoryview`) into cached native `.so`/`.pyd` kernels with private `0700` POSIX cache verification (`PA_CACHE_DIR`).
- **`pa-py` agent skill**: 4-tier Python-first acceleration ladder (`libpa` wheels → `from pa_lang import pa` → `loop-template/` → `py-to-pa`), bundled in `pac skill`.
- **Safe production bounds-check flag**: `pac build --mode prod --bounds-check` and `pac run --mode prod --bounds-check` retain runtime array/`Vec`/`span` index checks for untrusted production inputs.
- **Sensitive-data intrinsics**: `zeroize(mut(buf))` (non-elidable memory wipe that LLVM `-O2` cannot dead-store-eliminate) and `ct_eq(a, b)` (constant-time byte comparison), plus no-custom-crypto rules across all bundled skills.
- **Static safety & security diagnostics**: `PA_E006` (raw `alloc`/`free` disabled by default unless `--allow-unsafe`), `PA_E041` (mutating a `Vec`/`StackVec`/`String` while a `span`/`str_view` borrowing it is still live), `PA_E091` (blocking `eval`/`exec`/`os.system`/`os.popen`/`pickle`/`marshal`/`shelve`/`subprocess(..., shell=True)`/unsafe `yaml.load` in `.paw`), and `PA_W002` (audit warning for `subprocess`/`ctypes` imports in `.paw`).
- **VS Code extension & LSP (`pa-lang`)**: *Run Current File (dev|prod)* commands, completion, document outline/breadcrumbs, semantic tokens, and theme-adaptive violet Pa highlighting.

### Hardened
- **`@export` CPython wrappers (`--shared` & `--abi3`)**: enforce `PyBUF_WRITABLE` on mutated `span[T]` params, strict `PyBUF_FORMAT`/`itemsize`/native-endianness checks, overlapping-buffer alias rejection, and `OverflowError` bounds checks on narrow integers (`u8`/`i32`/`u32`).
- **Always-checked memory primitives**: `span()` (overflow-safe `start <= n` and `len <= n - start`) and `copy()` (bounds-checked, overlap-safe `llvm.memmove`) are enforced in both `dev` and `prod`; all heap `malloc`/`realloc` paths use checked overflow + OOM fault guards (`pa_alloc_checked` / `pa_realloc_checked`).
- **Leak-free `--shared` fault unwinding**: intrusive TLS RAII cleanup stack automatically frees local `Vec`/`String`/`CSR` heap buffers before `longjmp` returns to the Python host.
- **Bit-shift UB guards**: out-of-range constant shifts fail at compile time; variable shifts outside `0 <= s < bitwidth` raise `ValueError`.
- **Production fault redaction**: `--mode prod` redacts raw input values in `pa_boundary_fault.json` by default (`snapshot_redacted: true`; set `PA_FAULT_SNAPSHOT=1` to opt in for debugging).
- **Alias analysis (`PA_E089`)**: resolves local `span` variables back to their root container to catch `s = span(v, 0, 2); f(s, mut(v))`.

## [0.1.1] - 2026-11-25

### Added
- `pac run <file.pa> [--mode dev|prod] [-I DIR] [-- <args...>]`: compile and execute standalone `.pa` programs via a temporary directory with zero leftover binary artifacts.
- `pac build --shared --abi3`: emit CPython Limited API (`Py_LIMITED_API = 0x030B0000`, `cp311-abi3`) extensions (linking `python3.lib` on Windows) for forward-compatible wheels across Python 3.11+.
- Support for Python 3.10 and Python 3.14 (`requires-python = ">=3.10"`).

### Fixed
- Windows MinGW (`gcc` / MinGW `clang`) `--shared` and standalone builds now statically link `libgcc`, `libstdc++`, and `libwinpthread` (with fallback if `libwinpthread` is unavailable), producing self-contained `.pyd`/`.dll` modules with zero extra MinGW DLLs required.

## [0.1.0] - 2026-11-25

First public release.

### Language and compiler
- `.pa` front end: zero-annotation type inference, stack-bounded escape analysis, `Vec<T>` RAII, `@struct`, 2-D indexing,
  1-level ragged `Vec[Vec[T]]` lowered to flat contiguous CSR (`data + offsets`), owned `String` + zero-copy `str_view` slicing (`s[a:b]`),
  `**` exponentiation, `libm` intrinsics, default `int`/`uint`/`float` (`i64`/`u64`/`f64`) plus explicit narrow/unsigned types (`int32`, `uint8`, `uint32`, `uint64`, `float32`, `float64`), and `-> T` return annotations (`PA_E085`).
- Multi-file `.pa` modules: `import mod` / `from mod import ...` resolved via local directory, `-I` / `PA_PATH`, and `pa_lang.libs` pip entry points.
- `.paw` crossing zone: statically typed `In -> Out` signatures, embedded in the binary, two-way boundary customs,
  `@allow_nan`, dev/prod modes, `pa_boundary_fault.json` with replayable `in_payload_snapshot`.
- LLVM code generator (`llvmlite`), runtime faults (`ZeroDivisionError`, `IndexError`, `ValueError`, `OverflowError`),
  and `pac build --shared` emitting both guarded C-ABI wrappers and CPython `PyInit_<mod>` entry points for direct Python `import` with zero `ctypes` boilerplate.
- Hardening diagnostics `PA_E073`, `PA_E086`–`PA_E089`; Python-compatible `print`.

### Tooling
- `pac check [--ai-diagnostic] [-I DIR]`, `pac build [--mode dev|prod] [--shared] [--relocatable] [-I DIR]`, `pac lsp`, `pac doctor`, `pac bundle [--with-stdlib]`, `pac skill`, `pac --version`.
- Relocatable binaries (runtime Python resolution via `PA_PYTHON_HOME` / `PA_PYPATH` / `VIRTUAL_ENV` / `PA_PATH`), pure-Python ELF / Mach-O / PE loader diagnostics across Linux, macOS, and Windows, and macOS Framework Python symlink / `@rpath` + re-signing fixes.
- Language server (`pac lsp`): diagnostics, hover memory-audit cards, inlay hints, Go to Definition (`textDocument/definition`) across `.pa` and `.paw` modules, and auto-restart.
- VS Code extension (`pa` / `paw`): hover-only default (`pa.inlayHints.detail = "off"`), `#DCDCAA` function highlighting, and transparent RGBA Pa/Paw icons.
- Skills: `pa-coder`, `py-to-pa`, `cpp-to-pa` (installable via `pac skill --install claude|cursor|codex|copilot|antigravity`).

### Examples
- `pipeline_demo`, `hashlib_pa` (CRC-32 + SHA-256), and `raytracer` (`Ray Tracing in One Weekend` port).

### Known limits
- Needs CPython 3.11–3.13 with development headers/shared library and a C compiler (`gcc`, `clang`, or MSVC `cl`).
- Stepped string slicing (`s[a:b:step]`), list slicing (`arr[a:b]` — use `span()`), `str` returns from `.paw`, and structs across the `.paw` boundary are not supported.
