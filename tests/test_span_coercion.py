"""Tests for automatic zero-copy FixedList / Vec / StackVec -> Span callsite lowering."""
from __future__ import annotations

import subprocess
from pathlib import Path

from pa_lang.build import compile_pa


def _run_pa(tmp_path: Path, src: str) -> str:
    p = tmp_path / "prog.pa"
    p.write_text(src, encoding="utf-8")
    out = compile_pa(str(p), out=str(tmp_path / "prog"), mode="dev")
    res = subprocess.run([str(out)], capture_output=True, text=True, encoding="utf-8", check=True)
    return res.stdout.strip()


def test_different_length_fixed_lists_widen_to_span(tmp_path: Path) -> None:
    out = _run_pa(
        tmp_path,
        """
def sum_all(xs) -> float:
    acc = 0.0
    for i in range(len(xs)):
        acc = acc + xs[i]
    return acc

def main() -> int:
    a = [1.0, 2.0, 3.0, 4.0]
    b = [1.0, 2.0, 3.0, 4.0, 5.0]
    print(sum_all(a))
    print(sum_all(b))
    return 0
""",
    )
    lines = out.splitlines()
    assert float(lines[0]) == 10.0
    assert float(lines[1]) == 15.0


def test_mixed_fixed_list_heap_vec_and_span_readonly(tmp_path: Path) -> None:
    out = _run_pa(
        tmp_path,
        """
def sum_arr(xs) -> float:
    acc = 0.0
    for i in range(len(xs)):
        acc = acc + xs[i]
    return acc

def main() -> int:
    fixed = [1.0, 2.0, 3.0]
    n = 4
    heap = [2.5] * n
    sub = span(heap, 1, 2)
    print(sum_arr(fixed))
    print(sum_arr(heap))
    print(sum_arr(sub))
    return 0
""",
    )
    lines = out.splitlines()
    assert float(lines[0]) == 6.0
    assert float(lines[1]) == 10.0
    assert float(lines[2]) == 5.0


def test_mixed_mut_fixed_list_and_mut_heap_vec_mutate_in_place(tmp_path: Path) -> None:
    out = _run_pa(
        tmp_path,
        """
def fill_seq(out, start) -> int:
    n = len(out)
    for i in range(n):
        out[i] = start + float(i)
    return n

def main() -> int:
    f = [0.0] * 4
    m = 5
    h = [0.0] * m
    if fill_seq(out=mut(f), start=10.0) != 4:
        return 1
    if fill_seq(out=mut(h), start=20.0) != 5:
        return 2
    print(f[3])
    print(h[4])
    return 0
""",
    )
    lines = out.splitlines()
    assert float(lines[0]) == 13.0
    assert float(lines[1]) == 24.0


def test_direct_list_literal_to_span_param(tmp_path: Path) -> None:
    out = _run_pa(
        tmp_path,
        """
def count_gt(xs, thresh) -> int:
    c = 0
    for i in range(len(xs)):
        if xs[i] > thresh:
            c += 1
    return c

def main() -> int:
    n = 3
    v = [1.0] * n
    s = span(v, 0, n)
    print(count_gt(xs=s, thresh=0.5))
    print(count_gt(xs=[0.0, 2.0, 3.0, 0.1, 5.0], thresh=1.0))
    return 0
""",
    )
    assert out.splitlines() == ["3", "3"]
