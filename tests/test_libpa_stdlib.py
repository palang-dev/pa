"""Comprehensive tests for libpa minimal native standard library (zero Python dependency)."""
from __future__ import annotations

import hashlib
import hmac
import http.server
import json
import math
import os
import socket
import statistics
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from pa_lang.build import compile_pa
from pa_lang.validator import check_source


def _build_and_run(
    tmp_path,
    src: str,
    *,
    mode: str = "dev",
    args: list[str] | None = None,
    env: dict[str, str] | None = None,
    expect_code: int = 0,
):
    pa_file = tmp_path / "app.pa"
    pa_file.write_text(textwrap.dedent(src).lstrip(), encoding="utf-8")
    out_bin = str(tmp_path / ("app.exe" if sys.platform == "win32" else "app"))
    built = compile_pa(str(pa_file), out=out_bin, mode=mode)
    run_env = os.environ.copy()
    run_env.setdefault("PA_FAULT_PATH", str(tmp_path / "pa_runtime_fault.json"))
    if env:
        run_env.update(env)
    r = subprocess.run([built, *(args or [])], capture_output=True, text=True, encoding="utf-8", env=run_env, timeout=30)
    assert r.returncode == expect_code, f"rc={r.returncode} (want {expect_code})\nstdout:\n{r.stdout}\nstderr:\n{r.stderr}"
    return built, r


def _diag_codes(src: str) -> list[str]:
    return [d.code for d in check_source(textwrap.dedent(src).lstrip(), "test.pa") if d.severity == "error"]


# =============================================================================
# Priority 1: Memory-safe containers & zero-copy byte streams
# =============================================================================


def test_bytes_literals_slices_and_stream(tmp_path):
    _, r = _build_and_run(
        tmp_path,
        """
        from libpa.bytes import (
            bytes_new, bytes_append, as_bytes, from_utf8, is_valid_utf8,
            bytes_find, bytes_starts_with, bytes_ends_with, bytes_to_hex, bytes_from_hex,
            reader_new, reader_remaining, reader_read_u8, reader_read_u16_le, reader_read_u16_be,
            reader_read_u32_le, reader_read_u32_be, reader_read_u64_le, reader_read_slice,
            write_u8, write_u16_le, write_u16_be, write_u32_le, write_u32_be, write_u64_le,
        )

        def main() -> int:
            raw = b"hello world"
            sub = raw[0:5]
            print(len(raw), sub == b"hello", sub != b"world")
            print(bytes_find(raw, b"world"), bytes_starts_with(raw, b"hel"), bytes_ends_with(raw, b"rld"))
            print(is_valid_utf8(raw), is_valid_utf8(b"\\xff\\xfe"))
            s = from_utf8(sub)
            print(s, as_bytes(s) == b"hello")

            buf = bytes_new(32)
            write_u8(mut(buf), 7)
            write_u16_le(mut(buf), 0x1234)
            write_u16_be(mut(buf), 0x5678)
            write_u32_le(mut(buf), 0x11223344)
            write_u32_be(mut(buf), 0x55667788)
            write_u64_le(mut(buf), 0x0102030405060708)
            bytes_append(mut(buf), b"PA!")

            rd = reader_new(buf)
            a = reader_read_u8(mut(rd))
            b = reader_read_u16_le(mut(rd))
            c = reader_read_u16_be(mut(rd))
            d = reader_read_u32_le(mut(rd))
            e = reader_read_u32_be(mut(rd))
            f = reader_read_u64_le(mut(rd))
            tail = reader_read_slice(mut(rd), 3)
            print(a, b, c, d, e, f, tail == b"PA!", reader_remaining(rd))

            hx = bytes_to_hex(b"\\x0a\\xbc\\xff")
            back = bytes_from_hex(hx)
            print(hx, back == b"\\x0a\\xbc\\xff")
            return 0
        """,
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "11 True True"
    assert lines[1] == "6 True True"
    assert lines[2] == "True False"
    assert lines[3] == "hello True"
    assert lines[4] == f"7 {0x1234} {0x5678} {0x11223344} {0x55667788} {0x0102030405060708} True 0"
    assert lines[5] == "0abcff True"


def test_string_utilities_and_zero_copy_split(tmp_path):
    _, r = _build_and_run(
        tmp_path,
        """
        from libpa.string import (
            str_find, str_rfind, str_contains, str_starts_with, str_ends_with,
            str_trim, str_trim_left, str_trim_right, str_cmp,
            str_to_lower, str_to_upper, str_replace,
            str_parse_i64, str_try_parse_i64, str_parse_f64, str_try_parse_f64,
            str_from_i64, str_from_u64, str_from_f64, str_from_bool,
            str_split_ranges, str_slice_range,
        )

        def main() -> int:
            s = "  Hello, Pa World!  "
            t = str_trim(s)
            print(t)
            print(str_find(t, "Pa"), str_rfind(t, "l"), str_contains(t, "World"))
            print(str_starts_with(t, "Hello"), str_ends_with(t, "!"), str_cmp("abc", "abd"))
            lo = str_to_lower(t)
            up = str_to_upper(t)
            rep = str_replace(t, "Pa", "Native")
            print(lo)
            print(up)
            print(rep)
            print(str_parse_i64(" -42 "), str_try_parse_i64("nope", 99))
            print(str_parse_f64(" 3.25 "), str_try_parse_f64("bad", -1.5))
            si = str_from_i64(-123)
            su = str_from_u64(u64(456))
            sf = str_from_f64(2.5)
            print(si, su, sf, str_from_bool(True), str_from_bool(False))
            csv = "alpha,beta,,gamma"
            ranges = str_split_ranges(csv, ",")
            print(len(ranges), str_slice_range(csv, ranges[0]), str_slice_range(csv, ranges[1]), len(str_slice_range(csv, ranges[2])), str_slice_range(csv, ranges[3]))
            return 0
        """,
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "Hello, Pa World!"
    assert lines[1] == "7 13 True"
    assert lines[2] == "True True -1"
    assert lines[3] == "hello, pa world!"
    assert lines[4] == "HELLO, PA WORLD!"
    assert lines[5] == "Hello, Native World!"
    assert lines[6] == "-42 99"
    assert lines[7] == "3.25 -1.5"
    assert lines[8] == "-123 456 2.5 true false"
    assert lines[9] == "4 alpha beta 0 gamma"


def test_vec_methods_and_algorithms(tmp_path):
    _, r = _build_and_run(
        tmp_path,
        """
        from libpa.vec import sort_i64, sort_f64, binary_search_i64, reverse_i64, sum_i64, sum_f64

        def main() -> int:
            v = [0] * 0
            v.reserve(16)
            v.append(40)
            v.append(10)
            v.append(30)
            v.append(20)
            last = v.pop()
            v.append(last)
            sort_i64(mut(v))
            idx = binary_search_i64(v, 30)
            miss = binary_search_i64(v, 99)
            print(v[0], v[1], v[2], v[3], idx, miss, sum_i64(v))
            reverse_i64(mut(v))
            print(v[0], v[3])
            v.clear()
            print(len(v))

            fs = [3.5, 1.5, 2.5]
            sort_f64(mut(fs))
            print(fs[0], fs[1], fs[2], sum_f64(fs))
            return 0
        """,
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "10 20 30 40 2 -1 100"
    assert lines[1] == "40 10"
    assert lines[2] == "0"
    assert lines[3] == "1.5 2.5 3.5 7.5"

    # Pop from empty raises IndexError fault (exit 70)
    _, r_err = _build_and_run(
        tmp_path,
        """
        def main() -> int:
            v = [0] * 0
            print(v.pop())
            return 0
        """,
        expect_code=70,
    )
    assert "IndexError" in r_err.stderr


def test_map_all_variants_rehash_delete_iter(tmp_path):
    _, r = _build_and_run(
        tmp_path,
        """
        from libpa.map import map_str_int, map_str_float, map_str_str, map_int_int, map_int_float
        from libpa.string import str_from_i64

        def main() -> int:
            m = map_str_int()
            m["alpha"] = 10
            m.set("beta", 20)
            m["alpha"] = 15
            print(len(m), m["alpha"], m.get("beta", -1), m.get("missing", -1), m.has("beta"))
            deleted = m.delete("alpha")
            print(deleted, len(m), m.has("alpha"), m.key_at(0), m.val_at(0))

            # Stress rehash with 300 keys
            big = map_int_int()
            big.reserve(32)
            for i in range(300):
                big[i] = i * i
            for i in range(0, 300, 2):
                big.delete(i)
            acc = 0
            for i in range(len(big)):
                k = big.key_at(i)
                v = big.val_at(i)
                if v == k * k:
                    acc += 1
            print(len(big), acc, big[299])

            ms = map_str_str()
            ms["lang"] = "pa"
            ms["zone"] = "native"
            print(ms["lang"], ms.get("zone", ""), ms.get("none", "fallback"))

            mf = map_str_float()
            mf["pi"] = 3.14
            mif = map_int_float()
            mif[7] = 2.5
            print(mf["pi"], mif[7])
            return 0
        """,
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "2 15 20 -1 True"
    assert lines[1] == "True 1 False beta 20"
    assert lines[2] == f"150 150 {299 * 299}"
    assert lines[3] == "pa native fallback"
    assert lines[4] == "3.14 2.5"


def test_arena_bump_and_reset(tmp_path):
    _, r = _build_and_run(
        tmp_path,
        """
        from libpa.arena import arena_new, arena_alloc_bytes, arena_copy_str, arena_used, arena_capacity, arena_reset

        def main() -> int:
            a = arena_new(256)
            s1 = arena_copy_str(mut(a), "first slice")
            s2 = arena_copy_str(mut(a), "second slice")
            buf = arena_alloc_bytes(mut(a), 300)
            buf[0] = u8(65)
            buf[299] = u8(90)
            # Both s1 and s2 remain valid even after chunk growth!
            print(s1, "|", s2, "|", buf[0], buf[299], arena_used(a) > 300, arena_capacity(a) >= 512)
            arena_reset(mut(a))
            s3 = arena_copy_str(mut(a), "reused")
            print(s3, arena_used(a))
            return 0
        """,
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "first slice | second slice | 65 90 True True"
    assert lines[1] == "reused 7"


def test_static_safety_for_handles_and_views():
    # PA_E070: bare handle copy/aliasing forbidden
    assert "PA_E070" in _diag_codes("""
        from libpa.map import map_str_int
        def f() -> int:
            m = map_str_int()
            m2 = m
            return len(m2)
    """)

    # PA_E050: missing mut() on arena_reset
    assert "PA_E050" in _diag_codes("""
        from libpa.arena import arena_new, arena_reset
        def f() -> int:
            a = arena_new(64)
            arena_reset(a)
            return 0
    """)

    # PA_E040: returning view over local Arena forbidden
    assert "PA_E040" in _diag_codes("""
        from libpa.arena import arena_new, arena_copy_str
        def f() -> str_view:
            a = arena_new(64)
            s = arena_copy_str(mut(a), "hello")
            return s
    """)

    # PA_E040: returning JsonDoc borrowing local String forbidden
    assert "PA_E040" in _diag_codes("""
        from libpa.json import json_parse
        def f() -> JsonDoc:
            raw = "{\\"a\\":" + "1}"
            doc = json_parse(raw)
            return doc
    """)

    # PA_E041: reading Arena slice after arena_reset forbidden
    assert "PA_E041" in _diag_codes("""
        from libpa.arena import arena_new, arena_copy_str, arena_reset
        def f() -> int:
            a = arena_new(64)
            s = arena_copy_str(mut(a), "hello")
            arena_reset(mut(a))
            print(s)
            return 0
    """)

    # PA_E041: reading Map string view after map mutation forbidden
    assert "PA_E041" in _diag_codes("""
        from libpa.map import map_str_str
        def f() -> int:
            m = map_str_str()
            m["a"] = "one"
            v = m["a"]
            m["b"] = "two"
            print(v)
            return 0
    """)

    # PA_E072: unnamed temporary HttpResponse leak rejected
    assert "PA_E072" in _diag_codes("""
        from libpa.http import http_get, http_status
        def f() -> int:
            return http_status(http_get("http://127.0.0.1:1/"))
    """)


# =============================================================================
# Priority 2: Zero-copy JSON / CSV parsing & permission-controlled I/O
# =============================================================================


def test_json_zero_copy_and_escapes(tmp_path):
    _, r = _build_and_run(
        tmp_path,
        r"""
        from libpa.json import (
            JSON_OBJECT, JSON_ARRAY, JSON_STRING, JSON_NUMBER, JSON_BOOL, JSON_NULL,
            json_parse, json_ok, json_error, json_root, json_type, json_len,
            json_get, json_at, json_key_at, json_val_at,
            json_str, json_unescape, json_i64, json_f64, json_bool, json_escape,
        )

        def main() -> int:
            payload = '{"user":{"name":"Alice","age":31,"score":98.5,"active":true,"note":null},"tags":["pa","llvm"],"msg":"hi\\n\\u0041\\uD83D\\uDE00"}'
            doc = json_parse(payload)
            root = json_root(doc)
            user = json_get(doc, root, "user")
            tags = json_get(doc, root, "tags")
            msg = json_get(doc, root, "msg")
            print(json_ok(doc), json_type(doc, root) == JSON_OBJECT, json_len(doc, root))
            print(
                json_str(doc, json_get(doc, user, "name")),
                json_i64(doc, json_get(doc, user, "age")),
                json_f64(doc, json_get(doc, user, "score")),
                json_bool(doc, json_get(doc, user, "active")),
                json_type(doc, json_get(doc, user, "note")) == JSON_NULL,
            )
            print(json_len(doc, tags), json_str(doc, json_at(doc, tags, 0)), json_str(doc, json_at(doc, tags, 1)))
            un = json_unescape(doc, msg)
            print(len(un), un[0], un[2], un[3])
            esc = json_escape('a"b\nc')
            print(esc)

            bad = json_parse('{"broken": [1, 2,]}')
            print(json_ok(bad), len(json_error(bad)) > 0)
            return 0
        """,
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "True True 3"
    assert lines[1] == "Alice 31 98.5 True True"
    assert lines[2] == "2 pa llvm"
    # "hi\nA😀" -> 'h','i','\n','A', 4-byte UTF-8 emoji = 8 bytes
    assert lines[3] == "8 104 10 65"
    assert lines[4] == r'"a\"b\nc"'
    assert lines[5] == "False True"


def test_csv_rfc4180(tmp_path):
    _, r = _build_and_run(
        tmp_path,
        r'''
        from libpa.csv import csv_parse, csv_parse_delim, csv_rows, csv_cols, csv_field, csv_field_unescape, csv_field_i64, csv_field_f64

        def main() -> int:
            raw = 'name,count,price,note\r\n"Smith, Jo",12,4.5,"said ""ok"""\r\nbob,3,1.25,plain\n'
            doc = csv_parse(raw)
            print(csv_rows(doc), csv_cols(doc, 0), csv_cols(doc, 1))
            note = csv_field_unescape(doc, 1, 3)
            print(csv_field(doc, 1, 0), csv_field_i64(doc, 1, 1), csv_field_f64(doc, 1, 2), note)
            print(csv_field(doc, 2, 0), csv_field_i64(doc, 2, 1), csv_field_f64(doc, 2, 2))

            tsv = "x\ty\n10\t20\n"
            td = csv_parse_delim(tsv, 9)
            print(csv_rows(td), csv_field(td, 0, 1), csv_field_i64(td, 1, 1))
            return 0
        ''',
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "3 4 4"
    assert lines[1] == 'Smith, Jo 12 4.5 said "ok"'
    assert lines[2] == "bob 3 1.25"
    assert lines[3] == "2 y 20"


def test_fs_io_sandbox_and_scoped_dir(tmp_path):
    safe_dir = tmp_path / "safe"
    safe_dir.mkdir()
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("TOP_SECRET", encoding="utf-8")

    _, r = _build_and_run(
        tmp_path,
        f"""
        from libpa.io import (
            io_allow_read, io_allow_write, io_lock_policy, io_last_error,
            fs_write_text, fs_append_text, fs_read_text, fs_exists, fs_file_size,
            fs_open_dir, fs_dir_ok, fs_dir_write_text, fs_dir_read_text,
        )

        def main() -> int:
            safe = "{safe_dir.as_posix()}"
            secret = "{secret_file.as_posix()}"
            io_allow_read(safe)
            io_allow_write(safe)
            io_lock_policy()

            # Widening after lock must fail
            widen_rc = io_allow_read("/")

            # Allowed write + append + read inside safe_dir
            f1 = safe + "/hello.txt"
            wrc = fs_write_text(f1, "hello ")
            arc = fs_append_text(f1, "pa")
            txt = fs_read_text(f1)
            print(widen_rc < 0, wrc, arc, txt, fs_exists(f1), fs_file_size(f1))

            # Direct read outside sandbox & traversal attempt must fail
            denied = fs_read_text(secret)
            err1 = io_last_error()
            trav_path = safe + "/../secret.txt"
            trav = fs_read_text(trav_path)
            err2 = io_last_error()
            print(len(denied), err1 < 0, len(trav), err2 < 0)

            # Scoped FsDir capability handle (read-only vs writable + traversal defense)
            ro = fs_open_dir(safe, False)
            ro_w = fs_dir_write_text(ro, "x.txt", "no")
            ro_r = fs_dir_read_text(ro, "hello.txt")
            ro_esc = fs_dir_read_text(ro, "../secret.txt")
            err3 = io_last_error()
            print(fs_dir_ok(ro), ro_w < 0, ro_r, len(ro_esc), err3 < 0)
            return 0
        """,
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "True 0 0 hello pa True 8"
    assert lines[1] == "0 True 0 True"
    assert lines[2] == "True True hello pa 0 True"


def test_env_and_cli_args(tmp_path):
    _, r = _build_and_run(
        tmp_path,
        """
        from libpa.env import env_has, env_get, env_set
        from libpa.cli import cli_argc, cli_arg, cli_has_flag, cli_get_opt

        def main() -> int:
            v = env_get("PA_TEST_TOKEN")
            env_set("PA_RUNTIME_SET", "ok42")
            v2 = env_get("PA_RUNTIME_SET")
            print(env_has("PA_TEST_TOKEN"), v, v2)
            print(cli_argc(), cli_has_flag("--verbose"), cli_has_flag("--missing"))
            print(cli_get_opt("--mode", "dev"), cli_get_opt("--limit", "0"), cli_arg(cli_argc() - 1))
            return 0
        """,
        args=["--verbose", "--mode", "prod", "--limit=99", "data.csv"],
        env={"PA_TEST_TOKEN": "hello_env"},
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "True hello_env ok42"
    assert lines[1] == "6 True False"
    assert lines[2] == "prod 99 data.csv"


# =============================================================================
# Priority 3: Math LLVM intrinsics, Stats, RNG/CSPRNG, SHA-256/BLAKE3, Timers
# =============================================================================


def test_math_llvm_intrinsics_and_stats(tmp_path):
    pa_file = tmp_path / "math_check.pa"
    src = textwrap.dedent("""
        from libpa.math import PI, clamp, lerp, sigmoid
        from libpa.stats import mean, variance, sample_variance, stddev, min_f64, max_f64, dot, covariance, correlation, median, percentile, softmax

        def main() -> int:
            x = sqrt(9.0) + sin(0.0) + cos(0.0) + fma(2.0, 3.0, 4.0)
            y = log2(8.0) + log10(100.0) + cbrt(27.0) + hypot(3.0, 4.0)
            z = round(2.6) + trunc(-2.9) + clamp(15.0, 0.0, 10.0) + lerp(10.0, 20.0, 0.25)
            nanv = 0.0 / 0.0
            infv = 1.0 / 0.0
            print(x, y, z)
            print(isnan(nanv), isinf(infv), isfinite(3.14), isfinite(infv), sigmoid(0.0))

            xs = [2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0]
            ys = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0]
            print(mean(xs), variance(xs), stddev(xs), min_f64(xs), max_f64(xs), median(xs), percentile(xs, 75.0))
            print(dot(xs, ys), correlation(xs, ys))
            sm = softmax([1.0, 2.0, 3.0])
            print(sm[0] + sm[1] + sm[2])
            return 0
    """).lstrip()
    pa_file.write_text(src, encoding="utf-8")
    ir_text = compile_pa(str(pa_file), emit_ir=True)
    assert "llvm.sqrt.f64" in ir_text
    assert "llvm.sin.f64" in ir_text
    assert "llvm.cos.f64" in ir_text
    assert "llvm.fma.f64" in ir_text

    _, r = _build_and_run(tmp_path, src)
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "14.0 13.0 23.5"
    assert lines[1] == "True True True False 0.5"
    parts = [float(p) for p in lines[2].split()]
    assert parts[0] == pytest.approx(5.0)
    assert parts[1] == pytest.approx(4.0)
    assert parts[2] == pytest.approx(2.0)
    assert parts[3] == pytest.approx(2.0)
    assert parts[4] == pytest.approx(9.0)
    assert parts[5] == pytest.approx(4.5)
    assert parts[6] == pytest.approx(5.5)
    dot_v, corr_v = [float(p) for p in lines[3].split()]
    xs = [2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0]
    ys = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0]
    assert dot_v == pytest.approx(sum(a * b for a, b in zip(xs, ys)))
    assert corr_v == pytest.approx(statistics.correlation(xs, ys), rel=1e-6)
    assert float(lines[4]) == pytest.approx(1.0, rel=1e-9)


def test_rng_csprng_and_nanosecond_timers(tmp_path):
    _, r = _build_and_run(
        tmp_path,
        """
        from libpa.rand import rng_new, rng_u64, rng_f64, rand_seed, rand_u64, rand_f64, rand_normal, csprng_u64, csprng_bytes
        from libpa.time import now_ns, unix_ms, sleep_ms, elapsed_ms

        def main() -> int:
            r1 = rng_new(12345)
            r2 = rng_new(12345)
            a1 = rng_u64(mut(r1))
            a2 = rng_u64(mut(r2))
            f1 = rng_f64(mut(r1))
            f2 = rng_f64(mut(r2))
            print(a1 == a2, f1 == f2, f1 >= 0.0 and f1 < 1.0)

            rand_seed(777)
            x1 = rand_u64()
            rand_seed(777)
            x2 = rand_u64()
            norm_sum = 0.0
            for _ in range(1000):
                norm_sum += rand_normal(10.0, 1.0)
            print(x1 == x2, norm_sum / 1000.0)

            c1 = csprng_u64()
            c2 = csprng_u64()
            buf = [u8(0)] * 32
            got = csprng_bytes(mut(buf))
            nz = 0
            for i in range(32):
                if buf[i] != u8(0):
                    nz += 1
            print(c1 != c2, got, nz > 0)

            t0 = now_ns()
            sleep_ms(15)
            t1 = now_ns()
            print(t1 > t0, elapsed_ms(t0, t1), unix_ms())
            return 0
        """,
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "True True True"
    eq, avg = lines[1].split()
    assert eq == "True"
    assert 9.5 < float(avg) < 10.5
    assert lines[2] == "True 32 True"
    mono, el_ms, ums = lines[3].split()
    assert mono == "True"
    assert float(el_ms) >= 10.0
    assert abs(int(ums) - int(time.time() * 1000)) < 10_000


def test_sha256_hmac_and_blake3_official_vectors(tmp_path):
    _, r = _build_and_run(
        tmp_path,
        """
        from libpa.hash import sha256_hex, hmac_sha256_hex, blake3_hex, blake3_keyed_hex, fnv1a_64

        def make_b3_input(n) -> Vec[u8]:
            out = [u8(0)] * n
            for i in range(n):
                out[i] = u8(i % 251)
            return out

        def main() -> int:
            s0 = sha256_hex("")
            s1 = sha256_hex("abc")
            hm = hmac_sha256_hex("key", "The quick brown fox jumps over the lazy dog")
            print(s0)
            print(s1)
            print(hm)

            b0 = blake3_hex(make_b3_input(0))
            b1 = blake3_hex(make_b3_input(1))
            b64 = blake3_hex(make_b3_input(64))
            b1024 = blake3_hex(make_b3_input(1024))
            b1025 = blake3_hex(make_b3_input(1025))
            b2048 = blake3_hex(make_b3_input(2048))
            b3072 = blake3_hex(make_b3_input(3072))
            bk = blake3_keyed_hex("whats the Elvish word for friend", make_b3_input(1025))
            print(b0)
            print(b1)
            print(b64)
            print(b1024)
            print(b1025)
            print(b2048)
            print(b3072)
            print(bk)
            print(fnv1a_64("hello"))
            return 0
        """,
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == hashlib.sha256(b"").hexdigest()
    assert lines[1] == hashlib.sha256(b"abc").hexdigest()
    assert lines[2] == hmac.new(b"key", b"The quick brown fox jumps over the lazy dog", hashlib.sha256).hexdigest()
    # Official BLAKE3 test_vectors.json (input[i] = i % 251, 32-byte digest)
    assert lines[3] == "af1349b9f5f9a1a6a0404dea36dcc9499bcb25c9adc112b7cc9a93cae41f3262"
    assert lines[4] == "2d3adedff11b61f14c886e35afa036736dcd87a74d27b5c1510225d0f592e213"
    assert lines[5] == "4eed7141ea4a5cd4b788606bd23f46e212af9cacebacdc7d1f4c6dc7f2511b98"
    assert lines[6] == "42214739f095a406f3fc83deb889744ac00df831c10daa55189b5d121c855af7"
    assert lines[7] == "d00278ae47eb27b34faecf67b4fe263f82d5412916c1ffd97c8cb7fb814b8444"
    assert lines[8] == "e776b6028c7cd22a4d0ba182a8bf62205d2ef576467e838ed6f2529b85fba24a"
    assert lines[9] == "b98cb0ff3623be03326b373de6b9095218513e64f1ee2edd2525c7ad1e5cffd2"
    assert lines[10] == "357dc55de0c7e382c900fd6e320acc04146be01db6a8ce7210b7189bd664ea69"
    assert int(lines[11]) == 0xA430D84680AABD0B


# =============================================================================
# Priority 4: Secure HTTP / Socket client & Full Zero-Python Native Closed Loop
# =============================================================================


class _DemoHttpHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        if self.path == "/json":
            body = json.dumps({"service": "pa-native", "items": [10.0, 20.0, 30.0, 40.0]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Pa-Header", "zero-python")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/chunked":
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n")
        else:
            body = b"not found"
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(n)
        ct = self.headers.get("Content-Type", "")
        resp = json.dumps({"echo": raw.decode("utf-8"), "ct": ct, "len": n}).encode("utf-8")
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)


@pytest.fixture(scope="module")
def local_http_server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _DemoHttpHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield port
    srv.shutdown()
    srv.server_close()


def test_tcp_echo_client(tmp_path):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    srv.listen(1)

    def _serve_one():
        conn, _ = srv.accept()
        with conn:
            data = conn.recv(1024)
            conn.sendall(b"ECHO:" + data)

    th = threading.Thread(target=_serve_one, daemon=True)
    th.start()
    try:
        _, r = _build_and_run(
            tmp_path,
            f"""
            from libpa.net import tcp_connect, tcp_ok, tcp_write, tcp_read, tcp_close

            def main() -> int:
                s = tcp_connect("127.0.0.1", {port}, 3000)
                ok = tcp_ok(s)
                wn = tcp_write(mut(s), "ping-pa")
                reply = tcp_read(mut(s), 1024)
                tcp_close(mut(s))
                print(ok, wn, reply == b"ECHO:ping-pa", tcp_ok(s))
                return 0
            """,
        )
        assert r.stdout.strip() == "True 7 True False"
    finally:
        th.join(timeout=5)
        srv.close()


@pytest.mark.parametrize("backend", ["curl", "socket"])
def test_http_sync_get_post_and_security(tmp_path, local_http_server, backend):
    port = local_http_server
    _, r = _build_and_run(
        tmp_path,
        f"""
        from libpa.http import http_get, http_post_json, http_request, http_status, http_ok, http_text, http_header, http_error
        from libpa.json import json_parse, json_ok, json_root, json_get, json_str, json_i64

        def main() -> int:
            r1 = http_get("http://127.0.0.1:{port}/json")
            print(http_status(r1), http_ok(r1), http_header(r1, "x-pa-header"))
            d1 = json_parse(http_text(r1))
            print(json_ok(d1), json_str(d1, json_get(d1, json_root(d1), "service")))

            r2 = http_post_json("http://127.0.0.1:{port}/echo", '{{"k":42}}')
            d2 = json_parse(http_text(r2))
            print(http_status(r2), http_ok(r2), json_i64(d2, json_get(d2, json_root(d2), "len")))

            r3 = http_get("http://127.0.0.1:{port}/chunked")
            print(http_status(r3), http_text(r3))

            # Security defenses: scheme restriction & CRLF header injection rejection
            r_scheme = http_get("file:///etc/passwd")
            r_crlf = http_request("GET", "http://127.0.0.1:{port}/json", "X-Bad: a\\r\\nInjected: b", b"", 3000)
            print(http_ok(r_scheme), len(http_error(r_scheme)) > 0, http_ok(r_crlf), len(http_error(r_crlf)) > 0)
            return 0
        """,
        env={"PA_HTTP_BACKEND": backend},
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "200 True zero-python"
    assert lines[1] == "True pa-native"
    assert lines[2] == "201 True 8"
    assert lines[3] == "200 hello world"
    assert lines[4] == "False True False True"


def test_end_to_end_zero_python_native_closed_loop(tmp_path, local_http_server):
    """Full standalone closed loop: CLI -> Sandbox -> HTTP GET -> JSON -> Map -> Stats -> BLAKE3 -> File I/O -> Zero libpython."""
    port = local_http_server
    out_csv = tmp_path / "report.csv"

    built, r = _build_and_run(
        tmp_path,
        """
        from libpa.cli import cli_get_opt
        from libpa.io import io_allow_write, io_allow_net, io_lock_policy, fs_write_text
        from libpa.http import http_get, http_ok, http_text, http_error
        from libpa.json import json_parse, json_ok, json_root, json_get, json_at, json_len, json_str, json_f64
        from libpa.map import map_str_float
        from libpa.stats import mean, stddev, median
        from libpa.hash import blake3_hex
        from libpa.string import str_from_f64
        from libpa.time import now_ns, elapsed_ms

        def main() -> int:
            t0 = now_ns()
            url = cli_get_opt("--url", "")
            out_path = cli_get_opt("--out", "")
            allow_host = cli_get_opt("--allow-host", "")
            allow_dir = cli_get_opt("--allow-dir", "")

            io_allow_net(allow_host)
            io_allow_write(allow_dir)
            io_lock_policy()

            # Verify sandbox blocks disallowed network target
            blocked = http_get("http://127.0.0.1:1/nope")
            if http_ok(blocked):
                return 2

            resp = http_get(url)
            if not http_ok(resp):
                print("HTTP_ERR", http_error(resp))
                return 1
            body = http_text(resp)
            doc = json_parse(body)
            if not json_ok(doc):
                return 3

            root = json_root(doc)
            svc = json_str(doc, json_get(doc, root, "service"))
            arr = json_get(doc, root, "items")
            n = json_len(doc, arr)
            vals = [0.0] * n
            for i in range(n):
                vals[i] = json_f64(doc, json_at(doc, arr, i))

            metrics = map_str_float()
            metrics["mean"] = mean(vals)
            metrics["stddev"] = stddev(vals)
            metrics["median"] = median(vals)

            digest = blake3_hex(body)
            m_str = str_from_f64(metrics["mean"])
            s_str = str_from_f64(metrics["stddev"])
            csv_line = "service,mean,stddev,blake3\\n" + svc + "," + m_str + "," + s_str + "," + digest + "\\n"
            rc = fs_write_text(out_path, csv_line)
            if rc != 0:
                return 4

            dt = elapsed_ms(t0, now_ns())
            print(svc, metrics["mean"], metrics["median"], len(digest), dt >= 0.0)
            return 0
        """,
        mode="prod",
        args=[
            "--url", f"http://127.0.0.1:{port}/json",
            "--out", out_csv.as_posix(),
            "--allow-host", f"127.0.0.1:{port}",
            "--allow-dir", tmp_path.as_posix(),
        ],
    )
    assert r.stdout.strip() == "pa-native 25.0 25.0 64 True"
    report = out_csv.read_text(encoding="utf-8").splitlines()
    assert report[0] == "service,mean,stddev,blake3"
    assert report[1].startswith("pa-native,25.0,")

    # Verify standalone binary has ZERO libpython dependency on Linux
    if sys.platform.startswith("linux"):
        ldd = subprocess.run(["ldd", built], capture_output=True, text=True, check=True)
        assert "libpython" not in ldd.stdout.lower(), f"unexpected libpython dependency:\n{ldd.stdout}"


# =============================================================================
# Tier-1 Extensions: Streaming File, DirList, Atomic Rename, Path, Writers,
#                    Base64/URL, Compress (gzip/zlib), UTC ISO-8601
# =============================================================================


def test_streaming_file_dir_list_atomic_rename_and_sandbox(tmp_path):
    work = tmp_path / "work"
    sub = work / "sub"
    secret = tmp_path / "secret.txt"
    sub.mkdir(parents=True)
    secret.write_text("top-secret", encoding="utf-8")
    (work / "b_file.txt").write_text("b", encoding="utf-8")
    (work / "a_file.txt").write_text("a", encoding="utf-8")

    _, r = _build_and_run(
        tmp_path,
        """
        from libpa.io import (
            io_allow_read, io_allow_write, io_lock_policy, io_last_error,
            fs_is_dir, fs_is_file, fs_rename, fs_list_dir,
            dir_list_ok, dir_list_len, dir_list_name, dir_list_is_dir,
            file_open_read, file_open_write, file_open_append, file_ok, file_eof,
            file_read_line, file_read_bytes, file_write_text, file_flush, file_close,
            fs_open_dir, fs_dir_list, fs_dir_rename, fs_dir_open_read, fs_dir_open_write,
        )
        from libpa.cli import cli_arg
        from libpa.path import path_join

        def main() -> int:
            work = cli_arg(1)
            secret = cli_arg(2)
            io_allow_read(work)
            io_allow_write(work)
            io_lock_policy()

            # Streaming write + append + atomic rename
            tmp_p = path_join(work, "stream.tmp")
            dst_p = path_join(work, "stream.log")
            wf = file_open_write(tmp_p)
            w1 = file_write_text(mut(wf), "line1\\r\\nline2\\n")
            fl = file_flush(mut(wf))
            cl = file_close(mut(wf))

            af = file_open_append(tmp_p)
            w2 = file_write_text(mut(af), "line3")
            acl = file_close(mut(af))
            rn = fs_rename(tmp_p, dst_p)
            print(w1, fl, cl, w2, acl, rn, fs_is_dir(work), fs_is_file(dst_p))

            # Streaming line-by-line read
            rf = file_open_read(dst_p)
            l1 = file_read_line(mut(rf))
            l2 = file_read_line(mut(rf))
            l3 = file_read_line(mut(rf))
            l4 = file_read_line(mut(rf))
            print(l1, l2, l3, len(l4), file_eof(rf))

            # Chunked binary read
            bf = file_open_read(dst_p)
            c1 = file_read_bytes(mut(bf), 5)
            print(len(c1))

            # Sorted directory listing
            dl = fs_list_dir(work)
            print(dir_list_ok(dl), dir_list_len(dl))
            for i in range(dir_list_len(dl)):
                print(dir_list_name(dl, i), dir_list_is_dir(dl, i))

            # Scoped FsDir streaming + rename + traversal block
            cap = fs_open_dir(work, True)
            df = fs_dir_open_write(cap, "cap_tmp.txt")
            file_write_text(mut(df), "scoped-ok\\n")
            file_close(mut(df))
            drn = fs_dir_rename(cap, "cap_tmp.txt", "cap_final.txt")
            drf = fs_dir_open_read(cap, "cap_final.txt")
            cap_line = file_read_line(mut(drf))
            cdl = fs_dir_list(cap, ".")
            esc_f = fs_dir_open_read(cap, "../secret.txt")
            esc_rn = fs_dir_rename(cap, "cap_final.txt", "../escaped.txt")
            blk_f = file_open_read(secret)
            print(drn, cap_line, dir_list_len(cdl) >= 4, file_ok(esc_f), esc_rn < 0, file_ok(blk_f), io_last_error() != 0)
            return 0
        """,
        args=[work.as_posix(), secret.as_posix()],
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "13 0 0 5 0 0 True True"
    assert lines[1] == "line1 line2 line3 0 True"
    assert lines[2] == "5"
    assert lines[3] == "True 4"
    assert lines[4:8] == [
        "a_file.txt False",
        "b_file.txt False",
        "stream.log False",
        "sub True",
    ]
    assert lines[8] == "0 scoped-ok True False True False True"


def test_path_utilities_and_glob_match(tmp_path):
    _, r = _build_and_run(
        tmp_path,
        """
        from libpa.path import (
            path_is_abs, path_basename, path_dirname, path_ext, path_stem, path_join, glob_match,
        )

        def main() -> int:
            p = "/var/log/app/report.tar.gz"
            print(path_is_abs(p), path_is_abs("rel/file.pa"))
            print(path_basename(p), path_dirname(p), path_ext(p), path_stem(p))
            print(path_basename("a/b/dir///"), path_dirname("single.txt"), path_ext(".gitignore"), path_stem(".gitignore"))
            j1 = path_join("/tmp/work/", "out.csv")
            j2 = path_join("base", "/abs/target")
            j3 = path_join("", "leaf.pa")
            print(j1, j2, j3)
            print(
                glob_match("*.csv", "metrics.csv"),
                glob_match("*.csv", "metrics.json"),
                glob_match("data_??.json", "data_42.json"),
                glob_match("data_??.json", "data_4.json"),
                glob_match("*a*b*c*", "xxayybbzzc"),
                glob_match("*a*a*a*a*a*a*a*b", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"),
            )
            return 0
        """,
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "True False"
    assert lines[1] == "report.tar.gz /var/log/app .gz report.tar"
    assert lines[2] == "dir .  .gitignore"
    assert lines[3] == "/tmp/work/out.csv /abs/target leaf.pa"
    assert lines[4] == "True False True False True False"


def test_strbuf_json_writer_and_csv_writer(tmp_path):
    # Compile-time safety check: mutating StrBuf invalidates borrowed sb_view (PA_E041)
    bad_src = textwrap.dedent("""
        from libpa.string import sb_new, sb_push, sb_view

        def main() -> int:
            sb = sb_new(16)
            sb_push(mut(sb), "hello")
            v = sb_view(sb)
            sb_push(mut(sb), " world")
            print(v)
            return 0
    """).lstrip()
    diags = check_source(bad_src, "bad_sb.pa")
    assert any(d.code == "PA_E041" for d in diags), [d.brief() for d in diags]

    _, r = _build_and_run(
        tmp_path,
        """
        from libpa.string import (
            sb_new, sb_push, sb_push_byte, sb_push_int, sb_push_float, sb_push_bool,
            sb_len, sb_clear, sb_view, sb_to_str,
        )
        from libpa.json import (
            jw_new, jw_begin_obj, jw_end_obj, jw_begin_arr, jw_end_arr, jw_key,
            jw_str, jw_int, jw_float, jw_bool, jw_null,
            jw_str_field, jw_int_field, jw_float_field, jw_bool_field, jw_null_field,
            jw_view, jw_to_str, json_parse, json_ok, json_root, json_get, json_unescape,
        )
        from libpa.csv import (
            cw_new, cw_field, cw_int, cw_float, cw_end_row, cw_view, cw_to_str,
            csv_parse, csv_rows, csv_field_unescape,
        )

        def main() -> int:
            sb = sb_new(16)
            sb_push(mut(sb), "id=")
            sb_push_int(mut(sb), 42)
            sb_push_byte(mut(sb), u8(32))
            sb_push_float(mut(sb), 3.5)
            sb_push_byte(mut(sb), u8(32))
            sb_push_bool(mut(sb), True)
            built = sb_to_str(sb)
            print(sb_len(sb), built)
            sb_clear(mut(sb))
            print(sb_len(sb), len(sb_view(sb)))

            jw = jw_new(64)
            jw_begin_obj(mut(jw))
            jw_str_field(mut(jw), "msg", "hi \\"pa\\"\\nnext")
            jw_int_field(mut(jw), "count", 7)
            jw_float_field(mut(jw), "ratio", 2.5)
            jw_bool_field(mut(jw), "ok", True)
            jw_null_field(mut(jw), "empty")
            jw_key(mut(jw), "vals")
            jw_begin_arr(mut(jw))
            jw_int(mut(jw), 1)
            jw_float(mut(jw), 0.0 / 0.0)
            jw_bool(mut(jw), False)
            jw_null(mut(jw))
            jw_str(mut(jw), "z")
            jw_end_arr(mut(jw))
            jw_end_obj(mut(jw))
            jstr = jw_to_str(jw)
            print(jstr)
            doc = json_parse(jstr)
            rt = json_root(doc)
            un = json_unescape(doc, json_get(doc, rt, "msg"))
            print(json_ok(doc), len(un))

            cw = cw_new()
            cw_field(mut(cw), "name")
            cw_field(mut(cw), "note")
            cw_field(mut(cw), "val")
            cw_end_row(mut(cw))
            cw_field(mut(cw), "alice")
            cw_field(mut(cw), "say \\"hi\\", now")
            cw_float(mut(cw), 12.5)
            cw_end_row(mut(cw))
            cstr = cw_to_str(cw)
            cdoc = csv_parse(cstr)
            f_un = csv_field_unescape(cdoc, 1, 1)
            print(csv_rows(cdoc), f_un, len(cw_view(cw)) == len(cstr))
            return 0
        """,
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "14 id=42 3.5 true"
    assert lines[1] == "0 0"
    parsed = json.loads(lines[2])
    assert parsed == {
        "msg": 'hi "pa"\nnext',
        "count": 7,
        "ratio": 2.5,
        "ok": True,
        "empty": None,
        "vals": [1, None, False, None, "z"],
    }
    assert lines[3] == "True 12"
    assert lines[4] == '2 say "hi", now True'


def test_http_reexports_bytes_url_codec(tmp_path):
    """BUG-193: libpa.http re-exports url_encode/url_decode from libpa.bytes instead of
    redefining them (two public defs of one name in libpa were a PA_E003 clash)."""
    _, r = _build_and_run(
        tmp_path,
        """
        from libpa.http import url_encode, url_decode, http_status
        from libpa.bytes import base64_encode

        def main() -> int:
            e = url_encode("a b/c?d=1")
            print(e)
            d1 = url_decode(e)
            print(d1)
            b = base64_encode(d1)
            print(b)
            return 0
        """,
    )
    assert r.stdout.splitlines() == ["a%20b%2Fc%3Fd%3D1", "a b/c?d=1", "YSBiL2M/ZD0x"]

    # The clash only showed on the native pac_mini loader, where libpa public names share
    # one namespace; exercise it when a pac_mini is available.
    import shutil
    from pathlib import Path

    pac_mini = os.environ.get("PA_NATIVE_BIN") or shutil.which("pac_mini")
    if not pac_mini:
        return
    stdlib = Path(__file__).resolve().parents[1] / "pa_lang" / "stdlib"
    exe = tmp_path / "app_fast"
    built = subprocess.run(
        [pac_mini, "build", "--backend", "fast", "--stdlib", str(stdlib), "-o", str(exe),
         str(tmp_path / "app.pa")],
        capture_output=True, text=True, cwd=tmp_path,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    ran = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
    assert ran.stdout.splitlines() == ["a%20b%2Fc%3Fd%3D1", "a b/c?d=1", "YSBiL2M/ZD0x"]


def test_base64_url_encoding_and_compress(tmp_path):
    import gzip
    import zlib

    sample_payload = "Pa native stdlib compression test! " * 200
    py_gz_hex = gzip.compress(sample_payload.encode("utf-8")).hex()
    py_zl_hex = zlib.compress(sample_payload.encode("utf-8")).hex()
    # 200 KB of zeros compresses to ~250 bytes (zip bomb test)
    bomb_gz_hex = gzip.compress(b"\x00" * 200_000).hex()

    _, r = _build_and_run(
        tmp_path,
        """
        from libpa.bytes import (
            base64_encode, base64_decode, base64url_encode, base64url_decode,
            url_encode, url_decode, bytes_from_hex, bytes_to_hex, from_utf8,
        )
        from libpa.compress import (
            gzip_compress, gzip_decompress, gzip_decompress_max,
            zlib_compress, zlib_decompress,
        )
        from libpa.io import io_last_error
        from libpa.cli import cli_arg

        def main() -> int:
            # RFC 4648 Base64 & Base64URL
            e1 = base64_encode(b"foobar")
            e2 = base64_encode(b"f")
            e3 = base64_encode(b"fo")
            d1 = base64_decode(e1)
            raw_bin = bytes_from_hex("fbfffe")
            std_b = base64_encode(raw_bin)
            url_b = base64url_encode(raw_bin)
            rt_bin = base64url_decode(url_b)
            rt_hex = bytes_to_hex(rt_bin)
            print(e1, e2, e3, from_utf8(d1), std_b, url_b, rt_hex)

            bad_b64 = base64_decode("not!valid!")
            print(len(bad_b64), io_last_error() != 0)

            # RFC 3986 URL encode / decode
            ue = url_encode("hello world/a?b=1&c=你好")
            ud = url_decode(ue)
            print(ue, ud)
            bad_url = url_decode("%ZZ")
            print(len(bad_url), io_last_error() != 0)

            # gzip & zlib round-trip + cross-check with Python streams
            py_gz = bytes_from_hex(cli_arg(1))
            py_zl = bytes_from_hex(cli_arg(2))
            bomb_gz = bytes_from_hex(cli_arg(3))

            dec_gz = gzip_decompress(py_gz)
            dec_zl = zlib_decompress(py_zl)
            pa_gz = gzip_compress(dec_gz)
            pa_zl = zlib_compress(dec_zl)
            rt_gz = gzip_decompress(pa_gz)
            rt_zl = zlib_decompress(pa_zl)
            print(len(dec_gz), len(dec_zl), len(pa_gz) < len(dec_gz), len(rt_gz), len(rt_zl))

            # Zip-bomb guard must abort cleanly when exceeding max_bytes
            blocked = gzip_decompress_max(bomb_gz, 1024)
            print(len(blocked), io_last_error() != 0)
            return 0
        """,
        args=[py_gz_hex, py_zl_hex, bomb_gz_hex],
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "Zm9vYmFy Zg== Zm8= foobar +//+ -__- fbfffe"
    assert lines[1] == "0 True"
    assert lines[2] == "hello%20world%2Fa%3Fb%3D1%26c%3D%E4%BD%A0%E5%A5%BD hello world/a?b=1&c=你好"
    assert lines[3] == "0 True"
    n = len(sample_payload)
    assert lines[4] == f"{n} {n} True {n} {n}"
    assert lines[5] == "0 True"


def test_utc_iso8601_and_datetime(tmp_path):
    _, r = _build_and_run(
        tmp_path,
        """
        from libpa.time import (
            DateTime, unix_to_iso8601, unix_to_iso8601_ms, unix_to_iso8601_ns,
            iso8601_to_unix_ns, unix_to_datetime, datetime_to_unix_ns,
        )
        from libpa.io import io_last_error

        def main() -> int:
            s0 = unix_to_iso8601(0)
            # 1969-12-31T23:59:59.500Z = -500_000_000 ns
            s_neg = unix_to_iso8601_ms(-500000000)
            t_leap = iso8601_to_unix_ns("2024-02-29T12:34:56.789Z")
            ok_leap = io_last_error() == 0
            s_leap = unix_to_iso8601_ms(t_leap)
            s_leap_ns = unix_to_iso8601_ns(t_leap)

            # Timezone offset equivalence: 2026-12-06T20:00:00+09:00 == 2026-12-06T11:00:00Z
            t_jst = iso8601_to_unix_ns("2026-12-06T20:00:00+09:00")
            t_utc = iso8601_to_unix_ns("2026-12-06T11:00:00Z")
            print(s0, s_neg, ok_leap, s_leap, s_leap_ns, t_jst == t_utc)

            # DateTime struct round-trip (pre-1970, leap day, modern date)
            dt_neg = unix_to_datetime(-500000000)
            dt_leap = unix_to_datetime(t_leap)
            dt_utc = unix_to_datetime(t_utc)
            print(dt_neg.year, dt_neg.month, dt_neg.day, dt_neg.hour, dt_neg.second, dt_neg.nanos, datetime_to_unix_ns(dt_neg))
            print(dt_leap.year, dt_leap.month, dt_leap.day, dt_leap.hour, dt_leap.minute, dt_leap.second, datetime_to_unix_ns(dt_leap) == t_leap)
            print(dt_utc.year, dt_utc.month, dt_utc.day, dt_utc.hour, datetime_to_unix_ns(dt_utc) == t_utc)

            # Invalid non-leap date rejected
            bad = iso8601_to_unix_ns("2023-02-29T00:00:00Z")
            print(bad, io_last_error() != 0)
            return 0
        """,
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "1970-01-01T00:00:00Z 1969-12-31T23:59:59.500Z True 2024-02-29T12:34:56.789Z 2024-02-29T12:34:56.789000000Z True"
    assert lines[1] == "1969 12 31 23 59 500000000 -500000000"
    assert lines[2] == "2024 2 29 12 34 56 True"
    assert lines[3] == "2026 12 6 11 True"
    assert lines[4] == "0 True"

