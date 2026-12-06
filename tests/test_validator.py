import json

from pa_lang.validator import check_source


def codes(src, filename="t.pa"):
    return [d.code for d in check_source(src, filename)]


def test_clean_program_is_green():
    src = ("N = 4\n"
           "def total(xs):\n    s = 0.0\n    for i in range(N):\n        s = s + xs[i]\n    return s\n\n"
           "def main():\n    a = [1.0, 2.0, 3.0, 4.0]\n    t = total(a)\n    return 0\n")
    assert codes(src) == []


def test_third_party_import_blocked_but_paw_allowed(tmp_path):
    (tmp_path / "np_ops.paw").write_text("import numpy as np\n\ndef f(a: f64) -> f64:\n    return a\n")
    for imp in ("import requests", "import pandas as pd", "from sqlalchemy import create_engine", "import os"):
        d = check_source(imp + "\n", "main.pa", search_dirs=[str(tmp_path)])
        assert [x.code for x in d] == ["PA_E001"], imp
    assert codes("from pa import struct\n") == []
    assert check_source("import np_ops\n", "main.pa", search_dirs=[str(tmp_path)]) == []


PAW = "def fn(x: f64) -> f64:\n    return x\n\ndef batch_fn(xs: span[f64]) -> f64:\n    return 0.0\n"


def with_paw(tmp_path, src):
    (tmp_path / "w.paw").write_text(PAW)
    return [d.code for d in check_source(src, "main.pa", search_dirs=[str(tmp_path)])]


def test_paw_call_in_loop_blocked(tmp_path):
    for_loop = "import w\n\ndef f(n) -> int:\n    for i in range(n):\n        r = w.fn(1.0)\n    return 0\n"
    while_loop = "import w\n\ndef f(n) -> int:\n    i = 0\n    while i < n:\n        r = w.fn(1.0)\n        i = i + 1\n    return 0\n"
    assert "PA_E002" in with_paw(tmp_path, for_loop)
    assert "PA_E002" in with_paw(tmp_path, while_loop)


def test_paw_call_in_loop_via_helper_blocked(tmp_path):
    src = ("import w\n\ndef helper(x) -> float:\n    return w.fn(x)\n\n"
           "def f(n) -> int:\n    for i in range(n):\n        r = helper(1.0)\n    return 0\n")
    assert "PA_E002" in with_paw(tmp_path, src)


def test_batched_paw_call_ok(tmp_path):
    src = ("import w\n\ndef f(n) -> int:\n    batch = [1.0, 2.0]\n    r = w.batch_fn(batch)\n"
           "    for i in range(n):\n        x = i\n    return 0\n")
    assert with_paw(tmp_path, src) == []


def test_py_call_is_gone_and_points_to_paw():
    d = check_source('def f() -> int:\n    r = py_call("w.fn", 1)\n    return 0\n', "t.pa")
    assert [x.code for x in d] == ["PA_E003"] and ".paw" in d[0].summary


def test_banned_syntax():
    cases = {
        "try:\n        x = 1\n    except Exception:\n        x = 2": "PA_E003",
        "x = lambda a: a": "PA_E003",
        "x = eval('1')": "PA_E003",
        "x = getattr(1, 'a')": "PA_E003",
        "x = {1: 2}": "PA_E031",
        "x = {1, 2}": "PA_E031",
        "x = (1, 2)": "PA_E031",
        "x = dict()": "PA_E031",
        "x: int = 1": "PA_E005",
        "x = [1]\n    x.extend(x)": "PA_E071",
    }
    for body, code in cases.items():
        assert code in codes(f"def f():\n    {body}\n    return 0\n"), body


def test_closure_yield_varargs_metaclass():
    assert "PA_E003" in codes("def f():\n    def g():\n        return 1\n    return g()\n")
    assert "PA_E003" in codes("def f():\n    yield 1\n")
    assert "PA_E003" in codes("def f(*args):\n    return 0\n")
    assert "PA_E003" in codes("class A(metaclass=type):\n    x: i32\n")


def test_annotation_policy():
    assert "PA_E005" in codes("def f(a: i32):\n    return a\n")
    assert codes("@export\ndef f(a: i32) -> i32:\n    return a\n") == []
    assert "PA_E081" in codes("@export\ndef f(a):\n    return a\n")
    assert "PA_E005" in codes("@export\ndef f(a: Optional[i32]) -> i32:\n    return 0\n")
    assert codes("@struct\nclass P:\n    x: f64\n    y: i32\n") == []


def test_mut_borrow_rule():
    src = ("def fill(buf):\n    buf.append(1)\n    return 0\n"
           "def f():\n    a = []\n    fill(a)\n    return 0\n")
    assert "PA_E050" in codes(src)
    ok = src.replace("fill(a)\n", "fill(mut(a))\n")
    assert "PA_E050" not in codes(ok)
    sub = ("def setv(buf):\n    buf[0] = 1\n    return 0\n"
           "def f():\n    a = [0, 0]\n    setv(a)\n    return 0\n")
    assert "PA_E050" in codes(sub)


def test_mut_borrow_is_transitive():
    src = ("def inner(b):\n    b.append(1)\n    return 0\n"
           "def outer(b):\n    inner(mut(b))\n    return 0\n"
           "def f():\n    a = []\n    outer(a)\n    return 0\n")
    assert "PA_E050" in codes(src)


def test_keyword_args_two_tier():
    # <= 3 positional args: clean
    src3 = "def g(a, b, c):\n    return a\ndef f():\n    return g(1, 2, 3)\n"
    assert codes(src3) == []
    # 4-5 positional args: soft warning PA_W051 (promoted to error under --strict)
    src4 = "def g(a, b, c, d):\n    return a\ndef f():\n    return g(1, 2, 3, 4)\n"
    d4 = check_source(src4, "t.pa")
    assert [x.code for x in d4] == ["PA_W051"] and d4[0].severity == "warning"
    d4_strict = check_source(src4, "t.pa", strict=True)
    assert [x.code for x in d4_strict] == ["PA_W051"] and d4_strict[0].severity == "error"
    assert codes(src4.replace("g(1, 2, 3, 4)", "g(a=1, b=2, c=3, d=4)")) == []
    # > 5 positional args: hard cap PA_E051
    src6 = "def g(a, b, c, d, e, h):\n    return a\ndef f():\n    return g(1, 2, 3, 4, 5, 6)\n"
    d6 = check_source(src6, "t.pa")
    assert [x.code for x in d6] == ["PA_E051"] and d6[0].severity == "error"


def test_readability_limits_two_tier_and_elif_nesting():
    # Logical line count: comments/blanks do not trigger PA_W060
    commented = "def f():\n" + "\n".join("    # comment\n\n    x = 1" for _ in range(30)) + "\n    return 0\n"
    assert "PA_W060" not in codes(commented) and "PA_E060" not in codes(commented)
    # 51 logical lines -> soft warning PA_W060; 91 logical lines -> hard cap PA_E060
    warn_body = "\n".join(f"    x{i} = {i}" for i in range(52))
    d_w60 = check_source(f"def f():\n{warn_body}\n    return 0\n", "t.pa")
    assert any(d.code == "PA_W060" and d.severity == "warning" for d in d_w60)
    hard_body = "\n".join(f"    x{i} = {i}" for i in range(92))
    d_e60 = check_source(f"def f():\n{hard_body}\n    return 0\n", "t.pa")
    assert any(d.code == "PA_E060" and d.severity == "error" for d in d_e60)
    # Cyclomatic complexity: >10 warning, >18 hard error
    w_branches = "\n".join(f"    if a == {i}:\n        return {i}" for i in range(11))
    assert any(d.code == "PA_W061" and d.severity == "warning" for d in check_source(f"def f(a):\n{w_branches}\n    return 0\n", "t.pa"))
    e_branches = "\n".join(f"    if a == {i}:\n        return {i}" for i in range(19))
    assert any(d.code == "PA_E061" and d.severity == "error" for d in check_source(f"def f(a):\n{e_branches}\n    return 0\n", "t.pa"))
    # Flat elif chain stays at depth 1 (regression test for AST orelse bug)
    flat_elif = (
        "def f(a):\n    if a == 0:\n        return 0\n    elif a == 1:\n        return 1\n"
        "    elif a == 2:\n        return 2\n    elif a == 3:\n        return 3\n"
        "    elif a == 4:\n        return 4\n    else:\n        return 5\n"
    )
    assert "PA_W062" not in codes(flat_elif) and "PA_E062" not in codes(flat_elif)
    # True nesting: 4 levels -> PA_W062, 6 levels -> PA_E062
    deep4 = "def f(a):\n    if a:\n        if a:\n            if a:\n                if a:\n                    return 1\n    return 0\n"
    assert any(d.code == "PA_W062" and d.severity == "warning" for d in check_source(deep4, "t.pa"))
    deep6 = (
        "def f(a):\n    if a:\n        if a:\n            if a:\n                if a:\n"
        "                    if a:\n                        if a:\n                            return 1\n    return 0\n"
    )
    assert any(d.code == "PA_E062" and d.severity == "error" for d in check_source(deep6, "t.pa"))
    ok3 = "def f(a):\n    if a:\n        if a:\n            if a:\n                return 1\n    return 0\n"
    assert "PA_W062" not in codes(ok3) and "PA_E062" not in codes(ok3)


def test_import_math_gives_builtin_hint():
    d = check_source("import math\n\ndef f(x) -> float:\n    return sin(x)\n", "t.pa")
    assert len(d) == 1 and d[0].code == "PA_E001"
    assert "built-in globals" in d[0].summary


def test_subscript_tuple_index_not_flagged():
    assert "PA_E031" not in codes("def f(m):\n    return m[1, 2]\n")


def test_paw_signature_rules():
    ok = "import numpy as np\n\ndef f(arr: span[f64]) -> f64:\n    return float(np.sum(arr))\n"
    assert codes(ok, "a.paw") == []
    assert codes("def f(x):\n    return x\n", "a.paw") == ["PA_E080"]
    assert codes("def f(x: f64):\n    return x\n", "a.paw") == ["PA_E080"]
    assert codes("def f(x: dict) -> f64:\n    return 1.0\n", "a.paw") == ["PA_E082"]
    assert codes("def _private(x):\n    return x\n", "a.paw") == []
    assert codes("def f(x: f64) -> list[f64, 4]:\n    return x\n", "a.paw") == ["PA_E082"]


def test_syntax_error_reports_e000():
    assert codes("def f(:\n") == ["PA_E000"]


def test_ai_diagnostic_ticket_shape():
    src = "def f():\n    x = [1, \"a\"]\n    return 0\n"
    d = check_source(src, "main.pa")[0].to_dict()
    for key in ("code", "category", "severity", "skill_rule_ref", "location", "summary",
                "inferred_context", "causal_chain", "source_context", "repair_plan"):
        assert key in d
    for key in ("strategy", "anti_patterns_to_avoid", "suggested_patches"):
        assert key in d["repair_plan"]
    assert any(l["mark"] and "[1," in l["text"] for l in d["source_context"])
    json.dumps(d)


def test_guard_return_boolops_do_not_inflate_complexity():
    # Compound boolean conditions inside flat early-return guards count as +1 per guard,
    # not +1 per `or`/`and` operand.
    src = (
        "def validate_and_compute(a, b, c, xs, ys, out) -> int:\n"
        "    n = len(xs)\n"
        "    if len(ys) != n or len(out) != n or n <= 0:\n"
        "        return -1\n"
        "    if not isfinite(a) or not isfinite(b) or not isfinite(c) or a < 0.0 or b < 0.0 or c < 0.0:\n"
        "        return -1\n"
        "    total = 0\n"
        "    for i in range(n):\n"
        "        if xs[i] > a and ys[i] > b:\n"
        "            out[i] = xs[i] + ys[i]\n"
        "            total += 1\n"
        "    return total\n"
    )
    diags = check_source(src, "t.pa")
    assert not any(d.code in ("PA_W061", "PA_E061") for d in diags)

    # Non-guard compound boolops inside loops still count toward PA_W061/PA_E061
    loop_heavy = (
        "def messy(xs) -> int:\n"
        "    s = 0\n"
        "    for i in range(len(xs)):\n"
        "        v = xs[i]\n"
        "        if v == 1 or v == 2 or v == 3 or v == 4 or v == 5 or v == 6 or v == 7 or v == 8 or v == 9 or v == 10:\n"
        "            s += 1\n"
        "    return s\n"
    )
    assert any(d.code == "PA_W061" for d in check_source(loop_heavy, "t.pa"))

