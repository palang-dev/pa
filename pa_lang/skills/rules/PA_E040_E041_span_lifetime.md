# Rule: `PA_E040` / `PA_E041` — Zero-Copy `span` Lifetimes

- **`PA_E040` (span escapes owner)**: Never return `span(local_vec, ...)` from a function. Return an owned `Vec[T]` or scalar value instead.
- **`PA_E041` (span invalidated by mutation)**: Never `append`, rebind, or pass `mut(owner)` while a `span` borrowing `owner` is read afterwards (reallocation would dangle). Finish all reads from the span first, or re-create `span(owner, ...)` after the mutation.
