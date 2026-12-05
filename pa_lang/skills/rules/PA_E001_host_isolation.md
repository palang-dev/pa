# Rule: `PA_E001` — Host Isolation & Built-in Math Globals

- **If importing `math`**: Delete `import math` / `from math import ...` and call `sin`, `cos`, `tan`, `sqrt`, `atan`, `atan2`, `exp`, `log`, `floor`, `ceil`, `pow` directly as built-in globals (or run `pac check --fix`).
- **If importing a third-party Python library** (`numpy`, `requests`, `PIL`, `sqlite3`, etc.): Move it into a stateless `<tool>.paw` module with typed `In -> Out` signatures (allowed boundary types: scalars, `str_view`, `span[T]`, `list[T, N]`, `Vec[T]`), then `import tool` from `.pa`.
