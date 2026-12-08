"""AI self-healing diagnostics: structured JSON repair tickets + @struct surgery."""
from __future__ import annotations

import ast
import json
import os
from dataclasses import dataclass, field, asdict
from typing import Optional

# code -> (category, severity, skill_rule_ref, default strategy, anti-patterns)
CATALOG = {
    "PA_E000": ("syntax", "error", "pa-coder#python-syntax",
                "Fix the Python syntax error; Pa files must be valid Python.", []),
    "PA_E001": ("host-isolation", "error", "pa-coder#host-first-isolation",
                "Move the third-party usage into a <tool>.paw module (typed In -> Out signatures) and import that instead.",
                ["Do not import third-party libs in .pa", "Do not leak dynamic objects into .pa"]),
    "PA_E002": ("batching", "error", "pa-coder#batching-rule",
                "Pack inputs into one batch before the loop, cross the boundary once, then iterate the result.",
                ["Do not call a .paw function inside for/while", "Do not hide a .paw call in a helper called from a loop"]),
    "PA_E003": ("syntax-subset", "error", "pa-coder#clean-subset",
                "Rewrite with if/for/while and plain functions only.",
                ["No try/except, yield, closures, lambda, eval/exec, metaclass, reflection, *args/**kwargs"]),
    "PA_E004": ("memory-safety", "error", "pa-coder#alloc-free",
                "Pair every alloc with exactly one free on all exits; never use the pointer afterwards.",
                ["Do not free twice", "Do not return before free"]),
    "PA_E005": ("annotations", "error", "pa-coder#zero-annotation-bodies",
                "Remove annotations inside function bodies and on non-export parameters; annotate @struct fields and @export/.paw signatures (return annotations are allowed everywhere).",
                ["No Any/Union/Optional", "No redundant local annotations"]),
    "PA_E006": ("memory-safety", "error", "pa-coder#no-raw-alloc",
                "Use RAII Vec ([0] * n) and span(...) instead of raw alloc()/free(), or pass --allow-unsafe explicitly.",
                ["Do not use raw alloc()/free() pointers in normal Pa code"]),
    "PA_E011": ("inference", "error", "pa-coder#empty-list-inference",
                "Make the element type inferable: append a value, or use a fixed list like [0.0] * N.",
                ["Do not leave an empty list that is never appended"]),
    "PA_E030": ("layout", "error", "pa-coder#no-heterogeneous-list",
                "Promote the mixed row(s) to a @struct and use a contiguous Vec<Record> (AoS).",
                ["Do not mix element types in a list", "Do not use tuple/dict as a row substitute"]),
    "PA_E031": ("data-type", "error", "pa-coder#data-type-whitelist",
                "Replace dict/set/tuple with a @struct or a homogeneous list.",
                ["No dynamic dict", "No set", "No tuple"]),
    "PA_E040": ("memory-safety", "error", "pa-coder#span-escape",
                "Return an owned Vec<T>/value instead of a span over a local.",
                ["Do not return span() of a local container"]),
    "PA_E041": ("memory-safety", "error", "pa-coder#span-invalidation",
                "Do not append/rebind/mut() a container while a span borrowing it is still used afterwards; finish reading the span first or re-create it after mutation.",
                ["Do not mutate a Vec while a span over it is live (use-after-free on realloc)"]),
    "PA_E042": ("concurrency-safety", "error", "pa-coder#parallel-for",
                "Keep parallel loop iterations completely independent: do not mutate outer scalars, resize outer containers, pass outer variables via mut(), or write/read outer output arrays at indices other than the parallel loop variable.",
                ["No shared mutable state across iterations", "Write only to out[i] (disjoint index)", "No return/break/print/nested parallel inside parallel loops"]),
    "PA_E050": ("borrow", "error", "pa-coder#mut-borrow",
                "Wrap the argument in mut(...) at the call site because the callee mutates it.",
                ["Do not mutate through an implicit read-only borrow"]),
    "PA_E051": ("readability", "error", "pa-coder#keyword-args",
                "Pass arguments by keyword when a call exceeds 5 positional arguments (soft warning > 3, hard cap > 5).",
                ["No very long positional argument lists"]),
    "PA_E060": ("readability", "error", "pa-coder#function-size",
                "Split the function into smaller helpers (hard cap <= 90 logical lines; soft warning > 50).", []),
    "PA_E061": ("readability", "error", "pa-coder#complexity",
                "Reduce nested branches/loops with guard clauses or helpers (hard cap cyclomatic complexity <= 18; soft warning > 10; flat if/elif/else chains are exempt).", []),
    "PA_E062": ("readability", "error", "pa-coder#nesting",
                "Flatten nesting to <= 5 levels using early returns (soft warning > 3; flat elif chains stay at the same depth).", []),
    "PA_E070": ("memory-safety", "error", "pa-coder#no-ptr-alias",
                "Use copy(dst, src, count) or keep a single owner of the pointer.",
                ["Do not alias ptr[T] with bare assignment (double free)"]),
    "PA_E071": ("layout", "error", "pa-coder#no-implicit-heap",
                "Use span(arr, start, len), copy(...) or an explicit loop with append.",
                ["No arr[1:5] slices", "No a + b list concatenation", "No .extend()"]),
    "PA_E072": ("memory-safety", "error", "pa-coder#string-temporaries",
                "Bind the owned temporary to a local first (tmp = expr; use(tmp)) so RAII frees it, or run `pac check --fix` to auto-extract.",
                ["Do not concatenate or return-by-call an owned String/handle inside call arguments, comparisons or indexes"]),
    "PA_E073": ("memory-safety", "error", "pa-coder#no-negative-index",
                "Negative indexes are out of range in Pa: write a[len(a) - 1] instead of a[-1].",
                ["No Python-style negative indexing"]),
    "PA_E086": ("inference", "error", "pa-coder#stable-variable-types",
                "Use a new variable name for a value of a different type (a variable keeps one type).",
                ["Do not rebind a name to a different type or a different fixed length"]),
    "PA_E087": ("memory-safety", "error", "pa-coder#no-mutation-while-iterating",
                "Do not modify the list you are iterating over; iterate by index over a fixed range(len(x)) or build a second list.",
                ["No append/mut()/rebind of the iterated list inside the loop body"]),
    "PA_E088": ("definite-assignment", "error", "pa-coder#definite-assignment",
                "Assign the variable on every path before using it (initialise it before the if/loop).",
                ["Do not read a variable that is only assigned inside a branch or a loop body"]),
    "PA_E089": ("borrow", "error", "pa-coder#no-aliasing",
                "Do not pass the same variable twice in one call when one of them is mut(); copy it to a local first.",
                ["No f(v, mut(v))", "No f(mut(v), mut(v))"]),
    "PA_E080": ("boundary", "error", "pa-coder#paw-signature",
                "Give every public .paw function a static In -> Out signature (the 'header').", []),
    "PA_E082": ("boundary", "error", "pa-coder#paw-types",
                "Use only boundary types: scalars, str_view, span[T], list[T, N], Vec[T] (T numeric); return scalar | Vec[T] | void.", []),
    "PA_E083": ("boundary", "error", "pa-coder#paw-return",
                "Make every return path produce the declared return type (no implicit/explicit None, no int for f64).", []),
    "PA_E084": ("boundary", "error", "pa-coder#paw-readonly-input",
                "span/list/Vec parameters are read-only zero-copy views: copy first (np.array(arr)) before writing.", []),
    "PA_E085": ("annotations", "error", "pa-coder#return-annotation",
                "Make the `-> T` annotation match what the body actually returns (or fix the body).", []),
    "PA_E090": ("boundary", "error", "pa-coder#paw-call",
                "Call the .paw function with arguments matching its declared signature.", []),
    "PA_E091": ("security", "error", "pa-coder#paw-security",
                "Remove unsafe dynamic execution / deserialization / shell-injection calls from .paw (or pass --allow-unsafe if explicitly audited).",
                ["No eval/exec/compile/__import__", "No os.system/os.popen/subprocess(shell=True)", "No pickle/marshal/yaml.load"]),
    "PA_E081": ("annotations", "error", "pa-coder#export-annotations",
                "Annotate every parameter and the return type of @export functions.", []),
    "PA_W001": ("performance", "warning", "pa-coder#large-copy",
                "Pass by read-only borrow or use span(...) to avoid a >4KB memcpy.", []),
    "PA_W002": ("security", "warning", "pa-coder#paw-security",
                "Audit privileged capability usage (subprocess/ctypes) in .paw modules.", []),
    "PA_W051": ("readability", "warning", "pa-coder#keyword-args",
                "Consider passing arguments by keyword when a call has > 3 positional arguments (hard cap > 5; error under --strict).", []),
    "PA_W060": ("readability", "warning", "pa-coder#function-size",
                "Consider splitting functions longer than 50 logical lines into smaller helpers (hard cap > 90; error under --strict).", []),
    "PA_W061": ("readability", "warning", "pa-coder#complexity",
                "Consider simplifying functions with cyclomatic complexity > 10 (hard cap > 18; flat if/elif/else chains are exempt; error under --strict).", []),
    "PA_W062": ("readability", "warning", "pa-coder#nesting",
                "Consider flattening nesting deeper than 3 levels with guard returns (hard cap > 5; error under --strict).", []),
}


# Mapping from diagnostic code to on-demand micro-rule guide under `skills/rules/`
RULE_DOCS: dict[str, str] = {
    "PA_E001": "skills/rules/PA_E001_host_isolation.md",
    "PA_E002": "skills/rules/PA_E002_paw_batching.md",
    "PA_E030": "skills/rules/PA_E030_struct_surgery.md",
    "PA_E031": "skills/rules/PA_E030_struct_surgery.md",
    "PA_E040": "skills/rules/PA_E040_E041_span_lifetime.md",
    "PA_E041": "skills/rules/PA_E040_E041_span_lifetime.md",
    "PA_E042": "skills/rules/PA_E042_parallel_race.md",
    "PA_E050": "skills/rules/PA_E050_E089_borrow_mut.md",
    "PA_E089": "skills/rules/PA_E050_E089_borrow_mut.md",
    "PA_E051": "skills/rules/PA_E060_complexity_split.md",
    "PA_W051": "skills/rules/PA_E060_complexity_split.md",
    "PA_E060": "skills/rules/PA_E060_complexity_split.md",
    "PA_W060": "skills/rules/PA_E060_complexity_split.md",
    "PA_E061": "skills/rules/PA_E060_complexity_split.md",
    "PA_W061": "skills/rules/PA_E060_complexity_split.md",
    "PA_E062": "skills/rules/PA_E060_complexity_split.md",
    "PA_W062": "skills/rules/PA_E060_complexity_split.md",
    "PA_E071": "skills/rules/PA_E071_E073_memory_layout.md",
    "PA_E072": "skills/rules/PA_E071_E073_memory_layout.md",
    "PA_E073": "skills/rules/PA_E071_E073_memory_layout.md",
    "PA_E086": "skills/rules/PA_E071_E073_memory_layout.md",
    "PA_E087": "skills/rules/PA_E071_E073_memory_layout.md",
    "PA_E088": "skills/rules/PA_E071_E073_memory_layout.md",
}


# Upstream root-cause priority for fail-fast `--max-tickets` selection (lower = more upstream)
ROOT_CAUSE_PRIORITY: dict[str, int] = {
    "PA_E000": 0,   # syntax error
    "PA_E001": 10,  # host isolation / import
    "PA_E003": 15,  # unsupported syntax subset
    "PA_E031": 20,  # unsupported data type
    "PA_E030": 25,  # heterogeneous list
    "PA_E011": 30,  # uninferable empty list
    "PA_E086": 35,  # variable changed type
    "PA_E088": 38,  # definite assignment
    "PA_E080": 40,  # missing .paw sig
    "PA_E081": 42,  # missing @export sig
    "PA_E082": 44,  # disallowed .paw type
    "PA_E083": 46,  # .paw return mismatch
    "PA_E085": 48,  # return annotation mismatch
    "PA_E090": 49,  # .paw call mismatch
    "PA_E005": 50,  # redundant annotation
    "PA_E050": 55,  # missing mut()
    "PA_E089": 56,  # aliased mut()
    "PA_E040": 60,  # span escape
    "PA_E041": 61,  # span invalidation
    "PA_E042": 62,  # parallel data race
    "PA_E071": 65,  # implicit heap copy
    "PA_E072": 66,  # unbound String temp
    "PA_E073": 67,  # negative index
    "PA_E087": 68,  # mutation while iterating
    "PA_E002": 70,  # .paw in loop
    "PA_E004": 72,  # raw alloc leak
    "PA_E006": 73,  # raw alloc disabled
    "PA_E070": 74,  # ptr alias
    "PA_E084": 75,  # .paw readonly write
    "PA_E091": 76,  # unsafe dynamic call
    "PA_E060": 80,  # hard cap lines
    "PA_E061": 81,  # hard cap complexity
    "PA_E062": 82,  # hard cap nesting
    "PA_E051": 83,  # hard cap pos args
}


def select_root_cause_tickets(
    diags: list[Diagnostic],
    max_tickets: int,
    *,
    primary_files: Optional[set[str]] = None,
) -> list[Diagnostic]:
    """Select up to `max_tickets` highest-priority root-cause diagnostics (errors before warnings)."""
    if max_tickets <= 0 or len(diags) <= max_tickets:
        return diags
    abs_primary = {os.path.abspath(p) for p in primary_files} if primary_files else None

    def _is_dep(d: Diagnostic) -> int:
        if not abs_primary:
            return 0
        f = d.location.get("file", "")
        return 0 if (not f or os.path.abspath(f) in abs_primary) else 1

    ranked = sorted(
        diags,
        key=lambda d: (
            0 if d.severity == "error" else 1,
            ROOT_CAUSE_PRIORITY.get(d.code, 90),
            _is_dep(d),
            d.location["line"],
            d.location["col"],
        ),
    )
    return ranked[:max_tickets]


@dataclass
class Diagnostic:
    code: str
    category: str
    severity: str
    skill_rule_ref: str
    location: dict
    summary: str
    inferred_context: dict
    causal_chain: list
    source_context: list
    repair_plan: dict

    def to_dict(self) -> dict:
        return asdict(self)

    def to_compact_dict(
        self,
        *,
        target_file: Optional[str] = None,
        force_file: bool = False,
    ) -> dict:
        """Minimal-token diagnostic ticket omitting repeated source_context windows.

        Includes `"file"` only when `force_file` is True (multi-file checks) or when
        the diagnostic originates from a different file than `target_file` (e.g., an
        imported `.pa` module), saving tokens on single-file checks while avoiding
        ambiguous line numbers on cross-module failures.
        """
        out: dict = {
            "code": self.code,
            "severity": self.severity,
        }
        loc_file = self.location.get("file", "")
        if loc_file and (
            force_file
            or (target_file is not None and os.path.abspath(loc_file) != os.path.abspath(target_file))
        ):
            try:
                rel = os.path.relpath(loc_file)
                out["file"] = rel if len(rel) < len(loc_file) else loc_file
            except ValueError:
                out["file"] = loc_file
        out["line"] = self.location["line"]
        out["summary"] = self.summary
        if self.causal_chain:
            out["causal_chain"] = self.causal_chain[0]
        elif self.repair_plan.get("strategy"):
            out["causal_chain"] = self.repair_plan["strategy"]
        patches = self.repair_plan.get("suggested_patches")
        if patches:
            out["suggested_patches"] = patches
        rule_doc = RULE_DOCS.get(self.code)
        if rule_doc:
            out["rule_doc"] = rule_doc
        return out

    def brief(self) -> str:
        loc = self.location
        return f"{loc['file']}:{loc['line']}:{loc['col']}: {self.severity} {self.code}: {self.summary}"


class DiagnosticSink:
    def __init__(self, source: str = "", filename: str = "<mem>"):
        self.filename = filename
        self.source = source
        self.lines = source.splitlines()
        self.items: list[Diagnostic] = []
        self._source_cache: dict[str, list[str]] = {}
        if filename and source:
            self._source_cache[filename] = self.lines

    def register_sources(self, sources: Optional[dict[str, str]]) -> None:
        if not sources:
            return
        for path, src in sources.items():
            if path and src and path not in self._source_cache:
                self._source_cache[path] = src.splitlines()

    def _lines_for(self, file_path: str) -> list[str]:
        if file_path == self.filename:
            return self.lines
        cached = self._source_cache.get(file_path)
        if cached is not None:
            return cached
        if file_path and not file_path.startswith("<") and os.path.isfile(file_path):
            try:
                with open(file_path, encoding="utf-8") as f:
                    cached = f.read().splitlines()
                self._source_cache[file_path] = cached
                return cached
            except OSError:
                pass
        return []

    def _context(self, line: int, file_path: Optional[str] = None) -> list:
        lines = self._lines_for(file_path or self.filename)
        lo, hi = max(1, line - 3), min(len(lines), line + 3)
        return [{"line": n, "text": lines[n - 1], "mark": n == line} for n in range(lo, hi + 1)]

    def report(self, code: str, node, summary: str, *, inferred_context: Optional[dict] = None,
               causal_chain: Optional[list] = None, strategy: Optional[str] = None,
               patches: Optional[list] = None, line: Optional[int] = None,
               file_path: Optional[str] = None) -> Diagnostic:
        cat, sev, rule, default_strategy, avoid = CATALOG[code]
        ln = line if line is not None else getattr(node, "lineno", 1)
        col = getattr(node, "col_offset", 0) + 1 if node is not None else 1
        loc_file = file_path or (getattr(node, "_pa_src_file", None) if node is not None else None) or self.filename
        d = Diagnostic(
            code=code, category=cat, severity=sev, skill_rule_ref=rule,
            location={"file": loc_file, "line": ln, "col": col},
            summary=summary,
            inferred_context=inferred_context or {},
            causal_chain=causal_chain or [],
            source_context=self._context(ln, loc_file),
            repair_plan={"strategy": strategy or default_strategy,
                         "anti_patterns_to_avoid": list(avoid),
                         "suggested_patches": patches or []},
        )
        self.items.append(d)
        return d

    @property
    def errors(self) -> list:
        return [d for d in self.items if d.severity == "error"]

    def dump_json(self) -> str:
        return json.dumps([d.to_dict() for d in self.items], ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# @struct surgery for PA_E030
# ---------------------------------------------------------------------------
def struct_surgery(rows: list, struct_name: str = "Record") -> Optional[dict]:
    """Build a deterministic @struct patch from rows of AST nodes (list of list[ast.expr]).

    Each row is a list of element expressions. Columns become fields f0..fn typed by
    their literal values. Returns None if the column types are not consistent across rows.
    """
    from .types import I32, I64, F64, BOOL, STR_VIEW
    def lit_type(e):
        if isinstance(e, ast.Constant):
            v = e.value
            if isinstance(v, bool):
                return BOOL.name
            if isinstance(v, int):
                return I32.name if -2**31 <= v < 2**31 else I64.name
            if isinstance(v, float):
                return F64.name
            if isinstance(v, str):
                return STR_VIEW.name
        if isinstance(e, ast.UnaryOp) and isinstance(e.operand, ast.Constant):
            return lit_type(e.operand)
        return None
    if not rows or not rows[0]:
        return None
    width = len(rows[0])
    cols: list = [None] * width
    for row in rows:
        if len(row) != width:
            return None
        for i, e in enumerate(row):
            t = lit_type(e)
            if t is None or (cols[i] not in (None, t)):
                return None
            cols[i] = t
    fields = "\n".join(f"    f{i}: {t}" for i, t in enumerate(cols))
    struct_src = f"@struct\nclass {struct_name}:\n{fields}\n"
    ctor = ", ".join(
        f"{struct_name}(" + ", ".join(f"f{i}={ast.unparse(e)}" for i, e in enumerate(row)) + ")"
        for row in rows)
    return {"struct_definition": struct_src, "columns": cols,
            "literal": f"[{ctor}]", "target_layout": f"Vec<{struct_name}> (AoS, contiguous)"}
