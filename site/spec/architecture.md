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
