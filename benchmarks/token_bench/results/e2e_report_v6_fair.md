# Phase 2: End-to-End LLM Generation & Self-Healing Token Benchmark

> Model: `gemini-4-neon-low->gemini-4-neon-medium` (via `agy --output-format json`), Max Repair Rounds: `5`, Tasks: `6` (`t1`–`t6`), Performance Gate: `>= 10×` speedup vs Pure Python + automated differential verification. Pa group provided `skills/core_cheatsheet.md` (`524` tokens) + `pac check --fix --ai-diagnostic --compact` + on-demand `skills/rules/*.md`.

## 1. Headline Summary (All 6 Tasks Combined)

| Language | Pass@1 | Final Pass (<=5 rds) | Total Rounds | Real Output Tokens (incl. Thinking) | Thinking Tokens | Compiler Error Tokens | Cum. Generated Code | Steady-State Weighted Cost (100% Skill Cache) | vs Rust+PyO3 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Pa (`core_cheatsheet` + `--fix --compact`)** | 5/6 | 6/6 | 7 (1.17/task) | **34,518** | 23,494 | 381 | 9,242 | **176,060** | +6.6% |
| Rust + PyO3 (**Skill-Assisted**, `rust_pyo3_fast.md`) | 6/6 | 6/6 | 6 (1.00/task) | **23,303** | 10,070 | 0 | 10,514 | **119,381** | -27.7% |
| Cython (**Skill-Assisted**, `cython_fast.md`) | 6/6 | 6/6 | 6 (1.00/task) | **25,312** | 13,233 | 0 | 9,476 | **129,417** | -21.7% |
| Rust + PyO3 (Bare 0-shot) | 5/6 | 6/6 | 7 (1.17/task) | **32,386** | 18,095 | 563 | 11,391 | **165,216** | 0.0% |
| Cython (Bare 0-shot) | 6/6 | 6/6 | 6 (1.00/task) | **28,276** | 15,042 | 0 | 10,700 | **143,977** | -12.9% |

## 2. Prompt Cache (100% Skill Hit) Cost Breakdown

Pricing weights: `Output (code + thinking) = 5.0×` (uncacheable), `Uncached Input (spec + error logs) = 1.0×`, `Cache Write = 1.25×`, `Prompt Cache Hit = 0.1×` (90% discount, e.g. Claude/Gemini context caching). USD column uses `$3 / $15` per 1M input/output tokens (`$3` per 1M weighted tokens).

| Language | Output (`5×`) | Dynamic In + Errors | Skill Cost (Cold 6×Write) | Skill Cost (6-Task Amortized) | Skill Cost (100% Warm Cache) | Total Weighted (Amortized) | Total Weighted (100% Warm) | Est. USD (Warm, 6 tasks) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Pa (`core_cheatsheet` + `--fix --compact`)** | 172,590 | 3,104 | 3,982 | 969 | 367 | **176,663** | **176,060** | $0.5282 |
| Rust + PyO3 (**Skill-Assisted**, `rust_pyo3_fast.md`) | 116,515 | 2,597 | 3,360 | 784 | 269 | **119,896** | **119,381** | $0.3581 |
| Cython (**Skill-Assisted**, `cython_fast.md`) | 126,560 | 2,597 | 3,248 | 758 | 260 | **129,915** | **129,417** | $0.3883 |
| Rust + PyO3 (Bare 0-shot) | 161,930 | 3,286 | 0 | 0 | 0 | **165,216** | **165,216** | $0.4956 |
| Cython (Bare 0-shot) | 141,380 | 2,597 | 0 | 0 | 0 | **143,977** | **143,977** | $0.4319 |

## 3. Per-Task Breakdown (Rounds, Real Output Tokens, Error Logs & Speedup)

| Task | pa (Rds / Out / Err / Spd) | rust_pyo3_skill (Rds / Out / Err / Spd) | cython_skill (Rds / Out / Err / Spd) | rust_pyo3 (Rds / Out / Err / Spd) | cython (Rds / Out / Err / Spd) |
| --- | --- | --- | --- | --- | --- |
| `t1_levenshtein_batch` | PASS · 1rd · 2,483 out · 0 err · 107.7× | PASS · 1rd · 2,344 out · 0 err · 94.7× | PASS · 1rd · 3,028 out · 0 err · 112.7× | PASS · 2rd · 4,839 out · 563 err · 106.9× | PASS · 1rd · 3,146 out · 0 err · 99.3× |
| `t2_utm_convert` | PASS · 1rd · 3,727 out · 0 err · 16.5× | PASS · 1rd · 3,852 out · 0 err · 25.4× | PASS · 1rd · 3,360 out · 0 err · 13.3× | PASS · 1rd · 4,825 out · 0 err · 11.8× | PASS · 1rd · 3,241 out · 0 err · 22.6× |
| `t3_crc32_sha256` | PASS · 1rd · 6,179 out · 0 err · 232.8× | PASS · 1rd · 4,549 out · 0 err · 353.1× | PASS · 1rd · 6,538 out · 0 err · 532.0× | PASS · 1rd · 5,334 out · 0 err · 535.9× | PASS · 1rd · 7,008 out · 0 err · 560.6× |
| `t4_csv_scanner` | PASS · 2rd · 12,251 out · 381 err · 164.4× | PASS · 1rd · 3,666 out · 0 err · 163.3× | PASS · 1rd · 3,944 out · 0 err · 174.6× | PASS · 1rd · 7,080 out · 0 err · 92.9× | PASS · 1rd · 4,368 out · 0 err · 164.3× |
| `t5_sliding_window` | PASS · 1rd · 2,495 out · 0 err · 53.4× | PASS · 1rd · 2,754 out · 0 err · 91.7× | PASS · 1rd · 2,622 out · 0 err · 76.8× | PASS · 1rd · 3,546 out · 0 err · 79.5× | PASS · 1rd · 3,543 out · 0 err · 102.3× |
| `t6_raytracer` | PASS · 1rd · 7,383 out · 0 err · 187.5× | PASS · 1rd · 6,138 out · 0 err · 228.3× | PASS · 1rd · 5,820 out · 0 err · 251.6× | PASS · 1rd · 6,762 out · 0 err · 242.5× | PASS · 1rd · 6,970 out · 0 err · 270.5× |

## 4. Raw `agy` Session Telemetry (Including Live Repair-Turn Cache Hits)

| Language | `agy` Uncached Input | `agy` Live `cache_read_tokens` | Live Cache Share (incl. repair turns) | Total Wall Time (s) |
| --- | ---: | ---: | ---: | ---: |
| **Pa (`core_cheatsheet` + `--fix --compact`)** | 76,812 | 40,019 | 34.3% | 464.0s |
| Rust + PyO3 (**Skill-Assisted**, `rust_pyo3_fast.md`) | 41,373 | 53,122 | 56.2% | 359.1s |
| Cython (**Skill-Assisted**, `cython_fast.md`) | 56,796 | 53,258 | 48.4% | 383.4s |
| Rust + PyO3 (Bare 0-shot) | 60,046 | 51,582 | 46.2% | 440.4s |
| Cython (Bare 0-shot) | 30,920 | 76,346 | 71.2% | 367.8s |

