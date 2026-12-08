"""Stage 8 Bootstrap pure-Pa memory-safety parity (PA_E040/PA_E041/PA_E072),
pure-Pa PA_E072 autofix (`pac_mini check --fix`), and multi-module `pac_mini check` SourceMaps.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from pa_lang.build import compile_pa

REPO_ROOT = Path(__file__).resolve().parent.parent
BOOTSTRAP_DIR = REPO_ROOT / "bootstrap"
STDLIB_DIR = REPO_ROOT / "pa_lang" / "stdlib"


@pytest.fixture(scope="module")
def pac_mini_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    work = tmp_path_factory.mktemp("stage8_borrow")
    out = work / "pac_mini"
    compile_pa(
        str(BOOTSTRAP_DIR / "pac_mini.pa"),
        out=str(out),
        mode="prod",
        include_dirs=[str(BOOTSTRAP_DIR)],
    )
    return out


def _run_check(pac_mini: Path, target: Path, extra_args: list[str] | None = None) -> tuple[int, dict | list]:
    cmd = [str(pac_mini), "check", "--stdlib", str(STDLIB_DIR)]
    if extra_args:
        cmd.extend(extra_args)
    cmd.append(str(target))
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    return res.returncode, json.loads(res.stdout)


def _diag_codes(payload: dict) -> list[str]:
    return [d["code"] for d in payload["diagnostics"]]


def test_pac_mini_e040_span_and_view_escape_parity(pac_mini_bin: Path, tmp_path: Path) -> None:
    """PA_E040: local Vec span, StrBuf view, JsonDoc over local String, and view @struct escape."""
    bad_cases = [
        (
            "e040_vec_span.pa",
            "def bad() -> span[int]:\n"
            "    xs = [1, 2, 3]\n"
            "    return span(xs, 0, 2)\n",
        ),
        (
            "e040_sb_view.pa",
            "from libpa.string import sb_new, sb_push, sb_view\n\n"
            "def bad() -> str_view:\n"
            "    sb = sb_new(16)\n"
            '    sb_push(mut(sb), "hi")\n'
            "    return sb_view(sb)\n",
        ),
        (
            "e040_json_local_str.pa",
            "from libpa.json import json_parse\n\n"
            "def bad() -> JsonDoc:\n"
            '    s = "{" + "}"\n'
            "    doc = json_parse(s)\n"
            "    return doc\n",
        ),
        (
            "e040_view_struct.pa",
            "@struct\n"
            "class View:\n"
            "    xs: span[int]\n\n"
            "def bad() -> View:\n"
            "    buf = [1, 2, 3]\n"
            "    return View(xs=span(buf, 0, 2))\n",
        ),
        (
            "e040_owned_struct_field.pa",
            "from libpa.string import sb_new, sb_push, sb_view\n\n"
            "@struct\n"
            "class Box:\n"
            "    out: StrBuf\n\n"
            "def bad() -> str_view:\n"
            "    b = Box(out=sb_new(16))\n"
            '    sb_push(mut(b.out), "ok")\n'
            "    return sb_view(b.out)\n",
        ),
    ]
    for fname, src in bad_cases:
        p = tmp_path / fname
        p.write_text(src, encoding="utf-8")
        rc, payload = _run_check(pac_mini_bin, p)
        assert rc == 1, f"{fname} should fail with PA_E040"
        assert "PA_E040" in _diag_codes(payload), f"{fname} got {payload}"

    # Safe cases: borrowing a caller parameter, or moving an owned handle directly
    safe_p = tmp_path / "e040_safe.pa"
    safe_p.write_text(
        "from libpa.map import map_str_int\n"
        "from libpa.string import sb_new, sb_view\n\n"
        "def borrow_param(xs) -> span[int]:\n"
        "    return span(xs, 0, len(xs))\n\n"
        "def borrow_sb_param(sb) -> str_view:\n"
        "    return sb_view(sb)\n\n"
        "def move_map() -> Map[str_view, int]:\n"
        "    m = map_str_int()\n"
        '    m.set("k", 1)\n'
        "    return m\n",
        encoding="utf-8",
    )
    rc, payload = _run_check(pac_mini_bin, safe_p)
    assert rc == 0 and payload["errors"] == 0, f"safe E040 failed: {payload}"


def test_pac_mini_e041_disjoint_struct_field_and_arena_parity(pac_mini_bin: Path, tmp_path: Path) -> None:
    """PA_E041: catches same-field / whole-struct mutation, allows disjoint fields & Arena bumps."""
    bad_cases = [
        (
            "e041_vec.pa",
            "def bad() -> int:\n"
            "    xs = [0] * 0\n"
            "    xs.append(1)\n"
            "    s = span(xs, 0, 1)\n"
            "    xs.append(2)\n"
            "    return s[0]\n",
        ),
        (
            "e041_same_field.pa",
            "@struct\n"
            "class Buf:\n"
            "    code: Vec[int]\n"
            "    rodata: Vec[int]\n\n"
            "def bad() -> int:\n"
            "    b = Buf(code=[0] * 0, rodata=[0] * 0)\n"
            "    b.rodata.append(7)\n"
            "    sv = span(b.rodata, 0, 1)\n"
            "    b.rodata.append(8)\n"
            "    return sv[0]\n",
        ),
        (
            "e041_whole_mut.pa",
            "@struct\n"
            "class Buf:\n"
            "    code: Vec[int]\n"
            "    rodata: Vec[int]\n\n"
            "def touch(buf) -> void:\n"
            "    buf.rodata.append(9)\n\n"
            "def bad() -> int:\n"
            "    b = Buf(code=[0] * 0, rodata=[0] * 0)\n"
            "    b.rodata.append(7)\n"
            "    sv = span(b.rodata, 0, 1)\n"
            "    touch(mut(b))\n"
            "    return sv[0]\n",
        ),
        (
            "e041_map_str_str.pa",
            "from libpa.map import map_str_str\n\n"
            "def bad() -> int:\n"
            "    m = map_str_str()\n"
            '    m["a"] = "one"\n'
            '    v = m["a"]\n'
            '    m["b"] = "two"\n'
            "    return len(v)\n",
        ),
    ]
    for fname, src in bad_cases:
        p = tmp_path / fname
        p.write_text(src, encoding="utf-8")
        rc, payload = _run_check(pac_mini_bin, p)
        assert rc == 1, f"{fname} should fail with PA_E041"
        assert "PA_E041" in _diag_codes(payload), f"{fname} got {payload}"

    # Safe: disjoint struct-field mutation + Arena preserves_views
    safe_p = tmp_path / "e041_disjoint_safe.pa"
    safe_p.write_text(
        "from libpa.arena import arena_copy_str, arena_new\n\n"
        "@struct\n"
        "class Buf:\n"
        "    code: Vec[int]\n"
        "    rodata: Vec[int]\n\n"
        "def push_code(xs) -> void:\n"
        "    xs.append(99)\n\n"
        "def ok() -> int:\n"
        "    b = Buf(code=[0] * 0, rodata=[0] * 0)\n"
        "    b.rodata.append(10)\n"
        "    sv = span(b.rodata, 0, 1)\n"
        "    b.code.append(1)\n"
        "    push_code(mut(b.code))\n"
        "    ar = arena_new(64)\n"
        '    s1 = arena_copy_str(mut(ar), "hello")\n'
        '    s2 = arena_copy_str(mut(ar), "world")\n'
        "    return sv[0] + len(s1) + len(s2)\n",
        encoding="utf-8",
    )
    rc, payload = _run_check(pac_mini_bin, safe_p)
    assert rc == 0 and payload["errors"] == 0, f"disjoint E041 failed: {payload}"


def test_pac_mini_e072_and_pure_pa_autofix(pac_mini_bin: Path, tmp_path: Path) -> None:
    """PA_E072 detection + zero-Python `pac_mini check --fix` auto-extraction + native execution."""
    src = (
        "@struct\n"
        "class Box:\n"
        "    nums: Vec[int]\n\n"
        "def mk() -> Box:\n"
        "    v = [0] * 0\n"
        "    v.append(10)\n"
        "    v.append(20)\n"
        "    return Box(nums=v)\n\n"
        "def use_box(b) -> int:\n"
        "    return len(b.nums)\n\n"
        "def f(x) -> int:\n"
        "    return len(x)\n\n"
        "def main() -> int:\n"
        '    s = "hi"\n'
        '    n = f("a" + s)\n'
        '    print("b" + s)\n'
        '    s += "c" + "d"\n'
        "    total = n + use_box(mk()) + len(s)\n"
        "    print(total)\n"
        "    return 0\n"
    )
    p = tmp_path / "e072_fix.pa"
    p.write_text(src, encoding="utf-8")

    # 1. Before --fix: 4 PA_E072 errors detected by pure-Pa pac_mini
    rc_before, payload_before = _run_check(pac_mini_bin, p)
    assert rc_before == 1
    assert _diag_codes(payload_before).count("PA_E072") == 4, payload_before

    # 2. Run `pac_mini check --fix` in pure Pa
    rc_fix, payload_fix = _run_check(pac_mini_bin, p, ["--fix"])
    assert rc_fix == 0, f"expected clean after --fix, got {payload_fix}"
    assert payload_fix["errors"] == 0
    assert payload_fix["fixed"] == 4
    repaired = p.read_text(encoding="utf-8")
    assert "_pa_tmp_1 =" in repaired

    # 3. Compile & execute the auto-fixed program via --backend fast on Linux
    if sys.platform == "linux":
        bin_p = tmp_path / "e072_fixed_bin"
        bld = subprocess.run(
            [str(pac_mini_bin), "build", "--backend", "fast", "--stdlib", str(STDLIB_DIR), "-o", str(bin_p), str(p)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert bld.returncode == 0, bld.stderr
        run = subprocess.run([str(bin_p)], capture_output=True, text=True, timeout=15)
        assert run.returncode == 0
        assert run.stdout.strip().splitlines() == ["bhi", "9"]


def test_pac_mini_check_multimodule_sourcemap_formats(pac_mini_bin: Path, tmp_path: Path) -> None:
    """`pac_mini check` reports real sub-module file & original line across default, --ai-diagnostic, and --compact."""
    sub = tmp_path / "dep_borrow.pa"
    sub.write_text(
        "# line 1\n"
        "# line 2\n"
        "def bad_span() -> span[int]:\n"
        "    xs = [1, 2, 3]\n"
        "    return span(xs, 0, 2)\n",
        encoding="utf-8",
    )
    entry = tmp_path / "entry_check.pa"
    entry.write_text(
        "from dep_borrow import bad_span\n\n"
        "def main() -> int:\n"
        "    sv = bad_span()\n"
        "    return len(sv)\n",
        encoding="utf-8",
    )

    # Default JSON
    rc1, p1 = _run_check(pac_mini_bin, entry)
    assert rc1 == 1
    assert any(d["code"] == "PA_E040" and d["file"].endswith("dep_borrow.pa") and d["line"] == 5 for d in p1["diagnostics"]), p1

    # --ai-diagnostic
    rc2, p2 = _run_check(pac_mini_bin, entry, ["--ai-diagnostic"])
    assert rc2 == 1
    assert any(
        d["code"] == "PA_E040"
        and d["location"]["file"].endswith("dep_borrow.pa")
        and d["location"]["line"] == 5
        for d in p2
    ), p2

    # --compact (must include "file" for cross-module diagnostic)
    rc3, p3 = _run_check(pac_mini_bin, entry, ["--compact"])
    assert rc3 == 1
    assert len(p3) == 1
    assert p3[0]["code"] == "PA_E040"
    assert p3[0]["file"].endswith("dep_borrow.pa")
    assert p3[0]["line"] == 5


def test_stage21_autofix_e005_e085_and_t3_preservation(pac_mini_bin: Path, tmp_path: Path) -> None:
    """Verify Stage 21 `PA_E005` + `PA_E085` autofix parity between native `pac_mini check --fix`
    and Python `pa_lang.autofix`, including Stage 20 T3 `x: Vec[T] = []` preservation and
    multi-pass convergence on overlapping fixes (`PA_E085` + `PA_E073`)."""
    from pa_lang.autofix import autofix_source as py_autofix

    draft = (
        "import math\n\n"
        "@export\n"
        "def keep_export(a: int) -> int:\n"
        "    return a + 1\n\n"
        "def bump(xs: Vec[int], delta: int) -> void:\n"
        "    n: int = len(xs)\n"
        "    xs[n - 1] = xs[-1] + delta\n\n"
        "def make_vec_direct(a: int, b: int) -> Vec[int]:\n"
        "    out: Vec[int] = []\n"
        "    out.append(a)\n"
        "    bump(out, b)\n"
        "    return [out[0], out[-1]]\n\n"
        "def make_vec_var(a: int, b: int) -> Vec[int]:\n"
        "    res = [a, b]\n"
        "    return res\n\n"
        "def main() -> int:\n"
        "    v1 = make_vec_direct(10, 5)\n"
        "    v2 = make_vec_var(3, 4)\n"
        "    return v1[0] + v1[1] + v2[0] + v2[1] + keep_export(0)\n"
    )

    # 1. Native `pac_mini check --fix`
    p_mini = tmp_path / "s21_fix_mini.pa"
    p_mini.write_text(draft, encoding="utf-8")
    rc, payload = _run_check(pac_mini_bin, p_mini, ["--fix"])
    assert rc == 0, payload
    assert payload["errors"] == 0 and payload["fixed"] >= 10
    fixed_mini = p_mini.read_text(encoding="utf-8")
    assert "import math" not in fixed_mini
    assert "def keep_export(a: int) -> int:" in fixed_mini
    assert "def bump(xs, delta) -> void:" in fixed_mini
    assert "n = len(xs)" in fixed_mini
    assert "out: Vec[int] = []" in fixed_mini  # Stage 20 T3 MUST be preserved!
    assert "bump(mut(out), b)" in fixed_mini
    assert "[-1]" not in fixed_mini

    bin_p = tmp_path / "s21_fix_bin"
    bld = subprocess.run(
        [str(pac_mini_bin), "build", "--backend", "fast", "--stdlib", str(STDLIB_DIR), "-o", str(bin_p), str(p_mini)],
        capture_output=True, text=True, timeout=30,
    )
    assert bld.returncode == 0, bld.stderr
    run = subprocess.run([str(bin_p)], capture_output=True, text=True, timeout=15)
    assert run.returncode == 38  # (15 + 15) + (3 + 4) + 1

    # 2. Python `pa_lang.autofix` parity (must ALSO preserve Stage 20 T3 `out: Vec[int] = []`)
    p_py = tmp_path / "s21_fix_py.pa"
    p_py.write_text(draft, encoding="utf-8")
    fixed_py, py_fixes = py_autofix(draft, str(p_py))
    assert len(py_fixes) >= 10
    assert "out: Vec[int] = []" in fixed_py
    assert "def keep_export(a: int) -> int:" in fixed_py
    p_py.write_text(fixed_py, encoding="utf-8")
    rc_py, payload_py = _run_check(pac_mini_bin, p_py)
    assert rc_py == 0, payload_py

