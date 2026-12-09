"""Comprehensive regression tests for Stage 24.1 Token Ergonomics & Diagnostics (T9-T14).

Covers:
  - T9:  `--backend fast` pinpoint rejection diagnostics & ARM64 `ND_BYTES` (`b"..."`) support
  - T10: Pure-Pa LLVM scientific float literal normalization (`1e-12`, `2E5` -> `1.0e-12`, `2.0E5`)
  - T11: `pac check` soft-warning collapsing (`+N more PA_Wxxx`, `--verbose` expansion)
  - T12: `pac sig` one-line docstring summaries (Python & native `pac_mini`, text & JSON)
  - T13: `Bytes.write(view)` native method (3-way parity + `PA_E050` tracking, list `.extend()` still `PA_E071`)
  - T14: `@struct` Python-native static methods `def m(self, ...)` (3-way x86-64 parity,
         self-dispatch, kw args, `PA_E050` propagation, and ARM64 ELF64 + Mach-O64 cross-compile)
"""
from __future__ import annotations

import json
import stat
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from pa_lang.build import compile_pa
from pa_lang.validator import check_source

REPO_ROOT = Path(__file__).resolve().parent.parent
STDLIB_DIR = REPO_ROOT / "pa_lang" / "stdlib"
RUNTIME_CORE_C = REPO_ROOT / "pa_lang" / "runtime_core.c"
RUNTIME_STDLIB_C = REPO_ROOT / "pa_lang" / "runtime_stdlib.c"

pytestmark = pytest.mark.skipif(
    sys.platform != "linux",
    reason="x86-64 Linux ELF64 fast backend differential suite",
)


@pytest.fixture(scope="module")
def pac_mini_env(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    from pa_lang.native_backend import find_or_build_pac_mini

    work = tmp_path_factory.mktemp("t9_t14")
    ir2obj = work / "ir2obj.py"
    ir2obj.write_text(
        f"#!{sys.executable}\n"
        "import sys, llvmlite.binding as llvm\n"
        "llvm.initialize_native_target()\n"
        "llvm.initialize_native_asmprinter()\n"
        "tm = llvm.Target.from_default_triple().create_target_machine(opt=2, reloc='pic')\n"
        "mod = llvm.parse_assembly(open(sys.argv[1], encoding='utf-8').read())\n"
        "mod.triple = tm.triple\n"
        "mod.data_layout = str(tm.target_data)\n"
        "mod.verify()\n"
        "try:\n"
        "    pb = llvm.create_pass_builder(tm, llvm.create_pipeline_tuning_options(speed_level=2))\n"
        "    pb.getModulePassManager().run(mod, pb)\n"
        "except Exception:\n"
        "    pass\n"
        "open(sys.argv[2], 'wb').write(tm.emit_object(mod))\n",
        encoding="utf-8",
    )
    ir2obj.chmod(ir2obj.stat().st_mode | stat.S_IXUSR)
    out = find_or_build_pac_mini()
    assert out is not None and out.is_file(), "failed to locate or build pac_mini"
    return out, ir2obj


def _build_and_run_3way(
    pac_mini_env: tuple[Path, Path],
    src: Path,
    tmp_path: Path,
    tag: str,
) -> dict[str, str]:
    pac_mini, ir2obj = pac_mini_env
    outputs: dict[str, str] = {}
    for backend in ("fast", "llvm", "py"):
        exe = tmp_path / f"bin_{tag}_{backend}"
        if backend == "py":
            compile_pa(str(src), out=str(exe), mode="prod")
        else:
            cmd = [
                str(pac_mini),
                "build",
                "--backend",
                backend,
                "--stdlib",
                str(STDLIB_DIR),
                "-o",
                str(exe),
                str(src),
            ]
            if backend != "fast":
                cmd.extend([
                    "--ir2obj",
                    str(ir2obj),
                    "--runtime",
                    str(RUNTIME_CORE_C),
                    "--stdlib-rt",
                    str(RUNTIME_STDLIB_C),
                ])
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            assert res.returncode == 0, f"{backend} build failed:\nstdout={res.stdout}\nstderr={res.stderr}"
        run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
        assert run.returncode == 0, f"{backend} run failed: stderr={run.stderr}"
        outputs[backend] = run.stdout
    assert outputs["fast"] == outputs["llvm"] == outputs["py"], outputs
    return outputs


def test_t9_fast_reject_reason_and_arm64_bytes_lit(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """T9: pinpoint fast-reject diagnostics and ARM64 ND_BYTES (`b"..."`) support."""
    pac_mini, _ = pac_mini_env

    # 1. x86-64 fast reject explains exact function & line
    bad_pow = tmp_path / "pow_reject.pa"
    bad_pow.write_text(
        "def bad_fn(x) -> int:\n"
        "    return x ** 2\n"
        "def main() -> int:\n"
        "    print(bad_fn(3))\n"
        "    return 0\n",
        encoding="utf-8",
    )
    res = subprocess.run(
        [str(pac_mini), "build", "--backend", "fast", "-o", str(tmp_path / "bad_out"), str(bad_pow)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 2
    assert "does not support this program" in res.stderr
    assert "bad_fn" in res.stderr and "line 2" in res.stderr

    # 2. ARM64 fast backend compiles ND_BYTES (`b"..."`) cleanly to ELF64 & Mach-O64
    a64_src = tmp_path / "arm64_bytes.pa"
    a64_src.write_text(
        'def main() -> int:\n'
        '    raw = b"PALANG\\x01\\x02"\n'
        '    print(len(raw))\n'
        '    return 0\n',
        encoding="utf-8",
    )
    for tgt, magic in (("aarch64-linux", b"\x7fELF"), ("aarch64-macos", struct.pack("<I", 0xFEEDFACF))):
        out = tmp_path / f"bin_{tgt}"
        r = subprocess.run(
            [str(pac_mini), "build", "--backend", "fast", "--target", tgt, "-o", str(out), str(a64_src)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert r.returncode == 0, f"{tgt} failed: {r.stderr}"
        assert out.read_bytes()[:4] == magic


def test_t10_scientific_float_literals_3way(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """T10: dotless scientific float literals (`1e-12`, `1e-6`, `2E5`) compile cleanly in LLVM IR."""
    src = tmp_path / "sci_floats.pa"
    src.write_text(
        """\
def main() -> int:
    a = 1e-12
    b = 1e-6
    c = 2E5
    d = 5e-3
    ok = 1 if (a > 0.0 and b > a and c == 200000.0 and d == 0.005) else 0
    print(ok, int(c), int(d * 1000.0))
    return 0
""",
        encoding="utf-8",
    )
    outs = _build_and_run_3way(pac_mini_env, src, tmp_path, "sci")
    assert outs["fast"] == "1 200000 5\n"


def test_t11_warning_collapsing_and_verbose(tmp_path: Path) -> None:
    """T11: repeated PA_W* warnings collapse after 3 unless --verbose is passed."""
    src = tmp_path / "many_warns.pa"
    src.write_text(
        "def h(a, b, c, d) -> int:\n"
        "    return a + b + c + d\n\n"
        "def main() -> int:\n"
        "    s = h(1, 2, 3, 4)\n"
        "    s += h(1, 2, 3, 4)\n"
        "    s += h(1, 2, 3, 4)\n"
        "    s += h(1, 2, 3, 4)\n"
        "    s += h(1, 2, 3, 4)\n"
        "    s += h(1, 2, 3, 4)\n"
        "    print(s)\n"
        "    return 0\n",
        encoding="utf-8",
    )
    collapsed = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "check", "--python-backend", str(src)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert collapsed.returncode == 0
    assert "+3 more PA_W051 warnings" in collapsed.stdout
    assert collapsed.stdout.count("warning PA_W051:") == 3

    verbose = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "check", "--python-backend", "--verbose", str(src)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert verbose.returncode == 0
    assert verbose.stdout.count("warning PA_W051:") == 6


def test_t12_pac_sig_doc_summaries(pac_mini_env: tuple[Path, Path]) -> None:
    """T12: `pac sig` appends one-line docstring summaries in both Python and native modes."""
    pac_mini, _ = pac_mini_env
    py_text = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "sig", "--python-backend", "libpa.nn"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout
    assert "def dot_q4_0_q8_0(" in py_text
    assert "  # Zero-alloc offset integer dot product" in py_text

    nat_text = subprocess.run(
        [str(pac_mini), "sig", "--stdlib", str(STDLIB_DIR), "libpa.nn"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout
    assert "def dot_q4_0_q8_0(" in nat_text
    assert "  # Zero-alloc offset integer dot product" in nat_text

    nat_json = subprocess.run(
        [str(pac_mini), "sig", "--stdlib", str(STDLIB_DIR), "--json", "libpa.nn"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout
    entries = json.loads(nat_json)
    by_name = {e["name"]: e for e in entries}
    assert "doc" in by_name["dot_q4_0_q8_0"]
    assert "Q4_0" in by_name["dot_q4_0_q8_0"]["doc"]


def test_t13_bytes_write_method_3way_and_safety(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """T13: `Bytes.write(view)` works 3-way, tracks PA_E050, and keeps list `.extend()` as PA_E071."""
    src = tmp_path / "bytes_write.pa"
    src.write_text(
        """\
from libpa.bytes import bytes_new, from_utf8

def append_pair(dst, a, b) -> void:
    dst.write(a)
    dst.write(b)

def main() -> int:
    buf = bytes_new(8)
    buf.write(b"PA:")
    append_pair(mut(buf), b"fast", b"+llvm")
    buf.write("!")
    print(len(buf))
    print(from_utf8(buf))
    return 0
""",
        encoding="utf-8",
    )
    outs = _build_and_run_3way(pac_mini_env, src, tmp_path, "bwrite")
    assert outs["fast"] == "13\nPA:fast+llvm!\n"

    # Omitting mut(buf) triggers PA_E050
    bad_mut = src.read_text(encoding="utf-8").replace("mut(buf)", "buf")
    assert "PA_E050" in {d.code for d in check_source(bad_mut, "bad_mut.pa")}

    # List .extend() contract remains PA_E071
    bad_ext = "def f() -> int:\n    xs = [1, 2]\n    xs.extend(xs)\n    return len(xs)\n"
    assert "PA_E071" in {d.code for d in check_source(bad_ext, "bad_ext.pa")}


def test_t14_struct_methods_3way_safety_and_arm64(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """T14: `@struct` Python static methods (`def m(self, ...)`) work across fast/llvm/py/arm64."""
    pac_mini, _ = pac_mini_env
    src = tmp_path / "struct_methods.pa"
    src.write_text(
        """\
@struct
class Accum:
    total: int
    step: int

    def inc(self) -> void:
        self.total += self.step

    def add_scaled(self, n, mult) -> int:
        self.total += n * mult
        return self.total

    def bump_twice(self) -> int:
        self.inc()
        self.inc()
        return self.get()

    def get(self) -> int:
        return self.total

def helper_bump(a) -> void:
    a.inc()

def main() -> int:
    a = Accum(total=10, step=3)
    r1 = a.bump_twice()
    helper_bump(mut(a))
    r2 = a.add_scaled(mult=4, n=5)
    print(r1, r2, a.get())
    return 0
""",
        encoding="utf-8",
    )
    outs = _build_and_run_3way(pac_mini_env, src, tmp_path, "smeth")
    assert outs["fast"] == "16 39 39\n"

    # Cross-function PA_E050 still fires when caller omits mut(a)
    bad = src.read_text(encoding="utf-8").replace("helper_bump(mut(a))", "helper_bump(a)")
    assert "PA_E050" in {d.code for d in check_source(bad, "bad_sm.pa")}
    bad_file = tmp_path / "bad_sm.pa"
    bad_file.write_text(bad, encoding="utf-8")
    chk = subprocess.run([str(pac_mini), "check", str(bad_file)], capture_output=True, text=True, timeout=30)
    assert chk.returncode != 0 and "PA_E050" in (chk.stdout + chk.stderr)

    # Cross-compile to both ARM64 ELF64 & Mach-O64 with zero toolchain
    for tgt, magic in (("aarch64-linux", b"\x7fELF"), ("aarch64-macos", struct.pack("<I", 0xFEEDFACF))):
        out = tmp_path / f"sm_{tgt}"
        r = subprocess.run(
            [str(pac_mini), "build", "--backend", "fast", "--target", tgt, "-o", str(out), str(src)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert r.returncode == 0, f"{tgt} failed: {r.stderr}"
        assert out.read_bytes()[:4] == magic


def test_bytes_subscript_assign_and_pop_3way(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Regression: `Bytes[i] = u8(...)` uses `i8` GEP stride (not `i64`) and `Bytes.pop()` returns `u8`."""
    src = tmp_path / "bytes_idx_pop.pa"
    src.write_text(
        """\
from libpa.bytes import bytes_new

def main() -> int:
    b = bytes_new(16)
    for i in range(8):
        b.append(u8(0))
    for i in range(8):
        b[i] = u8(10 + i * 3)
    b[2] += u8(5)
    last = b.pop()
    acc = 0
    for i in range(len(b)):
        acc = acc * 100 + int(b[i])
    print(int(last), len(b), acc)
    return 0
""",
        encoding="utf-8",
    )
    outs = _build_and_run_3way(pac_mini_env, src, tmp_path, "bidxpop")
    # b = [10, 13, 21, 19, 22, 25, 28], popped = 31
    assert outs["fast"] == "31 7 10132119222528\n"

