"""Stage 6 tests: Dual-Engine Fast x86-64 ELF64 `--mode dev` backend + Route C Tiny-C99 (`pac_mini cc`).

All fast-backend and Tiny-C99 builds run with a stripped environment (no clang,
no gcc, no llvmlite, no libc) to prove zero-external-toolchain compilation.
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from pa_lang.native_backend import find_or_build_pac_mini

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or platform.machine().lower() not in ("x86_64", "amd64"),
    reason="Stage 6 direct x86-64 ELF64 fast backend & Tiny-C99 require Linux x86-64",
)


@pytest.fixture(scope="module")
def pac_mini_bin() -> Path:
    bin_path = find_or_build_pac_mini()
    assert bin_path is not None and bin_path.is_file(), "failed to locate or build pac_mini"
    return bin_path


def _zero_toolchain_env() -> dict[str, str]:
    """Minimal PATH with only /bin:/usr/bin (no venv, no clang, no llvmlite)."""
    return {"PATH": "/bin:/usr/bin", "HOME": os.environ.get("HOME", "/tmp")}


def test_fast_dev_backend_zero_toolchain_and_llvm_parity(pac_mini_bin: Path, tmp_path: Path):
    src = textwrap.dedent(
        """\
        def fib(n) -> int:
            if n <= 1:
                return n
            return fib(n - 1) + fib(n - 2)

        def main() -> int:
            print("fib(10) =", fib(10))
            a = 10
            b = 25
            a, b = b, a
            print("swap:", a, b)
            xs = [1, 2, 3]
            ys = xs
            ys.append(99)
            print("vec:", len(xs), len(ys), xs[0], ys[3], ys.pop(), len(ys))
            s = 0
            for i in range(1, 10, 2):
                s += i
            print("odd:", s)
            acc = 0
            for v in xs:
                acc += v
            print("for-vec:", acc)
            k = 0
            wsum = 0
            while k < 10:
                k += 1
                if k % 2 == 0:
                    continue
                if k > 7:
                    break
                wsum += k
            print("while:", wsum)
            f = 3.5 + 1.25
            print("float:", f, -f, f > 4.0, f < 4.0)
            print("builtins:", abs(-42), min(7, 3), max(7, 3), int(3.9))
            return 0
        """
    )
    pa_file = tmp_path / "fast_parity.pa"
    pa_file.write_text(src, encoding="utf-8")
    fast_bin = tmp_path / "fast_parity_fast"
    llvm_bin = tmp_path / "fast_parity_llvm"

    # 1. Compile with fast x86-64 ELF64 backend — zero clang/gcc/llvmlite
    t0 = time.perf_counter()
    res_fast = subprocess.run(
        [str(pac_mini_bin), "build", "--mode", "dev", "--backend", "fast", str(pa_file), "-o", str(fast_bin)],
        env=_zero_toolchain_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    dt_ms = (time.perf_counter() - t0) * 1000.0
    assert res_fast.returncode == 0, f"fast build failed:\n{res_fast.stderr}"
    raw_elf = fast_bin.read_bytes()
    assert raw_elf[:4] == b"\x7fELF", "output is not a valid ELF64 executable"
    assert len(raw_elf) < 16384, f"expected compact static ELF64 (<16KB), got {len(raw_elf)}B"
    assert dt_ms < 2000.0, f"expected millisecond fast build, took {dt_ms:.1f}ms"

    out_fast = subprocess.run([str(fast_bin)], capture_output=True, text=True, check=True)
    assert out_fast.returncode == 0

    # 2. Compile the exact same program with --mode prod --backend llvm and compare stdout
    res_llvm = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "build", "--mode", "prod", "--backend", "llvm", str(pa_file), "-o", str(llvm_bin)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_llvm.returncode == 0, f"llvm build failed:\n{res_llvm.stderr}"
    out_llvm = subprocess.run([str(llvm_bin)], capture_output=True, text=True, check=True)
    assert out_fast.stdout == out_llvm.stdout


def test_fast_dev_backend_runtime_faults(pac_mini_bin: Path, tmp_path: Path):
    cases = [
        (
            "div0",
            "def main() -> int:\n    x = 10\n    y = 0\n    print(x // y)\n    return 0\n",
            "ZeroDivisionError",
        ),
        (
            "oob",
            "def main() -> int:\n    xs = [1, 2]\n    i = 5\n    print(xs[i])\n    return 0\n",
            "IndexError",
        ),
    ]
    for name, src, expected in cases:
        pa_file = tmp_path / f"{name}.pa"
        out_bin = tmp_path / name
        pa_file.write_text(src, encoding="utf-8")
        b = subprocess.run(
            [str(pac_mini_bin), "build", "--mode", "dev", "--backend", "fast", str(pa_file), "-o", str(out_bin)],
            env=_zero_toolchain_env(),
            capture_output=True,
            text=True,
            check=False,
        )
        assert b.returncode == 0, b.stderr
        r = subprocess.run([str(out_bin)], capture_output=True, text=True, check=False)
        assert r.returncode == 70, f"{name} expected exit 70, got {r.returncode}"
        assert expected in r.stderr


def test_dual_engine_auto_fallback_and_fast_strict_rejection(pac_mini_bin: Path, tmp_path: Path):
    src = textwrap.dedent(
        """\
        @struct
        class Pair:
            x: int
            y: int

        def main() -> int:
            p = Pair(x=12, y=30)
            print(p.x + p.y)
            return 0
        """
    )
    pa_file = tmp_path / "struct_prog.pa"
    pa_file.write_text(src, encoding="utf-8")

    # --backend fast must reject unsupported @struct with exit code 2
    r_fast = subprocess.run(
        [str(pac_mini_bin), "build", "--mode", "dev", "--backend", "fast", str(pa_file), "-o", str(tmp_path / "s_fast")],
        env=_zero_toolchain_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_fast.returncode == 2
    assert "--backend fast does not support" in r_fast.stderr

    # --mode dev --backend auto transparently falls back to LLVM and runs cleanly
    r_auto = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "run", "--mode", "dev", "--backend", "auto", str(pa_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_auto.returncode == 0, r_auto.stderr
    assert r_auto.stdout.strip() == "42"


def test_tinyc99_mini_clang_zero_toolchain(pac_mini_bin: Path, tmp_path: Path):
    c_src = textwrap.dedent(
        r"""
        #include <stdint.h>
        #define BASE 100
        #define STEP 7

        typedef struct Point {
            int64_t x;
            int64_t y;
        } Point;

        int64_t g_counter;

        int64_t fact(int64_t n) {
            if (n <= 1) return 1;
            return n * fact(n - 1);
        }

        int main(void) {
            g_counter = BASE;
            Point *p = (Point *)malloc(sizeof(Point));
            p->x = 12;
            p->y = 30;
            int64_t arr[5];
            int64_t sum = 0;
            for (int64_t i = 0; i < 5; i++) {
                arr[i] = (i + 1) * STEP;
                sum += arr[i];
            }
            puts("hello from tiny-c99!");
            pa_print_i64(p->x + p->y + g_counter);
            putchar('\n');
            pa_print_i64(sum);
            putchar('\n');
            pa_print_i64(fact(6));
            putchar('\n');
            free(p);
            return 0;
        }
        """
    )
    c_file = tmp_path / "mini_clang_demo.c"
    c_bin = tmp_path / "mini_clang_demo"
    c_file.write_text(c_src, encoding="utf-8")

    b = subprocess.run(
        [str(pac_mini_bin), "cc", str(c_file), "-o", str(c_bin)],
        env=_zero_toolchain_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert b.returncode == 0, f"pac_mini cc failed:\n{b.stderr}"
    raw_elf = c_bin.read_bytes()
    assert raw_elf[:4] == b"\x7fELF"
    assert len(raw_elf) < 16384

    r = subprocess.run([str(c_bin)], capture_output=True, text=True, check=True)
    assert r.stdout == "hello from tiny-c99!\n142\n105\n720\n"
