"""Stage 6 tests: Dual-Engine Fast x86-64 ELF64 `--mode dev` backend + Route C Tiny-C99 (`pac_mini cc`).

All fast-backend and Tiny-C99 builds run with a stripped environment (no clang,
no gcc, no llvmlite, no libc) to prove zero-external-toolchain compilation.
"""

from __future__ import annotations

import hashlib
import os
import platform
import struct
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
        def main() -> int:
            x = 2 ** 5 + 10
            print(x)
            return 0
        """
    )
    pa_file = tmp_path / "pow_prog.pa"
    pa_file.write_text(src, encoding="utf-8")

    # --backend fast must reject unsupported power operator (`**`) with exit code 2
    r_fast = subprocess.run(
        [
            str(pac_mini_bin),
            "build",
            "--mode",
            "dev",
            "--backend",
            "fast",
            str(pa_file),
            "-o",
            str(tmp_path / "m_fast"),
        ],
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


def test_pa_tables_luts_and_arena_symtab(pac_mini_bin: Path, tmp_path: Path):
    """Verify static .rodata LUTs and O(1) generation-stamped Arena SymTab."""
    src = textwrap.dedent(
        """\
        from pa_tables import (
            lut_c_punct,
            lut_hex_val,
            lut_is_aug_op,
            lut_is_ident_start,
            lut_pa_punct,
            lut_x64_arg_reg,
            lut_x64_f64_cc,
            lut_x64_int_cc,
            sym_clear,
            sym_get,
            sym_get_or,
            sym_has,
            sym_new,
            sym_set,
        )
        from libpa.string import sb_new, sb_push, sb_push_int, sb_to_str

        def main() -> int:
            # Verify static LUTs
            print(lut_hex_val(48), lut_hex_val(65), lut_hex_val(102))
            print(lut_pa_punct(40), lut_pa_punct(43), lut_c_punct(33), lut_c_punct(123))
            print(lut_x64_arg_reg(0), lut_x64_arg_reg(4), lut_x64_int_cc(45), lut_x64_f64_cc(45))
            print(lut_is_ident_start(95), lut_is_aug_op(43), lut_is_aug_op(65))

            # Verify SymTab insert, overwrite, grow (16 -> 256+), O(1) generation clear
            st = sym_new(16)
            for i in range(120):
                sb = sb_new(16)
                sb_push(mut(sb), "sym_")
                sb_push_int(mut(sb), i)
                k = sb_to_str(sb)
                sym_set(mut(st), k, i * 3 + 1)
            sym_set(mut(st), "sym_42", 9999)
            print(st.count, sym_has(st, "sym_0"), sym_get(st, "sym_42"), sym_get(st, "sym_119"), sym_get_or(st, "nope", -7))

            # O(1) generation-stamped clear + reuse
            sym_clear(mut(st))
            print(st.count, sym_has(st, "sym_42"), st.gen)
            sym_set(mut(st), "sym_42", 77)
            print(st.count, sym_get(st, "sym_42"))
            return 0
        """
    )
    pa_file = tmp_path / "tables_test.pa"
    pa_file.write_text(src, encoding="utf-8")
    res = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "run", "-I", str(ROOT / "bootstrap"), str(pa_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"tables test failed:\n{res.stderr}"
    lines = res.stdout.strip().splitlines()
    assert lines == [
        "0 10 15",
        "10 30 28 12",
        "7 8 12 2",
        "True True False",
        "120 True 9999 358 -7",
        "0 False 2",
        "1 77",
    ]


def test_fast_dev_stage6e_lsra_constfold_dce_and_bce(pac_mini_bin: Path, tmp_path: Path):
    """Verify Stage 6e LSRA, Constant Folding/DCE, and sound Loop/Constant BCE."""
    src = textwrap.dedent(
        """\
        STEP = 3 + 4
        DEAD_FLAG = (10 - 10) * 99
        ALIVE_FLAG = 1 if (2 + 2 == 4) else 0
        FIXED_N = 8

        def mix(a, b, c, d, e, f) -> int:
            # 6 params + 4 locals (> 5 callee-saved regs) exercises LSRA + spill coexistence
            t1 = a + b
            t2 = c + d
            t3 = e + f
            acc = 0
            for i in range(4):
                acc += t1 + t2 + t3 + i * 2
            return acc

        def main() -> int:
            # 1. Dynamic-length Vec with Loop BCE: `for i in range(len(xs)): xs[i]`
            n = 16
            xs = [0] * n
            for i in range(len(xs)):
                xs[i] = (i * STEP + 1) % 31
            acc = 0
            for r in range(5):
                for i in range(len(xs)):
                    acc += xs[i]
                    if DEAD_FLAG:
                        acc += 1 // 0
            print("dyn_bce:", acc)

            # 2. Constant-length Vec with Loop BCE & constant-index BCE
            ys = [10, 20, 30, 40, 50, 60, 70, 80]
            ysum = ys[0] + ys[7]
            for j in range(FIXED_N):
                ysum += ys[j]
            print("const_bce:", ysum)

            # 3. DCE on while False and unreachable code after return
            while DEAD_FLAG:
                acc += 1 // 0
            v = mix(a=1, b=2, c=3, d=4, e=5, f=6)
            if ALIVE_FLAG:
                print("mix:", v)
            return 0
            print("unreachable", 1 // 0)
        """
    )
    pa_file = tmp_path / "opt_stage6e.pa"
    pa_file.write_text(src, encoding="utf-8")
    fast_bin = tmp_path / "opt_stage6e_fast"
    llvm_bin = tmp_path / "opt_stage6e_llvm"

    b_fast = subprocess.run(
        [str(pac_mini_bin), "build", "--mode", "dev", "--backend", "fast", str(pa_file), "-o", str(fast_bin)],
        env=_zero_toolchain_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert b_fast.returncode == 0, b_fast.stderr
    r_fast = subprocess.run([str(fast_bin)], capture_output=True, text=True, check=True)

    b_llvm = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "build", "--mode", "prod", "--backend", "llvm", str(pa_file), "-o", str(llvm_bin)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert b_llvm.returncode == 0, b_llvm.stderr
    r_llvm = subprocess.run([str(llvm_bin)], capture_output=True, text=True, check=True)
    assert r_fast.stdout == r_llvm.stdout
    assert "unreachable" not in r_fast.stdout

    # 4. Verify DCE actually shrinks generated ELF binary size
    dead_pa = tmp_path / "dce_dead.pa"
    live_pa = tmp_path / "dce_live.pa"
    dead_bin = tmp_path / "dce_dead"
    live_bin = tmp_path / "dce_live"
    body_pad = "        x = x + 1\n" * 12
    dead_pa.write_text(f"def main() -> int:\n    x = 0\n    if 0:\n{body_pad}    print(x)\n    return 0\n", encoding="utf-8")
    live_pa.write_text(f"def main() -> int:\n    x = 0\n    if 1:\n{body_pad}    print(x)\n    return 0\n", encoding="utf-8")
    subprocess.run([str(pac_mini_bin), "build", "--mode", "dev", "--backend", "fast", str(dead_pa), "-o", str(dead_bin)], env=_zero_toolchain_env(), check=True)
    subprocess.run([str(pac_mini_bin), "build", "--mode", "dev", "--backend", "fast", str(live_pa), "-o", str(live_bin)], env=_zero_toolchain_env(), check=True)
    assert dead_bin.stat().st_size < live_bin.stat().st_size

    # 5. BCE soundness negative tests: mutating Vec or loop var MUST retain runtime OOB trap (exit 70)
    unsafe_cases = [
        (
            "pop_in_loop",
            "def main() -> int:\n    xs = [1, 2, 3]\n    for i in range(len(xs)):\n        xs.pop()\n        print(xs[i])\n    return 0\n",
        ),
        (
            "mut_idx_in_loop",
            "def main() -> int:\n    xs = [1, 2, 3]\n    for i in range(len(xs)):\n        i = 99\n        print(xs[i])\n    return 0\n",
        ),
    ]
    for name, usrc in unsafe_cases:
        up = tmp_path / f"{name}.pa"
        ub = tmp_path / name
        up.write_text(usrc, encoding="utf-8")
        subprocess.run(
            [str(pac_mini_bin), "build", "--mode", "dev", "--backend", "fast", str(up), "-o", str(ub)],
            env=_zero_toolchain_env(),
            check=True,
        )
        ur = subprocess.run([str(ub)], capture_output=True, text=True, check=False)
        assert ur.returncode == 70, f"{name} expected IndexError exit 70, got {ur.returncode}"
        assert "IndexError" in ur.stderr


def test_fast_dev_stage6f_structs_strings_and_pure_pa_libpa(pac_mini_bin: Path, tmp_path: Path):
    """Verify Stage 6f @struct, full str/bytes ops, and pure-Pa libpa.* in zero-toolchain fast mode."""
    src = textwrap.dedent(
        """\
        from libpa.vec import sort_i64, binary_search_i64, reverse_i64, sum_i64
        from libpa.stats import mean, stddev, median, covariance
        from libpa.math import PI, clamp, lerp
        from libpa.string import (
            sb_new,
            sb_push,
            sb_push_int,
            sb_to_str,
            str_find,
            str_rfind,
            str_starts_with,
            str_ends_with,
            str_trim,
            str_parse_i64,
            str_from_i64,
            str_split_ranges,
            str_slice_range,
        )
        from libpa.bytes import (
            is_valid_utf8,
            bytes_to_hex,
            bytes_from_hex,
            base64_encode,
            base64_decode,
            url_encode,
            url_decode,
        )
        from libpa.hash import sha256_hex, hmac_sha256_hex, blake3_hex
        from libpa.csv import (
            csv_parse,
            csv_rows,
            csv_cols,
            csv_field,
            csv_field_unescape,
            cw_new,
            cw_field,
            cw_end_row,
            cw_to_str,
        )

        @struct
        class Point:
            x: int
            y: int

        @struct
        class Box:
            label: String
            origin: Point
            tags: Vec[int]

        def shift_pt(p, dx, dy) -> void:
            p.x += dx
            p.y += dy

        def make_box(name, x, y) -> Box:
            return Box(tags=[x, y], origin=Point(y=y, x=x), label="box:" + name)

        def greet(who) -> String:
            return "hello, " + who + "!"

        def main() -> int:
            # 1. @struct: keyword args, mut(), scalar value-semantics copy, Owned @struct, Vec[Struct]
            p1 = Point(y=20, x=10)
            p2 = p1
            shift_pt(mut(p2), 5, 7)
            b1 = make_box(y=20, x=10, name="alpha")
            shift_pt(mut(b1.origin), 5, 7)
            b1.tags.append(99)
            print("struct:", p1.x, p1.y, p2.x, p2.y, b1.label, b1.origin.x, b1.origin.y, len(b1.tags))
            pts = [Point(x=1, y=2), Point(x=3, y=4)]
            print("vec_struct:", pts[0].x + pts[1].y)

            # 2. Strings: concat, +=, slices (pos/neg/omitted), compare, index, for-byte
            s = greet("pa")
            s += " ok"
            print("str:", s, len(s), s[0:5], s[-2:], s[7:9], s == "hello, pa! ok", s != "other", int(s[0]))
            bsum = 0
            for ch in "ABC":
                bsum += int(ch)
            print("for_str:", bsum)

            # 3. libpa.vec + libpa.stats + libpa.math
            nums = [42, 7, 19, 3, 25]
            sort_i64(mut(nums))
            idx19 = binary_search_i64(nums, 19)
            reverse_i64(mut(nums))
            print("vec:", nums[0], nums[4], idx19, sum_i64(nums))
            fs = [2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0]
            print("stats:", mean(fs), stddev(fs), median(fs), covariance([1.0, 2.0, 3.0, 4.0], [2.0, 4.0, 6.0, 8.0]))
            print("math:", clamp(15.0, 0.0, 10.0), lerp(10.0, 20.0, 0.25), int(PI * 100.0))

            # 4. libpa.string
            sb = sb_new(16)
            sb_push(mut(sb), "n=")
            sb_push_int(mut(sb), -42)
            sb_out = sb_to_str(sb)
            s_987 = str_from_i64(987)
            print("sb:", sb_out, str_find("abracadabra", "cad"), str_rfind("abracadabra", "bra"))
            print("str_ops:", str_starts_with("pa-lang", "pa-"), str_ends_with("pa-lang", "lang"), str_trim("  hi\\t\\n"), str_parse_i64(" -123"), s_987)
            parts = str_split_ranges("a,bb,ccc", ",")
            print("split:", len(parts), str_slice_range("a,bb,ccc", parts[1]), str_slice_range("a,bb,ccc", parts[2]))

            # 5. libpa.bytes + libpa.hash (SHA-256, HMAC-SHA256, BLAKE3!)
            hx = bytes_to_hex("Pa!")
            b64 = base64_encode("hello world")
            ue = url_encode("a b+c/d")
            hx_raw = bytes_from_hex(hx)
            hx_rt = bytes_to_hex(hx_raw)
            b64_dec = base64_decode(b64)
            ue_dec = url_decode(ue)
            h_sha = sha256_hex("abc")
            h_hmac = hmac_sha256_hex("key", "The quick brown fox jumps over the lazy dog")
            h_b3 = blake3_hex("abc")
            print("codecs:", is_valid_utf8("ok"), hx, hx_rt, b64, b64_dec, ue, ue_dec)
            print("sha256:", h_sha)
            print("hmac:", h_hmac)
            print("blake3:", h_b3)

            # 6. libpa.csv (7-param parser + Owned @struct CsvDoc + CsvWriter)
            doc = csv_parse("name,val\\n\\"a,b\\",42\\n")
            csv_f0 = csv_field_unescape(doc, 1, 0)
            print("csv:", csv_rows(doc), csv_cols(doc, 1), csv_f0, csv_field(doc, 1, 1))
            cw = cw_new()
            cw_field(mut(cw), "x,y")
            cw_field(mut(cw), "7")
            cw_end_row(mut(cw))
            cw_out = cw_to_str(cw)
            print("csv_w:", cw_out)
            return 0
        """
    )
    pa_file = tmp_path / "stage6f_all.pa"
    pa_file.write_text(src, encoding="utf-8")
    fast_bin = tmp_path / "stage6f_all_fast"
    llvm_bin = tmp_path / "stage6f_all_llvm"

    t0 = time.perf_counter()
    b_fast = subprocess.run(
        [
            str(pac_mini_bin),
            "build",
            "--mode",
            "dev",
            "--backend",
            "fast",
            "--stdlib-dir",
            str(ROOT / "pa_lang" / "stdlib"),
            str(pa_file),
            "-o",
            str(fast_bin),
        ],
        env=_zero_toolchain_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    dt_ms = (time.perf_counter() - t0) * 1000.0
    assert b_fast.returncode == 0, f"stage6f fast build failed:\n{b_fast.stderr}"
    assert dt_ms < 2000.0, f"expected millisecond fast build, took {dt_ms:.1f}ms"
    r_fast = subprocess.run([str(fast_bin)], capture_output=True, text=True, check=True)

    b_llvm = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "build", "--mode", "prod", "--backend", "llvm", str(pa_file), "-o", str(llvm_bin)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert b_llvm.returncode == 0, b_llvm.stderr
    r_llvm = subprocess.run([str(llvm_bin)], capture_output=True, text=True, check=True)
    assert r_fast.stdout == r_llvm.stdout
    assert "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad" in r_fast.stdout
    assert "6437b3ac38465133ffb63b75273a8db548c558465d79db03fd359c6cd5bd9d85" in r_fast.stdout

    # String OOB indexing must still trap with exit code 70
    oob_pa = tmp_path / "str_oob.pa"
    oob_bin = tmp_path / "str_oob"
    oob_pa.write_text('def main() -> int:\n    s = "hi"\n    print(int(s[9]))\n    return 0\n', encoding="utf-8")
    subprocess.run([str(pac_mini_bin), "build", "--mode", "dev", "--backend", "fast", str(oob_pa), "-o", str(oob_bin)], env=_zero_toolchain_env(), check=True)
    r_oob = subprocess.run([str(oob_bin)], capture_output=True, text=True, check=False)
    assert r_oob.returncode == 70
    assert "IndexError" in r_oob.stderr


def test_fast_dev_stage6g_cli_fs_env_path_and_json_writer(pac_mini_bin: Path, tmp_path: Path):
    """Verify Stage 6g zero-libc Linux syscalls: libpa.cli, libpa.env, libpa.io, libpa.path, and JsonWriter."""
    src = textwrap.dedent(
        """\
        from libpa.cli import cli_argc, cli_arg, cli_has_flag, cli_get_opt
        from libpa.env import env_has, env_get
        from libpa.io import (
            fs_mkdir,
            fs_is_dir,
            fs_is_file,
            fs_exists,
            fs_file_size,
            fs_write_text,
            fs_append_text,
            fs_read_text,
            fs_rename,
            fs_remove,
            io_last_error,
            write_stderr,
            stdin_read_line,
            stdin_read_all,
        )
        from libpa.path import path_join, path_basename, path_ext, path_stem, glob_match
        from libpa.json import (
            jw_new,
            jw_begin_obj,
            jw_end_obj,
            jw_begin_arr,
            jw_end_arr,
            jw_key,
            jw_str,
            jw_int,
            jw_str_field,
            jw_int_field,
            jw_float_field,
            jw_bool_field,
            jw_null_field,
            jw_to_str,
            json_escape,
        )

        def main() -> int:
            # 1. libpa.cli: argc, arg, flags, options
            wd = cli_get_opt("--dir", "")
            tag = cli_get_opt("--tag", "none")
            verbose = cli_has_flag("-v")
            print("cli:", cli_argc(), verbose, tag, cli_arg(1))

            # 2. libpa.env
            env_v = env_get("STAGE6G_KEY")
            print("env:", env_has("STAGE6G_KEY"), env_v, env_has("STAGE6G_MISSING"))

            # 3. libpa.path + libpa.io direct Linux syscalls
            sub = path_join(wd, "sub")
            r_mk = fs_mkdir(sub)
            f1 = path_join(sub, "note.txt")
            f2 = path_join(sub, "moved.txt")
            r_w = fs_write_text(f1, "line1\\n")
            r_a = fs_append_text(f1, "line2")
            txt = fs_read_text(f1)
            sz = fs_file_size(f1)
            ex1 = fs_exists(f1)
            isf = fs_is_file(f1)
            isd = fs_is_dir(sub)
            r_mv = fs_rename(f1, f2)
            ex_old = fs_exists(f1)
            txt2 = fs_read_text(f2)
            r_rm = fs_remove(f2)
            r_rmdir = fs_remove(sub)
            missing = fs_read_text(f2)
            err_missing = io_last_error() < 0
            print("fs:", r_mk, r_w, r_a, sz, ex1, isf, isd, r_mv, ex_old, r_rm, r_rmdir, len(missing), err_missing)
            print("path:", path_basename(f1), path_stem(f1), path_ext(f1), glob_match("*.txt", "note.txt"), txt == txt2)

            # 4. stdin + stderr
            l1 = stdin_read_line()
            rest = stdin_read_all()
            print("stdin:", l1, "|", rest)
            write_stderr("stderr-ok\\n")

            # 5. libpa.json pure-Pa JsonWriter (including NaN -> null) + json_escape
            jw = jw_new(128)
            jw_begin_obj(mut(jw))
            jw_str_field(mut(jw), "tool", tag)
            jw_int_field(mut(jw), "size", sz)
            jw_float_field(mut(jw), "ratio", 2.5)
            nan_v = 0.0 / 0.0
            jw_float_field(mut(jw), "bad", nan_v)
            jw_bool_field(mut(jw), "ok", verbose)
            jw_null_field(mut(jw), "extra")
            jw_key(mut(jw), "items")
            jw_begin_arr(mut(jw))
            jw_int(mut(jw), 1)
            jw_str(mut(jw), "a\\"b")
            jw_end_arr(mut(jw))
            jw_end_obj(mut(jw))
            jw_s = jw_to_str(jw)
            je_s = json_escape("hi\\n\\"pa\\"")
            print("json:", jw_s, je_s)
            return 0
        """
    )
    pa_file = tmp_path / "stage6g_cli.pa"
    pa_file.write_text(src, encoding="utf-8")
    fast_bin = tmp_path / "stage6g_cli_fast"
    llvm_bin = tmp_path / "stage6g_cli_llvm"

    b_fast = subprocess.run(
        [
            str(pac_mini_bin),
            "build",
            "--mode",
            "dev",
            "--backend",
            "fast",
            "--stdlib-dir",
            str(ROOT / "pa_lang" / "stdlib"),
            str(pa_file),
            "-o",
            str(fast_bin),
        ],
        env=_zero_toolchain_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert b_fast.returncode == 0, f"stage6g fast build failed:\n{b_fast.stderr}"

    b_llvm = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "build", "--mode", "prod", "--backend", "llvm", str(pa_file), "-o", str(llvm_bin)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert b_llvm.returncode == 0, b_llvm.stderr

    fast_dir = tmp_path / "run_fast"
    llvm_dir = tmp_path / "run_llvm"
    fast_dir.mkdir()
    llvm_dir.mkdir()
    run_env = {"PATH": "/bin:/usr/bin", "STAGE6G_KEY": "hello-env"}
    stdin_payload = "first line\nsecond\nthird"

    r_fast = subprocess.run(
        [str(fast_bin), "-v", "--dir", str(fast_dir), "--tag=stage6g"],
        input=stdin_payload,
        env=run_env,
        capture_output=True,
        text=True,
        check=True,
    )
    r_llvm = subprocess.run(
        [str(llvm_bin), "-v", "--dir", str(llvm_dir), "--tag=stage6g"],
        input=stdin_payload,
        env=run_env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert r_fast.stdout == r_llvm.stdout
    assert r_fast.stderr == r_llvm.stderr == "stderr-ok\n"
    assert '"bad":null' in r_fast.stdout
    assert '"items":[1,"a\\"b"]' in r_fast.stdout


def test_fast_dev_stage6h_json_parse_time_and_rand(pac_mini_bin: Path, tmp_path: Path):
    """Verify Stage 6h zero-libc RFC 8259 json_parse, libpa.time, and libpa.rand in fast mode."""
    src = textwrap.dedent(
        """\
        from libpa.json import (
            JSON_NULL,
            JSON_BOOL,
            JSON_NUMBER,
            JSON_STRING,
            JSON_ARRAY,
            JSON_OBJECT,
            json_parse,
            json_ok,
            json_root,
            json_type,
            json_len,
            json_at,
            json_key_at,
            json_val_at,
            json_str,
            json_get,
            json_i64,
            json_f64,
            json_bool,
            json_unescape,
        )
        from libpa.time import now_ns, unix_ns, sleep_ms, elapsed_ms, unix_to_iso8601, unix_to_iso8601_ms
        from libpa.rand import rng_new, rng_u64, rng_f64, rng_range, csprng_u64, csprng_bytes, rand_seed, rand_u64
        from libpa.string import str_parse_f64

        def main() -> int:
            # 1. Zero-copy RFC 8259 JSON tape parser (nested objects/arrays/escapes/numbers/bools/null)
            raw = "{\\"name\\":\\"pa\\\\n\\\\u0041\\",\\"count\\":-42,\\"pi\\":3.25,\\"sci\\":1.5e2,\\"ok\\":true,\\"off\\":false,\\"nil\\":null,\\"arr\\":[10,20,30]}"
            doc = json_parse(raw)
            r = json_root(doc)
            print("jok:", json_ok(doc), json_type(doc, r) == JSON_OBJECT, json_len(doc, r))
            t_nm = json_get(doc, r, "name")
            t_cnt = json_get(doc, r, "count")
            t_pi = json_get(doc, r, "pi")
            t_sci = json_get(doc, r, "sci")
            t_ok = json_get(doc, r, "ok")
            t_off = json_get(doc, r, "off")
            t_nil = json_get(doc, r, "nil")
            t_arr = json_get(doc, r, "arr")
            t_nm_u = json_unescape(doc, t_nm)
            print("jvals:", t_nm_u, json_i64(doc, t_cnt), json_f64(doc, t_pi), json_f64(doc, t_sci), json_bool(doc, t_ok), json_bool(doc, t_off), json_type(doc, t_nil) == JSON_NULL)
            print("jarr:", json_len(doc, t_arr), json_i64(doc, json_at(doc, t_arr, 0)), json_i64(doc, json_at(doc, t_arr, 2)), json_key_at(doc, r, 0), json_str(doc, json_val_at(doc, r, 1)))
            bad = json_parse("{\\"unclosed\\": [1, 2")
            print("jbad:", json_ok(bad))

            # 2. str_parse_f64 (including negative & scientific notation)
            print("f64:", str_parse_f64("-12.5"), str_parse_f64("2.5e-1"))

            # 3. libpa.time (direct SYS_clock_gettime + SYS_nanosleep + pure-Pa ISO-8601)
            t0 = now_ns()
            sleep_ms(5)
            t1 = now_ns()
            un = unix_ns()
            print("time_ok:", t1 > t0, elapsed_ms(t0, t1) >= 1.0, un > 1700000000000000000)
            iso0 = unix_to_iso8601(0)
            iso1 = unix_to_iso8601_ms(1700000000123000000)
            print("iso:", iso0, iso1)

            # 4. libpa.rand (pure-Pa Xoshiro256** + SYS_getrandom CSPRNG)
            rng = rng_new(12345)
            u1 = rng_u64(mut(rng))
            u2 = rng_u64(mut(rng))
            rf = rng_f64(mut(rng))
            rr = rng_range(mut(rng), 10, 20)
            print("rng:", u1, u2, rf >= 0.0 and rf < 1.0, rr >= 10 and rr < 20)
            c1 = csprng_u64()
            c2 = csprng_u64()
            buf = [u8(0)] * 16
            rc_cs = csprng_bytes(mut(buf))
            nz = 0
            for b in buf:
                if int(b) != 0:
                    nz += 1
            rand_seed(42)
            du1 = rand_u64()
            rand_seed(42)
            du2 = rand_u64()
            print("csprng:", c1 != c2, rc_cs == 16, nz > 0, du1 == du2)
            return 0
        """
    )
    pa_file = tmp_path / "stage6h_all.pa"
    pa_file.write_text(src, encoding="utf-8")
    fast_bin = tmp_path / "stage6h_fast"
    llvm_bin = tmp_path / "stage6h_llvm"

    b_fast = subprocess.run(
        [
            str(pac_mini_bin),
            "build",
            "--mode",
            "dev",
            "--backend",
            "fast",
            "--stdlib-dir",
            str(ROOT / "pa_lang" / "stdlib"),
            str(pa_file),
            "-o",
            str(fast_bin),
        ],
        env=_zero_toolchain_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert b_fast.returncode == 0, f"stage6h fast build failed:\n{b_fast.stderr}"

    b_llvm = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "build", "--mode", "prod", "--backend", "llvm", str(pa_file), "-o", str(llvm_bin)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert b_llvm.returncode == 0, b_llvm.stderr

    r_fast = subprocess.run([str(fast_bin)], capture_output=True, text=True, check=True)
    r_llvm = subprocess.run([str(llvm_bin)], capture_output=True, text=True, check=True)
    assert r_fast.stdout == r_llvm.stdout
    assert "jok: True True 8" in r_fast.stdout
    assert "jbad: False" in r_fast.stdout
    assert "iso: 1970-01-01T00:00:00Z 2023-11-14T22:13:20.123Z" in r_fast.stdout
    assert "csprng: True True True True" in r_fast.stdout


def test_fast_dev_stage6i_arm64_elf64_and_macho64_cross_compile(pac_mini_bin: Path, tmp_path: Path):
    """Verify Stage 6i zero-toolchain ARM64 backend: Linux aarch64 ELF64 & macOS Apple Silicon arm64 Mach-O64."""
    src = textwrap.dedent(
        """\
        @struct
        class Point:
            x: int
            y: int

        def fib(n) -> int:
            if n <= 1:
                return n
            return fib(n - 1) + fib(n - 2)

        def sum_bce(xs) -> int:
            acc = 0
            for i in range(len(xs)):
                acc += xs[i]
            return acc

        def main() -> int:
            p = Point(x=3, y=4)
            v = [10, 20, 30, 40]
            v.append(50)
            last = v.pop()
            msg = "arm64:" + "ok"
            hyp = sqrt(float(p.x * p.x + p.y * p.y))
            print(msg, fib(10), sum_bce(v), last, abs(-7), hyp)
            return 0
        """
    )
    pa_file = tmp_path / "stage6i_arm64.pa"
    pa_file.write_text(src, encoding="utf-8")

    # 1. Cross-compile to Linux aarch64 static ELF64 with ZERO external toolchain
    elf_bin = tmp_path / "stage6i_aarch64_linux"
    t0 = time.perf_counter()
    b_elf = subprocess.run(
        [
            str(pac_mini_bin),
            "build",
            "--mode",
            "dev",
            "--backend",
            "fast",
            "--target",
            "aarch64-linux",
            str(pa_file),
            "-o",
            str(elf_bin),
        ],
        env=_zero_toolchain_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    elf_ms = (time.perf_counter() - t0) * 1000.0
    assert b_elf.returncode == 0, f"aarch64-linux fast build failed:\n{b_elf.stderr}"
    assert elf_ms < 2000.0, f"expected millisecond aarch64-linux build, took {elf_ms:.1f}ms"

    elf_data = elf_bin.read_bytes()
    assert len(elf_data) < 16384, f"expected compact aarch64 ELF64, got {len(elf_data)} bytes"
    assert elf_data[:4] == b"\x7fELF"
    assert elf_data[4] == 2 and elf_data[5] == 1  # ELFCLASS64, ELFDATA2LSB
    e_type, e_machine, _, e_entry, e_phoff = struct.unpack_from("<HHIQQ", elf_data, 16)
    assert e_type == 2, f"expected ET_EXEC(2), got {e_type}"
    assert e_machine == 183, f"expected EM_AARCH64(183), got {e_machine}"
    assert e_phoff == 64
    assert e_entry == 0x400100
    # Inspect AArch64 instructions in ELF64 .text (starts at offset 0x100)
    insns_elf = [struct.unpack_from("<I", elf_data, off)[0] for off in range(0x100, len(elf_data) - 3, 4)]
    assert 0xD4000001 in insns_elf, "missing Linux AArch64 SVC #0"
    assert 0xD65F03C0 in insns_elf, "missing AArch64 RET"
    assert 0xA9BF7BFD in insns_elf, "missing AArch64 STP X29, X30, [SP, #-16]!"
    assert 0x1E61C000 in insns_elf, "missing AArch64 FSQRT D0, D0"
    assert any((w & 0x9F000000) == 0x90000000 for w in insns_elf), "missing PIE-safe ADRP"
    assert any((w & 0xFC000000) == 0x94000000 for w in insns_elf), "missing BL call"
    assert any((w & 0xFFE0FC00) == 0xF8607800 for w in insns_elf), "missing BCE LDR Xt, [Xn, Xm, LSL #3]"

    # 2. Cross-compile to macOS Apple Silicon arm64 Mach-O64 with ZERO external toolchain
    macho_bin = tmp_path / "stage6i_aarch64_macos"
    t1 = time.perf_counter()
    b_macho = subprocess.run(
        [
            str(pac_mini_bin),
            "build",
            "--mode",
            "dev",
            "--backend",
            "fast",
            "--target",
            "aarch64-macos",
            str(pa_file),
            "-o",
            str(macho_bin),
        ],
        env=_zero_toolchain_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    macho_ms = (time.perf_counter() - t1) * 1000.0
    assert b_macho.returncode == 0, f"aarch64-macos fast build failed:\n{b_macho.stderr}"
    assert macho_ms < 2000.0, f"expected millisecond aarch64-macos build, took {macho_ms:.1f}ms"

    mdata = macho_bin.read_bytes()
    assert len(mdata) % 0x4000 == 0 and len(mdata) <= 32768, f"expected 16KB-aligned Mach-O64, got {len(mdata)}B"
    magic, cputype, cpusub, filetype, ncmds, sizeofcmds, flags, _ = struct.unpack_from("<IIIIIIII", mdata, 0)
    assert magic == 0xFEEDFACF, f"expected MH_MAGIC_64, got {hex(magic)}"
    assert cputype == 0x0100000C, f"expected CPU_TYPE_ARM64, got {hex(cputype)}"
    assert cpusub == 0
    assert filetype == 2, f"expected MH_EXECUTE(2), got {filetype}"
    assert ncmds == 10 and sizeofcmds == 688
    assert (flags & 0x00200000) != 0, "expected MH_PIE flag"

    # Walk all 10 Mach-O64 load commands
    off = 32
    seen_cmds: list[int] = []
    seen_segs: list[str] = []
    for _ in range(ncmds):
        cmd_id, cmdsize = struct.unpack_from("<II", mdata, off)
        seen_cmds.append(cmd_id)
        if cmd_id == 0x19:  # LC_SEGMENT_64
            segname = mdata[off + 8 : off + 24].split(b"\x00", 1)[0].decode("ascii")
            seen_segs.append(segname)
        off += cmdsize
    assert off == 32 + sizeofcmds
    assert seen_segs == ["__PAGEZERO", "__TEXT", "__DATA", "__LINKEDIT"]
    assert seen_cmds == [0x19, 0x19, 0x19, 0x19, 0x0E, 0x0C, 0x32, 0x80000028, 0x02, 0x0B]
    assert b"/usr/lib/dyld" in mdata[: 32 + sizeofcmds]
    assert b"/usr/lib/libSystem.B.dylib" in mdata[: 32 + sizeofcmds]

    insns_macho = [struct.unpack_from("<I", mdata, p)[0] for p in range(0x1000, len(mdata) - 3, 4)]
    assert 0xD4001001 in insns_macho, "missing macOS AArch64 SVC #0x80"
    assert 0xD65F03C0 in insns_macho, "missing AArch64 RET"
    assert 0x1E61C000 in insns_macho, "missing AArch64 FSQRT D0, D0"
    assert any((w & 0x9F000000) == 0x90000000 for w in insns_macho), "missing PIE-safe ADRP"
    assert any((w & 0xFFE0FC00) == 0xF8607800 for w in insns_macho), "missing BCE LDR Xt, [Xn, Xm, LSL #3]"

    # 3. Also verify exact x86_64-linux execution of the same source program
    x64_bin = tmp_path / "stage6i_x86_64_linux"
    b_x64 = subprocess.run(
        [str(pac_mini_bin), "build", "--mode", "dev", "--backend", "fast", "--target", "x86_64-linux", str(pa_file), "-o", str(x64_bin)],
        env=_zero_toolchain_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert b_x64.returncode == 0, b_x64.stderr
    r_x64 = subprocess.run([str(x64_bin)], capture_output=True, text=True, check=True)
    assert r_x64.stdout.strip() == "arm64:ok 55 100 50 7 5.0"


def test_fast_dev_stage6j_map_arena_and_process(pac_mini_bin: Path, tmp_path: Path):
    """Verify Stage 6j zero-libc Map[K, V], Arena, and libpa.process parity vs LLVM -O2."""
    src = textwrap.dedent(
        """\
        from libpa.map import map_str_int, map_str_float, map_str_str, map_int_int, map_int_float
        from libpa.arena import arena_new, arena_alloc_bytes, arena_copy_str, arena_used, arena_capacity, arena_reset
        from libpa.process import (
            proc_cmd,
            proc_arg,
            proc_cwd,
            proc_env,
            proc_stdin,
            proc_run,
            proc_ok,
            proc_exit_code,
            proc_stdout,
            proc_stderr,
            proc_error,
            proc_which,
        )

        def main() -> int:
            # 1. All 5 Map[K, V] variants + subscript m[k]/m[k]=v + delete/rehash/clear/iterate
            m1 = map_str_int()
            m1.reserve(32)
            m1["alpha"] = 10
            m1["beta"] = 20
            m1["gamma"] = 30
            m1.set("delta", 40)
            d1 = m1.delete("beta")
            d2 = m1.delete("absent")
            print("m1:", len(m1), m1["alpha"], m1.has("beta"), m1.get("gamma", -1), m1.get("beta", -9), d1, d2)
            vsum = 0
            for v in m1.values():
                vsum += v
            print("m1_vals:", vsum, m1.key_at(0), m1.val_at(0))
            m1.clear()
            print("m1_clr:", len(m1), m1.has("alpha"))

            m2 = map_int_int()
            for i in range(30):
                m2[i * 10] = i * i
            print("m2:", len(m2), m2[120], m2.has(290), m2.has(999))

            m3 = map_str_str()
            m3.set("lang", "pa")
            m3["mode"] = "fast"
            print("m3:", m3["lang"], m3.get("mode", ""))

            m4 = map_str_float()
            m4.set("pi", 3.25)
            m4["two"] = 2
            m5 = map_int_float()
            m5[7] = 1.5
            print("m45:", m4.get("pi", 0.0), m4["two"], m5[7])

            # 2. Zero-libc libpa.arena
            a = arena_new(64)
            s1 = arena_copy_str(mut(a), "hello-arena")
            sp = arena_alloc_bytes(mut(a), 100)
            print("arena:", s1, len(sp), arena_used(a) >= 100, arena_capacity(a) >= 164)
            arena_reset(mut(a))
            print("arena_reset:", arena_used(a))

            # 3. Zero-libc libpa.process (fork/execve/pipe/poll/wait4/env/stdin/cwd/which)
            c = proc_cmd("sh")
            proc_arg(mut(c), "-c")
            proc_arg(mut(c), "cat; echo ENV=$STAGE6J_ENV; echo ERR >&2")
            proc_env(mut(c), "STAGE6J_ENV", "zero-libc")
            proc_stdin(mut(c), "in-line\\n")
            res = proc_run(c)
            sh_path = proc_which("sh")
            print("proc:", proc_ok(res), proc_exit_code(res), len(sh_path) > 0)
            print("proc_io:", proc_stdout(res), "|", proc_stderr(res))

            bad = proc_cmd("definitely_nonexistent_stage6j_bin_xyz")
            r_bad = proc_run(bad)
            print("proc_bad:", proc_ok(r_bad), proc_exit_code(r_bad) != 0, len(proc_error(r_bad)) > 0)
            return 0
        """
    )
    pa_file = tmp_path / "stage6j_all.pa"
    pa_file.write_text(src, encoding="utf-8")
    fast_bin = tmp_path / "stage6j_fast"
    llvm_bin = tmp_path / "stage6j_llvm"

    b_fast = subprocess.run(
        [
            str(pac_mini_bin),
            "build",
            "--mode",
            "dev",
            "--backend",
            "fast",
            "--stdlib",
            str(ROOT / "pa_lang" / "stdlib"),
            str(pa_file),
            "-o",
            str(fast_bin),
        ],
        env=_zero_toolchain_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert b_fast.returncode == 0, f"stage6j fast build failed:\n{b_fast.stderr}"

    b_llvm = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "build", "--mode", "prod", "--backend", "llvm", str(pa_file), "-o", str(llvm_bin)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert b_llvm.returncode == 0, b_llvm.stderr

    r_fast = subprocess.run([str(fast_bin)], env={"PATH": "/bin:/usr/bin"}, capture_output=True, text=True, check=True)
    r_llvm = subprocess.run([str(llvm_bin)], env={"PATH": "/bin:/usr/bin"}, capture_output=True, text=True, check=True)
    assert r_fast.stdout == r_llvm.stdout
    assert "m1: 3 10 False 30 -9 True False" in r_fast.stdout
    assert "ENV=zero-libc" in r_fast.stdout
    assert "proc_bad: False True True" in r_fast.stdout


def test_fast_dev_stage6j_pac_mini_zero_toolchain_3gen_selfhost(pac_mini_bin: Path, tmp_path: Path):
    """Self-host ALL 35 modules of pac_mini via --backend fast (zero clang/gcc/llvm/libc) to a 3-gen fixed point."""
    std_dir = str(ROOT / "pa_lang" / "stdlib")
    boot_dir = str(ROOT / "bootstrap")
    entry = str(ROOT / "bootstrap" / "pac_mini.pa")
    env = _zero_toolchain_env()

    g1 = tmp_path / "pac_mini_fast_g1"
    g2 = tmp_path / "pac_mini_fast_g2"
    g3 = tmp_path / "pac_mini_fast_g3"

    t0 = time.perf_counter()
    b1 = subprocess.run(
        [str(pac_mini_bin), "build", "--mode", "dev", "--backend", "fast", "-I", boot_dir, "--stdlib", std_dir, entry, "-o", str(g1)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    dt1_ms = (time.perf_counter() - t0) * 1000.0
    assert b1.returncode == 0, f"fast self-host Gen 1 failed:\n{b1.stderr}"
    assert dt1_ms < 10000.0, f"expected sub-second/fast Gen 1 self-compile, took {dt1_ms:.1f}ms"
    assert g1.read_bytes()[:4] == b"\x7fELF"

    b2 = subprocess.run(
        [str(g1), "build", "--mode", "dev", "--backend", "fast", "-I", boot_dir, "--stdlib", std_dir, entry, "-o", str(g2)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert b2.returncode == 0, f"fast self-host Gen 2 failed:\n{b2.stderr}"

    b3 = subprocess.run(
        [str(g2), "build", "--mode", "dev", "--backend", "fast", "-I", boot_dir, "--stdlib", std_dir, entry, "-o", str(g3)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert b3.returncode == 0, f"fast self-host Gen 3 failed:\n{b3.stderr}"

    # Bit-for-bit zero-toolchain fixed point: sha256(Gen 2) == sha256(Gen 3)
    h2 = hashlib.sha256(g2.read_bytes()).hexdigest()
    h3 = hashlib.sha256(g3.read_bytes()).hexdigest()
    assert h2 == h3, f"fast self-host fixed point diverged: g2={h2} vs g3={h3}"

    # Byte-for-byte LLVM IR parity across all 35 compiler modules between LLVM pac_mini and zero-libc fast g2
    ir_llvm = tmp_path / "llvm_35mod.ll"
    ir_fast = tmp_path / "fast_35mod.ll"
    subprocess.run([str(pac_mini_bin), "build", "--emit-ir", "-I", boot_dir, "--stdlib", std_dir, entry, "-o", str(ir_llvm)], env=env, check=True)
    subprocess.run([str(g2), "build", "--emit-ir", "-I", boot_dir, "--stdlib", std_dir, entry, "-o", str(ir_fast)], env=env, check=True)
    assert hashlib.sha256(ir_llvm.read_bytes()).hexdigest() == hashlib.sha256(ir_fast.read_bytes()).hexdigest()

    # Zero-libc fast g2 can compile and run programs end-to-end with zero external toolchain
    demo = tmp_path / "demo_fast_g2.pa"
    demo.write_text('def main() -> int:\n    print("zero-libc-selfhost", 6 * 7)\n    return 0\n', encoding="utf-8")
    r_run = subprocess.run([str(g2), "run", "--mode", "dev", "--backend", "fast", str(demo)], env=env, capture_output=True, text=True, check=True)
    assert r_run.stdout.strip() == "zero-libc-selfhost 42"







