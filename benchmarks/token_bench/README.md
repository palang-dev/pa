# Pa Token Efficiency Benchmark Suite (`token_bench`)

Empirical comparison of **Pure Python**, **Pa (`--shared --mode prod`)**, **Cython (`-O3`, `.pyx + setup.py`)**, and **Rust + PyO3 (`lib.rs + Cargo.toml`)** across 6 real-world native Python extension tasks (`t1_levenshtein_batch`, `t2_utm_convert`, `t3_crc32_sha256`, `t4_csv_scanner`, `t5_sliding_window`, `t6_raytracer`).

## Reproduce

```bash
# Phase 1: Static deliverable tokens, differential verification, runtime & Prompt Cache model
/home/soso/pa/.venv/bin/python benchmarks/token_bench/run_bench.py

# Phase 2: End-to-end LLM generation + multi-turn compile/verify self-healing (via agy)
/home/soso/pa/.venv/bin/python benchmarks/token_bench/run_e2e_llm_bench.py \
  --model gemini-4-neon-medium --pa-prefix core --max-rounds 5 --workers 4
```

## Evolution & Fair Multi-Matrix Comparison (All 6 Tasks)

### Matrix A — 100% Same Model (`gemini-4-neon-medium` on every turn, zero tier asymmetry)

| Group | Prefix | Pass@1 / Final | Rounds | Real Output (incl. Thinking) | Cum. Generated Code | Warm Skill Cost | Steady-State Weighted Cost | Est. USD (6 tasks) | vs Rust+PyO3 |
| --- | ---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Pa **v1** (original `llms.txt` + strict 40/8/3) | 3,962 | 4/6 · 6/6 | 9 | 102,830 | 17,158 | 3,566 | 522,658 | $1.5680 | +52.8% |
| Pa **v2** (Scheme B + updated `llms.txt`) | 4,361 | 6/6 · 6/6 | 6 | 70,485 | 10,420 | 2,617 | 357,570 | $1.0727 | +4.6% |
| **Pa v5 (449-tok Core + 7-Pass `--fix --compact` + Diff)** | **449** | **6/6 · 6/6** | **6** | **68,994** (`-32.9%`) | **7,877** (`-35.8%` vs Rust) | **269** (0.08%) | **347,836** | **$1.0435** | **+1.7% (parity)** |
| Rust + PyO3 (`lib.rs + Cargo.toml`, 0-shot) | 0 | 6/6 · 6/6 | 6 | 67,873 | 12,276 | 0 | 341,962 | $1.0259 | 0.0% |
| Cython (`.pyx + setup.py`, 0-shot) | 0 | 5/6 · 6/6 | 7 | 64,807 | 13,686 | 0 | 327,852 | $0.9836 | -4.1% |

### Matrix B — Symmetric Skill Baseline (`gemini-4-neon-low` draft → `gemini-4-neon-medium` repair, 4 Groups)

| Group | Static Skill | Pass@1 / Final | Rounds | Real Output (incl. Thinking) | Thinking Tokens | Cum. Generated Code | Compiler Error Tokens | Steady-State Weighted Cost | Est. USD (6 tasks) | vs Bare Rust |
| --- | ---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Rust + PyO3 (**Skill-Assisted**, `rust_pyo3_fast.md` + Diff) | 448 | 5/6 · 6/6 | 7 | **25,638** | **12,087** | 10,801 | 617 | **131,855** | **$0.3956** | -40.7% |
| Cython (Bare 0-shot) | 0 | 6/6 · 6/6 | 6 | 25,879 | 13,867 | 10,247 | 0 | 131,992 | $0.3960 | -40.7% |
| **Pa v5 (Skill-Assisted, `core_cheatsheet.md` + 7-Pass `--fix --compact` + Diff)** | **449** | 3/6 · **6/6** | 9 | 35,708 (`-65.3%` vs v1) | 26,253 | **7,850** (**-27.3% vs Skill Rust / -42.2% vs Bare Rust**) | **152** (**-75.4% vs Skill Rust**) | 182,318 | $0.5470 | **-18.0%** |
| Rust + PyO3 (Bare 0-shot, default dev baseline) | 0 | 5/6 · 6/6 | 7 | 43,933 | 26,914 | 13,582 | 48 | 222,426 | $0.6673 | 0.0% |

> **Symmetric Control Insight**: Giving Rust+PyO3 an equally compact 448-token skill (`benchmarks/token_bench/skills/rust_pyo3_fast.md`) + `SEARCH/REPLACE` patches cuts Rust's own cost by `-40.7%` by halving `thinking_tokens` (`26.9k → 12.1k`) thanks to Rust's massive pretraining prior. Even under strictly symmetric skills, **Pa still produces 27.3% fewer generated code tokens (`7,850` vs `10,801`), 75.4% fewer error tokens (`152` vs `617`), zero `unsafe` FFI, and 15× smaller `.so` binaries (`37 KB` vs `542 KB`)** — the remaining `$0.15` total-bill gap across 6 tasks is 100% attributable to pretraining unfamiliarity (`+14.2k` `thinking_tokens`).

### Matrix C — Pure `gemini-4-neon-low` Stress Test (No `medium` Escalation)

| Group | `t1`–`t5` Pass@1 | `t1`–`t5` Output Tokens | `t6_raytracer` (220L 3D) | Overall Final Pass | Takeaway |
| --- | :---: | ---: | :---: | :---: | --- |
| **Pa v5 (Pure `low`)** | **5/5 (100%, 0 err)** | 24,717 (`t1`/`t2`/`t5` beat Rust!) | FAIL (5rd, runtime pixel bug) | 5/6 | `low` nails 50–150L kernels; complex runtime debugging needs `medium` escalation |
| Rust + PyO3 (Pure `low`) | 4/5 (604 err) | 22,642 | PASS (1rd) | 6/6 | Strong pretraining prior on pure `low`, higher code tokens (`11,275`) |
| Cython (Pure `low`) | 5/5 | 20,557 | PASS (1rd) | 6/6 | Fast on pure `low`, larger `.so` (1.2 MB) & `setup.py` glue |

## Reports & Artifacts

- Phase 1 (Static Token Density, Speedup & Prompt Cache Model): [results/static_report.md](results/static_report.md) · [results/static_results.json](results/static_results.json)
- Phase 2 Matrix A (`medium` v5): [results/e2e_report.md](results/e2e_report.md) · [results/e2e_results.json](results/e2e_results.json)
- Phase 2 Matrix B (Symmetric 4-Group Skill Baseline): [results/e2e_report_v5_symmetric.md](results/e2e_report_v5_symmetric.md) · [results/e2e_results_v5_symmetric.json](results/e2e_results_v5_symmetric.json)
- Phase 2 Matrix B (Prior `v4`/`v5` tiered archives): [results/e2e_report_v4_tiered.md](results/e2e_report_v4_tiered.md) · [results/e2e_report_v5_tiered.md](results/e2e_report_v5_tiered.md)
- Phase 2 Matrix C (Pure `low` v5): [results/e2e_report_v5_pure_low.md](results/e2e_report_v5_pure_low.md) · [results/e2e_results_v5_pure_low.json](results/e2e_results_v5_pure_low.json)
- Archived Baselines: `results/e2e_baseline_v1.json`, `results/e2e_v2_results.json`, `results/e2e_v3_results.json`
