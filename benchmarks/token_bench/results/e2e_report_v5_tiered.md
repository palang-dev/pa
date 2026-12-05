# Phase 2: End-to-End LLM Generation & Self-Healing Token Benchmark

> Model: `gemini-4-neon-low->gemini-4-neon-medium` (via `agy --output-format json`), Max Repair Rounds: `5`, Tasks: `6` (`t1`–`t6`), Performance Gate: `>= 10×` speedup vs Pure Python + automated differential verification. Pa group provided `skills/core_cheatsheet.md` (`449` tokens) + `pac check --fix --ai-diagnostic --compact` + on-demand `skills/rules/*.md`.

## 1. Headline Summary (All 6 Tasks Combined)

| Language | Pass@1 | Final Pass (<=5 rds) | Total Rounds | Real Output Tokens (incl. Thinking) | Thinking Tokens | Compiler Error Tokens | Cum. Generated Code | Steady-State Weighted Cost (100% Skill Cache) | vs Rust+PyO3 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Pa (`core_cheatsheet` + `--fix --compact`)** | 3/6 | 6/6 | 9 (1.50/task) | **35,708** | 26,253 | 152 | 7,850 | **182,318** | -18.0% |
| Cython (`.pyx + setup.py`) | 6/6 | 6/6 | 6 (1.00/task) | **25,879** | 13,867 | 0 | 10,247 | **131,992** | -40.7% |
| Rust + PyO3 (`lib.rs + Cargo.toml`) | 5/6 | 6/6 | 7 (1.17/task) | **43,933** | 26,914 | 48 | 13,582 | **222,426** | 0.0% |

## 2. Prompt Cache (100% Skill Hit) Cost Breakdown

Pricing weights: `Output (code + thinking) = 5.0×` (uncacheable), `Uncached Input (spec + error logs) = 1.0×`, `Cache Write = 1.25×`, `Prompt Cache Hit = 0.1×` (90% discount, e.g. Claude/Gemini context caching). USD column uses `$3 / $15` per 1M input/output tokens (`$3` per 1M weighted tokens).

| Language | Output (`5×`) | Dynamic In + Errors | Skill Cost (Cold 6×Write) | Skill Cost (6-Task Amortized) | Skill Cost (100% Warm Cache) | Total Weighted (Amortized) | Total Weighted (100% Warm) | Est. USD (Warm, 6 tasks) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Pa** | 178,540 | 3,374 | 3,502 | 920 | 404 | **182,835** | **182,318** | $0.5470 |
| Cython | 129,395 | 2,597 | 0 | 0 | 0 | **131,992** | **131,992** | $0.3960 |
| Rust + PyO3 | 219,665 | 2,760 | 0 | 0 | 0 | **222,426** | **222,426** | $0.6673 |

## 3. Per-Task Breakdown (Rounds, Real Output Tokens, Error Logs & Speedup)

| Task | Pa (Rds / OutTok / ErrTok / Spd) | Cython (Rds / OutTok / ErrTok / Spd) | Rust+PyO3 (Rds / OutTok / ErrTok / Spd) |
| --- | --- | --- | --- |
| `t1_levenshtein_batch` | PASS · 2rd · 4,992 out · 50 err · 65.4× | PASS · 1rd · 3,841 out · 0 err · 101.4× | PASS · 2rd · 18,515 out · 48 err · 183.4× |
| `t2_utm_convert` | PASS · 2rd · 5,173 out · 51 err · 22.5× | PASS · 1rd · 3,478 out · 0 err · 16.1× | PASS · 1rd · 3,990 out · 0 err · 19.3× |
| `t3_crc32_sha256` | PASS · 1rd · 7,236 out · 0 err · 353.3× | PASS · 1rd · 4,775 out · 0 err · 294.6× | PASS · 1rd · 4,883 out · 0 err · 482.7× |
| `t4_csv_scanner` | PASS · 1rd · 7,248 out · 0 err · 96.7× | PASS · 1rd · 4,135 out · 0 err · 129.1× | PASS · 1rd · 5,502 out · 0 err · 120.7× |
| `t5_sliding_window` | PASS · 1rd · 2,885 out · 0 err · 55.5× | PASS · 1rd · 3,316 out · 0 err · 89.6× | PASS · 1rd · 4,358 out · 0 err · 94.5× |
| `t6_raytracer` | PASS · 2rd · 8,174 out · 51 err · 156.1× | PASS · 1rd · 6,334 out · 0 err · 225.8× | PASS · 1rd · 6,685 out · 0 err · 203.8× |

## 4. Raw `agy` Session Telemetry (Including Live Repair-Turn Cache Hits)

| Language | `agy` Uncached Input | `agy` Live `cache_read_tokens` | Live Cache Share (incl. repair turns) | Total Wall Time (s) |
| --- | ---: | ---: | ---: | ---: |
| **Pa** | 36,105 | 117,546 | 76.5% | 519.5s |
| Cython | 51,367 | 37,392 | 42.1% | 361.9s |
| Rust + PyO3 | 68,796 | 38,733 | 36.0% | 511.2s |

