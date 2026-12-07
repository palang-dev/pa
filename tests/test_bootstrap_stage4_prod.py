"""Stage 4 Bootstrap tests: @export --shared CPython .so (PaBuffer/PaSpanLease/@struct tuple), @parallel, IEEE-754 math, dot/l2_sq."""

from __future__ import annotations

import array
import importlib.util
import math
import stat
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

from pa_lang.build import compile_pa

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="pac_mini POSIX linker / shebang PA_IR2OBJ targets POSIX (Linux/macOS)",
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PAC_MINI_PA = REPO_ROOT / "bootstrap" / "pac_mini.pa"
RUNTIME_CORE_C = REPO_ROOT / "pa_lang" / "runtime_core.c"
RUNTIME_STDLIB_C = REPO_ROOT / "pa_lang" / "runtime_stdlib.c"
STDLIB_DIR = REPO_ROOT / "pa_lang" / "stdlib"
INTEROP_INC = REPO_ROOT / "pa_lang"


@pytest.fixture(scope="module")
def stage4_selfhosted_compiler(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Build Stage 4 Gen 1 -> Gen 2 self-hosted compiler so tests run on the self-built binary."""
    work = tmp_path_factory.mktemp("stage4_prod")
    ir2obj = work / "ir2obj.py"
    ir2obj.write_text(
        f"#!{sys.executable}\n"
        "import sys, llvmlite.binding as llvm\n"
        "llvm.initialize_native_target()\n"
        "llvm.initialize_native_asmprinter()\n"
        "mod = llvm.parse_assembly(open(sys.argv[1], encoding='utf-8').read())\n"
        "mod.verify()\n"
        "tm = llvm.Target.from_default_triple().create_target_machine(opt=2, reloc='pic')\n"
        "open(sys.argv[2], 'wb').write(tm.emit_object(mod))\n",
        encoding="utf-8",
    )
    ir2obj.chmod(ir2obj.stat().st_mode | stat.S_IXUSR)

    gen1_bin = Path(compile_pa(str(PAC_MINI_PA), out=str(work / "pac_mini_gen1"), mode="prod"))
    gen2_bin = work / "pac_mini_gen2"
    res = subprocess.run(
        [
            str(gen1_bin),
            str(PAC_MINI_PA),
            "-o",
            str(gen2_bin),
            "--ir2obj",
            str(ir2obj),
            "--runtime",
            str(RUNTIME_CORE_C),
            "--stdlib-rt",
            str(RUNTIME_STDLIB_C),
            "--stdlib",
            str(STDLIB_DIR),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Gen1 -> Gen2 self-build failed:\n{res.stderr}"
    return gen2_bin, ir2obj


def test_stage4_shared_pyext_parallel_math_pabuffer_and_struct_tuple(
    stage4_selfhosted_compiler: tuple[Path, Path], tmp_path: Path
) -> None:
    """Gen 2 self-hosted pac_mini builds a real CPython .so extension with @export, @parallel, math, dot/l2_sq, PaBuffer."""
    gen2_bin, ir2obj = stage4_selfhosted_compiler
    src_pa = tmp_path / "stage4_num.pa"
    src_pa.write_text(
        "@struct\n"
        "class VecStats:\n"
        "    dot_val: float\n"
        "    dist: float\n"
        "    ok: bool\n\n"
        "@export\n"
        "def par_saxpy(a: float, x: span[float], y: span[float], out: span[float]) -> void:\n"
        "    n = len(out)\n"
        "    for i in parallel(n):\n"
        "        v = fma(a, x[i], y[i])\n"
        "        out[i] = v\n\n"
        "@export\n"
        "def f32_stats(xs: span[float32], ys: span[float32]) -> VecStats:\n"
        "    d = float(dot(xs, ys))\n"
        "    dist = sqrt(float(l2_sq(xs, ys)))\n"
        "    ok = isfinite(d) and (not isnan(dist)) and (not isinf(dist))\n"
        "    return VecStats(dot_val=d, dist=dist, ok=ok)\n\n"
        "@export\n"
        "def build_wave(n: int) -> Vec[float]:\n"
        "    out = [0.0] * n\n"
        "    for i in parallel(n):\n"
        "        t = float(i) * 0.25\n"
        "        out[i] = hypot(sin(t), cos(t))\n"
        "    return out\n\n"
        "@export\n"
        "def math_bundle(x: float, y: float) -> float:\n"
        "    return exp(log(x)) + pow(y, 2.0) + floor(3.7) + ceil(1.2) + atan2(1.0, 1.0)\n",
        encoding="utf-8",
    )

    py_inc = sysconfig.get_path("include")
    assert py_inc and Path(py_inc, "Python.h").is_file()
    so_path = tmp_path / "stage4_num.so"

    res = subprocess.run(
        [
            str(gen2_bin),
            "--shared",
            "--py-include",
            py_inc,
            "--interop-inc",
            str(INTEROP_INC),
            str(src_pa),
            "-o",
            str(so_path),
            "--ir2obj",
            str(ir2obj),
            "--runtime",
            str(RUNTIME_CORE_C),
            "--stdlib-rt",
            str(RUNTIME_STDLIB_C),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"pac_mini --shared failed:\n{res.stderr}"
    assert so_path.is_file()

    spec = importlib.util.spec_from_file_location("stage4_num", str(so_path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # 1. @parallel + fma + zero-copy writable span[float]
    n = 4096
    x = array.array("d", [float(i) for i in range(n)])
    y = array.array("d", [1.5] * n)
    out = array.array("d", [0.0] * n)
    mod.par_saxpy(2.0, x, y, out)
    assert all(abs(out[i] - (2.0 * i + 1.5)) < 1e-12 for i in range(n))

    # 2. Alias overlap rejection on mutated span
    with pytest.raises(ValueError, match="overlapping"):
        mod.par_saxpy(2.0, out, y, out)

    # 3. f32 dot + l2_sq + sqrt + isfinite/isnan/isinf + scalar @struct tuple return
    xs = array.array("f", [1.0, 2.0, 3.0])
    ys = array.array("f", [4.0, 5.0, 6.0])
    dv, dist, ok = mod.f32_stats(xs, ys)
    assert dv == pytest.approx(32.0, rel=1e-5)
    assert dist == pytest.approx(math.sqrt(27.0), rel=1e-5)
    assert ok is True

    # 4. @parallel + hypot(sin, cos) + zero-copy PaBuffer Vec[float] return
    buf = mod.build_wave(1024)
    assert type(buf).__name__ == "PaBuffer"
    mv = memoryview(buf)
    assert len(mv) == 1024
    assert all(abs(mv[i] - 1.0) < 1e-12 for i in range(1024))

    # 5. Extended IEEE-754 math builtins
    expected_m = math.exp(math.log(2.5)) + (3.0 ** 2.0) + 3.0 + 2.0 + math.atan2(1.0, 1.0)
    assert mod.math_bundle(2.5, 3.0) == pytest.approx(expected_m, rel=1e-12)


def test_stage4_unsigned_and_math_executable_parity(
    stage4_selfhosted_compiler: tuple[Path, Path], tmp_path: Path
) -> None:
    """Gen 2 self-hosted pac_mini compiles a standalone executable with u32/u64, f32, @parallel, and math."""
    gen2_bin, ir2obj = stage4_selfhosted_compiler
    src_pa = tmp_path / "num_cli.pa"
    src_pa.write_text(
        "def main() -> int:\n"
        "    a = u64(100)\n"
        "    b = u32(7)\n"
        "    q = a // u64(b)\n"
        "    r = a % u64(b)\n"
        "    n = 128\n"
        "    xs = [float32(0.0)] * n\n"
        "    ys = [float32(0.0)] * n\n"
        "    for i in parallel(n):\n"
        "        xs[i] = float32(i)\n"
        "        ys[i] = float32(2.0)\n"
        "    d = dot(xs, ys)\n"
        "    print(q, r, int(round(float(d))), int(cbrt(27.0)))\n"
        "    return 0\n",
        encoding="utf-8",
    )

    mini_exe = tmp_path / "num_cli_mini"
    py_exe = Path(compile_pa(str(src_pa), out=str(tmp_path / "num_cli_py"), mode="prod"))
    res = subprocess.run(
        [
            str(gen2_bin),
            str(src_pa),
            "-o",
            str(mini_exe),
            "--ir2obj",
            str(ir2obj),
            "--runtime",
            str(RUNTIME_CORE_C),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr

    r_mini = subprocess.run([str(mini_exe)], capture_output=True, text=True, check=True)
    r_py = subprocess.run([str(py_exe)], capture_output=True, text=True, check=True)
    assert r_mini.stdout == r_py.stdout
    assert r_mini.stdout.strip() == "14 2 16256 3"
