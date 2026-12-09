# Pa Benchmarks

Reproducible benchmark suites for Pa (`pac build --shared --mode prod`, LLVM `-O2`).

## 1. Zero-Copy Boundary & High-Frequency Call Benchmark (`zero_copy_bench.py`)

Measures cross-boundary data transfer overhead and small-payload high-frequency call latency between Python and native code:

1. **10M-Float Cross-Boundary Zero-Copy Scan** (`80,000,000 B = 76.29 MiB`):
   - **Pa (`--shared`, `span[float]` via CPython Buffer Protocol / `PyBUF_READ` view)**: binds raw pointer + length directly (`0 B` inbound copy).
   - **List / Sequence Unbox + Copy baselines** (C `-O2` extension): simulates conventional `list[float]` / `Vec<f64>` FFI by allocating `malloc(76.29 MiB)` and unboxing every `PyObject*` via `PyFloat_AsDouble` before running the identical `-O2` loop.
   - **Pure Python**: iterates the same contiguous 10M-float `memoryview`.
   - Peak RSS is measured per isolated worker subprocess via `/proc/self/status` `VmHWM` on Linux (falling back to `ru_maxrss` on other OSes).
2. **100k × 128-Float High-Frequency Stateful Calls**:
   - Calls a branching `if`/`elif`/`else` soft-clipping + running-drawdown filter 100,000 times on 128-element `float64` frames.
   - Compares **Pa (`--shared`)** vs **NumPy** (fully vectorized `np.where` + `np.cumsum` + `np.maximum.accumulate`) vs **Pure Python** (`list[float]`).

### Reproduce

```bash
python benchmarks/zero_copy_bench.py --mode prod --runs 3
```

Optional JSON export:

```bash
python benchmarks/zero_copy_bench.py --mode prod --runs 3 --json /tmp/zero_copy_results.json
```

### Reference Results (Linux x86-64, Python 3.12.16, NumPy 2.5.5, `--mode prod`, 3× median)

#### 10M-Float Cross-Boundary Zero-Copy Scan (`76.29 MiB` raw payload)

| Implementation | Total Time | vs Pa | Peak RSS (`VmHWM`) | Boundary Copy |
| :--- | ---: | ---: | ---: | ---: |
| **Pa (`--shared`, `span[float]` zero-copy)** | **19.52 ms** | **1.0×** | **95.07 MB** | **0 B** |
| List Unbox + Copy (`list[float]` → `malloc`) | 108.60 ms | 5.6× slower | 481.14 MB | 76.29 MB |
| Seq Unbox + Copy (buffer → `malloc`) | 273.78 ms | 14.0× slower | 171.35 MB | 76.29 MB |
| Pure Python (`for x in memoryview`) | 866.98 ms | 44.4× slower | 95.04 MB | 0 B |

#### 100k × 128-Float High-Frequency Stateful Calls (`if`/`elif`/`else` + drawdown)

| Implementation | Total Time | vs Pa | Mean Latency |
| :--- | ---: | ---: | ---: |
| **Pa (`--shared`, `span[float]`)** | **88.87 ms** | **1.0×** | **888.7 ns/call** |
| Pure Python (`list[float]`) | 1,584.23 ms | 17.8× slower | 15,842.3 ns/call |
| NumPy 2.5 (vectorized `np.where` + `cumsum`) | 3,487.19 ms | 39.2× slower | 34,871.9 ns/call |

All implementations are differential-verified against one another (`Δ < 1e-9`) before timing.

---

## 2. `.pa → .paw` Interop & End-to-End Pipeline Benchmark (`paw_interop_bench.py`)

Measures `.pa → .paw` zero-copy interoperability (`PaBuffer` via DLPack v1.0 / `PyBUF_READ`) and batched ecosystem pipelines (`pac build --mode prod`, `PA_DEEP_CHECKS=0`):

1. **Workload A — 10M-Float `.pa → NumPy` Zero-Copy Percentile (`80,000,000 B = 76.29 MiB`)**:
   - `.pa` natively allocates and fills `10,000,000` `float64` values, then passes the contiguous buffer into `.paw` to compute `np.percentile(arr, 95.0)`:
     - **Pa Zero-Copy (`PaBuffer → np.from_dlpack`)**: read-only zero-copy DLPack view (`arr.ctypes.data == xs.ptr`, `0 B` boundary copy).
     - **Buffer Deep-Copy Baseline (`memcpy 76.29 MB`)**: `np.from_dlpack(xs, copy=True)` simulating a full `76.29 MiB` boundary deep copy before percentile.
     - **Sequence Boxing Baseline (`PyList → np.asarray`)**: compiled C `-O2` helper boxing the 10M native `float64`s into a Python `list[float]`, then `np.asarray(py_list)` and `np.percentile`.
2. **Workload B — 1M-Record End-to-End Pipeline (`.pa` Filter → NumPy Quantiles → SQLite Batch)**:
   - Follows the `.paw` batching principle (single crossing, never calling `.paw` inside a loop): filters and calibrates `1,000,000` stateful telemetry records (`114,492` valid rows), passes `ids: span[i64]` & `scores: span[f64]` zero-copy to `.paw`, computes `p50`/`p95`/`p99` via `np.from_dlpack`, and batch-inserts all valid rows into an in-memory SQLite database in a single transaction (`executemany` over `memoryview`).
   - Compares **Pa (`.pa` + `.paw` NumPy/SQLite)** vs **Pure Python (`list` + NumPy + SQLite)** on end-to-end latency and isolated Peak RSS (`VmHWM`).

### Reproduce

```bash
python benchmarks/paw_interop_bench.py --mode prod --runs 3
```

Optional JSON export:

```bash
python benchmarks/paw_interop_bench.py --mode prod --runs 3 --json /tmp/paw_interop_results.json
```

### Reference Results (Linux x86-64, Python 3.12.16, NumPy 2.5.5, SQLite 3.53.1, `--mode prod`, 3× median)

#### Workload A: 10M-Float `.pa → NumPy` Zero-Copy Percentile (`76.29 MiB` payload, `p95 = 449.952066`)

| Implementation | Total Time | vs Pa | Boundary + p95 | Peak RSS (`VmHWM`) | Boundary Extra Copy |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **Pa Zero-Copy (`PaBuffer → np.from_dlpack`)** | **175.25 ms** | **1.0×** | 84.52 ms | **186.78 MB** | **0 B** |
| Buffer Deep-Copy Baseline (`memcpy 76.29 MB`) | 226.08 ms | 1.3× slower | 133.21 ms | 262.96 MB | 76.29 MB |
| Sequence Boxing Baseline (`PyList → np.asarray`) | 1,100.58 ms | 6.3× slower | 1,008.58 ms | 645.59 MB | 76.29 MB + PyList |

#### Workload B: 1M-Record End-to-End Pipeline (`.pa` Filter → NumPy Quantiles → SQLite Batch, `114,492` valid rows)

| Implementation | Total Time | vs Pa | Filter/Transform | NumPy Quantiles | SQLite Batch | Peak RSS (`VmHWM`) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **Pa (`.pa` + `.paw` NumPy/SQLite)** | **119.53 ms** | **1.0×** | 19.62 ms | 2.56 ms | 97.45 ms | **39.73 MB** |
| Pure Python (`list` + NumPy + SQLite) | 495.03 ms | 4.1× slower | 402.26 ms | 7.90 ms | 85.10 ms | 51.13 MB |

All implementations are differential-verified (exact row count & ID sum; `Δ < 1e-9` across all quantiles and floating-point sums).

---

## 3. Token Efficiency & E2E LLM Benchmark (`token_bench/`)

See [token_bench/README.md](token_bench/README.md) for the full Phase 1 static token density and Phase 2 strictly symmetric 5-group end-to-end LLM self-healing benchmark (`v6_fair`) comparing Pa, Rust + PyO3, and Cython across 6 native Python extension tasks (`t1`–`t6`):

- **Static Deliverable (`o200k`)**: Pa `7,287` tok (`94.6×` geomean speedup, `68.1 KB` avg `.so`) vs Cython `8,153` tok (`1,212.5 KB`) vs Rust + PyO3 `9,213` tok (`542.3 KB`).
- **E2E v6 Fair 5-Group (`low -> medium`, symmetric ~430–525 tok skills)**: Pa achieves **5/6 Pass@1** (**0** type/borrow/syntax errors; sole retry is `PA_E060` 90-line split), **lowest generated code tokens** (`9,242` vs `9,476` Skill Cython / `10,514` Skill Rust / `11,391` Bare Rust) and **lowest non-thinking output** (`11,024` vs `12,079` / `13,233`).

---

## 4. Self-Hosted `pac_mini` Default `--native` Fast-Path Benchmark (`native_cli_bench.py`)

Measures end-to-end compilation latency and isolated Peak RSS (`/usr/bin/time -f %M`) for the default POSIX `--native` CLI fast path (`pac_mini` zero-libc `--backend fast` vs `--mode prod` LLVM `-O2` vs `--python-backend`) and full multi-module self-hosting (`Gen 2 == Gen 3` bit-for-bit fixed-point verification).

### Reproduce

```bash
python benchmarks/native_cli_bench.py --runs 3
```

Optional JSON export:

```bash
python benchmarks/native_cli_bench.py --runs 3 --json /tmp/native_cli_results.json
```

### Reference Results (Linux x86-64, Python 3.12.16, 3× median)

#### Single-File Compile (`hello.pa`)

| Invocation | Median Compile Time | vs `--python-backend` | Peak RSS | Notes |
| :--- | ---: | ---: | ---: | :--- |
| **`pac_mini build --backend fast` (direct)** | **5.3 ms** | **86.3× faster** | **7.87 MB** | Zero Python, zero `libc`, static ELF64 |
| **`pac build` (default `--native` → fast)** | **126.4 ms** | **3.6× faster** | **21.45 MB** | Default CLI path (includes ~120 ms Python CLI startup) |
| `pac build --mode prod` (`--native` → LLVM `-O2`) | 501.8 ms | 0.9× | 87.86 MB | Bundled LLVM / `clang` / `llvmlite` `-O2` |
| `pac build --python-backend --mode dev` | 457.2 ms | 1.0× | 90.17 MB | Reference Python frontend + LLVM backend |

#### Full Self-Hosting Compiler (`bootstrap/pac_mini.pa`, 48–52 `.pa` modules, `Gen 2 == Gen 3`)

| Workload | Median Time | Peak RSS | Fixed Point |
| :--- | ---: | ---: | :--- |
| `pac_mini check` (Stage 21–22 48–49 modules / 52 modules) | 382.6–428.2 ms | **70.9–75.0 MB** | — |
| `pac_mini build --backend fast` (48–49 modules / 52 modules) | 561.4–609.0 ms | **87.5–99.6 MB** (`< 100 MB`) | **Bit-exact (`Gen 2 == Gen 3`)** |
| LLVM-built `pac_mini` (`--mode prod`, 49 modules `check` / `self-host`) | 249.2 ms / 401.3 ms | **27.1 MB / 30.4 MB** | **Bit-exact (`Gen 2 == Gen 3`)** |
