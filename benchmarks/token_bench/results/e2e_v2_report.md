# Phase 2: End-to-End LLM Generation & Self-Healing Token Benchmark

> Model: `gemini-4-neon-medium` (via `agy --output-format json`), Max Repair Rounds: `5`, Tasks: `6` (`t1`–`t6`), Performance Gate: `>= 10×` speedup vs Pure Python + automated differential verification. Pa group provided verbatim `site/llms.txt` (`4,628` tokens) + `pac check --ai-diagnostic`.

## 1. Headline Summary (All 6 Tasks Combined)

| Language | Pass@1 | Final Pass (<=5 rds) | Total Rounds | Real Output Tokens (incl. Thinking) | Thinking Tokens | Compiler Error Tokens | Cum. Generated Code | Steady-State Weighted Cost (100% Skill Cache) | vs Rust+PyO3 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Pa (`llms.txt` + `--ai-diagnostic`)** | 6/6 | 6/6 | 6 (1.00/task) | **70,485** | 60,065 | 0 | 8,505 | **357,799** | +4.6% |
| Cython (`.pyx + setup.py`) | 5/6 | 6/6 | 7 (1.17/task) | **64,807** | 48,503 | 980 | 13,686 | **327,852** | -4.1% |
| Rust + PyO3 (`lib.rs + Cargo.toml`) | 6/6 | 6/6 | 6 (1.00/task) | **67,873** | 52,688 | 0 | 12,276 | **341,962** | 0.0% |

## 2. Prompt Cache (100% Skill Hit) Cost Breakdown

Pricing weights: `Output (code + thinking) = 5.0×` (uncacheable), `Uncached Input (spec + error logs) = 1.0×`, `Cache Write = 1.25×`, `Prompt Cache Hit = 0.1×` (90% discount, e.g. Claude/Gemini context caching). USD column uses `$3 / $15` per 1M input/output tokens (`$3` per 1M weighted tokens).

| Language | Output (`5×`) | Dynamic In + Errors | Skill Cost (Cold 6×Write) | Skill Cost (6-Task Amortized) | Skill Cost (100% Warm Cache) | Total Weighted (Amortized) | Total Weighted (100% Warm) | Est. USD (Warm, 6 tasks) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Pa** | 352,425 | 2,597 | 34,710 | 8,099 | 2,777 | **363,121** | **357,799** | $1.0734 |
| Cython | 324,035 | 3,817 | 0 | 0 | 0 | **327,852** | **327,852** | $0.9836 |
| Rust + PyO3 | 339,365 | 2,597 | 0 | 0 | 0 | **341,962** | **341,962** | $1.0259 |

## 3. Per-Task Breakdown (Rounds, Real Output Tokens, Error Logs & Speedup)

| Task | Pa (Rds / OutTok / ErrTok / Spd) | Cython (Rds / OutTok / ErrTok / Spd) | Rust+PyO3 (Rds / OutTok / ErrTok / Spd) |
| --- | --- | --- | --- |
| `t1_levenshtein_batch` | PASS · 1rd · 9,539 out · 0 err · 75.0× | PASS · 1rd · 12,178 out · 0 err · 301.7× | PASS · 1rd · 11,652 out · 0 err · 527.9× |
| `t2_utm_convert` | PASS · 1rd · 10,054 out · 0 err · 26.5× | PASS · 1rd · 6,369 out · 0 err · 41.1× | PASS · 1rd · 11,502 out · 0 err · 44.5× |
| `t3_crc32_sha256` | PASS · 1rd · 12,580 out · 0 err · 340.6× | PASS · 2rd · 13,305 out · 980 err · 481.6× | PASS · 1rd · 11,299 out · 0 err · 358.5× |
| `t4_csv_scanner` | PASS · 1rd · 16,409 out · 0 err · 70.0× | PASS · 1rd · 14,738 out · 0 err · 133.7× | PASS · 1rd · 13,563 out · 0 err · 131.4× |
| `t5_sliding_window` | PASS · 1rd · 6,809 out · 0 err · 55.2× | PASS · 1rd · 8,280 out · 0 err · 76.0× | PASS · 1rd · 8,587 out · 0 err · 80.8× |
| `t6_raytracer` | PASS · 1rd · 15,094 out · 0 err · 89.1× | PASS · 1rd · 9,937 out · 0 err · 231.5× | PASS · 1rd · 11,270 out · 0 err · 185.3× |

## 4. Raw `agy` Session Telemetry (Including Live Repair-Turn Cache Hits)

| Language | `agy` Uncached Input | `agy` Live `cache_read_tokens` | Live Cache Share (incl. repair turns) | Total Wall Time (s) |
| --- | ---: | ---: | ---: | ---: |
| **Pa** | 40,244 | 78,846 | 66.2% | 734.5s |
| Cython | 102,022 | 12,789 | 11.1% | 666.3s |
| Rust + PyO3 | 64,136 | 24,659 | 27.8% | 665.9s |

