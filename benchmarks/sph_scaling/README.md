# SPH step scaling (libpa.particle)

Measures one SPH step (density/pressure + force passes) single-thread vs `parallel(n)` on `--backend fast`.

```bash
pac_mini build --backend fast --stdlib pa_lang/stdlib -o sph_bench benchmarks/sph_scaling/bench.pa && ./sph_bench
```

The binary prints a CSV header and one row per size:
`N,hash_ms,serial_ms,parallel_ms,pass_speedup,step_speedup,bad`. Each timing is the median of 5 interleaved
serial/parallel rounds after one warmup round. `parallel_ms` includes `acc_unpack`; `step_speedup` also adds the
serial `spatial_hash_build` cost to both sides. `bad` must be `0`: the parallel path is bit-identical.

Reference run: Intel Core i7-5500U (**2 physical cores / 4 hardware threads**, x86-64 Linux, `--backend fast`),
light background load, one run:

| Particles | Hash ms | Serial ms/step | Parallel ms/step | Pass speedup | Step speedup |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | 0.09 | 11.0 | 5.9 | 1.85x | 1.84x |
| 4,096 | 0.28 | 52.1 | 24.7 | 2.11x | 2.10x |
| 15,625 | 0.88 | 211.5 | 98.5 | 2.15x | 2.14x |
| 32,768 | 1.86 | 473.7 | 209.8 | 2.26x | 2.25x |

Reading the numbers: on 2 physical cores a ~2.1-2.3x speedup is already at or above linear scaling (the extra
hardware threads help hide memory latency in the neighbor scans), so this table does **not** show a parallelism
problem. Scaling beyond 2 cores has not been measured here; repeat on a machine with 4+ physical cores before
quoting a many-core number. Remaining serial work is the O(N) grid build and `acc_unpack`.
