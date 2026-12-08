# Compiler, Diagnostics & Tooling

> Pa Programming Language (palang) compiler pipeline and modules, AI JSON diagnostics, the pac CLI, LSP, and VS Code extension.

- Canonical HTML: https://palang.dev/architecture-compiler.html
- Raw Markdown: https://palang.dev/spec/architecture-compiler.md
- Version: 0.2.0

## 08 · Compiler pipeline & modules

> **TL;DR:** On POSIX, `pac` routes pure-`.pa` builds by default through the self-hosted zero-Python **`pac_mini`** compiler (`bootstrap/pac_mini.pa`, 3-generation bit-exact fixed point, `< 100 MB` Peak RSS), offering both a millisecond zero-libc native `--backend fast` (x86-64 & ARM64) and LLVM `-O2` (`--mode prod` / `--mode auto`), with transparent fallback to the reference Python frontend (`pa_lang/`) for `.paw` bridges, Windows, and rich `@struct`-surgery tickets.

### Compilation stages

```text
.pa + .paw headers -> ast.parse -> validator.py -> infer.py (fixed-point) -> codegen.py (LLVM IR) -> bundled LLVM -O2 (.o) -> link (+ runtime C) -> native bin / shared lib
```

### Compiler & runtime modules

| Module | Responsibility |
| :--- | :--- |
| `pa_lang/types.py` & `stdlib_spec.py` | Contiguous memory type system (`i32`/`i64`/`u8`/`u32`/`u64`/`f32`/`f64`/`bool`, `Bytes`, structs, vecs, spans, RAII `HandleT`/`MapT`), LLVM math intrinsics & native stdlib primitive specs. |
| `pa_lang/validator.py` | Subset rules, `.paw` import isolation, loop batching, `@parallel` data-race checks (`PA_E042`), `mut()` checks, definite assignment, readability limits. |
| `pa_lang/infer.py` | Fixed-point bidirectional type inference, stack-bound escape analysis, `Vec` promotion, cross-function borrow & invalidation tracking (`PA_E040`/`PA_E041`), handle alias & temp-resource checks (`PA_E070`/`PA_E072`), LSP hints. |
| `pa_lang/paw.py` | `.paw` signature header parser, static security audit (`PA_E091`, `PA_W002`), and dev-mode deep static lint (`PA_E083`, `PA_E084`). |
| `pa_lang/diagnostics.py` | Structured JSON repair tickets and `PA_E030` `@struct` surgery engine. |
| `pa_lang/codegen.py` & `_ir/` | Pure-Python opaque-pointer LLVM IR emitter, LLVM math intrinsics (`llvm.*.f64`), `@parallel` loop outlining, checked `span`/`copy`/shifts/allocs, optional prod `--bounds-check`, TLS RAII cleanup (`pa_raii_push_dtor`), `zeroize`/`ct_eq`, `.paw` marshaling stubs. |
| `pa_lang/build.py`, `toolchain.py` & `pep517.py` | Bundled trimmed host-only LLVM multicall (`clang`+`lld`, < 100 MB wheel) with `llvmlite`/system-CC fallback, on-demand `runtime_stdlib.c` linking, `.paw` embedding, hardened `@export` (`--shared`/`--abi3`, including scalar `@struct` returns auto-boxed to Python `tuple`), and zero-`setup.py` PEP 517/660 wheel backend (`pa_lang.pep517`). |
| `pa_lang/cli.py` & `native_backend.py` | `pac` CLI and default POSIX `--native` bridge to self-hosted `pac_mini` (`pa-toolchain` prebuilt binary or sub-second cached fast self-host, bundled LLVM clang wrapper, automatic `.paw` / `--python-backend` / `PA_NATIVE=0` fallback). |
| `bootstrap/pac_mini.pa` | Pure-Pa self-hosting compiler (3-gen fixed point, `< 100 MB` Peak RSS): zero-libc millisecond `--backend fast` (x86-64 ELF64 + ARM64 ELF64/Mach-O64, AVX2+FMA/NEON SIMD, persistent futex `parallel(n)`) and `--backend llvm` (`-O2`), plus tiered `--mode auto` routing. |
| `pa_lang/stdlib/libpa/` & `runtime_stdlib.c` | Bundled zero-Python native standard library (21 `.pa` modules + modular C runtime `runtime/std_*.c`: `Bytes`/`Map`/`Arena`/`compress`/`table`, zero-copy JSON/CSV/columnar `.pacol`, capability-sandboxed I/O, `path`/`process`, RNG/SHA-256/BLAKE3/timers, sync HTTP/TCP). |
| `pa_lang/pa/` | Python fast lane (`from pa_lang import pa`): non-capturing `lambda` `map`/`filter`/`reduce`, contiguous buffer validator, private `0700` `.so`/`.pyd` cache. |
| `runtime_core.c` / `bridge.c` | Always-linked core (checked allocs, TLS `setjmp` + typed RAII unwind, CLI argv init, `pa_parallel_for` pthread/Win32 pool, `pa_zeroize`/`pa_ct_eq`, Python-repr `print`) + optional embedded CPython bridge. |
| `doctor.py` / `skills_cmd.py` / `lsp_server.py` | Pure-Python ELF / Mach-O / PE inspector (`pac doctor`/`bundle`), `pac skill` installer, and `pygls` LSP server. |

## 09 · Diagnostics for AI agents

> **TL;DR:** `pac check --ai-diagnostic` outputs a JSON array of self-contained repair tickets (`code`, `category`, `skill_rule_ref`, `location`, `inferred_context`, `causal_chain`, `source_context`, and `repair_plan.suggested_patches`) so coding agents fix errors in one shot.

**pac check --ai-diagnostic main.pa (ticket excerpt)**

```json
{
  "code": "PA_E050",
  "category": "borrow",
  "location": { "file": "main.pa", "line": 7, "col": 19 },
  "causal_chain": ["scale_in_place() mutates parameter 'xs' on line 3"],
  "repair_plan": { "suggested_patches": ["wrap argument in mut(data)"] }
}
```

### Diagnostic code families

Every code below links directly to its full cause, fix strategy, and verified bad/fix example in the [Diagnostics Reference](https://palang.dev/diagnostics.html) (also available as [diagnostics.json](https://palang.dev/diagnostics.json)):

| Family | Codes |
| :--- | :--- |
| Syntax / subset | `PA_E000` · `PA_E003` · `PA_E031` |
| Isolation / `.paw` security | `PA_E001` · `PA_E002` · `PA_E080` · `PA_E082` · `PA_E083` · `PA_E084` · `PA_E090` · `PA_E091` · `PA_W002` |
| Annotations | `PA_E005` · `PA_E081` · `PA_E085` |
| Layout / inference | `PA_E011` · `PA_E030` (`@struct` surgery) · `PA_E071` · `PA_E086` · `PA_E088` |
| Memory & concurrency safety | `PA_E004` · `PA_E006` · `PA_E040` · `PA_E041` · `PA_E042` (`@parallel` race) · `PA_E070` · `PA_E072` · `PA_E073` · `PA_E087` · `PA_E089` |
| Borrow / style / perf | `PA_E050` · `PA_W051` · `PA_E051` · `PA_W060` · `PA_E060` · `PA_W061` · `PA_E061` · `PA_W062` · `PA_E062` · `PA_W001` |

## 10 · Tooling, CLI & editor support

> **TL;DR:** One `pip install pa-compiler` installs the `pac` CLI, bundled host-only LLVM toolchain, AI coding skills, and `pygls` LSP server.

### CLI command reference

| Command | Purpose |
| :--- | :--- |
| `pac check [--fix] [--ai-diagnostic] [--compact] [--max-tickets N] [--mode dev|prod] [-I DIR] [--strict] [--allow-unsafe] [--native|--python-backend] PATH…` | Front-end & security checks on `.pa` and `.paw` files (uses self-hosted `pac_mini` by default on POSIX for pure `.pa` + `-I`); `--fix` auto-repairs `import math`, `a[-k]`, redundant `PA_E005`, `PA_E085`, `PA_E072`, `>5` pos args, and non-aliasing `mut()`; `--compact` emits minimal fail-fast tickets (default `--max-tickets 1`, adding `"file"` only on cross-module/multi-file checks) with `rule_doc` routing. |
| `pac run [--mode dev|prod|auto] [--backend auto|fast|llvm] [-I DIR] [--bounds-check] [--strict] [--allow-unsafe] [--native|--python-backend] FILE [-- ARGS…]` | Compile to a temp dir (millisecond zero-libc fast path in `dev`/`auto` on Linux, LLVM `-O2` in `prod`), execute natively with zero leftover artifacts, and clean up. |
| `pac build FILE [-o OUT] [--mode dev|prod|auto] [--backend auto|fast|llvm] [--target TGT] [-I DIR] [--bounds-check] [--strict] [--shared] [--abi3] [--relocatable] [--allow-unsafe] [--emit-ir] [--native|--python-backend]` | Compile to a native executable (including zero-libc cross-targets `x86_64-linux`, `aarch64-linux`, `aarch64-macos`), hardened direct-import shared library (`.so`/`.pyd`, optional `cp311-abi3`), or LLVM IR. |
| `pac test FILE [--mode dev|prod|auto] [--backend auto|fast|llvm] [-I DIR]` | Discover and run zero-arg `def test_*()` unit tests natively via `pac_mini` (works without LLVM in `dev` mode on Linux). |
| `pac init [DIR]` | Scaffold a starter `main.pa` and `.gitignore` without overwriting existing files. |
| `pac doctor [BINARY]` | Diagnose bundled/system LLVM toolchain, self-hosted `pac_mini` fast-path status, or ELF / Mach-O / PE loader dependencies & Python home of a built binary. |
| `pac bundle BINARY [--dest D] [--with-stdlib]` | Copy `libpython` (and optionally trimmed stdlib) next to a relocatable binary. |
| `pac skill [NAME] [--list] [--install TARGET] [--global] [-o FILE]` | Print or idempotently install bundled AI `SKILL.md` files (`pa-coder`, `pa-py`, `py-to-pa`, `cpp-to-pa`), `core_cheatsheet.md`, and `rules/*.md`. |
| `pac sig TARGET [-I DIR] [--json]` | Emit a compact one-line-per-symbol signature index for a `.pa`/`.paw` file, directory, or module so agents inspect library APIs without reading full source. |
| `pac lsp` | Language server over stdio with `simple`/`detailed` inlay hints, hover memory audit cards, and auto-reload. |

### VS Code extension

The **VS Code extension (`vscode-pa/`)** registers `pa` and `paw` languages with TextMate grammars inheriting `source.python`, highlights Pa intrinsics, decorators, and narrow types, and connects directly to `pac lsp` for live hover memory-layout audit cards.
