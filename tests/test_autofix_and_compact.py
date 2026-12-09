"""Tests for `pac check --fix` (zero-token AST autofix) and `--ai-diagnostic --compact`."""
from __future__ import annotations

import json
from pathlib import Path

from pa_lang.autofix import autofix_source
from pa_lang.cli import main as pac_main
from pa_lang.validator import check_source


def test_autofix_extracts_temp_raii_pa_e072():
    src = (
        "@struct\n"
        "class Box:\n"
        "    nums: Vec[int]\n\n"
        "def mk() -> Box:\n"
        "    return Box(nums=[1, 2])\n\n"
        "def use_box(b) -> int:\n"
        "    return len(b.nums)\n\n"
        "def f(x) -> int:\n"
        "    return len(x)\n\n"
        "def main() -> int:\n"
        "    s = \"hi\"\n"
        "    n = f(\"a\" + s)\n"
        "    print(\"b\" + s)\n"
        "    s += \"c\" + \"d\"\n"
        "    return n + use_box(mk()) + len(s)\n"
    )
    before = [d.code for d in check_source(src, "t.pa")]
    assert before.count("PA_E072") == 4
    fixed, applied = autofix_source(src, "t.pa")
    assert sum(1 for fx in applied if fx["code"] == "PA_E072") == 4
    assert "_pa_tmp_1 =" in fixed
    assert check_source(fixed, "t.pa") == []


def test_autofix_removes_import_math_and_rewrites_calls():
    src = (
        "import math\n\n"
        "def hyp(a, b) -> float:\n"
        "    return math.sqrt(math.sin(a) * math.sin(a) + math.cos(b) * math.cos(b))\n"
    )
    fixed, applied = autofix_source(src, "t.pa")
    assert any(fx["code"] == "PA_E001" for fx in applied)
    assert "import math" not in fixed
    assert "math." not in fixed
    assert "sqrt(sin(a)" in fixed
    assert check_source(fixed, "t.pa") == []


def test_autofix_removes_from_math_import():
    src = (
        "from math import sin, cos, sqrt\n\n"
        "def f(x) -> float:\n"
        "    return sqrt(sin(x) * sin(x) + cos(x) * cos(x))\n"
    )
    fixed, applied = autofix_source(src, "t.pa")
    assert any(fx["code"] == "PA_E001" for fx in applied)
    assert "from math" not in fixed
    assert check_source(fixed, "t.pa") == []


def test_autofix_wraps_missing_mut_and_skips_aliasing():
    src = (
        "def fill(buf) -> void:\n"
        "    buf[0] = 42\n\n"
        "def main() -> int:\n"
        "    xs = [0] * 4\n"
        "    fill(xs)\n"
        "    return xs[0]\n"
    )
    fixed, applied = autofix_source(src, "t.pa")
    assert any(fx["code"] == "PA_E050" for fx in applied)
    assert "fill(mut(xs))" in fixed
    assert check_source(fixed, "t.pa") == []

    # Aliased call must NOT be auto-wrapped into PA_E089
    aliased = (
        "def mix(a, b) -> void:\n"
        "    b[0] = a[0]\n\n"
        "def main() -> int:\n"
        "    v = [1, 2]\n"
        "    mix(v, v)\n"
        "    return v[0]\n"
    )
    fixed_alias, applied_alias = autofix_source(aliased, "t.pa")
    assert applied_alias == []
    assert fixed_alias == aliased


def test_cli_check_fix_in_place(tmp_path, capsys):
    f = tmp_path / "m.pa"
    f.write_text(
        "import math\n\n"
        "def bump(xs) -> void:\n"
        "    xs[0] = math.sqrt(4.0)\n\n"
        "def main() -> int:\n"
        "    v = [0.0] * 2\n"
        "    bump(v)\n"
        "    return 0\n",
        encoding="utf-8",
    )
    rc = pac_main(["check", "--fix", "--ai-diagnostic", "--compact", str(f)])
    assert rc == 0
    out = capsys.readouterr().out.strip()
    assert json.loads(out) == []
    content = f.read_text(encoding="utf-8")
    assert "import math" not in content
    assert "bump(mut(v))" in content


def test_compact_diagnostic_shrinks_payload_and_includes_rule_doc(tmp_path, capsys):
    f = tmp_path / "bad.pa"
    f.write_text(
        "def f() -> int:\n"
        "    xs = [1, \"a\"]\n"
        "    return 0\n",
        encoding="utf-8",
    )
    assert pac_main(["check", "--ai-diagnostic", str(f)]) == 1
    full_out = capsys.readouterr().out
    assert pac_main(["check", "--ai-diagnostic", "--compact", str(f)]) == 1
    compact_out = capsys.readouterr().out

    items = json.loads(compact_out)
    assert len(items) == 1
    t = items[0]
    assert t["code"] == "PA_E030"
    assert "source_context" not in t
    assert t["rule_doc"] == "skills/rules/PA_E030_struct_surgery.md"
    assert "causal_chain" in t
    # Compact payload must be >60% smaller than full verbose ticket
    assert len(compact_out) < len(full_out) * 0.45


def test_autofix_rewrites_negative_index():
    src = (
        "def last_two(xs) -> int:\n"
        "    return xs[-1] + xs[-2]\n"
    )
    fixed, applied = autofix_source(src, "t.pa")
    assert sum(1 for fx in applied if fx["code"] == "PA_E073") == 2
    assert "xs[len(xs) - 1]" in fixed
    assert "xs[len(xs) - 2]" in fixed
    assert check_source(fixed, "t.pa") == []


def test_max_tickets_fail_fast_picks_upstream_root_cause(tmp_path, capsys):
    f = tmp_path / "multi.pa"
    f.write_text(
        "import numpy as np\n\n"
        "def f(a, b, c, d, e, g) -> int:\n"
        "    xs = [1, \"bad\"]\n"
        "    return f(1, 2, 3, 4, 5, 6)\n",
        encoding="utf-8",
    )
    # Default with --compact caps at 1 root-cause error ticket (PA_E001 beats PA_E030 / PA_E051)
    assert pac_main(["check", "--ai-diagnostic", "--compact", str(f)]) == 1
    out1 = json.loads(capsys.readouterr().out)
    assert len(out1) == 1
    assert out1[0]["code"] == "PA_E001"

    # --max-tickets 0 emits all diagnostics
    assert pac_main(["check", "--ai-diagnostic", "--compact", "--max-tickets", "0", str(f)]) == 1
    out_all = json.loads(capsys.readouterr().out)
    assert len(out_all) >= 3


def test_pac_sig_emits_compact_symbol_index(tmp_path, capsys):
    mod = tmp_path / "mathlib.pa"
    mod.write_text(
        "@struct\n"
        "class Vec2:\n"
        "    x: float\n"
        "    y: float\n\n"
        "def dot(a, b) -> float:\n"
        "    return a.x * b.x + a.y * b.y\n\n"
        "@export\n"
        "def scale_sum(xs: span[float], k: float) -> float:\n"
        "    total = 0.0\n"
        "    for i in range(len(xs)):\n"
        "        total += xs[i] * k\n"
        "    return total\n",
        encoding="utf-8",
    )
    assert pac_main(["sig", str(mod)]) == 0
    out = capsys.readouterr().out
    assert "@struct Vec2 { x: float, y: float }" in out
    assert "@export def scale_sum(xs: span[float], k: float) -> float" in out
    assert "def dot(" in out

    # Resolve by module name via -I and emit JSON
    assert pac_main(["sig", "mathlib", "-I", str(tmp_path), "--json"]) == 0
    j = json.loads(capsys.readouterr().out)
    assert len(j) == 1 and j[0]["module"] == "mathlib"
    assert any(s["name"] == "scale_sum" for s in j[0]["symbols"])


def test_autofix_converts_over_five_pos_args_to_kwargs_with_mut():
    src = (
        "def step(a, b, c, d, e, out) -> int:\n"
        "    out[0] = a + b + c + d + e\n"
        "    return out[0]\n\n"
        "def main() -> int:\n"
        "    buf = [0] * 2\n"
        "    return step(1, 2, 3, 4, 5, buf)\n"
    )
    fixed, applied = autofix_source(src, "t.pa")
    codes = {fx["code"] for fx in applied}
    assert "PA_E050" in codes and "PA_E051" in codes
    assert "step(a=1, b=2, c=3, d=4, e=5, out=mut(buf))" in fixed
    assert check_source(fixed, "t.pa") == []


def test_autofix_converts_fixed_list_literal_returned_as_vec():
    src = (
        "@struct\n"
        "class Item:\n"
        "    v: float\n\n"
        "def build_items() -> list[Item]:\n"
        "    return [Item(v=1.0), Item(v=2.0), Item(v=3.0)]\n"
    )
    fixed, applied = autofix_source(src, "t.pa")
    assert any(fx["code"] == "PA_E085" for fx in applied)
    assert "[Item(v=1.0)] * 0" in fixed
    assert check_source(fixed, "t.pa") == []


def test_autofix_strips_redundant_pa_e005_annotations():
    src = (
        "def helper(a: int, b: float) -> float:\n"
        "    acc: float = float(a) + b\n"
        "    return acc\n\n"
        "@export\n"
        "def entry(x: int) -> float:\n"
        "    y: float = helper(x, 1.5)\n"
        "    return y\n"
    )
    fixed, applied = autofix_source(src, "t.pa")
    assert sum(1 for fx in applied if fx["code"] == "PA_E005") == 4
    assert "def helper(a, b) -> float:" in fixed
    assert "def entry(x: int) -> float:" in fixed
    assert "acc = float(a) + b" in fixed
    assert "y = helper(x, 1.5)" in fixed
    assert check_source(fixed, "t.pa") == []


def test_autofix_syncs_fixed_list_and_vec_return_annotations():
    src = (
        "def build_table() -> Vec[int]:\n"
        "    t = [0] * 16\n"
        "    return t\n\n"
        "def build_dyn(n) -> list[int, 16]:\n"
        "    v = [0] * 0\n"
        "    for i in range(n):\n"
        "        v.append(i)\n"
        "    return v\n"
    )
    fixed, applied = autofix_source(src, "t.pa")
    assert sum(1 for fx in applied if fx["code"] == "PA_E085") == 2
    assert "def build_table() -> list[int, 16]:" in fixed
    assert "def build_dyn(n) -> Vec[int]:" in fixed
    assert check_source(fixed, "t.pa") == []


def test_compact_includes_file_for_cross_module_and_multi_file(tmp_path, capsys):
    # 1. Single file error -> omits "file" to save tokens
    single = tmp_path / "single.pa"
    single.write_text("import math\n\ndef f(x) -> float:\n    return sin(x)\n", encoding="utf-8")
    assert pac_main(["check", "--ai-diagnostic", "--compact", str(single)]) == 1
    t_single = json.loads(capsys.readouterr().out)
    assert len(t_single) == 1 and "file" not in t_single[0]

    # 2. Imported module hard error -> includes "file" pointing to dep.pa
    dep_err = tmp_path / "dep_err.pa"
    dep_err.write_text("import math\n\ndef helper(x) -> float:\n    return sin(x)\n", encoding="utf-8")
    entry_err = tmp_path / "entry_err.pa"
    entry_err.write_text("from dep_err import helper\n\ndef main() -> float:\n    return helper(1.0)\n", encoding="utf-8")
    assert pac_main(["check", "--ai-diagnostic", "--compact", "-I", str(tmp_path), str(entry_err)]) == 1
    t_dep = json.loads(capsys.readouterr().out)
    assert len(t_dep) == 1
    assert t_dep[0]["code"] == "PA_E001"
    assert "file" in t_dep[0] and t_dep[0]["file"].endswith("dep_err.pa")

    # 3. Imported module soft readability warning -> suppressed in non-strict, surfaced in --strict with "file"
    w_branches = "\n".join(f"    if a == {i}:\n        if a >= 0:\n            return {i}" for i in range(6))
    dep_warn = tmp_path / "dep_warn.pa"
    dep_warn.write_text(f"def noisy(a) -> int:\n{w_branches}\n    return 0\n", encoding="utf-8")
    entry_ok = tmp_path / "entry_ok.pa"
    entry_ok.write_text("from dep_warn import noisy\n\ndef main() -> int:\n    return noisy(1)\n", encoding="utf-8")
    assert pac_main(["check", "--ai-diagnostic", "--compact", "-I", str(tmp_path), str(entry_ok)]) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert pac_main(["check", "--strict", "--ai-diagnostic", "--compact", "-I", str(tmp_path), str(entry_ok)]) == 1
    t_strict = json.loads(capsys.readouterr().out)
    assert len(t_strict) == 1 and t_strict[0]["code"] == "PA_W061"
    assert "file" in t_strict[0] and t_strict[0]["file"].endswith("dep_warn.pa")

    # 4. Multi-file CLI invocation -> always includes "file"
    f2 = tmp_path / "second.pa"
    f2.write_text("import math\n\ndef g(x) -> float:\n    return cos(x)\n", encoding="utf-8")
    assert pac_main(["check", "--ai-diagnostic", "--compact", "--max-tickets", "0", str(single), str(f2)]) == 1
    t_multi = json.loads(capsys.readouterr().out)
    assert len(t_multi) == 2 and all("file" in item for item in t_multi)


def test_infer_reports_pa_e071_on_fixed_list_and_span_resize_methods():
    src = (
        "def bad_fixed() -> int:\n"
        "    a = [0]\n"
        "    a.append(1)\n"
        "    b = [1, 2, 3]\n"
        "    x = b.pop()\n"
        "    c = [0] * 4\n"
        "    c.clear()\n"
        "    d = [0] * 2\n"
        "    d.reserve(8)\n"
        "    return x + len(a) + len(c) + len(d)\n\n"
        "def bad_span() -> int:\n"
        "    xs = [1, 2, 3, 4]\n"
        "    s = span(xs, 0, 2)\n"
        "    s.append(5)\n"
        "    return len(s)\n"
    )
    diags = check_source(src, "t.pa")
    e071 = [d for d in diags if d.code == "PA_E071"]
    assert len(e071) == 5
    assert "fixed-size stack array" in e071[0].summary
    assert "borrowed view" in e071[-1].summary


def test_autofix_converts_resized_fixed_list_and_compiles_end_to_end(tmp_path):
    import subprocess
    from pa_lang.build import compile_pa

    src = (
        "def push_one(xs, v) -> void:\n"
        "    xs.append(v)\n\n"
        "def main() -> int:\n"
        "    indent_stack = [0]\n"
        "    indent_stack.append(4)\n"
        "    top = indent_stack.pop()\n"
        "    buf = [1] * 3\n"
        "    buf.append(9)\n"
        "    via_helper = [10, 20]\n"
        "    push_one(mut(via_helper), 30)\n"
        "    print(top + buf[3] + via_helper[2])\n"
        "    return 0\n"
    )
    # Before --fix: infer catches PA_E071 statically (no late PA_E100 codegen surprise)
    before = [d for d in check_source(src, "t.pa") if d.code == "PA_E071"]
    assert len(before) >= 3

    fixed, applied = autofix_source(src, "t.pa")
    assert sum(1 for fx in applied if fx["code"] == "PA_E071") == 3
    assert "indent_stack = [0] * 0" in fixed
    assert "via_helper = [10] * 0" in fixed
    assert "__pa_len_buf = 3" in fixed
    assert check_source(fixed, "t.pa") == []

    p = tmp_path / "fixed_vec.pa"
    p.write_text(fixed, encoding="utf-8")
    exe = compile_pa(str(p), out=str(tmp_path / "fixed_vec"), mode="dev")
    res = subprocess.run([str(exe)], capture_output=True, text=True, check=True)
    assert res.stdout.strip() == "43"  # 4 + 9 + 30


def test_autofix_pa_e005_struct_methods_empty_list_and_bare_decl():
    src = (
        "@struct\n"
        "class Counter:\n"
        "    n: int\n\n"
        "    def add(self, delta: int) -> int:\n"
        "        tmp: int\n"
        "        tmp = self.n + delta\n"
        "        return tmp\n\n"
        "def collect(n) -> Vec[int]:\n"
        "    xs: list[int] = []\n"
        "    for i in range(n):\n"
        "        xs.append(i)\n"
        "    return xs\n"
    )
    before = [d.code for d in check_source(src, "t.pa")]
    assert before.count("PA_E005") >= 3
    fixed, applied = autofix_source(src, "t.pa")
    assert sum(1 for fx in applied if fx["code"] == "PA_E005") >= 3
    assert "def add(self, delta) -> int:" in fixed
    assert "tmp: int" not in fixed
    assert "xs: Vec[int] = []" in fixed
    assert check_source(fixed, "t.pa") == []


def test_autofix_pa_e085_general_returns_with_imports_and_struct_methods():
    src = (
        "from libpa.bytes import bytes_new\n"
        "from libpa.string import sb_new\n\n"
        "@struct\n"
        "class Tag:\n"
        "    v: int\n\n"
        "    def label(self) -> str:\n"
        "        return \"ok\"\n\n"
        "def greet(name) -> str:\n"
        "    sb = sb_new(16)\n"
        "    sb.push(\"hi \")\n"
        "    sb.push(name)\n"
        "    return sb.to_str()\n\n"
        "def make_buf() -> bytes:\n"
        "    b = bytes_new(4)\n"
        "    b.write(b\"ab\")\n"
        "    return b\n\n"
        "def bad_void(x) -> void:\n"
        "    return x + 1\n\n"
        "def main() -> int:\n"
        "    s = greet(\"pa\")\n"
        "    b = make_buf()\n"
        "    t = Tag(v=1)\n"
        "    return len(s) + len(b) + len(t.label()) + bad_void(2)\n"
    )
    before = [d.code for d in check_source(src, "t.pa")]
    assert before.count("PA_E085") == 4
    fixed, applied = autofix_source(src, "t.pa")
    assert sum(1 for fx in applied if fx["code"] == "PA_E085") == 4
    assert "def label(self) -> str_view:" in fixed
    assert "def greet(name) -> String:" in fixed
    assert "def make_buf() -> Bytes:" in fixed
    assert "def bad_void(x) -> int:" in fixed
    assert check_source(fixed, "t.pa") == []


def test_autofix_pa_e050_imported_stdlib_and_transitive():
    src = (
        "from libpa.csv import csv_next_row_cols\n\n"
        "def inner(xs) -> void:\n"
        "    xs[0] = 9\n\n"
        "def outer(xs) -> void:\n"
        "    inner(xs)\n\n"
        "def main() -> int:\n"
        "    cols = [0] * 3\n"
        "    csv_next_row_cols(\"a,b,c\\n\", 0, 6, 44, cols)\n"
        "    outer(cols)\n"
        "    return cols[0]\n"
    )
    fixed, applied = autofix_source(src, "t.pa")
    assert sum(1 for fx in applied if fx["code"] == "PA_E050") == 3
    assert "csv_next_row_cols(\"a,b,c\\n\", 0, 6, 44, mut(cols))" in fixed
    assert "inner(mut(xs))" in fixed
    assert "outer(mut(cols))" in fixed
    assert [d for d in check_source(fixed, "t.pa") if d.severity == "error"] == []


def test_readonly_bytes_and_strbuf_borrow_no_mut_and_safety(tmp_path):
    import subprocess
    from pa_lang.build import compile_pa

    src = (
        "from libpa.bytes import bytes_new\n"
        "from libpa.string import sb_new\n\n"
        "def read_bytes(b) -> int:\n"
        "    return len(b) + int(b[0])\n\n"
        "def write_bytes(b) -> void:\n"
        "    b.write(b\"!\")\n\n"
        "def read_sb(sb) -> int:\n"
        "    return sb.len()\n\n"
        "def main() -> int:\n"
        "    buf = bytes_new(8)\n"
        "    buf.write(b\"AB\")\n"
        "    write_bytes(mut(buf))\n"
        "    bv = b\"Z\"\n"
        "    bv = buf\n"
        "    sb = sb_new(16)\n"
        "    sb.push(\"hello\")\n"
        "    print(read_bytes(buf) + read_bytes(b\"CD\") + read_bytes(bv) + read_sb(sb))\n"
        "    return 0\n"
    )
    assert check_source(src, "t.pa") == []
    p = tmp_path / "ro_borrow.pa"
    p.write_text(src, encoding="utf-8")
    exe = compile_pa(str(p), out=str(tmp_path / "ro_borrow"), mode="dev")
    res = subprocess.run([str(exe)], capture_output=True, text=True, check=True)
    assert res.stdout.strip() == "210"  # 68 + 69 + 68 + 5

    # Borrow safety remains enforced on Bytes -> bytes_view and StrBuf.view()
    bad_e041 = (
        "from libpa.bytes import bytes_new\n\n"
        "def main() -> int:\n"
        "    buf = bytes_new(8)\n"
        "    buf.write(b\"AB\")\n"
        "    bv = b\"Z\"\n"
        "    bv = buf\n"
        "    buf.write(b\"CD\")\n"
        "    return len(bv)\n"
    )
    assert "PA_E041" in [d.code for d in check_source(bad_e041, "bad1.pa")]
    bad_sb_e041 = (
        "from libpa.string import sb_new\n\n"
        "def main() -> int:\n"
        "    sb = sb_new(16)\n"
        "    sb.push(\"hi\")\n"
        "    v = sb.view()\n"
        "    sb.push(\"!\")\n"
        "    return len(v)\n"
    )
    assert "PA_E041" in [d.code for d in check_source(bad_sb_e041, "bad2.pa")]






