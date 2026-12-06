"""Tests for non-escaping view @structs with span/str_view fields and diagnostic improvements."""
from __future__ import annotations

import subprocess
from pathlib import Path

from pa_lang.build import compile_pa
from pa_lang.validator import check_source


def _run_pa(tmp_path: Path, src: str) -> str:
    p = tmp_path / "prog.pa"
    p.write_text(src, encoding="utf-8")
    out = compile_pa(str(p), out=str(tmp_path / "prog"), mode="dev")
    res = subprocess.run([str(out)], capture_output=True, text=True, encoding="utf-8", check=True)
    return res.stdout.strip()


def test_view_struct_reads_and_mutates_across_helpers(tmp_path: Path) -> None:
    out = _run_pa(
        tmp_path,
        """
@struct
class ArrayPair:
    xs: span[float]
    ys: span[float]
    scale: float


def dot_scaled(p) -> float:
    acc = 0.0
    for i in range(len(p.xs)):
        acc = acc + p.xs[i] * p.ys[i]
    return acc * p.scale


def bump_ys(p, delta) -> None:
    for i in range(len(p.ys)):
        p.ys[i] = p.ys[i] + delta


def forward_mut_field(p, idx, val) -> None:
    _set_elem(arr=mut(p.xs), idx=idx, val=val)


def _set_elem(arr, idx, val) -> None:
    arr[idx] = val


def main() -> int:
    a = [1.0, 2.0, 3.0]
    n = 3
    b = [10.0] * n
    pair = ArrayPair(xs=a, ys=b, scale=2.0)
    print(dot_scaled(pair))
    bump_ys(mut(pair), 5.0)
    forward_mut_field(mut(pair), 0, 4.0)
    print(dot_scaled(pair))
    print(a[0])
    print(b[2])
    return 0
""",
    )
    lines = [float(x) for x in out.splitlines()]
    assert lines[0] == 120.0   # (1*10 + 2*10 + 3*10) * 2
    assert lines[1] == 270.0   # (4*15 + 2*15 + 3*15) * 2
    assert lines[2] == 4.0     # mutated caller's FixedList in place
    assert lines[3] == 15.0    # mutated caller's HeapVec in place


def test_view_struct_escape_over_local_rejected_pa_e040() -> None:
    src = """
@struct
class SliceView:
    data: span[float]
    tag: int


def bad_direct() -> SliceView:
    local_buf = [1.0, 2.0, 3.0]
    return SliceView(data=local_buf, tag=1)


def bad_via_var() -> SliceView:
    n = 4
    local_vec = [0.0] * n
    v = SliceView(data=local_vec, tag=2)
    return v
"""
    diags = check_source(src, "escape.pa")
    e040 = [d for d in diags if d.code == "PA_E040"]
    assert len(e040) == 2


def test_view_struct_borrowing_caller_param_is_allowed(tmp_path: Path) -> None:
    out = _run_pa(
        tmp_path,
        """
@struct
class SliceView:
    data: span[int]
    offset: int


def wrap_param(xs, off) -> SliceView:
    return SliceView(data=xs, offset=off)


def main() -> int:
    buf = [10, 20, 30, 40]
    v = wrap_param(xs=buf, off=2)
    print(v.data[v.offset])
    return 0
""",
    )
    assert out == "30"


def test_undefined_function_gives_pa_e001_with_stdlib_hint() -> None:
    src = """
def main() -> int:
    t0 = clock_ns()
    return t0
"""
    diags = check_source(src, "undef.pa")
    e001 = [d for d in diags if d.code == "PA_E001"]
    assert len(e001) == 1
    assert "libpa.time" in e001[0].summary and "now_ns" in e001[0].summary


def test_wrapped_calls_and_loop_guard_continue_do_not_trigger_warnings() -> None:
    src = """
def callee(a, b, c, d, e, f, g, h) -> int:
    return a + b + c + d + e + f + g + h


def driver(xs, ys, limit) -> int:
    acc = 0
    for i in range(len(xs)):
        if xs[i] < 0 or ys[i] < 0 or xs[i] > limit or ys[i] > limit:
            continue
        if acc > 1000 and xs[i] == 0 and ys[i] == 0:
            break
        acc += callee(
            a=xs[i],
            b=ys[i],
            c=1,
            d=2,
            e=3,
            f=4,
            g=5,
            h=6,
        )
    return acc
"""
    diags = check_source(src, "clean.pa")
    assert not any(d.code in ("PA_W060", "PA_W061", "PA_E060", "PA_E061") for d in diags)
