"""Regression tests for Stage 24.2 Python-native Token Ergonomics (T15-T17) on open-source `pa_lang`."""
from __future__ import annotations

import subprocess
from pathlib import Path

from pa_lang.build import compile_pa
from pa_lang.validator import check_source


def test_t15_fstring_fixed_precision_float(tmp_path: Path) -> None:
    src = tmp_path / "fstr_prec.pa"
    src.write_text(
        'def main() -> int:\n'
        '    pi = 3.1415926\n'
        '    neg = -2.5\n'
        '    z = 0.0\n'
        '    print(f"pi={pi:.2f} neg={neg:.1f} z={z:.3f} whole={pi:.0f}")\n'
        '    return 0\n',
        encoding="utf-8",
    )
    assert [d for d in check_source(src.read_text(encoding="utf-8"), str(src)) if d.severity == "error"] == []
    exe = tmp_path / "fstr_prec"
    compile_pa(str(src), out=str(exe), mode="prod")
    out = subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout
    assert out == "pi=3.14 neg=-2.5 z=0.000 whole=3\n"


def test_t16_str_rfind_method(tmp_path: Path) -> None:
    src = tmp_path / "str_rfind.pa"
    src.write_text(
        'def main() -> int:\n'
        '    s = "ab cd ab ef ab"\n'
        '    print(s.find("ab"), s.find("ab", 2), s.rfind("ab"), s.rfind("zz"))\n'
        '    return 0\n',
        encoding="utf-8",
    )
    assert [d for d in check_source(src.read_text(encoding="utf-8"), str(src)) if d.severity == "error"] == []
    exe = tmp_path / "str_rfind"
    compile_pa(str(src), out=str(exe), mode="prod")
    out = subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout
    assert out == "0 6 12 -1\n"


def test_t17_enumerate_loop_and_safety(tmp_path: Path) -> None:
    src = tmp_path / "enum_ok.pa"
    src.write_text(
        'def main() -> int:\n'
        '    xs: Vec[int] = []\n'
        '    xs.append(10)\n'
        '    xs.append(20)\n'
        '    xs.append(30)\n'
        '    acc = 0\n'
        '    for i, x in enumerate(xs):\n'
        '        acc += i * x\n'
        '    acc2 = 0\n'
        '    for k, v in enumerate(xs, 1):\n'
        '        acc2 += k * v\n'
        '    print(acc, acc2)\n'
        '    return 0\n',
        encoding="utf-8",
    )
    assert [d for d in check_source(src.read_text(encoding="utf-8"), str(src)) if d.severity == "error"] == []
    exe = tmp_path / "enum_ok"
    compile_pa(str(src), out=str(exe), mode="prod")
    out = subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout
    assert out == "80 140\n"

    # Mutating container inside `for i, x in enumerate(xs)` still fires PA_E087
    bad = (
        "def bad(xs) -> int:\n"
        "    for i, x in enumerate(xs):\n"
        "        xs.append(x)\n"
        "    return len(xs)\n"
    )
    codes = {d.code for d in check_source(bad, "bad_enum.pa")}
    assert "PA_E087" in codes


def test_t19_str_replace_method(tmp_path: Path) -> None:
    src = tmp_path / "str_rep.pa"
    src.write_text(
        'def main() -> int:\n'
        '    s = "foo-bar-foo-baz"\n'
        '    r1 = s.replace("foo", "PA")\n'
        '    r2 = r1.replace("-", "_")\n'
        '    r3 = s.replace("missing", "X")\n'
        '    r4 = s.replace("", "X")\n'
        '    print(r1)\n'
        '    print(r2)\n'
        '    print(r3)\n'
        '    print(r4)\n'
        '    return 0\n',
        encoding="utf-8",
    )
    assert [d for d in check_source(src.read_text(encoding="utf-8"), str(src)) if d.severity == "error"] == []
    exe = tmp_path / "str_rep"
    compile_pa(str(src), out=str(exe), mode="prod")
    out = subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout
    assert out == "PA-bar-PA-baz\nPA_bar_PA_baz\nfoo-bar-foo-baz\nfoo-bar-foo-baz\n"

