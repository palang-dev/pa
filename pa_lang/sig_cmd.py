"""pac sig: emit a compact one-line-per-symbol signature index for `.pa` / `.paw` modules.

Designed so coding agents can inspect library APIs (e.g., libpa packages or sibling
`.pa`/`.paw` modules) in <10 tokens per symbol instead of reading full implementations.
"""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
from typing import Optional

from .diagnostics import DiagnosticSink
from .infer import _decorators, analyze
from .modules import extra_pa_search_dirs, find_pa
from .paw import find_paw
from .validator import default_search_dirs


def _fmt_ann(node: Optional[ast.AST]) -> str:
    return ast.unparse(node) if node is not None else "any"


def _doc_summary(node: ast.AST) -> str:
    doc = ast.get_docstring(node)
    if not doc:
        return ""
    first = " ".join(doc.strip().splitlines()[0].split())
    if len(first) > 84:
        first = first[:81].rstrip() + "..."
    return first


def _node_start_line(node: ast.AST) -> int:
    decs = getattr(node, "decorator_list", ())
    if decs:
        return min([node.lineno] + [d.lineno for d in decs])
    return node.lineno


def _node_end_line(node: ast.AST) -> int:
    return getattr(node, "end_lineno", None) or node.lineno


def _is_const_name(name: str) -> bool:
    if len(name) < 2:
        return False
    if not ("A" <= name[0] <= "Z"):
        return False
    has_upper = False
    for ch in name:
        if "A" <= ch <= "Z":
            has_upper = True
        elif not ("0" <= ch <= "9" or ch == "_"):
            return False
    return has_upper


def _count_src_lines(src: str) -> int:
    if not src:
        return 0
    n = src.count("\n")
    return n if src.endswith("\n") else n + 1


def _extract_deps(tree: ast.Module) -> list[str]:
    deps: list[str] = []
    seen: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name not in seen:
                    seen.add(alias.name)
                    deps.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = ("." * node.level) + (node.module or "")
            if mod and mod not in seen:
                seen.add(mod)
                deps.append(mod)
    return deps


def _extract_consts(tree: ast.Module) -> tuple[list[str], int, int]:
    names: list[str] = []
    first_line = 0
    last_line = 0
    for node in tree.body:
        name: Optional[str] = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name = node.target.id
        if name is not None and _is_const_name(name):
            names.append(name)
            sline = node.lineno
            eline = _node_end_line(node)
            first_line = sline if first_line == 0 else min(first_line, sline)
            last_line = max(last_line, eline)
    return names, first_line, last_line


def _extract_pa_symbols(
    path: Path,
    search_dirs: list[str],
    include_private: bool = False,
) -> tuple[list[dict], list[str]]:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, str(path))
    sink = DiagnosticSink(src, str(path))
    info = None
    try:
        info = analyze(tree, sink, src, str(path), search_dirs)
    except Exception:
        info = None

    symbols: list[dict] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and "struct" in _decorators(node):
            fields = [
                f"{st.target.id}: {_fmt_ann(st.annotation)}"
                for st in node.body
                if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name)
            ]
            sig = f"@struct {node.name} {{ {', '.join(fields)} }}" if fields else f"@struct {node.name} {{}}"
            item = {
                "kind": "struct",
                "name": node.name,
                "line": node.lineno,
                "end_line": _node_end_line(node),
                "signature": sig,
            }
            doc = _doc_summary(node)
            if doc:
                item["doc"] = doc
            symbols.append(item)
        elif isinstance(node, ast.FunctionDef):
            if not include_private and node.name.startswith("_"):
                continue
            decs = _decorators(node)
            prefix = ""
            if "export" in decs:
                prefix += "@export "
            if "parallel" in decs:
                prefix += "@parallel "
            if "inline" in decs:
                prefix += "@inline "
            fn_info = info.funcs.get(node.name) if info is not None else None
            params = []
            for arg in node.args.args:
                if arg.annotation is not None:
                    tstr = _fmt_ann(arg.annotation)
                elif fn_info is not None and arg.arg in fn_info.params:
                    tstr = fn_info.params[arg.arg].fmt()
                else:
                    tstr = "any"
                params.append(f"{arg.arg}: {tstr}")
            if node.returns is not None:
                ret = _fmt_ann(node.returns)
            elif fn_info is not None:
                ret = fn_info.ret.fmt()
            else:
                ret = "void"
            sig = f"{prefix}def {node.name}({', '.join(params)}) -> {ret}"
            item = {
                "kind": "function",
                "name": node.name,
                "line": node.lineno,
                "end_line": _node_end_line(node),
                "signature": sig,
            }
            doc = _doc_summary(node)
            if doc:
                item["doc"] = doc
            symbols.append(item)
    return symbols, _extract_deps(tree)


def _extract_paw_symbols(path: Path, include_private: bool = False) -> tuple[list[dict], list[str]]:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, str(path))
    symbols: list[dict] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and (include_private or not node.name.startswith("_")):
            params = [f"{a.arg}: {_fmt_ann(a.annotation)}" for a in node.args.args]
            ret = _fmt_ann(node.returns) if node.returns is not None else "void"
            sig = f"def {node.name}({', '.join(params)}) -> {ret}"
            item = {
                "kind": "paw_function",
                "name": node.name,
                "line": node.lineno,
                "end_line": _node_end_line(node),
                "signature": sig,
            }
            doc = _doc_summary(node)
            if doc:
                item["doc"] = doc
            symbols.append(item)
    return symbols, _extract_deps(tree)


_SKIP_DIRS = {"__pycache__", "node_modules", "dist", "build"}


def _resolve_targets_with_root(
    target: str, include_dirs: Optional[list[str]]
) -> tuple[list[Path], Optional[Path]]:
    p = Path(target)
    if p.is_file() and p.suffix in (".pa", ".paw"):
        return [p], None
    if p.is_dir():
        found: list[Path] = []
        for root, dirs, files in os.walk(p):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in _SKIP_DIRS)
            for fn in sorted(files):
                if fn.startswith(".") or fn.endswith(".__pac_test.pa"):
                    continue
                if fn.endswith((".pa", ".paw")):
                    found.append(Path(root) / fn)
        return found, p

    # Module-name resolution via search dirs (local, -I, PA_PATH, installed pa_lang.libs)
    dirs = [os.getcwd()] + list(include_dirs or []) + extra_pa_search_dirs()
    pa_mod = find_pa(target, dirs)
    if pa_mod:
        return [Path(pa_mod)], None
    paw_mod = find_paw(target, dirs)
    if paw_mod:
        return [Path(paw_mod)], None
    return [], None


def _resolve_targets(target: str, include_dirs: Optional[list[str]]) -> list[Path]:
    files, _ = _resolve_targets_with_root(target, include_dirs)
    return files


def collect_signatures(
    target: str,
    include_dirs: Optional[list[str]] = None,
    include_private: bool = False,
) -> list[dict]:
    files = _resolve_targets(target, include_dirs)
    out: list[dict] = []
    for f in files:
        dirs = default_search_dirs(str(f)) + list(include_dirs or [])
        if f.suffix == ".paw":
            syms, deps = _extract_paw_symbols(f, include_private=include_private)
        else:
            syms, deps = _extract_pa_symbols(f, dirs, include_private=include_private)
        out.append({"file": str(f), "module": f.stem, "kind": f.suffix.lstrip("."), "deps": deps, "symbols": syms})
    return out


def format_signatures(entries: list[dict], as_json: bool = False) -> str:
    if as_json:
        return json.dumps(entries, ensure_ascii=False, separators=(",", ":"))
    lines: list[str] = []
    for entry in entries:
        lines.append(f"# {entry['module']}.{entry['kind']} ({entry['file']})")
        for sym in entry["symbols"]:
            doc = sym.get("doc")
            lines.append(f"{sym['signature']}  # {doc}" if doc else sym["signature"])
    return "\n".join(lines)


def _fmt_pai_func(node: ast.FunctionDef) -> str:
    decs = _decorators(node)
    prefix = ""
    if "export" in decs:
        prefix += "@export "
    if "parallel" in decs:
        prefix += "@parallel "
    if "inline" in decs:
        prefix += "@inline "
    params = [
        f"{arg.arg}: {_fmt_ann(arg.annotation)}" if arg.annotation is not None else arg.arg
        for arg in node.args.args
    ]
    ret_part = f" -> {_fmt_ann(node.returns)}" if node.returns is not None else ""
    return f"{prefix}def {node.name}({', '.join(params)}){ret_part}"


def _fmt_pai_struct(node: ast.ClassDef) -> str:
    fields = [
        f"{st.target.id}: {_fmt_ann(st.annotation)}"
        for st in node.body
        if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name)
    ]
    if fields:
        return f"@struct {node.name} {{ {', '.join(fields)} }}"
    return f"@struct {node.name} {{}}"


def _extract_pai_module(path: Path, rel_path: str, include_private: bool = False) -> dict:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, str(path))
    deps = _extract_deps(tree)
    consts, cfirst, clast = _extract_consts(tree)
    items: list[str] = []
    symbol_count = 0
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and "struct" in _decorators(node):
            sline = _node_start_line(node)
            eline = _node_end_line(node)
            items.append(f"  {_fmt_pai_struct(node)}  # L{sline}-L{eline}")
            symbol_count += 1
            for st in node.body:
                if isinstance(st, ast.FunctionDef) and (include_private or not st.name.startswith("_")):
                    msline = _node_start_line(st)
                    meline = _node_end_line(st)
                    items.append(f"    {_fmt_pai_func(st)}  # L{msline}-L{meline}")
                    symbol_count += 1
        elif isinstance(node, ast.FunctionDef):
            if not include_private and node.name.startswith("_"):
                continue
            fline = _node_start_line(node)
            feline = _node_end_line(node)
            items.append(f"  {_fmt_pai_func(node)}  # L{fline}-L{feline}")
            symbol_count += 1
    return {
        "rel_path": rel_path,
        "total_lines": _count_src_lines(src),
        "deps": deps,
        "consts": consts,
        "consts_start": cfirst,
        "consts_end": clast,
        "items": items,
        "symbol_count": symbol_count,
    }


def collect_pai_modules(
    target: str,
    include_dirs: Optional[list[str]] = None,
    include_private: bool = False,
) -> list[dict]:
    files, root_dir = _resolve_targets_with_root(target, include_dirs)
    out: list[dict] = []
    for f in files:
        rel_path = f.relative_to(root_dir).as_posix() if root_dir is not None else f.name
        out.append(_extract_pai_module(f, rel_path=rel_path, include_private=include_private))
    return out


def format_pai(modules: list[dict]) -> str:
    total_files = len(modules)
    total_symbols = sum(m["symbol_count"] for m in modules)
    lines: list[str] = [f"# pa-index v1 | files={total_files} | symbols={total_symbols}"]
    for m in modules:
        lines.append("")
        tl = m["total_lines"]
        span = "L0-L0" if tl == 0 else f"L1-L{tl}"
        lines.append(f"@mod {m['rel_path']} ({span})")
        if m["deps"]:
            lines.append(f"  deps: {', '.join(m['deps'])}")
        if m["consts"]:
            cnames = m["consts"]
            if len(cnames) <= 12:
                clist = ", ".join(cnames)
            else:
                clist = ", ".join(cnames[:12]) + f" (+{len(cnames) - 12} more)"
            lines.append(f"  consts: {clist}  # L{m['consts_start']}-L{m['consts_end']}")
        for item in m["items"]:
            lines.append(item)
    return "\n".join(lines)
