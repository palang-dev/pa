"""Zero-token deterministic AST auto-fixer for `pac check --fix`.

Rewrites high-confidence, 100%-deterministic mistakes in `.pa` files in place
without invoking an LLM:
  1. Removes `import math` / `from math import ...` and rewrites `math.<fn>`
     calls to Pa's built-in math globals (`PA_E001`).
  2. Rewrites constant negative indexes `a[-k]` to `a[len(a) - k]` (`PA_E073`).
  3. Wraps non-aliasing mutated call-site arguments in `mut(...)` (`PA_E050`).
  4. Converts calls exceeding 5 positional arguments to keyword arguments (`PA_E051`).
  5. Strips redundant type annotations on non-`@export` parameters and inside
     function bodies (`PA_E005`).
  6. Synchronizes `list[T, N]` <-> `Vec[T]` return annotations on non-`@export`
     functions when inference disagrees (`PA_E085`).
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Optional

from .diagnostics import DiagnosticSink
from .infer import _decorators, analyze
from .modules import link_modules
from .stdlib_spec import STDLIB_PRIMITIVES
from .types import (
    INTRINSICS,
    MATH_BINARY,
    MATH_UNARY,
    UNKNOWN,
    BytesOwned,
    HandleT,
    StrOwned,
    Vec,
    has_owned_field,
    resolve,
)
from .validator import MAX_POS_ARGS, Validator, default_search_dirs, walk_code

MATH_BUILTINS = set(MATH_UNARY) | set(MATH_BINARY)
MATH_ATTR_REMAP = {name: name for name in MATH_BUILTINS}
MATH_ATTR_REMAP.update({
    "fabs": "abs",
    "pi": "3.141592653589793",
    "tau": "6.283185307179586",
})


def _line_offsets(source: str) -> list[int]:
    """Return 1-indexed byte/char offset of the start of each line."""
    offsets = [0, 0]
    pos = 0
    for line in source.splitlines(keepends=True):
        pos += len(line)
        offsets.append(pos)
    return offsets


def _node_span(source: str, line_offs: list[int], node: ast.AST) -> Optional[tuple[int, int]]:
    ln = getattr(node, "lineno", None)
    col = getattr(node, "col_offset", None)
    eln = getattr(node, "end_lineno", None)
    ecol = getattr(node, "end_col_offset", None)
    if None in (ln, col, eln, ecol):
        return None
    # AST col_offset is UTF-8 byte offset within the line; convert to str index safely
    lines = source.splitlines(keepends=True)
    if ln < 1 or eln > len(lines):
        return None
    start_char = len(lines[ln - 1].encode("utf-8")[:col].decode("utf-8"))
    end_char = len(lines[eln - 1].encode("utf-8")[:ecol].decode("utf-8"))
    return line_offs[ln] + start_char, line_offs[eln] + end_char


def _line_delete_span(source: str, line_offs: list[int], node: ast.AST) -> Optional[tuple[int, int]]:
    ln = getattr(node, "lineno", None)
    eln = getattr(node, "end_lineno", None)
    if ln is None or eln is None:
        return None
    lines = source.splitlines(keepends=True)
    if ln < 1 or eln > len(lines):
        return None
    return line_offs[ln], line_offs[eln] + len(lines[eln - 1])


def _apply_edits(source: str, edits: list[tuple[int, int, str]]) -> str:
    if not edits:
        return source
    # Deduplicate and sort descending; skip overlapping edits defensively
    ordered = sorted(set(edits), key=lambda e: (e[0], e[1]), reverse=True)
    out = source
    last_start = len(source) + 1
    for start, end, repl in ordered:
        if end > last_start or start < 0 or end > len(out):
            continue
        out = out[:start] + repl + out[end:]
        last_start = start
    return out


def _fix_math_imports(source: str, tree: ast.Module) -> tuple[str, list[dict]]:
    line_offs = _line_offsets(source)
    edits: list[tuple[int, int, str]] = []
    fixes: list[dict] = []

    math_aliases: set[str] = set()
    math_import_nodes: list[ast.Import] = []
    from_math_nodes: list[ast.ImportFrom] = []

    for node in tree.body:
        if isinstance(node, ast.Import):
            if len(node.names) == 1 and node.names[0].name == "math":
                math_aliases.add(node.names[0].asname or "math")
                math_import_nodes.append(node)
        elif isinstance(node, ast.ImportFrom) and node.module == "math":
            if all(a.name in MATH_ATTR_REMAP and a.asname is None for a in node.names):
                from_math_nodes.append(node)

    # Check if every math.<attr> usage is in MATH_ATTR_REMAP
    if math_aliases:
        all_supported = True
        attr_nodes: list[tuple[ast.Attribute, str]] = []
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in math_aliases:
                if n.attr in MATH_ATTR_REMAP:
                    attr_nodes.append((n, MATH_ATTR_REMAP[n.attr]))
                else:
                    all_supported = False
                    break
        if all_supported:
            for imp in math_import_nodes:
                span = _line_delete_span(source, line_offs, imp)
                if span:
                    edits.append((span[0], span[1], ""))
                    fixes.append({
                        "code": "PA_E001",
                        "line": imp.lineno,
                        "description": "removed unnecessary `import math` (math functions are built-in globals)",
                    })
            for attr_node, repl in attr_nodes:
                span = _node_span(source, line_offs, attr_node)
                if span:
                    edits.append((span[0], span[1], repl))

    for imp in from_math_nodes:
        span = _line_delete_span(source, line_offs, imp)
        if span:
            edits.append((span[0], span[1], ""))
            fixes.append({
                "code": "PA_E001",
                "line": imp.lineno,
                "description": "removed unnecessary `from math import ...` (math functions are built-in globals)",
            })

    return _apply_edits(source, edits), fixes


def _iter_all_funcs(tree: ast.Module):
    """Yield `(qualified_name, fn_node)` for top-level functions and `@struct` methods."""
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            yield node.name, node
        elif isinstance(node, ast.ClassDef) and "struct" in _decorators(node):
            for st in node.body:
                if isinstance(st, ast.FunctionDef):
                    yield f"{node.name}__{st.name}", st


def _fix_missing_mut(source: str, tree: ast.Module, filename: str, search_dirs: Optional[list]) -> tuple[str, list[dict]]:
    sink = DiagnosticSink(source, filename)
    dirs = search_dirs if search_dirs is not None else default_search_dirs(filename)
    try:
        linked_tree, _imp, _paw = link_modules(tree, filename, dirs, sink)
    except Exception:
        linked_tree = tree
    v = Validator(linked_tree, sink, dirs)
    mutated = v.compute_mutated()

    line_offs = _line_offsets(source)
    edits: list[tuple[int, int, str]] = []
    fixes: list[dict] = []

    for fn in v.funcs.values():
        if getattr(fn, "_pa_src_file", filename) != filename:
            continue
        for n in walk_code(fn):
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)):
                continue
            callee = n.func.id
            all_args = list(n.args) + [kw.value for kw in n.keywords]
            # Count root variable occurrences across all arguments to avoid introducing PA_E089 aliasing
            root_counts: dict[str, int] = {}
            for arg in all_args:
                inner = arg.args[0] if Validator.is_mut_call(arg) and arg.args else arg
                rn = Validator.root_name(inner)
                if rn:
                    root_counts[rn] = root_counts.get(rn, 0) + 1

            targets: list[ast.AST] = []
            if callee == "zeroize" and n.args and not Validator.is_mut_call(n.args[0]):
                targets.append(n.args[0])
            elif callee in STDLIB_PRIMITIVES:
                for midx in STDLIB_PRIMITIVES[callee].mut_args:
                    if midx < len(n.args) and not Validator.is_mut_call(n.args[midx]):
                        targets.append(n.args[midx])
            elif callee in v.funcs:
                params = [a.arg for a in v.funcs[callee].args.args]
                bound = list(zip(params, n.args)) + [(k.arg, k.value) for k in n.keywords]
                mut_params = mutated.get(callee, set())
                for p, arg in bound:
                    if p in mut_params and not Validator.is_mut_call(arg):
                        targets.append(arg)

            for arg in targets:
                if not isinstance(arg, (ast.Name, ast.Subscript)):
                    continue
                rn = Validator.root_name(arg)
                if rn and root_counts.get(rn, 0) > 1:
                    continue  # skip aliasing cases (PA_E089 requires explicit copy)
                span = _node_span(source, line_offs, arg)
                if span:
                    orig = source[span[0] : span[1]]
                    edits.append((span[0], span[1], f"mut({orig})"))
                    fixes.append({
                        "code": "PA_E050",
                        "line": getattr(arg, "lineno", n.lineno),
                        "description": f"wrapped mutated argument `{orig}` in `mut({orig})` for `{callee}()`",
                    })

    return _apply_edits(source, edits), fixes


def _fix_negative_index(source: str, tree: ast.Module) -> tuple[str, list[dict]]:
    """Rewrite constant negative subscripts `a[-k]` -> `a[len(a) - k]` for pure targets (`PA_E073`)."""
    line_offs = _line_offsets(source)
    edits: list[tuple[int, int, str]] = []
    fixes: list[dict] = []

    for n in ast.walk(tree):
        if not isinstance(n, ast.Subscript):
            continue
        if not isinstance(n.value, (ast.Name, ast.Attribute)):
            continue
        sl = n.slice
        if (
            isinstance(sl, ast.UnaryOp)
            and isinstance(sl.op, ast.USub)
            and isinstance(sl.operand, ast.Constant)
            and isinstance(sl.operand.value, int)
            and not isinstance(sl.operand.value, bool)
            and sl.operand.value > 0
        ):
            val_span = _node_span(source, line_offs, n.value)
            sl_span = _node_span(source, line_offs, sl)
            if val_span and sl_span:
                target_txt = source[val_span[0] : val_span[1]]
                k = sl.operand.value
                edits.append((sl_span[0], sl_span[1], f"len({target_txt}) - {k}"))
                fixes.append({
                    "code": "PA_E073",
                    "line": getattr(sl, "lineno", getattr(n, "lineno", 1)),
                    "description": f"rewrote negative index `{target_txt}[-{k}]` to `{target_txt}[len({target_txt}) - {k}]`",
                })

    return _apply_edits(source, edits), fixes


def _fix_positional_args_to_kwargs(source: str, tree: ast.Module) -> tuple[str, list[dict]]:
    """Rewrite calls with > MAX_POS_ARGS positional arguments to keyword arguments (`PA_E051`)."""
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    line_offs = _line_offsets(source)
    edits: list[tuple[int, int, str]] = []
    fixes: list[dict] = []

    for fn in funcs.values():
        for n in walk_code(fn):
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)):
                continue
            callee = n.func.id
            if callee in INTRINSICS or callee not in funcs:
                continue
            if len(n.args) <= MAX_POS_ARGS:
                continue
            params = [a.arg for a in funcs[callee].args.args]
            if len(n.args) > len(params):
                continue
            existing_kw = {kw.arg for kw in n.keywords if kw.arg}
            target_params = params[: len(n.args)]
            if any(p in existing_kw for p in target_params):
                continue
            for p_name, arg in zip(target_params, n.args):
                span = _node_span(source, line_offs, arg)
                if span:
                    orig = source[span[0] : span[1]]
                    edits.append((span[0], span[1], f"{p_name}={orig}"))
            fixes.append({
                "code": "PA_E051",
                "line": n.lineno,
                "description": f"converted {len(n.args)} positional arguments in `{callee}(...)` to keyword arguments",
            })

    return _apply_edits(source, edits), fixes


def _is_dynamic_vec_return(ret_ann: Optional[ast.AST]) -> bool:
    """True if return annotation is `Vec[T]` or 1-arg `list[T]` (not fixed `list[T, N]`)."""
    if not (isinstance(ret_ann, ast.Subscript) and isinstance(ret_ann.value, ast.Name)):
        return False
    head = ret_ann.value.id
    if head == "Vec":
        return True
    if head == "list" and not isinstance(ret_ann.slice, ast.Tuple):
        return True
    return False


_VEC_RESIZE_METHODS = {"append", "pop", "clear", "reserve"}


def _collect_vec_resize_params(tree: ast.Module) -> dict[str, set[str]]:
    """Map func name -> set of param names resized via .append/.pop/.clear/.reserve (transitively)."""
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    resizing: dict[str, set[str]] = {}
    for fname, fn in funcs.items():
        pnames = {a.arg for a in fn.args.args}
        hit: set[str] = set()
        for n in walk_code(fn):
            if (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr in _VEC_RESIZE_METHODS
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id in pnames
            ):
                hit.add(n.func.value.id)
        resizing[fname] = hit

    changed = True
    while changed:
        changed = False
        for fname, fn in funcs.items():
            pnames = {a.arg for a in fn.args.args}
            for n in walk_code(fn):
                if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in funcs):
                    continue
                callee = n.func.id
                if not resizing[callee]:
                    continue
                cparams = [a.arg for a in funcs[callee].args.args]
                bound = list(zip(cparams, n.args)) + [(kw.arg, kw.value) for kw in n.keywords if kw.arg]
                for cp, arg in bound:
                    if cp not in resizing[callee]:
                        continue
                    inner = arg.args[0] if (Validator.is_mut_call(arg) and arg.args) else arg
                    if isinstance(inner, ast.Name) and inner.id in pnames and inner.id not in resizing[fname]:
                        resizing[fname].add(inner.id)
                        changed = True
    return resizing


def _fix_fixed_list_mutated_as_vec(source: str, tree: ast.Module) -> tuple[str, list[dict]]:
    """Rewrite local fixed-size list literals resized via .append/.pop/.clear/.reserve into dynamic Vec (`PA_E071`)."""
    line_offs = _line_offsets(source)
    edits: list[tuple[int, int, str]] = []
    fixes: list[dict] = []
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    vec_params = _collect_vec_resize_params(tree)

    for fn in funcs.values():
        candidates: dict[str, tuple[ast.Assign, str, ast.AST]] = {}
        assign_counts: dict[str, int] = {}
        for st in fn.body:
            if not (isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name)):
                continue
            vname = st.targets[0].id
            assign_counts[vname] = assign_counts.get(vname, 0) + 1
            if isinstance(st.value, ast.List) and len(st.value.elts) >= 1 and not any(
                isinstance(x, ast.List) for x in st.value.elts
            ):
                candidates[vname] = (st, "list", st.value)
            elif (
                isinstance(st.value, ast.BinOp)
                and isinstance(st.value.op, ast.Mult)
                and isinstance(st.value.left, ast.List)
                and len(st.value.left.elts) == 1
                and not isinstance(st.value.left.elts[0], ast.List)
                and isinstance(st.value.right, ast.Constant)
                and isinstance(st.value.right.value, int)
                and not isinstance(st.value.right.value, bool)
                and st.value.right.value > 0
            ):
                candidates[vname] = (st, "repeat", st.value)

        if not candidates:
            continue

        resized_vars: set[str] = set()
        for n in walk_code(fn):
            if not isinstance(n, ast.Call):
                continue
            if (
                isinstance(n.func, ast.Attribute)
                and n.func.attr in _VEC_RESIZE_METHODS
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id in candidates
            ):
                resized_vars.add(n.func.value.id)
            elif isinstance(n.func, ast.Name) and n.func.id in funcs and vec_params.get(n.func.id):
                callee = n.func.id
                cparams = [a.arg for a in funcs[callee].args.args]
                bound = list(zip(cparams, n.args)) + [(kw.arg, kw.value) for kw in n.keywords if kw.arg]
                for cp, arg in bound:
                    if cp not in vec_params[callee]:
                        continue
                    inner = arg.args[0] if (Validator.is_mut_call(arg) and arg.args) else arg
                    if isinstance(inner, ast.Name) and inner.id in candidates:
                        resized_vars.add(inner.id)

        for vname in sorted(resized_vars, key=lambda v: candidates[v][0].lineno):
            if assign_counts.get(vname) != 1:
                continue
            assign_node, kind, val_node = candidates[vname]
            as_span = _node_span(source, line_offs, assign_node)
            if not as_span:
                continue
            indent = " " * assign_node.col_offset
            if kind == "list":
                assert isinstance(val_node, ast.List)
                elem_srcs = []
                for e in val_node.elts:
                    es = _node_span(source, line_offs, e)
                    if es:
                        elem_srcs.append(source[es[0] : es[1]].strip())
                if len(elem_srcs) != len(val_node.elts):
                    continue
                built = [f"{vname} = [{elem_srcs[0]}] * 0"]
                for esrc in elem_srcs:
                    built.append(f"{indent}{vname}.append({esrc})")
                edits.append((as_span[0], as_span[1], "\n".join(built)))
            else:
                assert isinstance(val_node, ast.BinOp) and isinstance(val_node.left, ast.List)
                es = _node_span(source, line_offs, val_node.left.elts[0])
                if not es:
                    continue
                esrc = source[es[0] : es[1]].strip()
                kval = val_node.right.value
                len_var = f"__pa_len_{vname}"
                built = [f"{len_var} = {kval}", f"{indent}{vname} = [{esrc}] * {len_var}"]
                edits.append((as_span[0], as_span[1], "\n".join(built)))
            fixes.append({
                "code": "PA_E071",
                "line": assign_node.lineno,
                "description": f"converted fixed list `{vname}` in `{fn.name}()` to dynamic Vec for resize methods",
            })

    return _apply_edits(source, edits), fixes


def _fix_fixed_list_return_for_vec(source: str, tree: ast.Module) -> tuple[str, list[dict]]:
    """Rewrite non-empty list literal returned from `-> list[T]`/`-> Vec[T]` into dynamic Vec (`PA_E085`)."""
    line_offs = _line_offsets(source)
    lines = source.splitlines(keepends=True)
    edits: list[tuple[int, int, str]] = []
    fixes: list[dict] = []

    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef) or not _is_dynamic_vec_return(fn.returns):
            continue
        # Track top-level simple `var = [e0, e1, ...]` assignments inside fn.body
        list_assigns: dict[str, tuple[ast.Assign, ast.List]] = {}
        assign_counts: dict[str, int] = {}
        for st in fn.body:
            if (
                isinstance(st, ast.Assign)
                and len(st.targets) == 1
                and isinstance(st.targets[0], ast.Name)
            ):
                vname = st.targets[0].id
                assign_counts[vname] = assign_counts.get(vname, 0) + 1
                if isinstance(st.value, ast.List) and len(st.value.elts) >= 1:
                    list_assigns[vname] = (st, st.value)

        for st in fn.body:
            if not isinstance(st, ast.Return) or st.value is None:
                continue
            # Case A: `return [e0, e1, ...]`
            if isinstance(st.value, ast.List) and len(st.value.elts) >= 1:
                st_span = _node_span(source, line_offs, st)
                if not st_span:
                    continue
                indent = " " * st.col_offset
                elem_srcs = []
                for e in st.value.elts:
                    es = _node_span(source, line_offs, e)
                    if es:
                        elem_srcs.append(source[es[0] : es[1]].strip())
                if len(elem_srcs) != len(st.value.elts):
                    continue
                built = [f"__pa_vec = [{elem_srcs[0]}] * 0"]
                for esrc in elem_srcs:
                    built.append(f"{indent}__pa_vec.append({esrc})")
                built.append(f"{indent}return __pa_vec")
                edits.append((st_span[0], st_span[1], "\n".join(built)))
                fixes.append({
                    "code": "PA_E085",
                    "line": st.lineno,
                    "description": f"converted fixed list literal return in `{fn.name}()` to dynamic Vec construction",
                })
            # Case B: `w = [e0, e1, ...]; ...; return w`
            elif isinstance(st.value, ast.Name) and st.value.id in list_assigns and assign_counts.get(st.value.id) == 1:
                vname = st.value.id
                assign_node, lst_node = list_assigns.pop(vname)
                as_span = _node_span(source, line_offs, assign_node)
                if not as_span:
                    continue
                indent = " " * assign_node.col_offset
                elem_srcs = []
                for e in lst_node.elts:
                    es = _node_span(source, line_offs, e)
                    if es:
                        elem_srcs.append(source[es[0] : es[1]].strip())
                if len(elem_srcs) != len(lst_node.elts):
                    continue
                built = [f"{vname} = [{elem_srcs[0]}] * 0"]
                for esrc in elem_srcs:
                    built.append(f"{indent}{vname}.append({esrc})")
                edits.append((as_span[0], as_span[1], "\n".join(built)))
                fixes.append({
                    "code": "PA_E085",
                    "line": assign_node.lineno,
                    "description": f"converted fixed list `{vname}` in `{fn.name}()` to dynamic Vec construction",
                })

    _ = lines
    return _apply_edits(source, edits), fixes


def _fix_redundant_annotations(source: str, tree: ast.Module) -> tuple[str, list[dict]]:
    """Strip redundant annotations on non-@export params and inside function bodies (`PA_E005`).

    Preserves valid PEP 526 `x: Vec[T] = []` empty-list hints, normalizes `x: list[T] = []`
    to `x: Vec[T] = []`, removes bare redundant `x: T` declarations when `x` is assigned later,
    and covers both top-level functions and `@struct` methods.
    """
    line_offs = _line_offsets(source)
    edits: list[tuple[int, int, str]] = []
    fixes: list[dict] = []

    for _qname, node in _iter_all_funcs(tree):
        is_export = "export" in _decorators(node)
        if not is_export:
            all_params = list(node.args.posonlyargs) + list(node.args.args) + list(node.args.kwonlyargs)
            for arg in all_params:
                if arg.annotation is not None:
                    span = _node_span(source, line_offs, arg)
                    if span:
                        edits.append((span[0], span[1], arg.arg))
                        fixes.append({
                            "code": "PA_E005",
                            "line": arg.lineno,
                            "description": f"removed redundant parameter annotation on non-@export `{node.name}({arg.arg})`",
                        })
        assigned_names: set[str] = set()
        for n in walk_code(node):
            if isinstance(n, ast.Assign):
                for tgt in n.targets:
                    if isinstance(tgt, ast.Name):
                        assigned_names.add(tgt.id)
                    elif isinstance(tgt, ast.Tuple):
                        for el in tgt.elts:
                            if isinstance(el, ast.Name):
                                assigned_names.add(el.id)
        for n in walk_code(node):
            if not isinstance(n, ast.AnnAssign):
                continue
            if n.value is None:
                if isinstance(n.target, ast.Name) and n.target.id in assigned_names:
                    span = _line_delete_span(source, line_offs, n)
                    if span:
                        edits.append((span[0], span[1], ""))
                        fixes.append({
                            "code": "PA_E005",
                            "line": n.lineno,
                            "description": f"removed bare local declaration `{n.target.id}: ...`",
                        })
                continue
            if (
                isinstance(n.target, ast.Name)
                and isinstance(n.value, ast.List)
                and len(n.value.elts) == 0
                and isinstance(n.annotation, ast.Subscript)
                and isinstance(n.annotation.value, ast.Name)
            ):
                if n.annotation.value.id == "Vec":
                    continue
                if n.annotation.value.id == "list" and not isinstance(n.annotation.slice, ast.Tuple):
                    head_span = _node_span(source, line_offs, n.annotation.value)
                    if head_span:
                        edits.append((head_span[0], head_span[1], "Vec"))
                        fixes.append({
                            "code": "PA_E005",
                            "line": n.lineno,
                            "description": f"rewrote empty list hint `{n.target.id}: list[T] = []` to `Vec[T]`",
                        })
                        continue
            st_span = _node_span(source, line_offs, n)
            t_span = _node_span(source, line_offs, n.target)
            v_span = _node_span(source, line_offs, n.value)
            if st_span and t_span and v_span:
                lhs = source[t_span[0] : t_span[1]]
                rhs = source[v_span[0] : v_span[1]]
                edits.append((st_span[0], st_span[1], f"{lhs} = {rhs}"))
                fixes.append({
                    "code": "PA_E005",
                    "line": n.lineno,
                    "description": f"removed redundant local variable annotation on `{lhs}`",
                })

    return _apply_edits(source, edits), fixes


def _is_concrete_pa_return(inf: str) -> bool:
    if not inf or inf == "any":
        return False
    return not any(tok in inf for tok in ("unknown", "<", ">", "(", ")"))


def _fix_vec_fixedlist_return_mismatch(
    source: str, tree: ast.Module, filename: str, search_dirs: Optional[list]
) -> tuple[str, list[dict]]:
    """Align non-@export return annotations to inferred Pa types (`PA_E085`).

    Handles `list[T, N]` <-> `Vec[T]`, `str_view` <-> `String`, `bytes_view` <-> `Bytes`,
    unknown Python annotations like `-> str`/`-> bytes`, and scalar/void mismatches,
    including files that import `libpa.*` or local modules and `@struct` methods.
    """
    sink = DiagnosticSink(source, filename)
    dirs = search_dirs if search_dirs is not None else default_search_dirs(filename)
    try:
        linked_tree, _imp, paw_paths = link_modules(tree, filename, dirs, sink)
        analyze(linked_tree, sink, source, filename, dirs, paw_paths=paw_paths)
    except Exception:
        return source, []

    mismatches: dict[str, tuple[str, str]] = {}
    for d in sink.items:
        if d.code == "PA_E085" and getattr(d, "file", filename) == filename:
            fn_name = d.inferred_context.get("function")
            decl = d.inferred_context.get("declared", "")
            inf = d.inferred_context.get("inferred", "")
            if fn_name and _is_concrete_pa_return(inf):
                mismatches[fn_name] = (decl, inf)
    if not mismatches:
        return source, []

    line_offs = _line_offsets(source)
    edits: list[tuple[int, int, str]] = []
    fixes: list[dict] = []

    for qname, fn in _iter_all_funcs(tree):
        if fn.returns is None or "export" in _decorators(fn):
            continue
        if qname not in mismatches:
            continue
        decl, inf = mismatches[qname]
        ret_span = _node_span(source, line_offs, fn.returns)
        if ret_span and source[ret_span[0] : ret_span[1]] != inf:
            orig_decl = decl or source[ret_span[0] : ret_span[1]]
            edits.append((ret_span[0], ret_span[1], inf))
            fixes.append({
                "code": "PA_E085",
                "line": fn.lineno,
                "description": f"aligned `{fn.name}()` return annotation `{orig_decl}` -> `{inf}` to match inferred type",
            })

    return _apply_edits(source, edits), fixes


def _fix_temp_raii(source: str, tree: ast.Module, filename: str, search_dirs: Optional[list]) -> tuple[str, list[dict]]:
    """Auto-extract unbound RAII owned temporaries into explicit locals (`PA_E072`)."""
    dirs = search_dirs if search_dirs is not None else default_search_dirs(filename)
    sink = DiagnosticSink(source, filename)
    try:
        linked_tree, _imp, paw_paths = link_modules(tree, filename, dirs, sink)
        mod = analyze(linked_tree, sink, source, filename, dirs, paw_paths=paw_paths)
    except Exception:
        return source, []

    if not any(d.code == "PA_E072" for d in sink.items):
        return source, []

    # Map (lineno, col, end_lineno, end_col) of PA_E072 expressions from the analyzed AST
    # back to the original parsed `tree` so edits apply cleanly to `source`.
    e072_spans: set[tuple[int, int, int, int]] = set()
    for fi in mod.funcs.values():
        parents: dict[int, ast.AST] = {}
        for n in ast.walk(fi.node):
            for ch in ast.iter_child_nodes(n):
                parents[id(ch)] = n

        def _is_bound(node: ast.AST) -> bool:
            par = parents.get(id(node))
            if isinstance(par, ast.Return):
                return True
            if isinstance(par, ast.Assign) and par.value is node and all(isinstance(t, (ast.Name, ast.Attribute)) for t in par.targets):
                return True
            if isinstance(par, ast.Tuple):
                gpar = parents.get(id(par))
                if (
                    isinstance(gpar, ast.Assign)
                    and gpar.value is par
                    and len(gpar.targets) == 1
                    and isinstance(gpar.targets[0], ast.Tuple)
                    and len(gpar.targets[0].elts) == len(par.elts)
                    and all(isinstance(t, (ast.Name, ast.Attribute)) for t in gpar.targets[0].elts)
                ):
                    return True
            kw_name = None
            if isinstance(par, ast.keyword) and par.value is node:
                kw_name = par.arg
                par = parents.get(id(par))
            if isinstance(par, ast.Call) and isinstance(par.func, ast.Name) and par.func.id in mod.structs:
                st = mod.structs[par.func.id]
                ft = st.field_type(kw_name) if kw_name is not None else None
                if ft is None and kw_name is None:
                    for idx, a in enumerate(par.args):
                        if a is node and idx < len(st.fields):
                            ft = st.fields[idx][1]
                            break
                rft = resolve(ft) if ft is not None else UNKNOWN
                if isinstance(rft, (Vec, HandleT)) or has_owned_field(rft):
                    return _is_bound(par)
            return False

        for n in ast.walk(fi.node):
            if getattr(n, "_pa_src_file", filename) != filename:
                continue
            if not isinstance(n, (ast.BinOp, ast.Call)) or (isinstance(n, ast.BinOp) and not isinstance(n.op, ast.Add)):
                continue
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "mut":
                continue
            nt = resolve(mod.expr_types.get(id(n), UNKNOWN))
            if not (isinstance(nt, (StrOwned, BytesOwned, HandleT)) or has_owned_field(nt)):
                continue
            par = parents.get(id(n))
            fused = isinstance(par, ast.BinOp) and isinstance(par.op, ast.Add) and isinstance(n, ast.BinOp) \
                and isinstance(resolve(mod.expr_types.get(id(par), UNKNOWN)), StrOwned)
            if fused or _is_bound(n):
                continue
            key = (
                getattr(n, "lineno", -1),
                getattr(n, "col_offset", -1),
                getattr(n, "end_lineno", -1),
                getattr(n, "end_col_offset", -1),
            )
            if -1 not in key:
                e072_spans.add(key)

    if not e072_spans:
        return source, []

    line_offs = _line_offsets(source)
    lines = source.splitlines(keepends=True)
    edits: list[tuple[int, int, str]] = []
    fixes: list[dict] = []

    def _collect_safe_temps(expr: Optional[ast.AST], out: list[ast.AST]) -> None:
        """Collect innermost safe-to-hoist PA_E072 nodes in evaluation order (skipping short-circuit branches)."""
        if expr is None or isinstance(expr, (ast.BoolOp, ast.IfExp)):
            return
        before = len(out)
        for ch in ast.iter_child_nodes(expr):
            _collect_safe_temps(ch, out)
        # Only extract innermost temp per pass so nested temps never produce overlapping edits
        if len(out) == before:
            key = (
                getattr(expr, "lineno", -1),
                getattr(expr, "col_offset", -1),
                getattr(expr, "end_lineno", -1),
                getattr(expr, "end_col_offset", -1),
            )
            if key in e072_spans:
                out.append(expr)

    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef):
            continue
        used_names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
        tmp_idx = 1

        def _next_tmp() -> str:
            nonlocal tmp_idx
            while f"_pa_tmp_{tmp_idx}" in used_names:
                tmp_idx += 1
            nm = f"_pa_tmp_{tmp_idx}"
            used_names.add(nm)
            tmp_idx += 1
            return nm

        def _visit_block(stmts: list[ast.stmt]) -> None:
            for st in stmts:
                if isinstance(st, ast.If):
                    _visit_block(st.body)
                    if st.orelse:
                        _visit_block(st.orelse)
                    # Hoisting out of a plain `if` test (not an `elif`) is semantics-preserving
                    if not (len(stmts) == 1 and getattr(st, "_pa_is_elif", False)):
                        temps: list[ast.AST] = []
                        _collect_safe_temps(st.test, temps)
                        _emit_hoists(st, temps)
                elif isinstance(st, (ast.For, ast.While)):
                    _visit_block(st.body)
                elif isinstance(st, (ast.Assign, ast.AugAssign, ast.Return, ast.Expr)):
                    temps = []
                    if isinstance(st, ast.Assign):
                        _collect_safe_temps(st.value, temps)
                    elif isinstance(st, ast.AugAssign):
                        _collect_safe_temps(st.value, temps)
                    elif isinstance(st, ast.Return):
                        _collect_safe_temps(st.value, temps)
                    elif isinstance(st, ast.Expr):
                        _collect_safe_temps(st.value, temps)
                    _emit_hoists(st, temps)

        def _emit_hoists(st: ast.stmt, temps: list[ast.AST]) -> None:
            if not temps:
                return
            st_ln = getattr(st, "lineno", None)
            if st_ln is None or st_ln < 1 or st_ln > len(lines):
                return
            raw_line = lines[st_ln - 1]
            indent = raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))]
            insert_pos = line_offs[st_ln]

            # Bare expression statement `temp_expr` -> `_pa_tmp_k = temp_expr`
            if isinstance(st, ast.Expr) and len(temps) == 1 and temps[0] is st.value:
                sp = _node_span(source, line_offs, temps[0])
                if sp:
                    nm = _next_tmp()
                    expr_src = source[sp[0] : sp[1]]
                    edits.append((sp[0], sp[1], f"{nm} = {expr_src}"))
                    fixes.append({
                        "code": "PA_E072",
                        "line": st_ln,
                        "description": f"bound temporary RAII expression to local `{nm}`",
                    })
                return

            hoist_lines: list[str] = []
            for tnode in temps:
                sp = _node_span(source, line_offs, tnode)
                if not sp:
                    continue
                nm = _next_tmp()
                expr_src = source[sp[0] : sp[1]]
                hoist_lines.append(f"{indent}{nm} = {expr_src}\n")
                edits.append((sp[0], sp[1], nm))
                fixes.append({
                    "code": "PA_E072",
                    "line": getattr(tnode, "lineno", st_ln),
                    "description": f"extracted temporary RAII expression into local `{nm}`",
                })
            if hoist_lines:
                edits.append((insert_pos, insert_pos, "".join(hoist_lines)))

        # Mark `elif` nodes so we never hoist out of an `elif` test across the `if` branch
        for n in ast.walk(fn):
            if isinstance(n, ast.If) and len(n.orelse) == 1 and isinstance(n.orelse[0], ast.If):
                n.orelse[0]._pa_is_elif = True

        _visit_block(fn.body)

    return _apply_edits(source, edits), fixes


def autofix_source(source: str, filename: str = "<mem>", search_dirs: Optional[list] = None) -> tuple[str, list[dict]]:
    """Apply deterministic AST auto-fixes to `.pa` source. Returns (new_source, applied_fixes)."""
    if filename.endswith(".paw"):
        return source, []
    try:
        tree = ast.parse(source, filename)
    except SyntaxError:
        return source, []

    all_fixes: list[dict] = []
    cur = source

    passes = [
        lambda s, t: _fix_math_imports(s, t),
        lambda s, t: _fix_redundant_annotations(s, t),
        lambda s, t: _fix_negative_index(s, t),
        lambda s, t: _fix_missing_mut(s, t, filename, search_dirs),
        lambda s, t: _fix_missing_mut(s, t, filename, search_dirs),
        lambda s, t: _fix_positional_args_to_kwargs(s, t),
        lambda s, t: _fix_fixed_list_mutated_as_vec(s, t),
        lambda s, t: _fix_fixed_list_return_for_vec(s, t),
        lambda s, t: _fix_vec_fixedlist_return_mismatch(s, t, filename, search_dirs),
        lambda s, t: _fix_temp_raii(s, t, filename, search_dirs),
        lambda s, t: _fix_temp_raii(s, t, filename, search_dirs),
        lambda s, t: _fix_temp_raii(s, t, filename, search_dirs),
    ]
    for fn_pass in passes:
        new_src, fixes = fn_pass(cur, tree)
        if fixes:
            try:
                tree = ast.parse(new_src, filename)
                cur = new_src
                all_fixes.extend(fixes)
            except SyntaxError:
                pass

    return cur, all_fixes


def autofix_file(path: str, include_dirs: Optional[list] = None) -> list[dict]:
    """Run deterministic auto-fixes on a `.pa` file in place. Returns applied fixes."""
    p = Path(path)
    if not p.is_file() or p.suffix != ".pa":
        return []
    orig = p.read_text(encoding="utf-8")
    dirs = default_search_dirs(path) + list(include_dirs or [])
    fixed, applied = autofix_source(orig, path, search_dirs=dirs)
    if applied and fixed != orig:
        p.write_text(fixed, encoding="utf-8")
    return applied
