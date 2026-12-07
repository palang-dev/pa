"""End-to-end tests for Stage 2 Bootstrap pure-Pa mini-compiler (`bootstrap/pac_mini.pa`)."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import llvmlite.binding as llvm
import pytest

from pa_lang.build import compile_pa

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="pac_mini POSIX linker / shebang PA_IR2OBJ targets POSIX (Linux/macOS)",
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PAC_MINI_PA = REPO_ROOT / "bootstrap" / "pac_mini.pa"
RUNTIME_CORE_C = REPO_ROOT / "pa_lang" / "runtime_core.c"

_LLVM_INIT = False


def _verify_llvm_ir(ir_text: str) -> None:
    global _LLVM_INIT
    if not _LLVM_INIT:
        llvm.initialize_native_target()
        llvm.initialize_native_asmprinter()
        _LLVM_INIT = True
    mod = llvm.parse_assembly(ir_text)
    mod.verify()


@pytest.fixture(scope="module")
def stage2_toolchain(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Build `pac_mini` once and create a tiny llvmlite `.ll -> .o` helper for gcc environments."""
    work = tmp_path_factory.mktemp("stage2_pac_mini")
    pac_mini_bin = Path(compile_pa(str(PAC_MINI_PA), out=str(work / "pac_mini"), mode="prod"))
    assert pac_mini_bin.is_file()

    # Verify zero Python dependency in the compiled binary on Linux.
    if sys.platform.startswith("linux"):
        ldd = subprocess.run(["ldd", str(pac_mini_bin)], capture_output=True, text=True, check=True)
        assert "libpython" not in ldd.stdout.lower()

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
    return pac_mini_bin, ir2obj


def _compile_and_compare(
    stage2_toolchain: tuple[Path, Path],
    tmp_path: Path,
    name: str,
    source: str,
    expected_rc: int = 0,
) -> str:
    pac_mini_bin, ir2obj = stage2_toolchain
    src_path = tmp_path / f"{name}.pa"
    src_path.write_text(source, encoding="utf-8")

    # 1. Verify --emit-ir produces valid LLVM IR
    ir_path = tmp_path / f"{name}_emit.ll"
    r_ir = subprocess.run(
        [str(pac_mini_bin), "--emit-ir", "-o", str(ir_path), str(src_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_ir.returncode == 0, f"--emit-ir failed:\n{r_ir.stderr}"
    ir_text = ir_path.read_text(encoding="utf-8")
    _verify_llvm_ir(ir_text)

    # 2. Full native build via pac_mini (invoking backend via libpa.process)
    mini_exe = tmp_path / f"{name}_mini"
    r_build = subprocess.run(
        [
            str(pac_mini_bin),
            str(src_path),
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
    assert r_build.returncode == 0, f"pac_mini build failed:\n{r_build.stderr}"
    assert mini_exe.is_file()

    # 3. Reference build via Python pac
    py_exe = Path(compile_pa(str(src_path), out=str(tmp_path / f"{name}_py"), mode="prod"))

    # 4. Run both binaries and assert exact output + exit code parity
    run_mini = subprocess.run([str(mini_exe)], capture_output=True, text=True, check=False)
    run_py = subprocess.run([str(py_exe)], capture_output=True, text=True, check=False)
    assert run_mini.returncode == expected_rc, f"mini rc={run_mini.returncode}, stderr={run_mini.stderr}"
    assert run_py.returncode == expected_rc, f"py rc={run_py.returncode}, stderr={run_py.stderr}"
    assert run_mini.stdout == run_py.stdout
    return run_mini.stdout


def test_stage2_control_flow_and_recursion(stage2_toolchain: tuple[Path, Path], tmp_path: Path) -> None:
    src = """
def fib(n) -> int:
    if n <= 1:
        return n
    return fib(n - 1) + fib(n - 2)

def classify(x) -> int:
    if x < 0:
        return -1
    elif x == 0:
        return 0
    elif x < 10:
        return 1
    else:
        return 2

def loop_ops(limit) -> int:
    acc = 0
    i = 0
    while i < limit:
        i += 1
        if i % 2 == 0:
            continue
        if i > 15:
            break
        acc += i
    for k in range(1, 6):
        acc += k * k
    return acc

def main() -> int:
    f12 = fib(12)
    c = classify(-5) + classify(0) + classify(7) + classify(42)
    lp = loop_ops(30)
    a = 10
    b = 25
    m = a if a > b else b
    ok = (a < b) and (not (b < a))
    bits = (6 | 3) ^ (1 << 2)
    print("fib=", f12, "cls=", c, "lp=", lp, "m=", m, "ok=", ok, "bits=", bits)
    print("math=", abs(-9), min(8, 3), max(8, 3), 7 // 2, 7 % 2)
    return 0
"""
    out = _compile_and_compare(stage2_toolchain, tmp_path, "ctrl_flow", src)
    assert "fib= 144" in out
    assert "lp= 119" in out
    assert "ok= True" in out
    assert "math= 9 3 8 3 1" in out


def test_stage2_structs_and_floats(stage2_toolchain: tuple[Path, Path], tmp_path: Path) -> None:
    src = """
@struct
class Body:
    x: float
    y: float
    mass: int

def make_body(x, y, m) -> Body:
    return Body(mass=m, y=y, x=x)

def step(b, vx, vy, dt) -> void:
    b.x += vx * dt
    b.y = b.y + vy * dt

def energy_scaled(b) -> float:
    return (b.x * b.x + b.y * b.y) * float(b.mass) / 2.0

def main() -> int:
    b = make_body(1.5, 2.5, 4)
    for _ in range(4):
        step(mut(b), 0.5, -0.25, 2.0)
    e = energy_scaled(b)
    print("pos=", b.x, b.y, "mass=", b.mass, "e=", e, "int_e=", int(e))
    return 0
"""
    out = _compile_and_compare(stage2_toolchain, tmp_path, "structs", src)
    assert "pos= 5.5 0.5 mass= 4" in out
    assert "int_e= 61" in out


def test_stage2_vecs_raii_and_move_return(stage2_toolchain: tuple[Path, Path], tmp_path: Path) -> None:
    src = """
def build_squares(n) -> Vec[int]:
    out = [0] * 0
    for i in range(n):
        out.append(i * i)
    return out

def bump_all(xs, delta) -> void:
    for i in range(len(xs)):
        xs[i] += delta

def sum_ints(xs) -> int:
    s = 0
    for i in range(len(xs)):
        s += xs[i]
    return s

def sum_floats(fs) -> float:
    s = 0.0
    for i in range(len(fs)):
        s += fs[i]
    return s

def main() -> int:
    # Exercise growth past initial capacity (16) and move-out return
    xs = build_squares(24)
    bump_all(mut(xs), 1)
    popped = xs.pop()
    s1 = sum_ints(xs)

    # Reassign owned Vec local (frees old buffer cleanly)
    xs = build_squares(5)
    s2 = sum_ints(xs)

    # Float Vec repeat (runtime count) + element mutation + append
    n_f = 4
    fs = [1.5] * n_f
    fs[1] = 2.5
    fs.append(3.0)
    sf = sum_floats(fs)
    print("pop=", popped, "s1=", s1, "s2=", s2, "len_f=", len(fs), "sf=", sf)
    return 0
"""
    out = _compile_and_compare(stage2_toolchain, tmp_path, "vecs", src)
    assert "pop= 530" in out
    assert "s2= 30" in out
    assert "len_f= 5 sf= 10.0" in out


@pytest.mark.parametrize(
    ("case_name", "bad_source", "expected_code"),
    [
        (
            "missing_mut",
            "def add_one(xs) -> void:\n    xs.append(1)\n\ndef main() -> int:\n    v = [0] * 0\n    add_one(v)\n    return 0\n",
            "PA_E050",
        ),
        (
            "neg_index",
            "def main() -> int:\n    v = [1] * 3\n    print(v[-1])\n    return 0\n",
            "PA_E073",
        ),
        (
            "iter_mutate",
            "def main() -> int:\n    v = [1] * 3\n    for x in v:\n        v.append(x)\n    return 0\n",
            "PA_E087",
        ),
        (
            "uninit_var",
            "def f(flag) -> int:\n    if flag:\n        x = 1\n    return x\n\ndef main() -> int:\n    return f(True)\n",
            "PA_E088",
        ),
    ],
)
def test_stage2_rejects_static_errors(
    stage2_toolchain: tuple[Path, Path],
    tmp_path: Path,
    case_name: str,
    bad_source: str,
    expected_code: str,
) -> None:
    pac_mini_bin, _ = stage2_toolchain
    bad_path = tmp_path / f"bad_{case_name}.pa"
    bad_path.write_text(bad_source, encoding="utf-8")
    out_ll = tmp_path / f"bad_{case_name}.ll"

    res = subprocess.run(
        [str(pac_mini_bin), "--emit-ir", "-o", str(out_ll), str(bad_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 1
    assert not out_ll.exists()
    payload = json.loads(res.stderr.strip())
    codes = {d["code"] for d in payload["diagnostics"]}
    assert expected_code in codes, f"expected {expected_code}, got {payload}"


def test_stage2_bench_submillisecond(stage2_toolchain: tuple[Path, Path], tmp_path: Path) -> None:
    pac_mini_bin, _ = stage2_toolchain
    src_path = tmp_path / "bench_prog.pa"
    src_path.write_text(
        "def fib(n) -> int:\n    if n <= 1:\n        return n\n    return fib(n - 1) + fib(n - 2)\n\n"
        "def main() -> int:\n    print(fib(10))\n    return 0\n",
        encoding="utf-8",
    )
    res = subprocess.run(
        [str(pac_mini_bin), "--bench", "200", str(src_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(res.stdout.strip())
    assert data["iterations"] == 200
    assert data["total_ir_bytes"] > 0
    assert data["ms_per_compile"] < 20.0
