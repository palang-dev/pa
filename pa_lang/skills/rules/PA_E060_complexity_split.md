# Rule: `PA_E060`–`PA_E062` / `PA_E051` — Readability & Helper Extraction

Pa enforces two-tier readability guardrails (soft warnings do not block builds unless `--strict` is set; hard caps always error):
- **Logical lines**: `> 50` warn (`PA_W060`) / `> 90` error (`PA_E060`) — comments and blank lines are excluded.
- **Cyclomatic complexity**: `> 10` warn (`PA_W061`) / `> 18` error (`PA_E061`).
- **Nesting depth**: `> 3` warn (`PA_W062`) / `> 5` error (`PA_E062`) — flat `elif` chains stay at the same depth.
- **Positional args**: `> 3` warn (`PA_W051`) / `> 5` error (`PA_E051`).

**Surgical Refactor**:
1. Extract cohesive inner loop bodies or validation blocks into top-level helper functions with explicit `-> T` return types (and `mut(buf)` for mutated buffers).
2. Replace deep nested `if` blocks with guard-clause early returns.
3. Convert calls with `> 3` arguments to keyword arguments (`f(a=x, b=y, ...)`).
