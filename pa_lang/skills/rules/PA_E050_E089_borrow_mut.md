# Rule: `PA_E050` / `PA_E089` — Mutable Borrows & Aliasing

- **`PA_E050` (missing `mut()`)**: Arguments borrow read-only by default. If the callee mutates a container or `@struct` (`x[i] = ...`, `x.append(...)`, `x.field = ...`, or forwards `mut(x)`), wrap the argument at the call site: `callee(mut(x))`. Run `pac check --fix` to auto-insert non-aliasing `mut(...)`.
- **`PA_E089` (aliased `mut()`)**: Never pass the same variable twice in one call when either occurrence is `mut(x)` (e.g. `f(v, mut(v))`). Copy it to a local first (`snap = v; f(snap, mut(v))`).
- Note: When `x = []` is filled via `mut(x)`, keep forwarding to one level or type it upfront (`x = [0] * 0`).
