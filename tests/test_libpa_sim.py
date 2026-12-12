"""Selftests for the zero-libc simulation stdlib on the fast backend.

Covers trig, math3d, ode, rigidbody, noise, mesh and particle.

Set PAC_MINI to a pac_mini binary (or put one on PATH); otherwise the tests are skipped.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

STDLIB = Path(__file__).resolve().parent.parent / "pa_lang" / "stdlib"
PAC = os.environ.get("PAC_MINI") or shutil.which("pac_mini")

MODULES = [
    ("libpa.trig", "trig_selftest"),
    ("libpa.math3d", "math3d_selftest"),
    ("libpa.ode", "ode_selftest"),
    ("libpa.rigidbody", "rigidbody_selftest"),
    ("libpa.noise", "noise_selftest"),
    ("libpa.mesh", "mesh_selftest"),
    ("libpa.particle", "particle_selftest"),
]


def _build_and_run(tmp_path: Path, module: str, fn: str, target: str | None = None) -> subprocess.CompletedProcess:
    src = tmp_path / "t.pa"
    src.write_text(
        f"from {module} import {fn}\n\n\ndef main() -> int:\n    return {fn}()\n",
        encoding="utf-8",
    )
    exe = tmp_path / "t"
    cmd = [PAC, "build", "--backend", "fast", "--stdlib", str(STDLIB), "-o", str(exe), str(src)]
    if target:
        cmd[2:2] = ["--target", target]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stdout + res.stderr
    return subprocess.run([str(exe)], capture_output=True, text=True, timeout=60) if not target else res


@pytest.mark.skipif(PAC is None, reason="pac_mini not available (set PAC_MINI)")
@pytest.mark.parametrize("module,fn", MODULES)
def test_selftest_x86_64(tmp_path: Path, module: str, fn: str) -> None:
    res = _build_and_run(tmp_path, module, fn)
    assert res.returncode == 0, f"{fn} failed with code {res.returncode}"


@pytest.mark.skipif(PAC is None, reason="pac_mini not available (set PAC_MINI)")
@pytest.mark.parametrize("module,fn", MODULES)
def test_cross_compile_aarch64(tmp_path: Path, module: str, fn: str) -> None:
    _build_and_run(tmp_path, module, fn, target="aarch64-linux")
