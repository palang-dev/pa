# Pa Language (VS Code)

Official VS Code language support for [Pa](https://palang.dev) (`.pa` / `.paw`) — syntax highlighting, live diagnostics, hover memory-audit cards, inferred-type inlay hints, cross-file navigation, completions, document outline, semantic tokens, and Run/Build/Check commands powered by `pac lsp`.

![Pa hover memory-audit card](https://palang.dev/lsp-hover.png)

## Features

- **Languages**: `pa` (`.pa`) and `paw` (`.paw`). Both TextMate grammars *inherit Python's* (`source.pa` → `source.python`, `source.paw` → `source.pa`).
- **Theme-adaptive colours**: standard tokens (keywords, types, functions, numbers, strings, comments) follow *your* theme. **Violet is reserved for Pa-only vocabulary**: compiler intrinsics (`mut span copy zeroize ct_eq parallel alloc free`, bold), decorators (`@struct @export @allow_nan @parallel`), and `.paw` FFI calls. Themes whose name contains *Dark* get `#A78BFA`; themes containing *Light* get `#7C3AED`; other themes are left untouched. Semantic highlighting is enabled so user functions, imported modules, and `@struct` types inherit your theme's own colours. Rules are scoped strictly to `.pa`/`.paw` and can be overridden via `editor.tokenColorCustomizations` / `editor.semanticTokenColorCustomizations`.
- **Language server (`pac lsp`)**:
  - **Hover memory-audit cards**: LLVM layout, exact byte size, element stride, stack vs. heap storage, automatic RAII `free` lines, and cyclomatic complexity.
  - **Inlay hints** (optional, default `off` for a clean editor): switch `pa.inlayHints.detail` to `simple` (`: int`, `: float`, `: list[float]`, `[🌉 .paw → float]`) or `detailed` (`: list[float, 16] (128B flat)`, `(Zero-Heap)`, `[free: RAII]`).
  - **Editing**: live diagnostics, cross-file go-to-definition (`.pa` modules, relative imports, `PA_PATH` / `pa.includePaths`, installed `pa_lang.libs` packages, and `.paw` bridges), context-aware completion, outline/breadcrumbs, and semantic tokens.
- **Commands**: *Pa: Run Current File (dev|prod)* (`Ctrl+Alt+R` / `Cmd+Alt+R`), *Pa: Build Current File (dev|prod)*, *Pa: Check Current File (--ai-diagnostic)*, and *Pa: Restart Language Server*.

## Requirements & Setup

Install the extension from the [VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=palang-dev.pa-lang) (`code --install-extension palang-dev.pa-lang`) or [Open VSX](https://open-vsx.org/extension/palang-dev/pa-lang), then install the Pa compiler CLI (`pac`), which includes the `pac lsp` language server:

```bash
pip install pa-compiler
```

### Settings

- **`pa.pacPath`** (default: `"pac"`): Path to the `pac` executable. `<workspace>/.venv/bin/pac` (or `venv/bin/pac` / `.venv/Scripts/pac.exe`) is preferred automatically when present.
- **`pa.includePaths`** (default: `[]`): Extra directories to search for `.pa` modules (forwarded to `pac lsp` and `pac run`/`build`/`check` as `-I`; relative paths resolve against the workspace folder and `${workspaceFolder}` is supported; `PA_PATH` and installed `pa_lang.libs` packages are also discovered automatically).
- **`pa.inlayHints.detail`** (default: `"off"`): `"off"` (hover-only), `"simple"`, or `"detailed"`.

## Build from Source

```bash
cd vscode-pa
npm ci && npx @vscode/vsce package
code --install-extension pa-lang-*.vsix
```

## Tests

```bash
cd vscode-pa && npm test
# From repo root:
pytest tests/test_lsp.py tests/test_lsp_stdio.py
```
