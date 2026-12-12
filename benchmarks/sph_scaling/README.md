# SPH step scaling (libpa.particle)

Measures one SPH step (density/pressure + force passes) single-thread vs `parallel(n)` on `--backend fast`.

```bash
pac_mini build --backend fast --stdlib pa_lang/stdlib -o sph_bench benchmarks/sph_scaling/bench.pa && ./sph_bench
```

The binary prints five lines per size: particle count, serial ms/step, parallel ms/step, speedup, and the
number of mismatching values between the two results (must be `0`: the parallel path is bit-identical).

Reference run (4-core x86-64 workstation under light background load, three runs, speedups stable within ~10%):

| Particles | Serial ms/step | Parallel ms/step | Speedup |
| ---: | ---: | ---: | ---: |
| 1,000 | 11.9 | 6.1-7.3 | 1.6-1.9x |
| 4,096 | 54 | 25-27 | 2.0-2.1x |
| 15,625 | 223-229 | 100-110 | 2.1-2.3x |
| 32,768 | 479-481 | 220-224 | 2.1-2.2x |

Speedup is sub-linear because the neighbor scans are memory-bound and the density/force passes remain separate
dispatches; the O(N) grid build and `acc_unpack` stay serial.
