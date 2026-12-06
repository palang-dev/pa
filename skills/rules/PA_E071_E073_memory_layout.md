# Rule: `PA_E071` / `PA_E072` / `PA_E073` — Explicit Memory Layout

- **`PA_E071` (implicit heap copy / fixed-array resize)**: Replace list slices `arr[a:b]` with `span(arr, a, b - a)`; replace list `+` / `.extend()` with explicit `for` + `.append()` or `copy(dst, src, count)`; initialize resized lists as `Vec` (`xs = [x] * 0` + `.append()` or `pac check --fix`) instead of fixed `[x]` / `[x] * K`.
- **`PA_E072` (unbound `String` temporary)**: Bind concatenated strings to a local before passing or indexing (`tmp = a + b; f(tmp)`) so RAII owns and frees the temporary.
- **`PA_E073` (negative index)**: Replace `a[-1]` with `a[len(a) - 1]`.
- **`PA_E086` / `PA_E087` / `PA_E088`**: Keep one static type per variable name; never mutate a list while iterating `for x in xs` (use `range(len(xs))`); initialize variables on all paths before use.
