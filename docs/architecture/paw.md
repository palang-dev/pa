---
slug: architecture-paw
title: The .paw Boundary
short_title: The .paw Boundary
description: How the Pa Programming Language (palang) crosses into Python and NumPy/AI ecosystems: bidirectional zero-copy Buffer Protocol, __array_interface__ v3, and DLPack v0.8/v1.0 interop (PaBuffer/PaCSR), typed .paw signatures, customs, and runtime footprint.
order: 3
---

## 07 · The `.paw` boundary {#paw}

> **TL;DR:** Pa provides bidirectional zero-copy memory interop with NumPy and the Python/AI ecosystem via **Python Buffer Protocol**, **`__array_interface__` v3**, and **DLPack v0.8/v1.0** (`runtime_interop.h`): `--shared` `@export` modules take over contiguous `ndarray`/tensor pointers in-place via `span[T]` and hand computed flat `Vec[T]` / CSR `Vec[Vec[T]]` buffers back zero-copy as refcount-pinned `PaBuffer` / `PaCSR` objects, while `.paw` bridges let standalone `.pa` binaries call any Python library through typed, audited headers.

```paw title="data_fetcher.paw (Crossing zone · CPython)"
import numpy as np

def fetch_series(n: i32, seed: i32) -> Vec[f64]:
    rng = np.random.default_rng(seed)
    return np.cumsum(rng.normal(0.0, 1.0, int(n)))    # C-buffer / DLPack -> RAII Vec

def percentile(arr: span[f64], q: f64) -> f64:
    view = np.asarray(arr)                            # zero-copy read-only view (Buffer / __array_interface__ / DLPack)
    return float(np.percentile(view, q))
```

### Bidirectional zero-copy interop (`--shared` / `@export` & `runtime_interop.h`) {#paw-zero-copy}

Compiled `--shared` (and `--abi3`, `Py_LIMITED_API >= 0x030B0000`) extensions link `runtime_interop.h` for zero-copy two-way memory exchange with NumPy, PyTorch, JAX, and standard Python buffers:

| Direction | Pa Signature | Python / AI Side | Protocol & Ownership |
| :--- | :--- | :--- | :--- |
| Python -> Pa (read or in-place write) | `span[T]` (`f64`, `f32`, `i64`, `i32`, `u8`, `u32`, `u64`, `bool`) | 1D/N-D C-contiguous `np.ndarray`, `PaBuffer`, `memoryview`, `array`, PyTorch/JAX CPU tensor | **Zero-copy borrow / in-place takeover**: tries Buffer Protocol first, then **DLPack** (`kDLCPU`), then **`__array_interface__` v3**. Enforces writable checks for mutated spans, dtype/endianness/C-contiguity, and cross-protocol overlap rejection. |
| Pa -> Python (flat 1D array) | `@export ... -> Vec[T]` | `PaBuffer` (`np.asarray(b)`, `np.from_dlpack(b)`, `memoryview(b)`, `b.to_numpy(shape=...)`) | **Zero-copy ownership move**: moves Pa's `malloc` pointer directly into `PaBuffer`; implements Buffer Protocol, `__array_interface__` v3, and DLPack v0.8/v1.0 (GIL-safe `deleter`). Memory stays pinned while any view/tensor lives and frees on GC. |
| Pa -> Python (flattened ragged 2D) | `@export ... -> Vec[Vec[T]]` | `PaCSR` (`.data: PaBuffer[T]`, `.offsets`/`.indptr: PaBuffer[i64]`, `csr[i]`, `.to_numpy()`) | **Zero-copy CSR move**: hands Pa's statically flattened CSR `data` and `offsets` pointers straight to NumPy/SciPy/PyG without copying or re-boxing. |

```pa title="zero_copy_kernel.pa (@export --shared)"
@export
def scale_inplace(xs: span[f64], factor: f64) -> void:
    for i in range(len(xs)):
        xs[i] = xs[i] * factor

@export
@parallel
def transform_out(xs: span[f64], bias: f64) -> Vec[f64]:
    out = [0.0] * len(xs)
    for i in range(len(xs)):
        out[i] = xs[i] * 2.0 + bias
    return out
```

### At-a-glance `.paw` data flow {#paw-dataflow}

| Direction | Pa Type | Python Side | Copy & Ownership | Boundary Customs |
| :--- | :--- | :--- | :--- | :--- |
| In (`.pa` -> `.paw`) | `int`, `uint`, `float`, `bool`, `int32`, `uint8`, `uint32`, `float32` | `int` / `float` / `bool` | Boxed value copy | Rejects `NaN`/`Inf` (unless `@allow_nan`); narrow int `OverflowError` guard |
| In (`.pa` -> `.paw`) | `str_view` / `String` | `str` | Strict UTF-8 decode copy | `len >= 0`, non-NULL pointer, strict UTF-8 |
| In (`.pa` -> `.paw`) | `span[T]`, `Vec[T]`, `list[T, N]` | read-only `PaBuffer` (Buffer / `__array_interface__` / DLPack) | **Zero-copy** (borrows Pa memory; invalidated on return) | `len >= 0`, non-NULL; **dev**: element-wise `NaN`/`Inf` scan on floats |
| Out (`.paw` -> `.pa`) | `void` | `None` | — | Must return `None` (any other object faults) |
| Out (`.paw` -> `.pa`) | `int`, `uint`, `float`, `bool`, `int32`, `uint8`, `uint32`, `float32` | `int` / `float` / `bool` / `np.bool_` | Unboxed value copy | Rejects `None`, type drift (`bool` != `int` != `float`), width overflow, `NaN`/`Inf` |
| Out (`.paw` -> `.pa`) | `Vec[T]` (text via `Vec[uint8]`) | `ndarray` / DLPack / `__array_interface__` / `array` / `bytes` / `list` | **RAII-owned copy** (`malloc` + `memcpy`) | 3-protocol buffer format & `itemsize` check (or sequence checks); **dev**: float `NaN`/`Inf` scan |

### Inbound & outbound marshaling (`runtime_bridge.c` & `runtime_interop.h`) {#paw-marshaling}

When `infer.py` sees `import x` and `x.paw` exists, it parses only the public function signatures as a static header. At codegen time, each call emits a marshaling stub into `pa_call_paw()` in `runtime_bridge.c`:

:::cards cols=2
- **Inbound (`PA_TO_PY_IN` · `.pa` -> `.paw`)** — Pre-flight customs (`check_out`) verify finite floats (unless `@allow_nan`), non-negative lengths, and non-NULL pointers (plus element-wise `NaN`/`Inf` scan in `--mode dev`). Contiguous containers wrap in a borrowed read-only `PaBuffer` exposing Buffer Protocol, `__array_interface__` v3, and DLPack v1.0 (`READ_ONLY`) so `np.asarray(arr)`, `np.frombuffer(arr, ...)`, and `np.from_dlpack(arr)` read Pa memory with zero copy; the view is invalidated on return.
- **Outbound (`PY_TO_PA_OUT` · `.paw` -> `.pa`)** — Strict unboxing catches Python exceptions, rejects `None` for non-`void`, blocks `bool`/`int`/`float` drift, enforces width bounds, and blocks `NaN`/`Inf`. C-contiguous buffers (`ndarray`, `PaBuffer`, `array.array`, `bytes`, `memoryview`), DLPack tensors, and `__array_interface__` objects validate via `_pa_acquire_span` and copy once (`malloc` + `memcpy`) into an RAII-owned `Vec[T]`. Plain `list`/`tuple` falls back to `PySequence_Fast`.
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
