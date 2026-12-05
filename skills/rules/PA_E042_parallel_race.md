# Rule: `PA_E042` — Race-Free `@parallel` Loops

- Iterations in `@parallel` / `parallel(n)` must be completely independent:
  - Write only to disjoint outer outputs indexed by the parallel loop variable (`out[i] = ...`).
  - Do not mutate outer scalars, resize outer containers, pass outer variables via `mut()`, or use `return`/`break`/`print` inside the loop.
- **Fix**: Compute per-index results into `out[i]` in parallel, then run a sequential reduction loop afterwards.
