---
slug: architecture-paw
title: The .paw Boundary
short_title: The .paw Boundary
description: How the Pa Programming Language (palang) crosses into Python: typed .paw signatures, zero-copy buffer views, boundary customs, security audit, and runtime footprint.
order: 3
---

## 07 · The `.paw` boundary {#paw}

> **TL;DR:** `.paw` modules let native `.pa` code call any Python library (NumPy, Pandas, PIL, requests) through a static C-like header: buffers enter Python as zero-copy read-only `memoryview`s and return as RAII-owned `Vec[T]` copies, guarded by bidirectional customs and static security audits.

```paw title="data_fetcher.paw (Crossing zone · CPython)"
import numpy as np

def fetch_series(n: i32, seed: i32) -> Vec[f64]:
    rng = np.random.default_rng(seed)
    return np.cumsum(rng.normal(0.0, 1.0, int(n)))    # fast-path C-buffer -> RAII Vec

def percentile(arr: span[f64], q: f64) -> f64:
    view = np.frombuffer(arr, dtype=np.float64)       # zero-copy read-only view
    return float(np.percentile(view, q))
```

### At-a-glance data flow {#paw-dataflow}

| Direction | Pa Type | Python Side | Copy & Ownership | Boundary Customs |
| :--- | :--- | :--- | :--- | :--- |
| In (`.pa` -> `.paw`) | `int`, `uint`, `float`, `bool`, `int32`, `uint8`, `uint32`, `float32` | `int` / `float` / `bool` | Boxed value copy | Rejects `NaN`/`Inf` (unless `@allow_nan`); narrow int `OverflowError` guard |
| In (`.pa` -> `.paw`) | `str_view` / `String` | `str` | Strict UTF-8 decode copy | `len >= 0`, non-NULL pointer, strict UTF-8 |
| In (`.pa` -> `.paw`) | `span[T]`, `Vec[T]`, `list[T, N]` | read-only `memoryview` | **Zero-copy** (borrows Pa memory) | `len >= 0`, non-NULL; **dev**: element-wise `NaN`/`Inf` scan on floats |
| Out (`.paw` -> `.pa`) | `void` | `None` | — | Must return `None` (any other object faults) |
| Out (`.paw` -> `.pa`) | `int`, `uint`, `float`, `bool`, `int32`, `uint8`, `uint32`, `float32` | `int` / `float` / `bool` / `np.bool_` | Unboxed value copy | Rejects `None`, type drift (`bool` != `int` != `float`), width overflow, `NaN`/`Inf` |
| Out (`.paw` -> `.pa`) | `Vec[T]` (text via `Vec[uint8]`) | `ndarray` / `array` / `bytes` / `list` | **RAII-owned copy** (`malloc` + `memcpy`) | Buffer format & `itemsize` check (or sequence element checks); **dev**: float `NaN`/`Inf` scan |

### Inbound & outbound marshaling (`runtime_bridge.c`) {#paw-marshaling}

When `infer.py` sees `import x` and `x.paw` exists, it parses only the public function signatures as a static header. At codegen time, each call emits a marshaling stub into `pa_call_paw()` in `runtime_bridge.c`:

:::cards cols=2
- **Inbound (`PA_TO_PY_IN` · `.pa` -> `.paw`)** — Pre-flight customs (`check_out`) verify finite floats (unless `@allow_nan`), non-negative lengths, and non-NULL pointers (plus element-wise `NaN`/`Inf` scan in `--mode dev`). Contiguous containers wrap via `PyMemoryView_FromMemory(..., PyBUF_READ)` + `.cast()` (`i/q/B/I/Q/f/d/?`) so `np.frombuffer(arr, ...)` reads Pa memory with zero copy. Strings decode as strict UTF-8; scalars box directly.
- **Outbound (`PY_TO_PA_OUT` · `.paw` -> `.pa`)** — Strict unboxing catches Python exceptions, rejects `None` for non-`void`, blocks `bool`/`int`/`float` drift, enforces width bounds, and blocks `NaN`/`Inf`. C-contiguous buffers (`ndarray`, `array.array`, `bytes`, `memoryview`) validate format & `itemsize` via `PyObject_GetBuffer` and copy once (`malloc` + `memcpy`) into an RAII-owned `Vec[T]`. Plain `list`/`tuple` falls back to `PySequence_Fast` with per-element validation.
:::

### Fault isolation, security audit & embedding {#paw-security}

- **Fault reporting & isolation:** Any violation or Python exception writes `pa_boundary_fault.json`. In `dev` mode it includes a replayable `in_payload_snapshot` (up to 1024 buffer elements); in `prod` mode raw values are redacted by default (`snapshot_redacted: true`; set `PA_FAULT_SNAPSHOT=1` for 16-element truncated snapshots). Executables exit with code **70**; `--shared` libraries release the GIL, unwind local RAII allocations, and `longjmp` cleanly back to the host.
- **Static security audit (`PA_E091` / `PA_W002`):** `paw.py` blocks `eval`/`exec`/`compile`/`__import__`, `os.system`/`os.popen`, `subprocess(..., shell=True)`, `pickle`/`marshal`/`shelve`, and unsafe `yaml.load` unless `--allow-unsafe` is passed, and warns on `subprocess`/`ctypes` imports.
- **Embedded & relocatable:** Imported `.paw` sources are embedded directly into the binary (runtime `__file__` is `<embedded>/<name>.paw`; override with `PA_PATH`). Pure-native binaries with no `.paw` link no Python at all.

### Runtime footprint & isolation (Peak RSS) {#paw-footprint}

Pure-native `.pa` binaries link zero `libpython` and run in a **2–3 MB** resident footprint. Importing a `.paw` bridge that loads PIL (~25 MB) or NumPy (~38 MB) raises RSS to **20–38 MB** — that baseline comes from the on-demand embedded CPython runtime and third-party C extensions, not from Pa's native runtime.

| Example (Linux x86-64) | Pure-Native Pa RSS | Pa + `.paw` RSS | Reference Equivalent RSS |
| :--- | :--- | :--- | :--- |
| `pipeline_demo` (NumPy) | n/a (uses NumPy RNG) | **38.57 MB** | 41.79 MB (CPython) |
| `hashlib_pa` (stdlib verify) | **2.67 MB** | **19.86 MB** | ~21.1 MB (CPython) |
| `raytracer` (PIL PNG save) | **2.10 MB** | **27.28 MB** | 4.25 MB (`g++ -O2`, no PIL) |

> **Engineering best practice:** For ultra-lightweight CLIs, edge workers, or high-concurrency micro-processes (2–3 MB RSS), stay pure-native with zero `.paw` imports. When you need NumPy/PIL/ecosystem libraries, keep large intermediate arrays in Pa's flat `Vec[T]` and cross `.paw` only at the final I/O or export step.
