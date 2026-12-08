"""Minimal bad/fix examples and plain-language causes for every catalogued PA_E*** / PA_W*** diagnostic.

Used by `scripts/build_diagnostics_page.py` (site/diagnostics.html + site/diagnostics.json) and verified by
`tests/test_diagnostics_docs.py`, which re-runs the checker on every `bad` snippet so the docs never drift.

Fields: cause (why it fires), bad / fix (Pa or .paw source), kind ("pa" | "paw"), paw (sibling tool.paw source for
boundary examples), allow_unsafe (compile with --allow-unsafe), shown_bad (abbreviated text to display instead of a
generated `bad`), verified (False only when the trigger cannot be reproduced from a tiny stand-alone snippet).
"""
from __future__ import annotations

_PAW_TOOL = "def double(x: f64) -> f64:\n    return x * 2.0\n\n\ndef double_all(xs: span[f64]) -> Vec[f64]:\n    return [v * 2.0 for v in xs]\n"

_WARN_LONG_BODY = "def f(x) -> int:\n" + "    x = x + 1\n" * 51 + "    return x\n"
_LONG_BODY = "def f(x) -> int:\n" + "    x = x + 1\n" * 91 + "    return x\n"
_WARN_BRANCHY = "def f(x, y) -> int:\n" + "".join(f"    if x == {i}:\n        if y == {i}:\n            x = x + 1\n" for i in range(6)) + "    return x\n"
_BRANCHY = "def f(x, y) -> int:\n" + "".join(f"    if x == {i}:\n        if y == {i}:\n            x = x + 1\n" for i in range(10)) + "    return x\n"

EXAMPLES: dict[str, dict] = {
    "PA_E000": dict(
        cause="The file is not valid Python: Pa sources are parsed with `ast.parse` before anything else runs.",
        bad="def f(:\n    return 1\n",
        fix="def f(x) -> int:\n    return x\n",
    ),
    "PA_E001": dict(
        cause="A `.pa` file imports a third-party package (numpy, sqlite3, requests, ...). Pure `.pa` only imports other `.pa` modules and `.paw` bridges.",
        bad="import numpy as np\n\n\ndef main() -> int:\n    return 0\n",
        fix="import stats  # stats.paw wraps numpy behind a typed signature\n\n\ndef main() -> int:\n    return 0\n",
        paw="def mean(xs: span[f64]) -> f64:\n    return 0.0\n",
        paw_name="stats",
        verified=True,
    ),
    "PA_E002": dict(
        cause="A `.paw` function is called inside a `for`/`while` loop (directly or through a helper), so every iteration would cross the Pa<->Python boundary.",
        bad="import tool\n\n\ndef main() -> int:\n    total = 0.0\n    for i in range(100):\n        total += tool.double(float(i))\n    return 0\n",
        fix="import tool\n\n\ndef main() -> int:\n    xs = [1.0] * 100\n    ys = tool.double_all(xs)  # one crossing for the whole batch\n    return len(ys)\n",
        paw=_PAW_TOOL,
        paw_name="tool",
    ),
    "PA_E003": dict(
        cause="The code uses a Python feature outside the clean Pa subset: lambda, closures, nested functions, try/except, yield, `*args`, metaclasses, eval/exec.",
        bad="def f(x) -> int:\n    g = lambda v: v + 1\n    return g(x)\n",
        fix="def add_one(v) -> int:\n    return v + 1\n\n\ndef f(x) -> int:\n    return add_one(x)\n",
    ),
    "PA_E004": dict(
        cause="A raw `alloc()` pointer is leaked or freed twice (only reachable with `--allow-unsafe`).",
        bad="def f() -> int:\n    p = alloc(8)\n    return 0\n",
        fix="def f() -> int:\n    buf = [0] * 8  # RAII Vec: freed automatically\n    return len(buf)\n",
        allow_unsafe=True,
    ),
    "PA_E005": dict(
        cause="Annotations are only allowed on `@export` / `.paw` signatures, `@struct` fields and return types; parameters and locals of normal functions are inferred.",
        bad="def f(x: int) -> int:\n    return x + 1\n",
        fix="def f(x) -> int:\n    return x + 1\n",
    ),
    "PA_E006": dict(
        cause="Raw `alloc()` / `free()` pointers are disabled by default because they bypass RAII and bounds checks.",
        bad="def f(n) -> int:\n    p = alloc(n)\n    free(p)\n    return 0\n",
        fix="def f(n) -> int:\n    buf = [0] * n  # RAII Vec\n    return len(buf)\n",
    ),
    "PA_E011": dict(
        cause="An empty list `[]` never receives a value the compiler can see, so its element type cannot be inferred.",
        bad="def f() -> int:\n    xs = []\n    return len(xs)\n",
        fix="def f() -> int:\n    xs = [0] * 0  # typed empty Vec[int]\n    xs.append(1)\n    return len(xs)\n",
    ),
    "PA_E030": dict(
        cause="A list mixes element types (for example an int and a str), which cannot be laid out contiguously.",
        bad="def f() -> int:\n    row = [1, \"a\"]\n    return len(row)\n",
        fix="@struct\nclass Row:\n    id: int\n    score: float\n\n\ndef f() -> int:\n    rows = [Row(id=1, score=2.5)]\n    return len(rows)\n",
    ),
    "PA_E031": dict(
        cause="`dict`, `set` and `tuple` are dynamic containers that have no flat memory layout in Pa.",
        bad="def f() -> int:\n    d = {}\n    return len(d)\n",
        fix="def f() -> int:\n    keys = [0] * 4  # parallel homogeneous lists or a @struct\n    return len(keys)\n",
    ),
    "PA_E040": dict(
        cause="A `span` (borrowed view) over a local container is returned, but the container is freed when the function exits.",
        bad="def head(n):\n    xs = [0] * n\n    return span(xs, 0, 2)\n",
        fix="def head(n):\n    xs = [0] * n\n    return xs  # return the owned Vec instead\n",
    ),
    "PA_E041": dict(
        cause="A `Vec` is mutated (append / rebind / `mut()`) while a `span` borrowing it is still read afterwards; a realloc would leave the span dangling.",
        bad="def f(n) -> int:\n    v = [0] * n\n    s = span(v, 0, 2)\n    v.append(1)\n    return s[0]\n",
        fix="def f(n) -> int:\n    v = [0] * n\n    s = span(v, 0, 2)\n    first = s[0]  # finish reading the span first\n    v.append(1)\n    return first\n",
    ),
    "PA_E042": dict(
        cause="A parallel loop (`@parallel` / `parallel()`) shares mutable state across iterations: outer scalar writes, non-disjoint outer writes, cross-iteration reads of written outputs, `return`/`break`/`print`, or nested `parallel()`.",
        bad="def f(xs) -> float:\n    total = 0.0\n    for i in parallel(len(xs)):\n        total += xs[i]\n    return total\n",
        fix="def f(xs, out) -> float:\n    for i in parallel(len(xs)):\n        out[i] = xs[i]  # disjoint write to out[i]\n    total = 0.0\n    for i in range(len(out)):  # reduce sequentially afterwards\n        total += out[i]\n    return total\n",
    ),
    "PA_E050": dict(
        cause="The callee mutates a container parameter, but the caller passed it as a default read-only borrow.",
        bad="def fill(xs):\n    xs[0] = 1\n\n\ndef main() -> int:\n    v = [0] * 4\n    fill(v)\n    return v[0]\n",
        fix="def fill(xs):\n    xs[0] = 1\n\n\ndef main() -> int:\n    v = [0] * 4\n    fill(mut(v))\n    return v[0]\n",
    ),
    "PA_E051": dict(
        cause="A call passes more than 5 positional arguments (hard cap; > 3 emits soft warning `PA_W051`). Use keyword arguments for long parameter lists.",
        bad="def mix(a, b, c, d, e, f) -> int:\n    return a + b + c + d + e + f\n\n\ndef main() -> int:\n    return mix(1, 2, 3, 4, 5, 6)\n",
        fix="def mix(a, b, c, d, e, f) -> int:\n    return a + b + c + d + e + f\n\n\ndef main() -> int:\n    return mix(a=1, b=2, c=3, d=4, e=5, f=6)\n",
    ),
    "PA_E060": dict(
        cause="A function exceeds the hard cap of 90 logical (non-blank, non-comment) lines (> 50 emits soft warning `PA_W060`).",
        bad=_LONG_BODY,
        shown_bad="def f(x) -> int:\n    x = x + 1\n    # ... 91 statements in total: exceeds the 90-line hard cap\n    return x\n",
        fix="def step(x) -> int:\n    return x + 10\n\n\ndef f(x) -> int:\n    for i in range(9):\n        x = step(x)\n    return x\n",
    ),
    "PA_E061": dict(
        cause="A function exceeds the hard cap of cyclomatic complexity 18 (> 10 emits soft warning `PA_W061`; flat `if`/`elif`/`else` dispatch chains are exempt).",
        bad=_BRANCHY,
        shown_bad="def f(x, y) -> int:\n    if x == 0:\n        if y == 0:\n            x = x + 1\n    # ... 10 nested `if` blocks in total (complexity > 18)\n    return x\n",
        fix="def f(x, y) -> int:\n    if x == y and x >= 0 and x < 10:\n        return x + 1  # flat condition instead of nested branch ladder\n    return x\n",
    ),
    "PA_E062": dict(
        cause="Control flow nests more than 5 levels deep (hard cap; > 3 emits soft warning `PA_W062`). Flat `elif` chains stay at the same depth.",
        bad="def f(x) -> int:\n    if x > 0:\n        if x > 1:\n            if x > 2:\n                if x > 3:\n                    if x > 4:\n                        if x > 5:\n                            return 1\n    return 0\n",
        fix="def f(x) -> int:\n    if x <= 5:\n        return 0  # early return flattens the nesting\n    return 1\n",
    ),
    "PA_E070": dict(
        cause="A raw `ptr[T]` is aliased with a bare assignment, which would double-free (only reachable with `--allow-unsafe`).",
        bad="def f() -> int:\n    p = alloc(8)\n    q = p\n    free(p)\n    free(q)\n    return 0\n",
        fix="def f() -> int:\n    a = [0] * 8\n    b = copy_of(a)\n    return len(b)\n",
        allow_unsafe=True,
        verified=False,
    ),
    "PA_E071": dict(
        cause="List slicing, list concatenation and `.extend()` would allocate implicit heap copies.",
        bad="def f(xs) -> int:\n    ys = xs[1:3]\n    return len(ys)\n",
        fix="def f(xs) -> int:\n    ys = span(xs, 1, 2)  # zero-copy view\n    return len(ys)\n",
    ),
    "PA_E072": dict(
        cause="A String temporary (concatenation or String-returning call) is used directly as a call argument, operand or index, so nothing owns and frees it.",
        bad="def show(s) -> int:\n    return len(s)\n\n\ndef main() -> int:\n    b = \"b\"\n    return show(\"a\" + b)\n",
        fix="def show(s) -> int:\n    return len(s)\n\n\ndef main() -> int:\n    b = \"b\"\n    tmp = \"a\" + b  # RAII owns the String\n    return show(tmp)\n",
    ),
    "PA_E073": dict(
        cause="Negative indexes are out of range in Pa (no Python-style wrap-around).",
        bad="def last(xs) -> int:\n    return xs[-1]\n",
        fix="def last(xs) -> int:\n    return xs[len(xs) - 1]\n",
    ),
    "PA_E080": dict(
        cause="A public `.paw` function has no `In -> Out` type signature, so the boundary cannot be checked.",
        kind="paw",
        bad="def scale(x):\n    return x * 2.0\n",
        fix="def scale(x: f64) -> f64:\n    return x * 2.0\n",
    ),
    "PA_E081": dict(
        cause="An `@export` function is missing a parameter or return annotation; exported functions are C/Python ABI entry points and must be fully typed.",
        bad="@export\ndef scale(x):\n    return x * 2.0\n",
        fix="@export\ndef scale(x: float) -> float:\n    return x * 2.0\n",
    ),
    "PA_E082": dict(
        cause="A `.paw` signature uses a type that cannot cross the boundary (dict, list of str, Optional, ...). Allowed: scalars, str_view, span[T], list[T, N], Vec[T]; returns scalar | Vec[T] | void.",
        kind="paw",
        bad="def f(x: dict) -> f64:\n    return 0.0\n",
        fix="def f(xs: span[f64]) -> f64:\n    return 0.0\n",
    ),
    "PA_E083": dict(
        cause="A `.paw` function returns a value that does not match its declared return type (implicit/explicit `None`, int for f64, ...).",
        kind="paw",
        bad="def f(x: f64) -> f64:\n    if x > 0.0:\n        return x\n",
        fix="def f(x: f64) -> f64:\n    if x > 0.0:\n        return x\n    return 0.0\n",
    ),
    "PA_E084": dict(
        cause="A `.paw` function writes into a `span` / `list` / `Vec` parameter, but these cross the boundary as read-only zero-copy views.",
        kind="paw",
        bad="def f(xs: span[f64]) -> void:\n    xs[0] = 1.0\n",
        fix="def f(xs: span[f64]) -> Vec[f64]:\n    out = [v for v in xs]  # copy first, then write\n    out[0] = 1.0\n    return out\n",
    ),
    "PA_E085": dict(
        cause="The declared `-> T` return annotation disagrees with what the function body actually returns.",
        bad="def f() -> float:\n    return \"x\"\n",
        fix="def f() -> float:\n    return 1.5  # body now matches the declared Out\n",
    ),
    "PA_E086": dict(
        cause="A variable is rebound to a value of a different type (or a different fixed list length); every local keeps one static type.",
        bad="def f() -> int:\n    x = 1\n    x = \"one\"\n    return 0\n",
        fix="def f() -> int:\n    count = 1\n    label = \"one\"  # new name for a different type\n    return count + len(label)\n",
    ),
    "PA_E087": dict(
        cause="A list is modified (append / `mut()` / rebind) inside a `for x in that_list` loop.",
        bad="def f() -> int:\n    v = [1, 2, 3]\n    for x in v:\n        v.append(x)\n    return len(v)\n",
        fix="def f() -> int:\n    v = [1, 2, 3]\n    out = [0] * 0\n    for x in v:\n        out.append(x)  # build a second list\n    return len(out)\n",
    ),
    "PA_E088": dict(
        cause="A variable is read on a path where it may not have been assigned (assigned only in one branch or inside a loop body).",
        bad="def f(c) -> int:\n    if c > 0:\n        y = 1\n    return y\n",
        fix="def f(c) -> int:\n    y = 0  # initialise before the branch\n    if c > 0:\n        y = 1\n    return y\n",
    ),
    "PA_E089": dict(
        cause="The same container is passed twice in one call while one occurrence is `mut(...)`, creating a mutable alias.",
        bad="def mix(a, b):\n    b[0] = a[0]\n\n\ndef main() -> int:\n    v = [1, 2]\n    mix(v, mut(v))\n    return v[0]\n",
        fix="def mix(a, b):\n    b[0] = a[0]\n\n\ndef main() -> int:\n    v = [1, 2]\n    snapshot = v  # assignment deep-copies\n    mix(snapshot, mut(v))\n    return v[0]\n",
    ),
    "PA_E090": dict(
        cause="A `.paw` function is called with arguments that do not match its declared signature (arity or type).",
        bad="import tool\n\n\ndef main() -> int:\n    y = tool.double(1.0, 2.0)\n    return 0\n",
        fix="import tool\n\n\ndef main() -> int:\n    y = tool.double(1.0)\n    return 0\n",
        paw=_PAW_TOOL,
        paw_name="tool",
    ),
    "PA_E091": dict(
        cause="A `.paw` module uses dynamic execution, unsafe deserialization or shell injection primitives (eval, exec, os.system, pickle.load, subprocess(shell=True), yaml.load).",
        kind="paw",
        bad="def run(code: str_view) -> f64:\n    return float(eval(code))\n",
        fix="def run(x: f64) -> f64:\n    return x * 2.0  # compute directly; never eval input\n",
    ),
    "PA_W001": dict(
        cause="A large (> 4 KB) aggregate is passed or assigned by value, forcing a memcpy.",
        bad="@struct\nclass Big:\n    a: float\n    b: float\n\n\ndef f() -> int:\n    return 0\n",
        fix="def f(xs) -> int:\n    view = span(xs, 0, len(xs))  # borrow instead of copying\n    return len(view)\n",
        verified=False,
    ),
    "PA_W002": dict(
        cause="A `.paw` module imports privileged capabilities (`subprocess`, `ctypes`) that deserve a manual security audit.",
        kind="paw",
        bad="import subprocess\n\n\ndef f(x: f64) -> f64:\n    return x\n",
        fix="def f(x: f64) -> f64:\n    return x  # keep .paw modules free of subprocess/ctypes\n",
    ),
    "PA_W051": dict(
        cause="A call passes 4–5 positional arguments (soft readability warning; > 5 becomes hard error `PA_E051`, and `--strict` promotes this warning to an error).",
        bad="def mix(a, b, c, d) -> int:\n    return a + b + c + d\n\n\ndef main() -> int:\n    return mix(1, 2, 3, 4)\n",
        fix="def mix(a, b, c, d) -> int:\n    return a + b + c + d\n\n\ndef main() -> int:\n    return mix(a=1, b=2, c=3, d=4)\n",
    ),
    "PA_W060": dict(
        cause="A function has 51–90 logical lines (soft readability warning; > 90 becomes hard error `PA_E060`, and `--strict` promotes this warning to an error).",
        bad=_WARN_LONG_BODY,
        shown_bad="def f(x) -> int:\n    x = x + 1\n    # ... 51 statements in total: soft warning above 50 logical lines\n    return x\n",
        fix="def step(x) -> int:\n    return x + 10\n\n\ndef f(x) -> int:\n    for i in range(5):\n        x = step(x)\n    return x\n",
    ),
    "PA_W061": dict(
        cause="A function has cyclomatic complexity 11–18 (soft readability warning; > 18 becomes hard error `PA_E061`, flat `if`/`elif`/`else` dispatch chains are exempt, and `--strict` promotes this warning to an error).",
        bad=_WARN_BRANCHY,
        shown_bad="def f(x, y) -> int:\n    if x == 0:\n        if y == 0:\n            x = x + 1\n    # ... 6 nested `if` blocks in total (complexity > 10)\n    return x\n",
        fix="def f(x, y) -> int:\n    if x == y and x >= 0 and x < 6:\n        return x + 1\n    return x\n",
    ),
    "PA_W062": dict(
        cause="Control flow nests 4–5 levels deep (soft readability warning; > 5 becomes hard error `PA_E062`, and `--strict` promotes this warning to an error).",
        bad="def f(x) -> int:\n    if x > 0:\n        if x > 1:\n            if x > 2:\n                if x > 3:\n                    return 1\n    return 0\n",
        fix="def f(x) -> int:\n    if x <= 3:\n        return 0\n    return 1\n",
    ),
}


# Short human titles (used as page headings / search snippets).
TITLES: dict[str, str] = {
    "PA_E000": "Invalid Python syntax",
    "PA_E001": "Third-party import in a .pa file",
    "PA_E002": ".paw call inside a loop",
    "PA_E003": "Construct outside the clean Pa subset",
    "PA_E004": "Raw alloc leak or double free",
    "PA_E005": "Redundant or forbidden annotation",
    "PA_E006": "Raw alloc()/free() is disabled",
    "PA_E011": "Cannot infer element type of empty list",
    "PA_E030": "Heterogeneous list",
    "PA_E031": "dict / set / tuple is not supported",
    "PA_E040": "span escapes its owner",
    "PA_E041": "span invalidated by Vec mutation",
    "PA_E042": "Data race in a parallel loop",
    "PA_E050": "Missing mut() at the call site",
    "PA_E051": "More than 5 positional arguments (hard cap)",
    "PA_E060": "Function longer than 90 logical lines (hard cap)",
    "PA_E061": "Cyclomatic complexity above 18 (hard cap)",
    "PA_E062": "Nesting deeper than 5 levels (hard cap)",
    "PA_E070": "Raw pointer aliasing",
    "PA_E071": "Implicit heap copy (slice / concat / extend)",
    "PA_E072": "String temporary in an expression",
    "PA_E073": "Negative index",
    "PA_E080": ".paw function without a signature",
    "PA_E081": "@export without full annotations",
    "PA_E082": "Type not allowed at the .paw boundary",
    "PA_E083": ".paw return type violation",
    "PA_E084": "Write to a read-only .paw input view",
    "PA_E085": "Return annotation does not match the body",
    "PA_E086": "Variable changed type",
    "PA_E087": "List modified while iterating it",
    "PA_E088": "Variable may be unassigned",
    "PA_E089": "Aliased mut() argument",
    "PA_E090": ".paw call does not match its signature",
    "PA_E091": "Unsafe dynamic call in .paw",
    "PA_W001": "Large by-value copy",
    "PA_W002": "Privileged capability in .paw",
    "PA_W051": "More than 3 positional arguments (soft warning)",
    "PA_W060": "Function longer than 50 logical lines (soft warning)",
    "PA_W061": "Cyclomatic complexity above 10 (soft warning)",
    "PA_W062": "Nesting deeper than 3 levels (soft warning)",
}
