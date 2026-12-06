# Pa Architecture & Specification

> Pa Programming Language (palang) architecture and engineering specification: two-zone .pa/.paw model, contiguous RAII memory, @parallel loops, LLVM compiler pipeline, and AI diagnostics.

- Canonical HTML: https://palang.dev/architecture.html
- Raw Markdown: https://palang.dev/spec/architecture.md
- Version: 0.1.2

> **TL;DR:** The **Pa Programming Language (palang)** is inspired by Python and 100% Python-syntax compatible — written by AI, auditable by humans. Pa (`.pa`) compiles zero-annotation Python syntax into contiguous C++-style memory with deterministic RAII, zero GC, and LLVM machine code, while crossing into the Python ecosystem through typed, checked, replayable `.paw` modules.

### System architecture at a glance

```text
+-------------------------------+      zero-copy memoryview      +---------------------------+      CPython calls      +---------------------------+
| NATIVE ZONE (*.pa -> LLVM -O2)| -----------------------------> | BOUNDARY CUSTOMS (.paw)   | ----------------------> | CROSSING ZONE (*.paw)     |
| • Zero-annotation Python      |                                | • Static In -> Out header |                         | • NumPy, Pandas, PIL, ... |
| • Contiguous Stack / RAII Vec | <----------------------------- | • NaN/Inf & bounds checks | <---------------------- | • Stateless adapters      |
| • @parallel pool · 0 GC       |      RAII-owned Vec memcpy     | • PA_E091 audit · JSON    |     strict unboxing     | • Batch outside loops     |
+-------------------------------+                                +---------------------------+                         +---------------------------+
  Optional thin host (*.py): FastAPI / Flask / Streamlit imports compiled @export .so/.pyd (--shared --abi3, setjmp-guarded)
```

### Mental model in four rules

- **Native host (`.pa`)** — Owns `main()`, control flow, structs, and hot compute. Compiles to native LLVM `-O2` binaries (2–3 MB RSS) or `--shared` Python extensions with zero GC.
- **Typed crossing (`.paw`)** — Stateless Python adapters for NumPy, Pandas, PIL, or HTTP. Static `In -> Out` headers enforce zero-copy views in, RAII copies out, and static security audits (`PA_E091`).
- **Predictable memory** — Assignment deep-copies; function calls borrow read-only by default; mutation requires explicit `mut(x)` at the call site (`PA_E050`). No aliasing (`PA_E089`), no dangling spans (`PA_E041`).
- **AI-native repair loop** — `pac check --ai-diagnostic` emits self-contained JSON repair tickets with causal chains and deterministic patches for every `PA_E***` / `PA_W***` rule.

### Three-stage memory flow across the boundary

Zero-copy pointer binding at the boundary and flat register/stack execution inside the loop explain both Pa's bulk buffer throughput and its sub-microsecond call latency (see [Zero-Copy Benchmarks](https://palang.dev/#zero-copy-bench)):

| Compute Stage | Dynamic Containers / Conventional FFI (`Vec<T>`) | Vectorized & External Array Bridges | **Pa (`.pa` + `.paw` / `@export`)** |
| :--- | :--- | :--- | :--- |
| **1. Inbound** | **Full deep copy & unboxing:** unboxes each `PyObject*` element-by-element and `malloc`s a fresh native buffer | **Conditional zero-copy:** non-contiguous slices or string/object lists fall back to copying, with per-call dynamic guard & dispatch overhead | **Zero-copy physical view (`span[T]`):** binds contiguous `ndarray` / tensor pointers in-place (read-only or mutable) via Python Buffer Protocol, DLPack, or `__array_interface__` (`0 B` copy); jagged data flattens statically to CSR (`Vec[Vec[T]]`) |
| **2. Compute** | **Pointer chasing & object bloat:** every element carries a `PyObject*` header and reference count | **Intermediate array round-trip tax:** branch-heavy `if`/`else` filters or state machines materialize multiple temporary arrays | **In-place register & stack compute:** loop state lives in registers, bounded containers stay on the stack (`[N x T]` / `StackVec`), zero `malloc`, zero GC |
| **3. Outbound** | **Full re-boxing:** allocates new `PyObject*` wrappers per element into a Python list | **Framework wrapper construction:** builds tensor / ndarray metadata wrappers on every return | **Zero-copy ownership move (`@export -> Vec[T]` / `Vec[Vec[T]]`):** exposes `PaBuffer` / `PaCSR` directly to NumPy/PyTorch/JAX via Buffer Protocol, `__array_interface__` v3, and DLPack v0.8/v1.0 (refcount-pinned, `0 B` copy); `.paw` returns copy once into an independent RAII `Vec[T]` |

- **10M-element contiguous buffers straight into native loops:** `span[float]` binds the underlying buffer pointer with zero inbound copy (`0 B`), feeding data in-place directly into LLVM `-O2` register loops.
- **Branch-heavy and stateful hot loops:** Complex `if`/`else` filters and state machines execute in a single flat stack/register loop with zero intermediate array allocations or dispatch tax.
- **Zero-lifetime borrow contracts:** Parameters borrow read-only by default (`const T&`); in-place mutation only requires explicit `mut(xs)` at the call site (`PA_E050`) — no `'a` lifetimes, GIL tokens, or `unsafe` casts.
