# Pa Language (VS Code)

Minimal local extension for `.pa` / `.paw` files.

- **Languages**: `pa` (`.pa`) and `paw` (`.paw`). Both TextMate grammars *inherit Python's* (`source.pa` → `source.python`, `source.paw` → `source.pa`).
- **Colours**: standard tokens (keywords, types, functions, numbers, strings, comments) follow *your* theme, so they look like any mainstream language. **Violet is reserved for Pa-only vocabulary**: compiler intrinsics (`mut span copy alloc free …`, bold), decorators (`@struct @export @allow_nan`) and `.paw` FFI calls. Themes whose name contains *Dark* get `#A78BFA`, themes containing *Light* get `#7C3AED`; other themes are left untouched. Semantic highlighting is on, so your theme's own function/class/namespace colours apply to user functions, imported modules and `@struct` types. Rules are scoped to `.pa`/`.paw` only; override via `editor.tokenColorCustomizations` / `editor.semanticTokenColorCustomizations`.
- **Dedicated scopes**: compiler intrinsics `mut span copy alloc free`, decorators `@struct @export @allow_nan`, and the Pa types `i32 i64 u8 f32 f64 str_view bytes_view void Vec[...] ptr[...] span[...]`.
- **Language server** (`pac lsp`): inferred-type **inlay hints** — by default only Python names (`: int`, `: float`, `: list[float]`, `: str`, `[🌉 .paw → float]`; narrow types stay loud: `: i32`, `: u8`); set `pa.inlayHints.detail` to `detailed` for sizes and memory strategy (`: list[float, 16] (128B flat)`, `(Zero-Heap)`, `[free: RAII]`), **hover memory-audit card** (LLVM layout, bytes, stride, stack/heap, RAII free lines, complexity) and live **diagnostics**.
- **Editing**: go to definition (cross-file), completion, outline/breadcrumbs and semantic colours via the language server.
- **Commands**: *Pa: Run Current File (dev|prod)*, *Pa: Restart Language Server*, *Pa: Build Current File (dev|prod)*, *Pa: Check Current File (--ai-diagnostic)*.

## Install
```bash
pip install -e ..                 # provides `pac`  (or use the project's .venv)
npm install && npx @vscode/vsce package --skip-license --allow-missing-repository
code --install-extension pa-lang-0.1.2.vsix
```
`pa.pacPath` defaults to `pac`; `<workspace>/.venv/bin/pac` is preferred automatically when present.

## Tests
`npm test` (TextMate scopes via vscode-textmate) and, from the repo root, `pytest tests/test_lsp_stdio.py`
(real LSP JSON-RPC against `pac lsp`).
