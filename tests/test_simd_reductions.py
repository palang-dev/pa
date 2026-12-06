"""Tests for SIMD-vectorizable dot() and l2_sq() vector reduction builtins."""
from __future__ import annotations

import math
import os
import subprocess
from pathlib import Path

from pa_lang.build import compile_pa


def _run_pa(tmp_path: Path, src: str, mode: str = "prod") -> str:
    p = tmp_path / "prog.pa"
    p.write_text(src, encoding="utf-8")
    out = compile_pa(str(p), out=str(tmp_path / "prog"), mode=mode)
    res = subprocess.run([str(out)], capture_output=True, text=True, encoding="utf-8", check=True)
    return res.stdout.strip()


def test_dot_and_l2_sq_f32_and_f64(tmp_path: Path) -> None:
    out = _run_pa(
        tmp_path,
        """
def main() -> int:
    n = 64
    a32 = [f32(0.0)] * n
    b32 = [f32(0.0)] * n
    a64 = [0.0] * n
    b64 = [0.0] * n
    for i in range(n):
        v1 = float(i) * 0.25
        v2 = float(n - i) * 0.125
        a32[i] = f32(v1)
        b32[i] = f32(v2)
        a64[i] = v1
        b64[i] = v2
    print(dot(a32, b32))
    print(l2_sq(a32, b32))
    print(dot(span(a64, 0, n), span(b64, 0, n)))
    print(l2_sq(span(a64, 0, n), span(b64, 0, n)))
    empty = [0.0] * 0
    print(dot(empty, empty))
    print(l2_sq(empty, empty))
    return 0
""",
    )
    vals = [float(x) for x in out.splitlines()]
    ref_dot = sum((i * 0.25) * ((64 - i) * 0.125) for i in range(64))
    ref_l2 = sum(((i * 0.25) - ((64 - i) * 0.125)) ** 2 for i in range(64))
    assert math.isclose(vals[0], ref_dot, rel_tol=1e-5)
    assert math.isclose(vals[1], ref_l2, rel_tol=1e-5)
    assert math.isclose(vals[2], ref_dot, rel_tol=1e-12)
    assert math.isclose(vals[3], ref_l2, rel_tol=1e-12)
    assert vals[4] == 0.0
    assert vals[5] == 0.0


def test_dot_mismatched_lengths_raises_runtime_fault(tmp_path: Path) -> None:
    p = tmp_path / "mismatch.pa"
    p.write_text(
        """
def main() -> int:
    a = [1.0, 2.0, 3.0]
    b = [1.0, 2.0]
    print(dot(a, b))
    return 0
""",
        encoding="utf-8",
    )
    out = compile_pa(str(p), out=str(tmp_path / "mismatch"), mode="dev")
    env = {**os.environ, "PA_FAULT_PATH": str(tmp_path / "pa_fault.json")}
    res = subprocess.run([str(out)], capture_output=True, text=True, encoding="utf-8", env=env)
    assert res.returncode != 0
    assert "equal-length" in (res.stderr + res.stdout)


def test_dot_emits_fast_math_reassoc_flags(tmp_path: Path) -> None:
    p = tmp_path / "ir_check.pa"
    p.write_text(
        """
@export
def kernel(a: span[f32], b: span[f32]) -> float:
    return dot(a, b) + l2_sq(a, b)
""",
        encoding="utf-8",
    )
    ir_text = compile_pa(str(p), shared=True, emit_ir=True, mode="prod")
    assert "fadd reassoc nsz contract float" in ir_text
    assert "fmul reassoc nsz contract float" in ir_text
