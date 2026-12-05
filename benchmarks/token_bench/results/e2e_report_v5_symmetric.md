# Phase 2: End-to-End LLM Generation & Self-Healing Token Benchmark

> Model: `gemini-4-neon-low->gemini-4-neon-medium` (via `agy --output-format json`), Max Repair Rounds: `5`, Tasks: `6` (`t1`–`t6`), Performance Gate: `>= 10×` speedup vs Pure Python + automated differential verification. Pa group provided `skills/core_cheatsheet.md` (`449` tokens) + `pac check --fix --ai-diagnostic --compact` + on-demand `skills/rules/*.md`.

## 1. Headline Summary (All 6 Tasks Combined)

| Language | Pass@1 | Final Pass (<=5 rds) | Total Rounds | Real Output Tokens (incl. Thinking) | Thinking Tokens | Compiler Error Tokens | Cum. Generated Code | Steady-State Weighted Cost (100% Skill Cache) | vs Rust+PyO3 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Pa (`core_cheatsheet` + `--fix --compact`)** | 3/6 | 6/6 | 9 (1.50/task) | **35,708** | 26,253 | 152 | 7,850 | **182,318** | -18.0% |
| Rust + PyO3 (**Skill-Assisted**, `rust_pyo3_fast.md`) | 5/6 | 6/6 | 7 (1.17/task) | **25,638** | 12,087 | 617 | 10,801 | **131,855** | -40.7% |
| Rust + PyO3 (Bare 0-shot) | 5/6 | 6/6 | 7 (1.17/task) | **43,933** | 26,914 | 48 | 13,582 | **222,426** | 0.0% |
| Cython (Bare 0-shot) | 6/6 | 6/6 | 6 (1.00/task) | **25,879** | 13,867 | 0 | 10,247 | **131,992** | -40.7% |

## 2. Prompt Cache (100% Skill Hit) Cost Breakdown

Pricing weights: `Output (code + thinking) = 5.0×` (uncacheable), `Uncached Input (spec + error logs) = 1.0×`, `Cache Write = 1.25×`, `Prompt Cache Hit = 0.1×` (90% discount, e.g. Claude/Gemini context caching). USD column uses `$3 / $15` per 1M input/output tokens (`$3` per 1M weighted tokens).

| Language | Output (`5×`) | Dynamic In + Errors | Skill Cost (Cold 6×Write) | Skill Cost (6-Task Amortized) | Skill Cost (100% Warm Cache) | Total Weighted (Amortized) | Total Weighted (100% Warm) | Est. USD (Warm, 6 tasks) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Pa (`core_cheatsheet` + `--fix --compact`)** | 178,540 | 3,374 | 3,502 | 920 | 404 | **182,835** | **182,318** | $0.5470 |
| Rust + PyO3 (**Skill-Assisted**, `rust_pyo3_fast.md`) | 128,190 | 3,351 | 3,405 | 829 | 314 | **132,370** | **131,855** | $0.3956 |
| Rust + PyO3 (Bare 0-shot) | 219,665 | 2,760 | 0 | 0 | 0 | **222,426** | **222,426** | $0.6673 |
| Cython (Bare 0-shot) | 129,395 | 2,597 | 0 | 0 | 0 | **131,992** | **131,992** | $0.3960 |

## 3. Per-Task Breakdown (Rounds, Real Output Tokens, Error Logs & Speedup)

| Task | pa (Rds / Out / Err / Spd) | rust_pyo3_skill (Rds / Out / Err / Spd) | rust_pyo3 (Rds / Out / Err / Spd) | cython (Rds / Out / Err / Spd) |
| --- | --- | --- | --- | --- |
| `t1_levenshtein_batch` | PASS · 2rd · 4,992 out · 50 err · 65.4× | PASS · 2rd · 3,952 out · 617 err · 46.2× | PASS · 2rd · 18,515 out · 48 err · 183.4× | PASS · 1rd · 3,841 out · 0 err · 101.4× |
| `t2_utm_convert` | PASS · 2rd · 5,173 out · 51 err · 22.5× | PASS · 1rd · 3,724 out · 0 err · 21.3× | PASS · 1rd · 3,990 out · 0 err · 19.3× | PASS · 1rd · 3,478 out · 0 err · 16.1× |
| `t3_crc32_sha256` | PASS · 1rd · 7,236 out · 0 err · 353.3× | PASS · 1rd · 4,608 out · 0 err · 150.8× | PASS · 1rd · 4,883 out · 0 err · 482.7× | PASS · 1rd · 4,775 out · 0 err · 294.6× |
| `t4_csv_scanner` | PASS · 1rd · 7,248 out · 0 err · 96.7× | PASS · 1rd · 3,886 out · 0 err · 127.5× | PASS · 1rd · 5,502 out · 0 err · 120.7× | PASS · 1rd · 4,135 out · 0 err · 129.1× |
| `t5_sliding_window` | PASS · 1rd · 2,885 out · 0 err · 55.5× | PASS · 1rd · 3,041 out · 0 err · 77.7× | PASS · 1rd · 4,358 out · 0 err · 94.5× | PASS · 1rd · 3,316 out · 0 err · 89.6× |
| `t6_raytracer` | PASS · 2rd · 8,174 out · 51 err · 156.1× | PASS · 1rd · 6,427 out · 0 err · 195.2× | PASS · 1rd · 6,685 out · 0 err · 203.8× | PASS · 1rd · 6,334 out · 0 err · 225.8× |

## 4. Raw `agy` Session Telemetry (Including Live Repair-Turn Cache Hits)

| Language | `agy` Uncached Input | `agy` Live `cache_read_tokens` | Live Cache Share (incl. repair turns) | Total Wall Time (s) |
| --- | ---: | ---: | ---: | ---: |
| **Pa (`core_cheatsheet` + `--fix --compact`)** | 36,105 | 117,546 | 76.5% | 519.5s |
| Rust + PyO3 (**Skill-Assisted**, `rust_pyo3_fast.md`) | 19,647 | 91,458 | 82.3% | 398.5s |
| Rust + PyO3 (Bare 0-shot) | 68,796 | 38,733 | 36.0% | 511.2s |
| Cython (Bare 0-shot) | 51,367 | 37,392 | 42.1% | 361.9s |

