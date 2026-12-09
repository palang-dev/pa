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


def _extract_pa_symbols(path: Path, search_dirs: list[str]) -> list[dict]:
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
            sig = f"@struct {node.name} {{ {', '.join(fields)} }}"
            item = {"kind": "struct", "name": node.name, "line": node.lineno, "signature": sig}
            doc = _doc_summary(node)
            if doc:
                item["doc"] = doc
            symbols.append(item)
        elif isinstance(node, ast.FunctionDef):
            if node.name.startswith("_"):
                continue
            decs = _decorators(node)
            prefix = ""
            if "export" in decs:
                prefix += "@export "
            if "parallel" in decs:
                prefix += "@parallel "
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
            item = {"kind": "function", "name": node.name, "line": node.lineno, "signature": sig}
            doc = _doc_summary(node)
            if doc:
                item["doc"] = doc
            symbols.append(item)
    return symbols


def _extract_paw_symbols(path: Path) -> list[dict]:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, str(path))
    symbols: list[dict] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
            params = [f"{a.arg}: {_fmt_ann(a.annotation)}" for a in node.args.args]
            ret = _fmt_ann(node.returns) if node.returns is not None else "void"
            sig = f"def {node.name}({', '.join(params)}) -> {ret}"
            item = {"kind": "paw_function", "name": node.name, "line": node.lineno, "signature": sig}
            doc = _doc_summary(node)
            if doc:
                item["doc"] = doc
            symbols.append(item)
    return symbols


def _resolve_targets(target: str, include_dirs: Optional[list[str]]) -> list[Path]:
    p = Path(target)
    if p.is_file() and p.suffix in (".pa", ".paw"):
        return [p]
    if p.is_dir():
        found: list[Path] = []
        for root, _, files in os.walk(p):
            if any(x in root for x in (".venv", "__pycache__", ".git", "node_modules", ".build")):
                continue
            for fn in sorted(files):
                if fn.endswith((".pa", ".paw")):
                    found.append(Path(root) / fn)
        return found

    # Module-name resolution via search dirs (local, -I, PA_PATH, installed pa_lang.libs)
    dirs = [os.getcwd()] + list(include_dirs or []) + extra_pa_search_dirs()
    pa_mod = find_pa(target, dirs)
    if pa_mod:
        return [Path(pa_mod)]
    paw_mod = find_paw(target, dirs)
    if paw_mod:
        return [Path(paw_mod)]
    return []


def collect_signatures(target: str, include_dirs: Optional[list[str]] = None) -> list[dict]:
    files = _resolve_targets(target, include_dirs)
    out: list[dict] = []
    for f in files:
        dirs = default_search_dirs(str(f)) + list(include_dirs or [])
        syms = _extract_paw_symbols(f) if f.suffix == ".paw" else _extract_pa_symbols(f, dirs)
        out.append({"file": str(f), "module": f.stem, "kind": f.suffix.lstrip("."), "symbols": syms})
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
