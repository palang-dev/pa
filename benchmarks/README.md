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

## 2. Token Efficiency & E2E LLM Benchmark (`token_bench/`)

See [token_bench/README.md](token_bench/README.md) for the static token density and end-to-end LLM self-healing benchmark comparing Pa, Cython, and Rust + PyO3.
