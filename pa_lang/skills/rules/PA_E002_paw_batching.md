# Rule: `PA_E002` — `.paw` Boundary Batching

- Never call a `.paw` function inside a `for` or `while` loop (directly or via a helper).
- **Fix**: Pack all loop inputs into a contiguous `Vec` / `list`, cross the `.paw` boundary **once** before or after the loop (`span[T]` in, `Vec[T]` or scalar out), then iterate the native buffer inside `.pa`.
