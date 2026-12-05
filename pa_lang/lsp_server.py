"""pac lsp: diagnostics, Inlay Hints (inferred types / memory strategy / .paw FFI), Hover, Go to Definition,
Completion, Document Symbols and Semantic Tokens."""
from __future__ import annotations

import ast
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from .diagnostics import DiagnosticSink
from .infer import FuncInfo, ModuleInfo, analyze
from .modules import extra_pa_search_dirs, find_pa, link_modules
from .paw import find_paw
from .types import (BUILTINS_OK, INTRINSICS, MATH_BINARY, MATH_UNARY, SCALARS, FixedList, Scalar, StackVec,
                    StructT, Vec, display, resolve, simple_display)
from .validator import check_source, complexity, default_search_dirs

PAW_ICON = "[🌉 .paw FFI -> {ret}]"          # detailed
PAW_ICON_SIMPLE = "[🌉 .paw → {ret}]"         # default

SEM_TYPES = ("namespace", "function", "class")
SEM_MODIFIERS = ("declaration", "defaultLibrary", "paw")
SEM_DECL, SEM_DEFLIB, SEM_PAW = 1, 2, 4        # bit values matching SEM_MODIFIERS order


def _u16(text: str, char_col: int) -> int:
    """UTF-16 code-unit length of text[:char_col] (LSP's default position encoding)."""
    return len(text[:char_col].encode("utf-16-le")) // 2


def _byte_to_char(text: str, byte_col: int) -> int:
    """`ast` column offsets are UTF-8 byte offsets; convert to a str index."""
    return len(text.encode("utf-8")[:byte_col].decode("utf-8", "ignore"))


def uri_to_path(uri: str) -> str:
    p = urlparse(uri)
    if p.scheme != "file":
        return uri
    raw = unquote(p.path)
    if len(raw) >= 3 and raw[0] == "/" and raw[2] == ":" and raw[1].isalpha():
        return url2pathname(raw) if sys.platform == "win32" else raw[1:]
    return url2pathname(raw)


def path_to_uri(path: str) -> str:
    return Path(os.path.abspath(path)).as_uri()


def _name_span(lines: list[str], lineno: int, kw: str, name: str, fallback_col: int) -> tuple[int, int, int, int]:
    line0 = max(0, lineno - 1)
    text = lines[line0] if line0 < len(lines) else ""
    m = re.search(rf"\b{kw}\s+({re.escape(name)})\b", text)
    if m:
        return line0, m.start(1), line0, m.end(1)
    return line0, fallback_col, line0, fallback_col + len(name)


def _index_module_defs(tree: ast.Module, path: str, lines: list[str]) -> dict[str, tuple[str, int, int, int, int]]:
    """Map top-level function, @struct class, and global variable/constant names to (path, l0, c0, l1, c1)."""
    defs: dict[str, tuple[str, int, int, int, int]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            l0, c0, l1, c1 = _name_span(lines, node.lineno, "def", node.name, node.col_offset)
            defs.setdefault(node.name, (path, l0, c0, l1, c1))
        elif isinstance(node, ast.ClassDef):
            l0, c0, l1, c1 = _name_span(lines, node.lineno, "class", node.name, node.col_offset)
            defs.setdefault(node.name, (path, l0, c0, l1, c1))
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                for sub in ast.walk(target):
                    if isinstance(sub, ast.Name):
                        defs.setdefault(
                            sub.id,
                            (path, sub.lineno - 1, sub.col_offset,
                             (sub.end_lineno or sub.lineno) - 1,
                             sub.end_col_offset if sub.end_col_offset is not None else sub.col_offset + len(sub.id)),
                        )
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            t = node.target
            defs.setdefault(
                t.id,
                (path, t.lineno - 1, t.col_offset,
                 (t.end_lineno or t.lineno) - 1,
                 t.end_col_offset if t.end_col_offset is not None else t.col_offset + len(t.id)),
            )
    return defs


def _index_struct_fields(tree: ast.Module, class_name: str, path: str) -> dict[str, tuple[str, int, int, int, int]]:
    fields: dict[str, tuple[str, int, int, int, int]] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    t = stmt.target
                    fields.setdefault(
                        t.id,
                        (path, t.lineno - 1, t.col_offset,
                         (t.end_lineno or t.lineno) - 1,
                         t.end_col_offset if t.end_col_offset is not None else t.col_offset + len(t.id)),
                    )
    return fields


def _index_func_locals(fn: ast.FunctionDef, path: str) -> dict[str, tuple[str, int, int, int, int]]:
    locs: dict[str, tuple[str, int, int, int, int]] = {}
    all_args = list(fn.args.posonlyargs) + list(fn.args.args) + list(fn.args.kwonlyargs)
    if fn.args.vararg:
        all_args.append(fn.args.vararg)
    if fn.args.kwarg:
        all_args.append(fn.args.kwarg)
    for arg in all_args:
        l0 = arg.lineno - 1
        c0 = arg.col_offset
        locs.setdefault(arg.arg, (path, l0, c0, l0, c0 + len(arg.arg)))

    def _visit(stmts):
        for stmt in stmts:
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    for sub in ast.walk(target):
                        if isinstance(sub, ast.Name):
                            locs.setdefault(
                                sub.id,
                                (path, sub.lineno - 1, sub.col_offset,
                                 (sub.end_lineno or sub.lineno) - 1,
                                 sub.end_col_offset if sub.end_col_offset is not None else sub.col_offset + len(sub.id)),
                            )
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                t = stmt.target
                locs.setdefault(
                    t.id,
                    (path, t.lineno - 1, t.col_offset,
                     (t.end_lineno or t.lineno) - 1,
                     t.end_col_offset if t.end_col_offset is not None else t.col_offset + len(t.id)),
                )
            elif isinstance(stmt, ast.For):
                for sub in ast.walk(stmt.target):
                    if isinstance(sub, ast.Name):
                        locs.setdefault(
                            sub.id,
                            (path, sub.lineno - 1, sub.col_offset,
                             (sub.end_lineno or sub.lineno) - 1,
                             sub.end_col_offset if sub.end_col_offset is not None else sub.col_offset + len(sub.id)),
                        )
                _visit(stmt.body)
                _visit(stmt.orelse)
            elif isinstance(stmt, (ast.If, ast.While)):
                _visit(stmt.body)
                _visit(stmt.orelse)

    _visit(fn.body)
    return locs


def _resolve_module_path(mod_name: str, search_dirs: list[str], level: int = 0) -> Optional[str]:
    p = find_pa(mod_name, search_dirs, level=level)
    if p:
        return p
    if level == 0 and mod_name and "." not in mod_name:
        return find_paw(mod_name, search_dirs)
    return None


def _parse_and_index_file(file_path: str) -> tuple[Optional[ast.Module], dict[str, tuple[str, int, int, int, int]]]:
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            src = f.read()
        tree = ast.parse(src, file_path)
    except (OSError, SyntaxError):
        return None, {}
    return tree, _index_module_defs(tree, file_path, src.splitlines())


def _is_in_comment(line: str, col: int) -> bool:
    in_quote: Optional[str] = None
    i = 0
    limit = min(col, len(line))
    while i < limit:
        ch = line[i]
        if in_quote:
            if ch == "\\" and i + 1 < limit:
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
        else:
            if ch in ("'", '"'):
                in_quote = ch
            elif ch == "#":
                return True
        i += 1
    return False


class DocAnalysis:
    """Everything the LSP needs for one document version (pure Python, unit-testable)."""

    def __init__(self, source: str, path: str, detail: str = "simple", include_dirs: Optional[list[str]] = None):
        self.source, self.path = source, path
        self.detail = "detailed" if detail == "detailed" else "simple"
        self.lines = source.splitlines()
        self.search_dirs = default_search_dirs(path)
        for d in include_dirs or ():
            if d:
                ad = os.path.abspath(os.path.expanduser(d))
                if ad not in self.search_dirs:
                    self.search_dirs.append(ad)
        self.diags = check_source(source, path, search_dirs=self.search_dirs)
        self.info: Optional[ModuleInfo] = None
        self.tree = None
        try:
            self.tree = ast.parse(source, path)
        except SyntaxError:
            return
        if path.endswith(".paw"):
            return
        linked_tree, _, paw_paths = link_modules(self.tree, path, self.search_dirs)
        self.info = analyze(linked_tree, DiagnosticSink(source, path), source, path, self.search_dirs, paw_paths=paw_paths)

    # ---- inlay hints: list of (line0, col0, label) --------------------
    def hints(self) -> list:
        out = []
        if not self.info:
            return out
        detailed = self.detail == "detailed"
        for fi in self.info.funcs.values():
            if fi.name.startswith("__pa_m"):
                continue
            for line, name, text in (fi.hints if detailed else fi.hints_simple):
                out.append((line - 1, self.hint_col(line, name), text))
            if not detailed:          # simple mode: memory-strategy notes live in the hover card
                continue
            for line in fi.raii_free_lines:
                if 1 <= line <= len(self.lines):
                    out.append((line - 1, len(self.lines[line - 1]), "[free: RAII]"))
        out += self.paw_hints()
        return sorted(out)

    def hint_col(self, line: int, name: str) -> int:
        text = self.lines[line - 1] if 0 < line <= len(self.lines) else ""
        m = re.search(rf"\b{re.escape(name)}\b", text) if name else None
        return m.end() if m else len(text)

    def paw_hints(self) -> list:
        out = []
        for n in ast.walk(self.tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) \
                    and n.func.value.id in self.info.paw:
                pm = self.info.paw[n.func.value.id]
                pf = pm.funcs.get(n.func.attr)
                detailed = self.detail == "detailed"
                ret = (display if detailed else simple_display)(pf.ret) if pf else "?"
                icon = PAW_ICON if detailed else PAW_ICON_SIMPLE
                out.append((n.end_lineno - 1, n.end_col_offset, " " + icon.format(ret=ret)))
        return out

    # ---- hover --------------------------------------------------------
    def word_at(self, line0: int, col0: int) -> str:
        text = self.lines[line0] if line0 < len(self.lines) else ""
        for m in re.finditer(r"[A-Za-z_]\w*", text):
            if m.start() <= col0 <= m.end():
                return m.group(0)
        return ""

    def func_at(self, line: int) -> Optional[FuncInfo]:
        if not self.info:
            return None
        for fi in self.info.funcs.values():
            if fi.name.startswith("__pa_m"):
                continue
            if fi.node.lineno <= line <= fi.node.end_lineno:
                return fi
        return None

    def hover(self, line0: int, col0: int) -> Optional[str]:
        fi = self.func_at(line0 + 1)
        word = self.word_at(line0, col0)
        if not fi or not word:
            return None
        loc = fi.locals.get(word)
        if loc is None:
            return None
        return self.card(fi, loc)

    def card(self, fi: FuncInfo, loc) -> str:
        from .codegen import ModuleGen
        t = resolve(loc.type)
        try:
            llvm_t = str(ModuleGen(self.tree, self.info).lt(t))
        except Exception:
            llvm_t = "n/a"
        stride = getattr(getattr(t, "elem", None), "size", None)
        where = {"stack": "stack (Zero-Heap)", "heap": "heap Vec<T> (RAII)", "param": "borrowed parameter",
                 "scalar": "register / stack slot"}.get(loc.storage, loc.storage)
        short = {"stack": "stack", "scalar": "stack", "heap": "heap", "param": "param"}.get(loc.storage, loc.storage)
        shown, real = display(t), t.fmt()
        head = f"{shown} ({real}, {t.size}B, {short})" if shown != real else f"{shown} ({t.size}B, {short})"
        rows = [f"**{loc.name}**: `{head}`", ""]
        if isinstance(t, Scalar) and t.name in ("i32", "u8", "u32", "f32"):
            rows += [f"> narrow type `{display(t)}` (`{t.name}`): watch for overflow / precision loss (chosen for size or C ABI)", ""]
        rows += [f"- LLVM layout: `{llvm_t}`",
                f"- size: **{t.size} B**" + (f", element stride: **{stride} B**" if stride else ""),
                f"- storage: {where}" + (" -- ownership transferred to caller" if loc.escapes else "")]
        if loc.storage == "heap" and not loc.escapes and fi.raii_free_lines:
            rows.append(f"- auto `free` inserted at line(s): {', '.join(map(str, fi.raii_free_lines))}")
        rows.append(f"- function `{fi.name}`: cyclomatic complexity **{complexity(fi.node)}**")
        return "\n".join(rows)

    # ---- go to definition ---------------------------------------------
    def _collect_imports(self, tree=None) -> tuple[dict[str, str], dict[str, tuple[str, Optional[str]]]]:
        """Return (imported_modules, imported_symbols) for the current (or given) AST."""
        imported_modules: dict[str, str] = {}
        imported_symbols: dict[str, tuple[str, Optional[str]]] = {}
        tree = tree or self.tree
        if not tree:
            return imported_modules, imported_symbols
        for stmt in tree.body:
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    target = _resolve_module_path(alias.name, self.search_dirs)
                    if target:
                        local = alias.asname or alias.name
                        imported_modules[local] = target
                        if not alias.asname and "." in alias.name:
                            root = alias.name.split(".", 1)[0]
                            root_path = _resolve_module_path(root, self.search_dirs)
                            if root_path:
                                imported_modules.setdefault(root, root_path)
            elif isinstance(stmt, ast.ImportFrom):
                mod_name = stmt.module or ""
                mod_path = _resolve_module_path(mod_name, self.search_dirs, level=stmt.level)
                for alias in stmt.names:
                    if alias.name == "*":
                        continue
                    local = alias.asname or alias.name
                    sub_name = f"{mod_name}.{alias.name}" if mod_name else alias.name
                    sub_path = _resolve_module_path(sub_name, self.search_dirs, level=stmt.level)
                    if mod_path:
                        _, mod_defs = _parse_and_index_file(mod_path)
                        if alias.name in mod_defs or not sub_path:
                            imported_symbols[local] = (mod_path, alias.name)
                            continue
                    if sub_path:
                        imported_modules[local] = sub_path
                        imported_symbols[local] = (sub_path, None)
        return imported_modules, imported_symbols

    def _enclosing_func_node(self, line1: int) -> Optional[ast.FunctionDef]:
        if not self.tree:
            return None
        for node in self.tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                end = node.end_lineno or node.lineno
                if node.lineno <= line1 <= end:
                    return node
        return None

    def definition(self, line0: int, col0: int) -> Optional[tuple[str, int, int, int, int]]:
        """Resolve symbol under cursor to (file_path, start_line0, start_col0, end_line0, end_col0) or None."""
        if not self.tree or line0 < 0 or line0 >= len(self.lines):
            return None
        line_text = self.lines[line0]
        match = None
        for m in re.finditer(r"[A-Za-z_]\w*", line_text):
            if m.start() <= col0 <= m.end():
                match = m
                break
        if match is None or _is_in_comment(line_text, match.start()):
            return None

        word = match.group(0)
        prefix_m = re.search(r"([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\.\s*$", line_text[:match.start()])
        prefix = prefix_m.group(1) if prefix_m else None

        imported_modules, imported_symbols = self._collect_imports()

        # 1. Cursor on an `import` / `from ... import ...` statement line
        line1 = line0 + 1
        for stmt in self.tree.body:
            if isinstance(stmt, ast.Import) and stmt.lineno <= line1 <= (stmt.end_lineno or stmt.lineno):
                for alias in stmt.names:
                    if word == alias.asname or word == alias.name or word in alias.name.split("."):
                        target = _resolve_module_path(alias.name, self.search_dirs)
                        if target:
                            return (target, 0, 0, 0, 0)
                return None
            if isinstance(stmt, ast.ImportFrom) and stmt.lineno <= line1 <= (stmt.end_lineno or stmt.lineno):
                imp_m = re.search(r"\bimport\b", line_text)
                if imp_m and match.start() < imp_m.start():
                    target = _resolve_module_path(stmt.module or "", self.search_dirs, level=stmt.level)
                    return (target, 0, 0, 0, 0) if target else None
                for alias in stmt.names:
                    local = alias.asname or alias.name
                    if word in (alias.name, local):
                        entry = imported_symbols.get(local)
                        if entry:
                            target_path, orig_sym = entry
                            if orig_sym is None:
                                return (target_path, 0, 0, 0, 0)
                            _, tdefs = _parse_and_index_file(target_path)
                            return tdefs.get(orig_sym, (target_path, 0, 0, 0, 0))
                return None

        # 2. Dotted attribute access: `mod.func` / `mod.Struct` / `mod.CONST` / `struct_var.field`
        if prefix is not None:
            if prefix in imported_modules:
                target_path = imported_modules[prefix]
                _, tdefs = _parse_and_index_file(target_path)
                return tdefs.get(word)
            fi = self.func_at(line1)
            if fi and "." not in prefix and prefix in fi.locals:
                t = resolve(fi.locals[prefix].type)
                if isinstance(t, StructT):
                    fields = _index_struct_fields(self.tree, t.name, self.path)
                    if word in fields:
                        return fields[word]
            return None

        # 3. Module alias reference (e.g. clicking `data_fetcher` in `data_fetcher.fetch_series(...)`)
        if word in imported_modules:
            return (imported_modules[word], 0, 0, 0, 0)

        # 4. Symbol imported via `from mod import sym [as alias]`
        if word in imported_symbols:
            target_path, orig_sym = imported_symbols[word]
            if orig_sym is None:
                return (target_path, 0, 0, 0, 0)
            _, tdefs = _parse_and_index_file(target_path)
            return tdefs.get(orig_sym, (target_path, 0, 0, 0, 0))

        # 5. Enclosing function parameter or local variable
        fn_node = self._enclosing_func_node(line1)
        if fn_node is not None:
            fn_locals = _index_func_locals(fn_node, self.path)
            if word in fn_locals:
                return fn_locals[word]

        # 6. Top-level module definitions (functions, @struct classes, constants/globals)
        mod_defs = _index_module_defs(self.tree, self.path, self.lines)
        if word in mod_defs:
            return mod_defs[word]

        return None

    # ---- completion: list of (label, kind, detail) ---------------------
    def _recovery_tree(self, line0: int):
        """Parse the document with the (half-typed) cursor line neutralised so completion works mid-edit."""
        if self.tree is not None:
            return self.tree
        lines = list(self.lines)
        bad = line0
        for _ in range(8):                      # neutralise the cursor line, then any other half-typed lines
            if 0 <= bad < len(lines):
                indent = re.match(r"\s*", lines[bad]).group(0)
                lines[bad] = indent + "pass"
            try:
                return ast.parse("\n".join(lines), self.path)
            except SyntaxError as e:
                nxt = (e.lineno or 0) - 1
                if nxt < 0 or nxt >= len(lines) or lines[nxt].strip() == "pass":
                    return None
                bad = nxt
        return None

    def _module_names(self, base_dir: Optional[str] = None) -> list[str]:
        names: set[str] = set()
        if base_dir is not None:
            dirs = [base_dir]
        else:
            dirs = list(self.search_dirs)
            for d in extra_pa_search_dirs():
                if d not in dirs:
                    dirs.append(d)
        self_dir = os.path.dirname(os.path.abspath(self.path)) if self.path and not self.path.startswith("<") else None
        self_stem = os.path.splitext(os.path.basename(self.path))[0]
        for d in dirs:
            try:
                entries = os.listdir(d)
            except OSError:
                continue
            for entry in entries:
                full = os.path.join(d, entry)
                stem, ext = os.path.splitext(entry)
                if ext in (".pa", ".paw") and stem.isidentifier():
                    if stem == self_stem and self_dir and os.path.abspath(d) == self_dir:
                        continue
                    names.add(stem)
                elif entry.isidentifier() and os.path.isfile(os.path.join(full, "__init__.pa")):
                    names.add(entry)
        return sorted(names)

    @staticmethod
    def _signature(fn) -> str:
        args = [a.arg + (f": {ast.unparse(a.annotation)}" if a.annotation else "") for a in fn.args.args]
        ret = f" -> {ast.unparse(fn.returns)}" if fn.returns else ""
        return f"({', '.join(args)}){ret}"

    def _defs_items(self, tree, skip_private: bool = False) -> list[tuple[str, str, str]]:
        out = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.append((node.name, "function", self._signature(node)))
            elif isinstance(node, ast.ClassDef):
                out.append((node.name, "struct", "@struct"))
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        out.append((t.id, "constant", ""))
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                out.append((node.target.id, "constant", ast.unparse(node.annotation)))
        if skip_private:
            out = [i for i in out if not i[0].startswith("_")]
        return out

    def _local_items(self, tree, line1: int) -> list[tuple[str, str, str]]:
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno <= line1 <= (node.end_lineno or node.lineno):
                names = _index_func_locals(node, self.path)
                return [(n, "variable", "") for n in names]
        return []

    def _struct_var_fields(self, tree, line1: int, var: str) -> list[tuple[str, str, str]]:
        fi = self.func_at(line1)
        cls = None
        if fi and var in fi.locals:
            t = resolve(fi.locals[var].type)
            if isinstance(t, StructT):
                cls = t.name
        if cls is None:
            for node in ast.walk(tree):
                if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == var \
                        and isinstance(node.annotation, ast.Name):
                    cls = node.annotation.id
                elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) \
                        and isinstance(node.value.func, ast.Name) \
                        and any(isinstance(t, ast.Name) and t.id == var for t in node.targets):
                    cls = node.value.func.id
        if cls is None:
            return []
        out = []
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == cls:
                for stmt in node.body:
                    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                        out.append((stmt.target.id, "field", ast.unparse(stmt.annotation)))
        return out

    def completions(self, line0: int, col0: int) -> list[tuple[str, str, str]]:
        """Context-aware completion items as (label, kind, detail); kind is a plain string the server maps."""
        if line0 < 0 or line0 >= len(self.lines):
            return []
        text = self.lines[line0]
        before = text[:col0]
        if _is_in_comment(text, len(before)):
            return []
        tree = self._recovery_tree(line0)
        if tree is None:
            return []
        line1 = line0 + 1

        m = re.match(r"\s*from\s+(\.*)([A-Za-z_][\w.]*)?\s+import\s+(?:[\w\s,]*,\s*)?[\w]*$", before)
        if m and (m.group(1) or m.group(2)):
            level = len(m.group(1))
            mod_name = m.group(2) or ""
            items: list[tuple[str, str, str]] = []
            target = _resolve_module_path(mod_name, self.search_dirs, level=level)
            if target:
                t_tree, _ = _parse_and_index_file(target)
                if t_tree:
                    items.extend(self._defs_items(t_tree, skip_private=True))
            if level > 0 and not mod_name and self.search_dirs:
                base = os.path.abspath(self.search_dirs[0])
                for _ in range(level - 1):
                    base = os.path.dirname(base)
                existing = {lbl for lbl, _, _ in items}
                for nm in self._module_names(base_dir=base):
                    if nm not in existing:
                        items.append((nm, "module", ""))
            return items
        m_rel = re.match(r"\s*from\s+(\.+)[\w.]*$", before)
        if m_rel and self.search_dirs:
            level = len(m_rel.group(1))
            base = os.path.abspath(self.search_dirs[0])
            for _ in range(level - 1):
                base = os.path.dirname(base)
            return [(n, "module", "") for n in self._module_names(base_dir=base)]
        if re.match(r"\s*(?:from|import)\s+[\w.]*$", before) or re.match(r"\s*import\s+[\w\s,]*,\s*\w*$", before):
            return [(n, "module", "") for n in self._module_names()]

        if re.match(r"\s*@\w*$", before):
            return [
                ("export", "decorator", "export to C-ABI / Python"),
                ("struct", "decorator", "flat struct"),
                ("parallel", "decorator", "data-parallel loop / function across pthread pool"),
                ("allow_nan", "decorator", "allow NaN/Inf across .paw boundary"),
            ]

        attr = re.search(r"([A-Za-z_]\w*)\.\w*$", before)
        if attr:
            base = attr.group(1)
            imported_modules, _ = self._collect_imports(tree)
            if base in imported_modules:
                target = imported_modules[base]
                t_tree, _ = _parse_and_index_file(target)
                return self._defs_items(t_tree, skip_private=True) if t_tree else []
            return self._struct_var_fields(tree, line1, base)

        seen: dict[str, tuple[str, str, str]] = {}
        for kw in ("def", "class", "if", "elif", "else", "for", "while", "return", "break", "continue", "pass",
                   "in", "not", "and", "or", "import", "from", "as", "True", "False", "None"):
            seen.setdefault(kw, (kw, "keyword", ""))
        for name in sorted(SCALARS):
            seen.setdefault(name, (name, "type", "type"))
        for name in ("list", "Vec", "String", "span"):
            seen.setdefault(name, (name, "type", "type"))
        for name in sorted(BUILTINS_OK):
            if name not in seen:
                seen[name] = (name, "builtin", "math" if name in (*MATH_UNARY, *MATH_BINARY) else "builtin")
        for name, doc in INTRINSICS.items():
            seen[name] = (name, "intrinsic", doc)
        imported_modules, imported_symbols = self._collect_imports(tree)
        for name in imported_modules:
            seen[name] = (name, "module", "")
        for name, (path, orig) in imported_symbols.items():
            seen.setdefault(name, (name, "function" if orig else "module", os.path.basename(path)))
        for item in self._defs_items(tree):
            seen[item[0]] = item
        for item in self._local_items(tree, line1):
            seen[item[0]] = item
        return list(seen.values())

    # ---- semantic tokens (colour user functions / modules / structs / .paw bridges) ----
    def semantic_tokens(self) -> list[tuple[int, int, int, int, int]]:
        """Absolute tokens as (line0, utf16_col, utf16_len, type_index, modifier_bits), sorted and de-duplicated.

        Intrinsics (`span`, `mut`, `parallel`, `zeroize`, `ct_eq`, ...) are intentionally left to the TextMate grammar.
        """
        if not self.tree:
            return []
        imported_modules, imported_symbols = self._collect_imports()
        parsed: dict[str, Optional[ast.Module]] = {}

        def tree_of(path: str):
            if path not in parsed:
                parsed[path] = _parse_and_index_file(path)[0]
            return parsed[path]

        def top_kind(tree, name: str) -> Optional[str]:
            for node in (tree.body if tree else []):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
                    return "function"
                if isinstance(node, ast.ClassDef) and node.name == name:
                    return "class"
            return None

        local_funcs = {n.name for n in self.tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        local_classes = {n.name for n in self.tree.body if isinstance(n, ast.ClassDef)}
        call_funcs = {id(n.func) for n in ast.walk(self.tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}

        out: list[tuple[int, int, int, int, int]] = []

        def emit_chars(line0: int, char_col: int, name: str, kind: str, mods: int = 0) -> None:
            if not 0 <= line0 < len(self.lines):
                return
            text = self.lines[line0]
            out.append((line0, _u16(text, char_col), _u16(name, len(name)), SEM_TYPES.index(kind), mods))

        def emit_node(node, name: str, kind: str, mods: int = 0) -> None:
            if not 0 <= node.lineno - 1 < len(self.lines):
                return
            text = self.lines[node.lineno - 1]
            emit_chars(node.lineno - 1, _byte_to_char(text, node.col_offset), name, kind, mods)

        def classify_call_name(name: str) -> tuple[Optional[str], int]:
            if name in local_classes:
                return "class", 0
            if name in local_funcs:
                return "function", 0
            if name in imported_symbols:
                path, orig = imported_symbols[name]
                if orig is None:
                    return "namespace", 0
                kind = top_kind(tree_of(path), orig) or "function"
                return kind, (SEM_PAW if path.endswith(".paw") and kind == "function" else 0)
            if name in BUILTINS_OK:
                return "function", SEM_DEFLIB
            return None, 0

        for node in ast.walk(self.tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                l0, c0, _, _ = _name_span(self.lines, node.lineno, "def", node.name, node.col_offset)
                emit_chars(l0, c0, node.name, "function", SEM_DECL)
            elif isinstance(node, ast.ClassDef):
                l0, c0, _, _ = _name_span(self.lines, node.lineno, "class", node.name, node.col_offset)
                emit_chars(l0, c0, node.name, "class", SEM_DECL)
            elif isinstance(node, ast.Name):
                if id(node) in call_funcs:
                    kind, mods = classify_call_name(node.id)
                    if kind:
                        emit_node(node, node.id, kind, mods)
                elif node.id in imported_modules:
                    emit_node(node, node.id, "namespace")
                elif node.id in local_classes:
                    emit_node(node, node.id, "class")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and isinstance(node.func.value, ast.Name) and node.func.value.id in imported_modules:
                path = imported_modules[node.func.value.id]
                kind = top_kind(tree_of(path), node.func.attr)
                if kind and node.func.end_lineno == node.func.lineno:
                    text = self.lines[node.func.end_lineno - 1]
                    end_c = _byte_to_char(text, node.func.end_col_offset)
                    emit_chars(node.func.end_lineno - 1, end_c - len(node.func.attr), node.func.attr, kind,
                               SEM_PAW if path.endswith(".paw") and kind == "function" else 0)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if _resolve_module_path(alias.name, self.search_dirs):
                        emit_node(alias, alias.name, "namespace")
            elif isinstance(node, ast.ImportFrom):
                mod_path = _resolve_module_path(node.module or "", self.search_dirs, level=node.level)
                if mod_path and node.module and node.lineno - 1 < len(self.lines):
                    text = self.lines[node.lineno - 1]
                    m = re.search(rf"\bfrom\s+\.*\s*({re.escape(node.module)})\b", text)
                    if m:
                        emit_chars(node.lineno - 1, m.start(1), node.module, "namespace")
                for alias in node.names:
                    entry = imported_symbols.get(alias.asname or alias.name)
                    if not entry or alias.name == "*":
                        continue
                    path, orig = entry
                    kind = "namespace" if orig is None else (top_kind(tree_of(path), orig) or "function")
                    emit_node(alias, alias.name, kind,
                              SEM_PAW if path.endswith(".paw") and kind == "function" else 0)

        seen: set[tuple[int, int]] = set()
        result = []
        for tok in sorted(out):
            if (tok[0], tok[1]) not in seen:
                seen.add((tok[0], tok[1]))
                result.append(tok)
        return result

    def semantic_data(self) -> list[int]:
        """LSP-encoded (delta line, delta start, length, type, modifiers) integer stream."""
        data: list[int] = []
        prev_line = prev_col = 0
        for line, col, length, kind, mods in self.semantic_tokens():
            data += [line - prev_line, col - prev_col if line == prev_line else col, length, kind, mods]
            prev_line, prev_col = line, col
        return data

    # ---- document symbols (outline / breadcrumbs) ----------------------
    def symbols(self) -> list[dict]:
        """Hierarchical outline: functions, @struct classes (with fields) and module constants."""
        if not self.tree:
            return []
        out: list[dict] = []

        def rng(node):
            return (node.lineno - 1, node.col_offset, (node.end_lineno or node.lineno) - 1,
                    node.end_col_offset if node.end_col_offset is not None else node.col_offset)

        for node in self.tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                l0, c0, l1, c1 = _name_span(self.lines, node.lineno, "def", node.name, node.col_offset)
                out.append({"name": node.name, "kind": "function", "detail": self._signature(node),
                            "range": rng(node), "sel": (l0, c0, l1, c1), "children": []})
            elif isinstance(node, ast.ClassDef):
                l0, c0, l1, c1 = _name_span(self.lines, node.lineno, "class", node.name, node.col_offset)
                kids = []
                for stmt in node.body:
                    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                        t = stmt.target
                        sel = (t.lineno - 1, t.col_offset, t.lineno - 1, t.col_offset + len(t.id))
                        kids.append({"name": t.id, "kind": "field", "detail": ast.unparse(stmt.annotation),
                                     "range": rng(stmt), "sel": sel, "children": []})
                out.append({"name": node.name, "kind": "struct", "detail": "@struct",
                            "range": rng(node), "sel": (l0, c0, l1, c1), "children": kids})
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    if isinstance(t, ast.Name):
                        sel = (t.lineno - 1, t.col_offset, t.lineno - 1, t.col_offset + len(t.id))
                        out.append({"name": t.id, "kind": "constant", "detail": "",
                                    "range": rng(node), "sel": sel, "children": []})
        return out


# ---------------------------------------------------------------------------
def build_server(include_dirs: Optional[list[str]] = None):
    from lsprotocol import types
    from pygls.lsp.server import LanguageServer
    from . import __version__

    server = LanguageServer("pac-lsp", __version__)
    cache: dict = {}
    cli_includes = [os.path.abspath(os.path.expanduser(d)) for d in (include_dirs or ()) if d]
    options: dict = {"detail": "simple", "include_dirs": list(cli_includes)}

    def _resolve_include_paths(raw_paths, root_dir: Optional[str]) -> list[str]:
        out: list[str] = list(cli_includes)
        for item in raw_paths or ():
            if not isinstance(item, str):
                continue
            p = item.strip()
            if not p:
                continue
            if root_dir and "${workspaceFolder}" in p:
                p = p.replace("${workspaceFolder}", root_dir)
            p = os.path.expanduser(p)
            if root_dir and not os.path.isabs(p):
                p = os.path.join(root_dir, p)
            ap = os.path.abspath(p)
            if ap not in out:
                out.append(ap)
        return out

    @server.feature(types.INITIALIZE)
    def on_initialize(params):
        opts = params.initialization_options or {}
        root_dir: Optional[str] = None
        if getattr(params, "root_uri", None):
            root_dir = uri_to_path(params.root_uri)
        elif getattr(params, "root_path", None):
            root_dir = params.root_path
        elif getattr(params, "workspace_folders", None):
            first = params.workspace_folders[0]
            if getattr(first, "uri", None):
                root_dir = uri_to_path(first.uri)
        if isinstance(opts, dict):
            if opts.get("hintDetail") in ("off", "simple", "detailed"):
                options["detail"] = opts["hintDetail"]
            if isinstance(opts.get("includePaths"), list):
                options["include_dirs"] = _resolve_include_paths(opts["includePaths"], root_dir)

    def analysis(uri: str) -> DocAnalysis:
        doc = server.workspace.get_text_document(uri)
        key = (uri, doc.version)
        if key not in cache:
            cache.clear()
            cache[key] = DocAnalysis(doc.source, uri_to_path(uri), options["detail"], include_dirs=options["include_dirs"])
        return cache[key]

    def publish(uri: str) -> None:
        da = analysis(uri)
        diags = []
        for d in da.diags:
            ln = d.location["line"] - 1
            col = d.location["col"] - 1
            sev = types.DiagnosticSeverity.Error if d.severity == "error" else types.DiagnosticSeverity.Warning
            diags.append(types.Diagnostic(
                range=types.Range(types.Position(ln, col), types.Position(ln, max(col + 1, len(da.lines[ln]) if ln < len(da.lines) else col + 1))),
                message=f"{d.summary}\n-> {d.repair_plan['strategy']}", severity=sev, code=d.code, source="pac"))
        server.text_document_publish_diagnostics(types.PublishDiagnosticsParams(uri=uri, diagnostics=diags))

    for feat in (types.TEXT_DOCUMENT_DID_OPEN, types.TEXT_DOCUMENT_DID_CHANGE, types.TEXT_DOCUMENT_DID_SAVE):
        server.feature(feat)(lambda params: publish(params.text_document.uri))

    @server.feature(types.TEXT_DOCUMENT_INLAY_HINT)
    def inlay(params: types.InlayHintParams):
        if options["detail"] == "off":
            return []
        da = analysis(params.text_document.uri)
        return [types.InlayHint(position=types.Position(l, c), label=text, padding_left=True,
                                kind=types.InlayHintKind.Type) for l, c, text in da.hints()]

    @server.feature(types.TEXT_DOCUMENT_HOVER)
    def hover(params: types.HoverParams):
        md = analysis(params.text_document.uri).hover(params.position.line, params.position.character)
        if not md:
            return None
        return types.Hover(contents=types.MarkupContent(kind=types.MarkupKind.Markdown, value=md))

    @server.feature(types.TEXT_DOCUMENT_DEFINITION)
    def definition(params: types.DefinitionParams):
        loc = analysis(params.text_document.uri).definition(params.position.line, params.position.character)
        if not loc:
            return None
        path, l0, c0, l1, c1 = loc
        return types.Location(
            uri=path_to_uri(path),
            range=types.Range(types.Position(l0, c0), types.Position(l1, c1)),
        )

    kind_map = {
        "keyword": types.CompletionItemKind.Keyword,
        "type": types.CompletionItemKind.Class,
        "builtin": types.CompletionItemKind.Function,
        "intrinsic": types.CompletionItemKind.Function,
        "function": types.CompletionItemKind.Function,
        "struct": types.CompletionItemKind.Struct,
        "constant": types.CompletionItemKind.Constant,
        "variable": types.CompletionItemKind.Variable,
        "field": types.CompletionItemKind.Field,
        "module": types.CompletionItemKind.Module,
        "decorator": types.CompletionItemKind.Property,
    }

    @server.feature(types.TEXT_DOCUMENT_COMPLETION, types.CompletionOptions(trigger_characters=[".", "@"]))
    def completion(params: types.CompletionParams):
        items = analysis(params.text_document.uri).completions(params.position.line, params.position.character)
        return types.CompletionList(is_incomplete=False, items=[
            types.CompletionItem(label=label, kind=kind_map.get(kind), detail=detail or None)
            for label, kind, detail in items
        ])

    @server.feature(types.TEXT_DOCUMENT_SEMANTIC_TOKENS_FULL,
                    types.SemanticTokensLegend(token_types=list(SEM_TYPES), token_modifiers=list(SEM_MODIFIERS)))
    def semantic_tokens(params: types.SemanticTokensParams):
        return types.SemanticTokens(data=analysis(params.text_document.uri).semantic_data())

    symbol_kind = {
        "function": types.SymbolKind.Function,
        "struct": types.SymbolKind.Struct,
        "field": types.SymbolKind.Field,
        "constant": types.SymbolKind.Constant,
    }

    def to_symbol(d: dict):
        r, s = d["range"], d["sel"]
        return types.DocumentSymbol(
            name=d["name"], kind=symbol_kind[d["kind"]], detail=d["detail"] or None,
            range=types.Range(types.Position(r[0], r[1]), types.Position(r[2], r[3])),
            selection_range=types.Range(types.Position(s[0], s[1]), types.Position(s[2], s[3])),
            children=[to_symbol(c) for c in d["children"]] or None,
        )

    @server.feature(types.TEXT_DOCUMENT_DOCUMENT_SYMBOL)
    def document_symbol(params: types.DocumentSymbolParams):
        return [to_symbol(d) for d in analysis(params.text_document.uri).symbols()]

    return server


class SourceWatcher:
    """Detects edits to the compiler's own source files (*.py, *.c) so a stale server never lingers."""

    def __init__(self, directory: Optional[str] = None):
        self.dir = directory or os.path.dirname(os.path.abspath(__file__))
        self.snapshot = self.scan()

    def scan(self) -> dict:
        out = {}
        for name in sorted(os.listdir(self.dir)):
            if name.endswith((".py", ".c")):
                try:
                    st = os.stat(os.path.join(self.dir, name))
                    out[name] = (st.st_mtime_ns, st.st_size)
                except OSError:
                    pass
        return out

    def changed(self) -> bool:
        return self.scan() != self.snapshot

    def run(self, on_change, interval: float = 1.0, debounce: float = 0.5) -> None:
        while True:
            time.sleep(interval)
            if self.changed():
                time.sleep(debounce)           # let multi-file edits / saves settle
                on_change()
                return


def _exit_for_restart() -> None:
    sys.stderr.write("pac lsp: compiler sources changed, exiting so the client restarts a fresh server\n")
    sys.stderr.flush()
    os._exit(0)


def main(include_dirs: Optional[list[str]] = None) -> None:
    """Start the server. Auto-exits when pa_lang sources change (VS Code's client restarts it).

    Disable with PA_LSP_AUTORELOAD=0; PA_LSP_WATCH_DIR overrides the watched directory (tests).
    """
    if os.environ.get("PA_LSP_AUTORELOAD", "1") != "0":
        watcher = SourceWatcher(os.environ.get("PA_LSP_WATCH_DIR"))
        threading.Thread(target=watcher.run, args=(_exit_for_restart,), daemon=True).start()
    build_server(include_dirs=include_dirs).start_io()


if __name__ == "__main__":
    main()
