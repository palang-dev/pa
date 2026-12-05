# Phase 2: End-to-End LLM Generation & Self-Healing Token Benchmark

> Model: `gemini-4-neon-low` (via `agy --output-format json`), Max Repair Rounds: `5`, Tasks: `6` (`t1`–`t6`), Performance Gate: `>= 10×` speedup vs Pure Python + automated differential verification. Pa group provided `skills/core_cheatsheet.md` (`449` tokens) + `pac check --fix --ai-diagnostic --compact` + on-demand `skills/rules/*.md`.

## 1. Headline Summary (All 6 Tasks Combined)

| Language | Pass@1 | Final Pass (<=5 rds) | Total Rounds | Real Output Tokens (incl. Thinking) | Thinking Tokens | Compiler Error Tokens | Cum. Generated Code | Steady-State Weighted Cost (100% Skill Cache) | vs Rust+PyO3 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Pa (`core_cheatsheet` + `--fix --compact`)** | 5/6 | 5/6 | 10 (1.67/task) | **58,414** | 47,953 | 565 | 8,719 | **297,391** | +97.8% |
| Cython (`.pyx + setup.py`) | 6/6 | 6/6 | 6 (1.00/task) | **27,110** | 15,283 | 0 | 9,476 | **138,147** | -8.1% |
| Rust + PyO3 (`lib.rs + Cargo.toml`) | 5/6 | 6/6 | 7 (1.17/task) | **29,405** | 15,358 | 604 | 11,275 | **150,347** | 0.0% |

## 2. Prompt Cache (100% Skill Hit) Cost Breakdown

Pricing weights: `Output (code + thinking) = 5.0×` (uncacheable), `Uncached Input (spec + error logs) = 1.0×`, `Cache Write = 1.25×`, `Prompt Cache Hit = 0.1×` (90% discount, e.g. Claude/Gemini context caching). USD column uses `$3 / $15` per 1M input/output tokens (`$3` per 1M weighted tokens).

| Language | Output (`5×`) | Dynamic In + Errors | Skill Cost (Cold 6×Write) | Skill Cost (6-Task Amortized) | Skill Cost (100% Warm Cache) | Total Weighted (Amortized) | Total Weighted (100% Warm) | Est. USD (Warm, 6 tasks) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Pa** | 292,070 | 4,872 | 3,547 | 965 | 449 | **297,907** | **297,391** | $0.8922 |
| Cython | 135,550 | 2,597 | 0 | 0 | 0 | **138,147** | **138,147** | $0.4144 |
| Rust + PyO3 | 147,025 | 3,322 | 0 | 0 | 0 | **150,347** | **150,347** | $0.4510 |

## 3. Per-Task Breakdown (Rounds, Real Output Tokens, Error Logs & Speedup)

| Task | Pa (Rds / OutTok / ErrTok / Spd) | Cython (Rds / OutTok / ErrTok / Spd) | Rust+PyO3 (Rds / OutTok / ErrTok / Spd) |
| --- | --- | --- | --- |
| `t1_levenshtein_batch` | PASS · 1rd · 4,166 out · 0 err · 68.3× | PASS · 1rd · 3,519 out · 0 err · 108.4× | PASS · 2rd · 4,596 out · 604 err · 82.0× |
| `t2_utm_convert` | PASS · 1rd · 3,220 out · 0 err · 22.4× | PASS · 1rd · 3,561 out · 0 err · 22.4× | PASS · 1rd · 4,539 out · 0 err · 17.2× |
| `t3_crc32_sha256` | PASS · 1rd · 6,512 out · 0 err · 359.1× | PASS · 1rd · 6,496 out · 0 err · 474.6× | PASS · 1rd · 5,759 out · 0 err · 480.9× |
| `t4_csv_scanner` | PASS · 1rd · 8,124 out · 0 err · 25.6× | PASS · 1rd · 4,389 out · 0 err · 13.9× | PASS · 1rd · 4,584 out · 0 err · 127.5× |
| `t5_sliding_window` | PASS · 1rd · 2,695 out · 0 err · 57.1× | PASS · 1rd · 2,592 out · 0 err · 86.6× | PASS · 1rd · 3,164 out · 0 err · 90.1× |
| `t6_raytracer` | FAIL · 5rd · 33,697 out · 565 err · FAIL | PASS · 1rd · 6,553 out · 0 err · 219.3× | PASS · 1rd · 6,763 out · 0 err · 199.8× |

## 4. Raw `agy` Session Telemetry (Including Live Repair-Turn Cache Hits)

| Language | `agy` Uncached Input | `agy` Live `cache_read_tokens` | Live Cache Share (incl. repair turns) | Total Wall Time (s) |
| --- | ---: | ---: | ---: | ---: |
| **Pa** | 46,596 | 184,383 | 79.8% | 725.8s |
| Cython | 15,509 | 87,933 | 85.0% | 381.7s |
| Rust + PyO3 | 31,266 | 76,365 | 71.0% | 423.0s |

