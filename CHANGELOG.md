# Changelog

All notable changes to this project are documented here. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
versioning: [SemVer](https://semver.org/) (`0.x` = alpha, the language and ABI may still change).

## [Unreleased]

### Added & Improved
- **Stage 6b — Precompiled `.rodata` Static Lookup Tables & O(1)-Clear Arena `SymTab` (`bootstrap/pa_tables.pa`)**: added 128-byte `.rodata` constant lookup tables (`lut_ascii_class`, `lut_hex_val`, `lut_pa_punct`, `lut_c_punct`, `lut_x64_arg_reg`, `lut_x64_int_cc`, `lut_x64_f64_cc`) and a fixed-capacity power-of-2 open-addressing symbol table backed by a single contiguous `StrBuf` key arena with generation-stamped O(1) instant `sym_clear`. Replaced branch-heavy lexer/codegen switches in `pa_lex.pa`, `pa_tinyc_lex.pa`, `pa_x64_asm.pa`, and `pa_dev_codegen.pa` (~140 lines & 70+ branches removed; `-24.6%` `pac_mini check` latency) and eliminated C `Map[str_view, int]` (`std_containers.c`) dependencies across `pa_infer.pa`, `pa_ir.pa`, `pa_codegen.pa`, `pa_x64_asm.pa`, `pa_elf64.pa`, `pa_dev_codegen.pa`, and `pa_tinyc.pa` (verified across all 26 self-hosted modules in 3-generation bit-for-bit fixed-point self-hosting).
- **Stage 6 Dual-Engine Hybrid Backend — Millisecond Zero-Toolchain x86-64 ELF64 `--mode dev` (`bootstrap/pa_x64_asm.pa`, `bootstrap/pa_elf64.pa`, `bootstrap/pa_dev_codegen.pa`, `bootstrap/pac_mini.pa`, `pa_lang/cli.py`, `pa_lang/native_backend.py`)**: added a pure-Pa x86-64 machine-code encoder + static ELF64 executable writer + zero-libc micro-runtime (with O(1) `SYS_mmap`-backed bump Arena allocator, IEEE-754 SSE2 `f64`, dynamic `Vec` with value-semantics deep copy, and dev-mode `ZeroDivisionError`/`IndexError` guards). `--mode dev` on Linux x86-64 now auto-routes eligible programs through `--backend fast` (~4 ms compile, ~5 KB static ELF64, zero `clang`/`gcc`/`lld`/`llvmlite`/`libc`), while transparently falling back to LLVM `-O2` for `--mode prod`, `--shared`, `@struct`, `@parallel`, `libpa.*`, or non-Linux-x86-64 (controllable via `--backend auto|fast|llvm`).
- **Stage 6 Route C — Pure-Pa Tiny-C99 Frontend / "Mini-Clang" (`bootstrap/pa_tinyc_lex.pa`, `bootstrap/pa_tinyc.pa`, `pac_mini cc`)**: compiles a C99 subset (scalars, pointers, `struct`, `typedef`, local arrays, globals, `#define` integer macros, control flow, `malloc`/`free`/`puts`/`putchar`/`pa_print_i64`/`pa_write`) directly into ~3 KB standalone Linux x86-64 static ELF64 binaries in ~4 ms with zero external C compiler or libc.
- **Entry-block `alloca` hoisting in self-hosted LLVM IR emitter (`bootstrap/pa_ir.pa`, `bootstrap/pa_codegen.pa`)**: hoisted all temporary `alloca`s (`boolop`, `ifexp`, `for`, `list`, `str_concat`, `struct` ctors, `@parallel` ctx) into `CgCtx.entry_allocas` at function `entry:`, eliminating loop-body stack growth on large multi-module compilations and enabling full LLVM `mem2reg` promotion across all 25 self-hosted modules (verified bit-for-bit `Gen 1 → Gen 2 → Gen 3` fixed-point self-hosting).
- **Split reverse-dependency PyPI packaging (`pa-compiler` → `pa-compiler-core` + `pa-toolchain`)**: added `scripts/build_distributions.py` and external `pa_toolchain` discovery in `pa_lang/toolchain.py` & `pa_lang/native_backend.py` so security-conscious or system-LLVM users can install pure-Python zero-binary `pip install pa-compiler-core` (~350 KB, verified by `check_wheel_size.py --forbid-binaries`), while `pip install pa-compiler` keeps the 60-second out-of-the-box experience by pulling `pa-compiler-core` + platform-marked `pa-toolchain` (trimmed LLVM 19 + precompiled `pac_mini`).
- **Portable standalone `pac_mini` asset discovery & bundler (`bootstrap/pa_paths.pa`, `scripts/build_standalone_pac.py`)**: `pac_mini` now automatically resolves `runtime_core.c`, `runtime_stdlib.c`, `runtime_interop.h`, `stdlib/`, `clang` (`clang`/`clang-19`/`18`/`17`), and `ir2obj` from CLI overrides, `PA_HOME`/`PA_CLANG`/`PA_IR2OBJ`, or relative to its own executable path (`<prefix>/bin/pac_mini` + `<prefix>/share/pa/`), allowing zero-flag out-of-repo standalone execution verified across all 20 self-hosted modules.
- **Native Map & `enumerate` iteration (`bootstrap/pa_infer.pa`, `bootstrap/pa_codegen.pa`, `bootstrap/pa_stdlib_emit.pa`)**: self-hosted `pac_mini` now natively compiles `for k, v in m.items()`, `for k in m.keys()`, `for v in m.values()`, bare `for k in m`, and `for i, x in enumerate(seq[, start])` across `Vec`, `span`, strings, and all 5 `Map` variants (removing the last pure-Pa `for`-loop fallback in `pa_lang/native_backend.py`).
- **Transitive module re-exports (`bootstrap/pa_loader.pa`, `bootstrap/pa_mangle.pa`)**: `LoadState.reexports` propagates re-exported symbols across arbitrary module depths for both `from mod import X` and qualified `mod.X` references, verified across all 19 self-hosted compiler modules in 3-generation bit-for-bit fixed-point self-hosting (`gen2 == gen3`).
- **Native rich `--ai-diagnostic`, `--compact`, `--max-tickets`, and `pac sig --json` (`bootstrap/pa_diag_fmt.pa`, `bootstrap/pac_mini.pa`, `pa_lang/native_backend.py`, `pa_lang/cli.py`)**: standalone `pac_mini check` and `pac check --native` now emit structured `category`, `summary`, `strategy`/`causal_chain`, `rule_doc`, and root-cause priority-ranked `--max-tickets` (default `1` under `--compact`), and `pac sig --json` now runs natively by default via `pac_mini`.

## [0.2.0] - 2026-12-07

### Added
- **Owned RAII `@struct` (Phase 1 & Phase 2)**: `@struct` definitions may now directly own `Vec[T]`, `String`, `Bytes`, `Map[K, V]`, `StrBuf`, `Arena`, `JsonWriter`, and nested owned `@struct` fields with zero C runtime changes, deterministic field-level TLS RAII cleanup on normal exit and `--shared` `longjmp` faults, in-place construction (`Ctx(nums=[], symtab=map_str_int())`), zero-copy move-out `return`, and compile-time safety enforcement (`PA_E050`/`PA_E070`/`PA_E072`/`PA_E031`/`PA_E040`/`PA_E041`).
- **Stage 0 & Stage 1 pure-Pa Flat-AST bootstrap frontend (`bootstrap/pac_parse.pa`, `bootstrap/pac_check.pa`, `bootstrap/pa_safety.pa`)**: zero-Python standalone native CLIs (`174 KB` / `216 KB`, linking only `libc`/`libm`) using RAII `@struct ParserCtx`/`ValCtx`, 64-bit bitmask transitive `mut()` fixed-point analysis, 64-bit bitmask definite-assignment dataflow (`PA_E088`), container-iteration mutation (`PA_E087`), and `@parallel` data-race checks (`PA_E042`), plus `libpa.json.JsonWriter`; self-parse and self-check all repository `.pa` files with 0 errors and 0 differential mismatches vs Python `ast.parse` + `Validator` (**14.4× faster** parsing at 42.8 MB/s; **115.4× faster** parse + validate at 8.27 ms/repo).
- **Stage 2–4c pure-Pa true fixed-point self-hosting compiler (`bootstrap/pac_mini.pa` + 17 modular `.pa` subsystems)**: standalone zero-Python native binary (`~400 KB` ELF linking only `libc`/`libm`) implementing the full multi-module compiler pipeline and complete `pac` CLI (`build`, `run`, `check [--strict] [--fix]`, `test`, `sig [--json]`, `init`, `--mode dev|prod`, `--version`, `--bench`) — DFS topological module loading with full Python-style module symbol isolation (`bootstrap/pa_mangle.pa` + `bootstrap/pa_loader.pa`: `import mod [as alias]`, `from mod import X as Y`, `mod.sym`, diamond-import `__pm<id>_` isolation with local shadowing, dotted/relative package imports, `PA_PATH`, and all 20 `libpa.*` stdlib modules loaded directly from `pa_lang/stdlib/libpa/*.pa`), Lex + Flat-AST Parse, Static Validation + deterministic AST autofixer, Bidirectional Fixed-Point Type Inference, Opaque-Pointer `StrBuf` LLVM IR, table-driven 189-primitive `libpa.*` C runtime dispatcher (all 13 RAII `HandleT` destructors, all 5 `Map` variants, `Bytes`/`bytes_view`, automatic `-ldl` linking for `libpa.compress`), generic `Vec[T]` & nested `Vec[Vec[T]]` (2D/N-D `m[i, j]` indexing + recursive RAII cleanup), balanced parallel tuple assignment (`a, b = b, a`, `xs[i], xs[j] = xs[j], xs[i]`, `@struct` swaps, `@parallel` private tracking), `span[T]`, `int32`/`uint8`/`uint32`/`uint64`/`float32`/`str_view`/`String`, Owned `@struct` RAII + move-out returns, 29 IEEE-754 math builtins & SIMD-vectorizable `dot`/`l2_sq`, multi-threaded `@parallel` / `parallel()` loop outlining (`pa_parallel_for`), and `@export --shared [--abi3]` CPython `.so` extension emission (Linux & macOS `-dynamiclib -Wl,-undefined,dynamic_lookup`, `PyInit_<mod>`, `#define Py_LIMITED_API 0x030B0000`, zero-copy `PaSpanLease` with transitive `mut_mask` alias-overlap guards, owned `PaBuffer` `Vec[T]` returns, scalar `@struct` → Python `tuple` boxing):
  - Compiles single-file programs at **0.19 ms/compile** (**85.7× faster** than warm in-process Python `pac`).
  - Passes **3-generation fixed-point self-hosting (`Gen 1 → Gen 2 → Gen 3`)**: compiles all 18 compiler modules plus imported `libpa/*.pa` stdlib source files into **byte-for-byte identical LLVM IR (`gen2.ll == gen3.ll`)** and **bit-for-bit identical ELF binaries (`sha256(pac_mini_gen2) == sha256(pac_mini_gen3)`)**.
- **Stage 5 default self-hosted native backend (`pa_lang/native_backend.py`, `pa_lang/cli.py`) & `pac test` / `pac init`**: `pac build`, `pac run`, `pac check`, `pac sig`, `pac test`, and `pac init` now route pure-Pa workloads through an automatically cached native `pac_mini` binary by default on POSIX (with seamless AST-based `needs_python_backend()` fallback for `.paw` bridges, `ptr[T]`/`alloc`/`free`, Windows, or wheel installs without `bootstrap/`, and explicit `--python-backend` / `PA_NATIVE=0` opt-out). Verified at **132/132 passing** across all 12 core compiler suites (**128/132 — 97.0%** compiled natively by `pac_mini`), including `b"..."`/`\xHH`, `0x`/`0b`/`0o`/`u64`, `**`/`**=`, value-semantics `Vec`/`String`/`Bytes` deep copy, `Map.key_at`/`val_at`/`reserve`, 3-arg `range`, and runtime `pa_rt_fault` / `pa_rt_index_fault` guards.
- **Cross-platform subprocess execution (`libpa.process`, 20th bundled stdlib module)**: RAII `ProcCmd` / `ProcResult` handles (`proc_cmd`/`arg`/`cwd`/`env`/`stdin`/`timeout_ms`/`max_output`/`run`/`ok`/`exit_code`/`stdout`/`stderr`/`which`), zero shell interpolation, dual-pipe non-blocking drain (no deadlock on large outputs), and `PA_ALLOW_EXEC` / `io_allow_exec` capability sandbox integration.
- **Native Pa scanner pilot (`pa_lang/_native_scanner.pa`)**: optional `@export` native `.so` extension accelerating `Validator` readability metrics (**47.9×**) and per-function rule pre-screening (**3.69×**) with automatic pure-Python fallback.

### Fixed & Improved
- **Fixed double-evaluation of unary `not` operands in `codegen.py`**: `not fn(mut(x))` previously evaluated its operand twice (`v_UnaryOp` called `value()` then `cond()`), causing side-effectful boolean functions to execute twice.
- **Early `PA_E071` diagnostics + `--fix` for resized `FixedList` / `Span`**: calling `.append()` / `.pop()` / `.clear()` / `.reserve()` on fixed-size stack arrays (`[0]`, `[1, 2]`, `[0] * 4`) or borrowed `span`s now fails statically in `infer.py` (instead of late codegen `PA_E100`) and auto-repairs to dynamic `Vec` via `pac check --fix`.
- **Faster `pac check` front-end (-44% end-to-end)**: cached `importlib.metadata.entry_points(group="pa_lang.libs")` in `modules.py`, cached bundled stdlib validation in `validator.py`, and skipped redundant cross-module mutation/boundary passes.

## [0.1.6] - 2026-12-07

### Added
- **Non-escaping View `@struct` with `span[T]` / `str_view` / `bytes_view` fields**: `@struct` definitions may now bundle contiguous view fields alongside scalars (constructed directly from `FixedList`, `Vec`, `StackVec`, or `Span` with zero heap allocation), supporting `v.field[i]` reads/mutations, `len(v.field)`, transitive `mut(v.field)` borrow checking, and compile-time `PA_E040` rejection when returning a view `@struct` borrowing a local container.
- **SIMD-vectorizable vector reduction builtins (`dot(a, b)` & `l2_sq(a, b)`)**: computes float32/float64 dot product and squared Euclidean distance with runtime equal-length guards and explicit LLVM `reassoc nsz contract` fast-math flags (**5.6×** faster than scalar LLVM `-O2` loops on 384-D `f32` vectors) while preserving strict IEEE-754 determinism on normal arithmetic.
- **Bundled `libpa` Tier-1 Native Stdlib Extensions (19 modules total)**:
  - **Streaming File I/O, Directory Listing, Atomic Rename & Path/Glob (`libpa.io`, `libpa.path`)**: RAII streaming `File` (`file_open_read`/`write`/`append`, `file_read_line`, `file_read_bytes`, `file_write`, `file_flush`, `file_close`), sorted RAII `DirList` (`fs_list_dir`, `dir_list_name`/`is_dir`), `fs_is_dir`/`fs_is_file`, sandboxed atomic `fs_rename`, scoped `FsDir` extensions (`fs_dir_list`/`rename`/`open_read`/`open_write`), and pure-Pa `libpa.path` (`path_join`, `path_basename`, `path_dirname`, `path_ext`, `path_stem`, `path_is_abs`, ReDoS-safe linear-time `glob_match`).
  - **Growable String Builder & Structured Serialization (`libpa.string`, `libpa.json`, `libpa.csv`)**: RAII `StrBuf` (`sb_new`/`push`/`push_int`/`push_float`/`push_bool`/`view`/`to_str`/`clear` with compile-time `PA_E041` view invalidation), RFC 8259 `JsonWriter` (`jw_*` with automatic comma/nesting/escaping and non-finite float → `null`), and RFC 4180 `CsvWriter` (`cw_*` with automatic quoting and `""` escaping).
  - **Web/API Codecs & Lightweight Compression (`libpa.bytes`, `libpa.http`, `libpa.compress`)**: RFC 4648 `base64_encode`/`decode` & `base64url_encode`/`decode`, RFC 3986 `url_encode`/`decode`, and `libpa.compress` (`gzip_compress`/`decompress`, `zlib_compress`/`decompress` via runtime `dlopen` `libz` with zip-bomb `max_bytes` guard).
  - **Pure-UTC ISO-8601 / RFC 3339 Timestamps (`libpa.time`)**: zero-tzdata `unix_to_iso8601`/`_ms`/`_ns`, `iso8601_to_unix_ns` (supporting `Z` and `±HH:MM` offsets + leap-year validation), and `@struct DateTime` (`unix_to_datetime` / `datetime_to_unix_ns`).

### Fixed & Improved
- **Automatic zero-copy `FixedList` / `Vec` / `StackVec` → `Span` callsite lowering**: mixed sequence callsites (including `mut(...)`) widen cleanly to `Span(elem)` in `infer.py` and lower via `span_view_of()` in `codegen.py`, eliminating invalid `fptrunc` IR errors and guarding `coerce()` against non-float casts.
- **Crisper diagnostics & readability gates**: undefined function calls now report `PA_E001` with fuzzy `libpa.*` stdlib import hints (instead of `PA_E100`); `PA_W060` counts AST logical statements cleanly without penalizing multi-line call wrapping; `PA_W061` discounts flat loop-body `if <cond>: continue / break` guards.
- **Updated `core_cheatsheet.md`**: added 19-module `libpa.*` index, `pac sig libpa.<mod>` guidance, view `@struct`, and `dot`/`l2_sq`.

## [0.1.5] - 2026-12-06

### Fixed
- **CPython 3.10 `--shared` wrapper compatibility**: guarded `PyType_GetName` in `pa_lang/runtime_interop.h` with `#if PY_VERSION_HEX >= 0x030B0000`, falling back to `PyObject_GetAttrString((PyObject *)Py_TYPE(o), "__name__")` on Python 3.10 so `cp310` shared extensions compile cleanly across Linux, macOS, and Windows.

## [0.1.4] - 2026-12-06

### Added
- **Scalar `@struct` returns in `@export` (`--shared` & `--abi3`)**: `@export` functions returning a scalar-only `@struct` now lower via pointer-safe C-ABI out-params (`bool` zero-extended to `uint8_t`) and auto-box to Python `tuple` using Stable ABI `PyTuple_New` / `PyTuple_SetItem`, eliminating manual scratch-buffer FFI boilerplate for multi-value native APIs (including cross-module imported `@struct`s and fault-safe `setjmp` unwinds).
- **Balanced parallel tuple assignment (`a, b = b, a`, `xs[i], xs[j] = xs[j], xs[i]`)**: supports in-place swaps and parallel assignment for scalars, views, array/`span` elements, and value `@struct`s with Python-identical RHS-first evaluation, integrated with `mut()` (`PA_E050`) and `@parallel` (`PA_E042`) checks while continuing to reject standalone `tuple` literals and heap `Vec`/handle swaps (`PA_E031`).
- **Zero-`setup.py` PEP 517 / PEP 660 build backend (`pa_lang.pep517`)**: compiles `@export` bindings in-process into platform- & ABI-tagged wheels (`cp311-abi3` on Python 3.11+, `cp310` on 3.10), bundles pure `.pa` sources into `<mod>/_pa/` for `pa_lang.libs`, excludes stale local `_native*` binaries, and supports `build_wheel`, `build_editable`, and `build_sdist` from `pyproject.toml` `[tool.pa]`.

### Improved
- **Cross-module `--compact` diagnostics**: `pac check --compact` omits `"file"` on single-file checks (zero extra tokens) and automatically includes `"file"` when a diagnostic comes from an imported `.pa` module or multi-file invocation; non-`--strict` checks no longer spam soft readability warnings from imported modules into every caller.
- **Guard-clause cyclomatic complexity (`PA_W061` / `PA_E061`)**: top-level flat early-return guard clauses (`if <cond>: return <expr>`) now count as `+1` total without inflating complexity for each `or`/`and` inside the guard test.
- **AI `core_cheatsheet.md` prefix & `libpa` portal**: added missing math/predicate built-ins (`asin`/`acos`/`sinh`/`cosh`/`tanh`/`log1p`/`hypot`/`fma`/`isfinite`/`isnan`/`isinf`) and `@export` scalar `@struct` return rule within the 449-token static prefix budget; promoted `utm-pa`, `kdtree-pa`, and `bm25-pa` into the EN/ZH/JA `site/libpa.html` package catalog.

## [0.1.3] - 2026-12-06

### Added
- **Zero-dependency platform wheels with bundled trimmed LLVM 19 multicall toolchain**: self-contained `py3-none-<platform>.whl` builds for Linux (`manylinux_2_28_x86_64`, ~28 MB), macOS (`macosx_11_0_arm64`, ~23 MB), and Windows (`win_amd64`, ~37 MB) shipping a single stripped `llvm` binary (`clang` + `lld`), pruned builtin headers, precompiled `runtime_core_{dev,prod}.o/.obj`, and minimal OS CRT/sysroot (including bare-container Linux glibc runtime bridge and Windows MinGW-UCRT sysroot) — zero `llvmlite` and zero external C compiler required.
- **Race-free `@parallel` / `parallel()` data-parallel loops**: native pthread / Win32 thread pool lowering with compile-time data-race checking (`PA_E042`).
- **Bidirectional zero-copy NumPy / AI memory interop (`runtime_interop.h`, Buffer Protocol + `__array_interface__` v3 + DLPack v0.8/v1.0, standard & `--abi3`)**:
  - **Pa → Python/NumPy/AI (`PaBuffer` & `PaCSR`)**: `@export` functions can now return flat `Vec[T]` (all 8 scalar dtypes) as zero-copy owned `PaBuffer` and flattened ragged CSR `Vec[Vec[T]]` as `PaCSR` (`.data`, `.offsets`/`.indptr`, row views, `.to_numpy()`), implementing Python Buffer Protocol, `__array_interface__` v3, and DLPack v0.8/v1.0 (`__dlpack__` / `__dlpack_device__` with GIL-safe deleters and refcount-pinned lifetime) so `np.asarray()`, `np.from_dlpack()`, `torch.from_dlpack()`, and `memoryview()` share Pa's raw pointer with 0 B copy.
  - **NumPy/AI → Pa (`PaSpanLease` 3-protocol zero-copy takeover)**: `@export` `span[T]` parameters accept 1D/N-D C-contiguous `ndarray` / Buffer Protocol objects, DLPack CPU tensors (v1.0 `READ_ONLY` checked & legacy v0.8), and `__array_interface__` v3 objects zero-copy (read-only or in-place mutable) with cross-protocol alias/overlap rejection; `.paw` bridges and `from pa_lang import pa` fast lane adopt the same 3-protocol interop.
  - **Fault-safe RAII return move**: all local heap `Vec`s register on the TLS RAII stack and move out on `return` by nulling the local slot, preventing leaks on early `--shared` `longjmp` faults and multi-branch returns.
- **Bundled `libpa` Minimal Native Standard Library (17 zero-Python modules)**: auto-discovered via `from libpa.<mod> import ...` and `pac sig libpa.<mod>`, linking `runtime_stdlib.c` on demand with zero `libpython` dependency:
  - **Containers & zero-copy byte streams**: `b"..."` literals, `bytes_view` / `Bytes`, `Vec` `.pop()`/`.clear()`/`.reserve()`, `libpa.bytes` (`ByteReader` endian readers, zero-copy `read_slice`, strict UTF-8 & Hex), `libpa.string` (zero-copy trim/split ranges, parse/format), `libpa.vec`, `libpa.map` (HashDoS-resistant compact RAII `Map[K, V]`), `libpa.arena` (chained-chunk bump `Arena` with compile-time `PA_E040`/`PA_E041` safety).
  - **Zero-copy parsing & capability-sandboxed I/O**: `libpa.json` (RFC 8259 flat tape, O(1) indexing, 256-depth guard, `json_unescape`/`json_escape`), `libpa.csv` (RFC 4180), `libpa.io` (`PA_SANDBOX` / `PA_ALLOW_*` / irreversible `io_lock_policy()`, canonical path traversal defense, scoped `FsDir`), `libpa.env`, `libpa.cli` (`cli_argc`/`cli_arg`/`cli_has_flag`/`cli_get_opt`).
  - **Math, stats, RNG, crypto & timers**: LLVM `llvm.*.f64` intrinsics (`sqrt`, `sin`, `cos`, `fma`, `log2`, `log10`, `floor`, `ceil`, `round`, `trunc`, `isnan`/`isinf`/`isfinite`), `libpa.math`, `libpa.stats`, `libpa.rand` (`Xoshiro256**` + OS CSPRNG), `libpa.hash` (FIPS 180-4 SHA-256, HMAC-SHA256, official-vector BLAKE3 & keyed BLAKE3, FNV-1a), `libpa.time` (monotonic/UTC ns clocks).
  - **Lightweight secure HTTP & TCP client**: `libpa.http` (sync GET/POST via runtime `dlopen` `libcurl` + built-in HTTP/1.1 socket fallback with TLS verification, timeouts, response size limits, CRLF injection blocking, and `PA_ALLOW_NET`), `libpa.net` (RAII `TcpStream`).
- **Generalized RAII handle support (`HandleT` / `pa_raii_push_dtor`)**: deterministic cleanup on normal exit and `--shared` `longjmp` unwinds, with static checks for handle aliasing (`PA_E070`), temporary resource leaks (`PA_E072`), and cross-function borrow/invalidation (`PA_E040`/`PA_E041`).
- **CLI, AI skills & LSP upgrades**: two-tier readability guardrails, `pac check --fix` autofixer, `--compact` repair tickets, `pac sig` signature inspector, split `core_cheatsheet` + on-demand micro-rule AI skills, LSP `-I`/`--include` / `PA_PATH` / relative import resolution, `pa.includePaths` VS Code setting, and automated VS Code Marketplace / Open VSX release publishing.
- **Documentation & site**: single-source Architecture spec + generated `/diagnostics` reference (`diagnostics.json`), enriched `/llms.txt` & `/llms-full.txt`, EN/ZH/JA trilingual pages, and `Pa Programming Language (palang)` SEO + `SoftwareSourceCode` JSON-LD.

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
