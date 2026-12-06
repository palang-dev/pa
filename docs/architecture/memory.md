---
slug: architecture-memory
title: Memory, Runtime & Parallelism
short_title: Memory & Parallelism
description: Pa Programming Language (palang) memory model (stack, RAII heap, CSR), dev/prod runtime semantics, fault handling, and race-free @parallel loops.
order: 2
---

## 05 · Memory model {#memory}

> **TL;DR:** Pa gives you deterministic C++ memory performance without lifetime annotations: assignments copy, calls borrow read-only, mutations are explicit with `mut(x)`, and stack vs. RAII heap placement is inferred statically.

```pa title="borrow_and_span.pa"
def scale_in_place(xs, factor):        # callee mutates xs
    for i in range(len(xs)):
        xs[i] = xs[i] * factor

def main() -> int:
    data = [1.0, 2.0, 3.0, 4.0]
    scale_in_place(mut(data), 2.0)     # explicit mut() required (PA_E050)
    head = span(data, 0, 2)            # zero-copy read-only view
    print(head[0], head[1])            # mutating data before last read -> PA_E041
    return 0
```

### Ownership & borrowing rules {#memory-rules}

:::cards cols=3
- **Assignment copies** — `b = a` deep-copies arrays, structs, and vecs (`llvm.memcpy`; stack copies > 4 KB warn `PA_W001`). Raw pointer aliasing is forbidden (`PA_E070`).
- **Calls borrow** — Containers and structs pass as zero-copy read-only borrows. Mutating callees require explicit `mut(x)` at the call site (`PA_E050`).
- **No aliasing or dangling spans** — Passing the same container twice when one is `mut()` (including via a local `span`) is rejected (`PA_E089`). Mutating a `Vec`/`StackVec`/`String` while a borrowing `span` is live fails statically (`PA_E041`).
:::

### Three-tier storage placement {#memory-tiers}

| Storage Tier | Condition | Compiled Representation |
| :--- | :--- | :--- |
| Tier 1 · Stack | Scalars, structs, constant lists (<= 64 KB), or non-escaping dynamic lists with a known constant append bound | `[N x T]` or stack-backed `StackVec`: zero `malloc`, O(1) stack pointer release. |
| Tier 2 · Heap RAII | Unbounded appends, runtime `[x] * n`, escapes via `return`, > 64 KB, `libpa` RAII handles (`Map`, `Arena`, `StrBuf`, `JsonDoc`, `JsonWriter`, `CsvDoc`, `CsvWriter`, `FsDir`, `File`, `DirList`, `HttpResponse`, `TcpStream`, `ProcCmd`, `ProcResult`), or owned RAII `@struct`s holding `Vec`/handle fields | `Vec[T]` / `HandleT` / field-level RAII `@struct` allocated via overflow/OOM-checked helpers; compiler frees via typed destructors (`pa_raii_push_dtor`) on every exit and unwinds on `--shared` `longjmp` faults. |
| Tier 3 · Hard Error | Heterogeneous list (`PA_E030`), uninferable `[]` (`PA_E011`), escaping/invalidated `span` or borrowed view (`PA_E040`/`PA_E041`), bare handle/ptr alias (`PA_E070`), unbound owned temp (`PA_E072`), raw `alloc`/`free` (`PA_E006` unless `--allow-unsafe`; leak/UAF `PA_E004`) | Compilation stops with a structured JSON repair ticket. |

### Strings, bytes & RAII handles {#memory-strings}

Strings (`str_view`/`String`) and byte streams (`bytes_view`/`Bytes`) are contiguous UTF-8 / raw-byte slices (`s[i]` is `u8`, zero-copy `s[a:b]` and `b[a:b]`). Concatenation (`a + b`, `s += x`) and `libpa` constructors allocate RAII-owned heap resources; unbound owned temporaries are rejected (`PA_E072`), bare handle copies are forbidden (`PA_E070`), and views borrowed from local `Arena`/`Map`/`StrBuf`/`JsonDoc`/`JsonWriter`/`CsvDoc`/`CsvWriter`/`DirList`/`HttpResponse` owners are tracked statically across wrapper functions (`PA_E040`/`PA_E041`). For secrets and keys in mutable byte buffers, use built-in `zeroize(mut(buf))` (non-elidable wipe) and `ct_eq(a, b)` (constant-time byte comparison).

## 06 · Runtime semantics, modes & parallelism {#runtime}

> **TL;DR:** Pa uses C/LLVM arithmetic semantics (truncating `//` and `%`, non-negative indexing), checks bounds by default in `--mode dev`, strips hot checks in `--mode prod`, and verifies `@parallel` loops race-free at compile time.

### Pa vs Python runtime semantics {#runtime-semantics}

| Topic | Pa Behaviour | Python |
| :--- | :--- | :--- |
| Integer `//`, `%` | C semantics: truncates toward zero (`-7 // 2 == -3`, `-7 % 3 == -1`) | Floors toward -infinity |
| Float `%` | C `fmod` (`-1.0 % 6.283 == -1.0`) | Floored |
| Div / mod by zero | Integer: `ZeroDivisionError` fault (both modes; `INT_MIN // -1` safe). Float `/`: IEEE `inf`/`nan`. | Exception |
| Indexing | `0 <= i < len` only; **negative indexes are out of range** (write `a[len(a) - 1]`) | Negative wraps |
| Ternary `IfExp` | Scalar-only (`a if c else b`); use `if / else` for structs or lists | Any value |
| `print()` | Matches Python `repr` for ints, `u64`, bools, strs, and floats | — |

### Dev vs prod safety modes & fault handling {#runtime-modes}

| Check | `--mode dev` (default) | `--mode prod` |
| :--- | :--- | :--- |
| Variable index bounds (`a[i]`, `m[i, j]`, `span`, `str`) | Checked (`IndexError`) | Removed by default; **checked with `--bounds-check`** |
| `span()` / overlap-safe `copy()`, heap alloc overflow/OOM, bit shifts, div-by-zero, `range` step 0, `@export` buffer & narrow-int checks | Checked | Always checked |
| Narrowing on assignments / fields / args | Checked (`OverflowError`) | Removed (boundary params stay checked) |
| `.paw` static lint, security audit & boundary customs | Deep lint + `PA_E091` audit + element NaN scans (1024-elem snapshots) | Signature check + `PA_E091` audit + scalar customs (snapshots redacted by default; opt-in via `PA_FAULT_SNAPSHOT=1`) |

Executables write a structured JSON fault report (`pa_runtime_fault.json` or `pa_boundary_fault.json`, override with `PA_FAULT_PATH`) and exit with code **70**. Shared libraries unwind local RAII heap buffers via the TLS cleanup stack, record the fault in TLS, and raise `RuntimeError` in Python (or return `0` to C callers).

### Data-parallel multi-core loops (`@parallel`) {#runtime-parallel}

For compute-heavy kernels or large iteration counts, decorate a function with `@parallel` (stackable with `@export`) or use inline `for i in parallel(start, stop):` for sub-loops. Keep small or trivial loops sequential so thread-pool dispatch overhead does not outweigh compute.

```pa title="parallel_kernels.pa"
@parallel
def saxpy(a, x, y, out):
    for i in range(len(out)):          # disjoint writes to out[i]
        out[i] = a * x[i] + y[i]

def stencil(src, dst):                 # inline parallel sub-loop
    for i in parallel(1, len(src) - 1):
        dst[i] = 0.25 * src[i - 1] + 0.5 * src[i] + 0.25 * src[i + 1]
```

- **Compile-time data-race prevention (`PA_E042`):** Forbids mutating outer scalars, reassigning the loop variable, calling `.append()`/`mut(outer)`/`copy`/`zeroize` on outer containers, `return`, outer `break`, nested `parallel()`, and `print()`. Writes to outer containers must be disjoint and indexed directly by `i` (`out[i]`, `out[i].x`, `mat[i, j]`); read-only containers allow arbitrary indices (stencils).
- **Outlining & fault-safe thread pool:** `codegen.py` outlines the loop body into an internal worker function dispatched via `pa_parallel_for()` over a lazy-initialized persistent `pthread`/Win32 pool (defaults to CPU core count `1..64`, override via `PA_NUM_THREADS`). Each worker chunk runs inside `PaGuard` (`setjmp` + TLS RAII unwind), freeing thread-private `Vec`/`String` buffers per iteration and safely re-raising any worker fault on the calling thread.
