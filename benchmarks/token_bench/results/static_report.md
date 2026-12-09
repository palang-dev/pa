# Static Token Efficiency & Native Delivery Benchmark (Phase 1)

> Environment: `Linux x86_64`, Python `3.12.16`, `pac 0.2.0`, `rustc 1.100.1 (20ddd0171 2026-11-25)`, Cython `3.3.2`, `tiktoken` (`o200k_base` & `cl100k_base`). Every implementation passed automated differential verification.

## 1. Headline Summary (Sum Across All 6 Tasks)

| Implementation | Deliverable Tokens (`o200k`) | vs Pa | Deliverable (`cl100k`) | Source-Only (`o200k`) | Code-Only (`o200k`) | Total SLOC | Median Speedup vs Python | Avg `.so` Size |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Pure Python (Baseline) | 5,855 | 0.80× | 5,838 | 5,855 | 5,852 | 487 | 1.0× | — |
| **Pa (`--shared --mode prod`)** | 7,287 | 1.00× | 7,258 | 7,287 | 7,283 | 609 | 94.6× (geomean) | 68.1 KB |
| Cython (`-O3`, `.pyx + setup.py`) | 8,153 | 1.12× | 8,132 | 7,736 | 7,733 | 684 | 132.7× (geomean) | 1212.5 KB |
| Rust + PyO3 (`lib.rs + Cargo.toml`) | 9,213 | 1.26× | 9,189 | 8,813 | 8,765 | 873 | 117.8× (geomean) | 542.3 KB |
| Rust (Algorithm-Only, no PyO3/Cargo) | 6,685 | 0.92× | 6,662 | 6,685 | 6,685 | 639 | — | — |

## 2. Per-Task Deliverable Tokens (`o200k_base`)

| Task | Python | **Pa** | Cython (`.pyx+setup.py`) | Rust+PyO3 (`lib.rs+Cargo`) | Rust Algo-Only | Cython / Pa | Rust+PyO3 / Pa |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `t1_levenshtein_batch` | 435 | **494** | 834 | 960 | 532 | 1.69× | 1.94× |
| `t2_utm_convert` | 1,010 | **1,193** | 1,363 | 1,828 | 1,181 | 1.14× | 1.53× |
| `t3_crc32_sha256` | 1,021 | **1,471** | 1,648 | 1,524 | 1,226 | 1.12× | 1.04× |
| `t4_csv_scanner` | 762 | **769** | 836 | 1,006 | 715 | 1.09× | 1.31× |
| `t5_sliding_window` | 396 | **619** | 651 | 1,043 | 490 | 1.05× | 1.68× |
| `t6_raytracer` | 2,231 | **2,741** | 2,821 | 2,852 | 2,541 | 1.03× | 1.04× |

## 3. Per-Task Runtime (ms, 3× median) & Speedup vs Pure Python

| Task | Python (ms) | **Pa (ms)** | Cython (ms) | Rust+PyO3 (ms) | Pa Speedup | Cython Speedup | Rust Speedup |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `t1_levenshtein_batch` | 268.04 | **5.68** | 1.78 | 2.49 | **47.1×** | 150.7× | 107.7× |
| `t2_utm_convert` | 247.32 | **10.19** | 11.86 | 11.52 | **24.3×** | 20.9× | 21.5× |
| `t3_crc32_sha256` | 620.98 | **1.67** | 1.22 | 1.19 | **372.5×** | 509.9× | 519.7× |
| `t4_csv_scanner` | 182.40 | **1.91** | 1.22 | 1.24 | **95.6×** | 149.2× | 146.6× |
| `t5_sliding_window` | 1099.63 | **12.16** | 10.90 | 12.74 | **90.4×** | 100.8× | 86.3× |
| `t6_raytracer` | 1967.99 | **10.13** | 8.69 | 11.20 | **194.3×** | 226.5× | 175.7× |

## 4. Native Delivery Footprint & Build Time

| Task | Pa `.so` (KB) | Cython `.so` (KB) | Rust+PyO3 `.so` (KB) | Pa Build (s) | Cython Build (s) | Rust Build (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `t1_levenshtein_batch` | **66.0** | 1214.4 | 540.7 | 1.37 | 12.57 | 0.09 |
| `t2_utm_convert` | **70.2** | 1217.4 | 549.4 | 2.11 | 14.00 | 0.04 |
| `t3_crc32_sha256` | **78.2** | 1201.9 | 541.5 | 2.05 | 9.55 | 0.03 |
| `t4_csv_scanner` | **66.0** | 1194.1 | 537.3 | 1.52 | 10.51 | 0.05 |
| `t5_sliding_window` | **62.0** | 1200.4 | 541.9 | 1.50 | 11.26 | 0.03 |
| `t6_raytracer` | **66.0** | 1247.0 | 543.1 | 1.51 | 11.13 | 0.03 |

## 5. Prompt Cache (100% Hit) & Effective Billing Token Model

Static Pa skill/spec prefixes (`SKILL.md` / `llms.txt`) remain byte-identical across turns and tasks, achieving **100% Prompt Cache hits** after the first turn. Meanwhile, extra generated code and retry turns are billed as **uncacheable Output Tokens** (typically **4×–5×** base input price, i.e. **40×–50×** cached input price).

### 5.1 Pa Skill / Spec Prefix Sizes (`o200k_base`)

| Skill / Spec File | Bytes | Tokens (`o200k`) | Steady-State Cached Read Cost (`0.1×` weight) | Equivalent Output Tokens (`5×` weight) |
| --- | ---: | ---: | ---: | ---: |
| `skills/core_cheatsheet.md` | 1,670 | 524 | 52.4 weighted | 10.5 output tok |
| `skills/pa-py/SKILL.md` | 4,564 | 1,197 | 119.7 weighted | 23.9 output tok |
| `skills/py-to-pa/SKILL.md` | 2,176 | 568 | 56.8 weighted | 11.4 output tok |
| `site/llms.txt` | 20,456 | 5,743 | 574.3 weighted | 114.9 output tok |
| `skills/pa-coder/SKILL.md` | 3,187 | 911 | 91.1 weighted | 18.2 output tok |

### 5.2 Single-Shot Effective Billing Tokens (6 Tasks, Zero Retries Assumed)

Using standard API pricing weights (`Cached Input = 0.1×`, `Cache Write = 1.25×` once on Task 1, `Output = 5.0×`):

| Scenario (6 Tasks) | Output Tokens (`5.0×`) | Skill Cache Write (1×) | Skill Cache Read (100% Hit) | Total Weighted Tokens | vs Rust+PyO3 | Steady-State Per-Task Avg |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **Pa + `pa-py` Skill (100% Cache)** | 36,435 | 1,496 | 598 | **38,530** | -16.4% | 6,192 |
| **Pa + `py-to-pa` Skill (100% Cache)** | 36,435 | 710 | 284 | **37,429** | -18.7% | 6,129 |
| **Pa + full `llms.txt` (100% Cache)** | 36,435 | 7,179 | 2,872 | **46,485** | +0.9% | 6,647 |
| Cython (0-shot, `.pyx + setup.py`) | 40,765 | 0 | 0 | **40,765** | -11.5% | 6,794 |
| Rust + PyO3 (0-shot, `lib.rs + Cargo.toml`) | 46,065 | 0 | 0 | **46,065** | 0.0% | 7,678 |

- **Break-even vs Rust+PyO3 (even with ZERO Rust compile retries)**: steady-state Pa saves **1,031** weighted tokens/task (full `llms.txt` cached), paying off the one-time cache write in **~7.0 tasks** (or **< 1 task** with `pa-py` Skill).
- **Break-even vs Cython (with ZERO Cython compile retries)**: steady-state Pa saves **147** weighted tokens/task with full `llms.txt` cached (~**48.7 tasks** break-even; with `pa-py` Skill: **602** saved/task, ~**2.5 tasks**).
- **Phase 2 Amplification**: Any real compile/borrow-checker/nogil retry round adds uncached error logs + an entire extra `5.0×` Output turn, which further widens Pa's net cost advantage.

