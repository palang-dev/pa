"""Tests for balanced parallel tuple assignment (`a, b = b, a`, `xs[i], xs[j] = xs[j], xs[i]`)."""
from __future__ import annotations

import subprocess
from pathlib import Path

from pa_lang.build import compile_pa
from pa_lang.validator import check_source


def _run_pa(tmp_path: Path, code: str) -> str:
    src = tmp_path / "prog.pa"
    src.write_text(code, encoding="utf-8")
    bin_path = tmp_path / "prog"
    compile_pa(str(src), out=str(bin_path), mode="dev")
    return subprocess.check_output([str(bin_path)], text=True).strip()


def test_parallel_assign_scalars_subscripts_structs_and_parallel_loop(tmp_path: Path):
    code = (
        "@struct\n"
        "class Pair:\n"
        "    x: int\n"
        "    y: float\n\n"
        "def swap_elems(xs, i, j) -> void:\n"
        "    xs[i], xs[j] = xs[j], xs[i]\n\n"
        "def fib(n) -> int:\n"
        "    a, b = 0, 1\n"
        "    for _ in range(n):\n"
        "        a, b = b, a + b\n"
        "    return a\n\n"
        "def main() -> int:\n"
        "    x, y = 10, 20\n"
        "    x, y = y, x\n"
        "    xs = [1, 2, 3, 4]\n"
        "    swap_elems(xs=mut(xs), i=0, j=3)\n"
        "    swap_elems(xs=mut(xs), i=1, j=1)\n"
        "    p1 = Pair(x=1, y=1.5)\n"
        "    p2 = Pair(x=2, y=2.5)\n"
        "    p1, p2 = p2, p1\n"
        "    out = [0] * 4\n"
        "    for i in parallel(4):\n"
        "        lo, hi = i, i + 10\n"
        "        lo, hi = hi, lo\n"
        "        out[i] = lo - hi\n"
        "    print(x, y, xs[0], xs[1], xs[3], fib(10), p1.x, p2.x, out[2])\n"
        "    return 0\n"
    )
    assert check_source(code, "prog.pa") == []
    assert _run_pa(tmp_path, code) == "20 10 4 2 1 55 2 1 10"


def test_parallel_assign_mut_and_safety_gates():
    # Subscript swap mutates parameter -> missing mut() must trigger PA_E050
    missing_mut = (
        "def swap_elems(xs, i, j) -> void:\n"
        "    xs[i], xs[j] = xs[j], xs[i]\n\n"
        "def main() -> int:\n"
        "    xs = [1, 2]\n"
        "    swap_elems(xs, 0, 1)\n"
        "    return 0\n"
    )
    assert any(d.code == "PA_E050" for d in check_source(missing_mut, "t.pa"))

    # Standalone tuple literal still rejected by PA_E031
    standalone = "def f() -> int:\n    t = (1, 2)\n    return 0\n"
    assert any(d.code == "PA_E031" for d in check_source(standalone, "t.pa"))

    # Unbalanced parallel assign rejected by PA_E031
    unbalanced = "def f() -> int:\n    a, b = 1, 2, 3\n    return a\n"
    assert any(d.code == "PA_E031" for d in check_source(unbalanced, "t.pa"))

    # Heap Vec parallel swap rejected cleanly by PA_E031
    vec_swap = (
        "def f() -> int:\n"
        "    v1 = [1] * 0\n"
        "    v2 = [2] * 0\n"
        "    v1.append(1)\n"
        "    v2.append(2)\n"
        "    v1, v2 = v2, v1\n"
        "    return len(v1)\n"
    )
    assert any(d.code == "PA_E031" for d in check_source(vec_swap, "t.pa"))
