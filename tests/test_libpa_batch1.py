"""Dual-backend regression tests for Batch 1 stdlib additions (BUG-205).

Covers:
- `libpa.hash`: `sha1`, `sha1_hex`
- `libpa.io`: `fs_mkdir_all`, `fs_write_bytes_atomic`, `fs_write_text_atomic`
- `libpa.trig`: `ftanh`, `flog2`, `fexp2`, `trig_selftest`
- `libpa.string`: `str_utf8_byte_len`, `str_char_count`, `str_codepoints`,
  `str_fold_width`, `str_split_lines`, `str_fuzzy_substring_distance`
- `libpa.time` & `libpa.ui_calendar`: civil-date helpers and delegation
- `libpa.ui_pab` & `libpa.ui_highlight`: inline/download flags, `pab_unpack_text_mono`,
  and single-pass syntax highlighting + line diffing
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pa_lang.build import compile_pa

ROOT = Path(__file__).resolve().parent.parent
STDLIB = ROOT / "pa_lang" / "stdlib"


def _find_pac_mini() -> Path | None:
    env_bin = os.environ.get("PA_NATIVE_BIN")
    if env_bin:
        return Path(env_bin)
    for cand in (
        ROOT.parent / "pa-core" / "dist" / "pac-standalone" / "bin" / "pac_mini",
        ROOT.parent.parent / "pa-core" / "dist" / "pac-standalone" / "bin" / "pac_mini",
    ):
        if cand.exists():
            return cand
    found = shutil.which("pac_mini")
    return Path(found) if found is not None else None


PAC = _find_pac_mini()
_REQUIRES_PAC_MINI = pytest.mark.skipif(
    PAC is None or not PAC.exists(),
    reason="pac_mini (fast backend) not found",
)


def _render_core_pa(out_dir: str) -> str:
    escaped = out_dir.replace("\\", "/")
    return f'''
from libpa.bytes import as_bytes
from libpa.hash import sha1, sha1_hex
from libpa.io import (
    fs_is_dir,
    fs_mkdir_all,
    fs_read_bytes,
    fs_read_text,
    fs_write_bytes_atomic,
    fs_write_text_atomic,
)
from libpa.string import (
    str_char_count,
    str_codepoints,
    str_fold_width,
    str_fuzzy_substring_distance,
    str_split_lines,
    str_utf8_byte_len,
)
from libpa.time import (
    date_days_in_month,
    date_is_leap,
    date_parse_ymd,
    date_to_civil_days,
    date_weekday,
    date_ym_str,
    date_ymd,
    date_ymd_str,
    unix_to_ymd,
)
from libpa.trig import fexp2, flog2, ftanh, trig_selftest
from libpa.ui_highlight import DIFF_MODIFIED, code_hl_build


def _check_hash() -> int:
    h0 = sha1_hex("")
    if h0 != "da39a3ee5e6b4b0d3255bfef95601890afd80709":
        return 1
    h1 = sha1_hex("abc")
    if h1 != "a9993e364706816aba3e25717850c26c9cd0d89d":
        return 2
    raw = sha1("abc")
    if len(raw) != 20:
        return 3
    if int(raw[0]) != 0xA9 or int(raw[19]) != 0x9D:
        return 4
    return 0


def _check_io() -> int:
    nested = "{escaped}/a/b/c"
    if fs_mkdir_all(nested) != 0:
        return 10
    if fs_mkdir_all(nested) != 0 or not fs_is_dir(nested):
        return 11
    tpath = "{escaped}/a/b/c/t.txt"
    if fs_write_text_atomic(tpath, "hello") != 0:
        return 12
    s1 = fs_read_text(tpath)
    if s1 != "hello":
        return 13
    if fs_write_text_atomic(tpath, "world!") != 0:
        return 14
    s2 = fs_read_text(tpath)
    if s2 != "world!":
        return 15
    bpath = "{escaped}/a/b/c/b.bin"
    payload = as_bytes("BIN42")
    if fs_write_bytes_atomic(bpath, payload) != 0:
        return 16
    got = fs_read_bytes(bpath)
    if len(got) != 5 or int(got[0]) != 66 or int(got[4]) != 50:
        return 17
    return 0


def _check_trig() -> int:
    rc = trig_selftest()
    if rc != 0:
        return 20 + rc
    if ftanh(0.0) != 0.0:
        return 21
    t1 = ftanh(1.0)
    if t1 < 0.761594 or t1 > 0.761595:
        return 22
    l2 = flog2(8.0)
    if l2 < 2.999999 or l2 > 3.000001:
        return 23
    e2 = fexp2(10.0)
    if e2 < 1023.999 or e2 > 1024.001:
        return 24
    return 0


def _check_string() -> int:
    if str_utf8_byte_len(65) != 1 or str_utf8_byte_len(228) != 3:
        return 30
    if str_char_count("日本語a") != 4:
        return 31
    cps = str_codepoints("日本語a")
    if len(cps) != 4 or cps[3] != 97:
        return 32
    folded = str_fold_width("ＡＢＣ　１２３")
    if folded != "ABC 123":
        return 33
    lines = str_split_lines("a\\r\\nb\\n")
    if len(lines) != 2 or len(lines[0]) != 1 or int(lines[0][0]) != 97 or len(lines[1]) != 1 or int(lines[1][0]) != 98:
        return 34
    empty_lines = str_split_lines("")
    if len(empty_lines) != 0:
        return 35
    d1 = str_fuzzy_substring_distance("kitten", "xx sitting yy")
    if d1 != 2:
        return 36
    d2 = str_fuzzy_substring_distance("abcdef", "x")
    if d2 != 6:
        return 37
    d3 = str_fuzzy_substring_distance("abcdef", "c")
    if d3 != 5:
        return 38
    return 0


def _check_time() -> int:
    if not date_is_leap(2024) or date_is_leap(2026):
        return 40
    if date_days_in_month(2024, 2) != 29 or date_days_in_month(2026, 13) != 0:
        return 41
    if date_weekday(1970, 1, 1) != 4:
        return 42
    if date_to_civil_days(1970, 1, 1) != 0:
        return 43
    if date_to_civil_days(2026, 3, 5) - date_to_civil_days(2026, 3, 1) != 4:
        return 44
    if date_ymd(2026, 3, 5) != 20260305:
        return 45
    s_ymd = date_ymd_str(20260305)
    if s_ymd != "2026-03-05":
        return 46
    s_ym = date_ym_str(202603)
    if s_ym != "2026-03":
        return 47
    if date_parse_ymd("2026年3月5日") != 20260305:
        return 48
    if date_parse_ymd("2026-02-29") != 0:
        return 49
    if unix_to_ymd(0, 0) != 19700101:
        return 50
    return 0


def _check_hl() -> int:
    cur_src = "def f():\\n    return 1\\n"
    old_src = "def f():\\n    return 0\\n"
    doc = code_hl_build(cur_src, old_src, ".pa")
    if doc.total_lines < 2 or len(doc.spans) == 0:
        return 63
    if doc.lines[1].diff_kind != DIFF_MODIFIED:
        return 64
    return 0


def main() -> int:
    rc = _check_hash()
    if rc != 0:
        print(f"FAIL hash {{rc}}")
        return rc
    rc = _check_io()
    if rc != 0:
        print(f"FAIL io {{rc}}")
        return rc
    rc = _check_trig()
    if rc != 0:
        print(f"FAIL trig {{rc}}")
        return rc
    rc = _check_string()
    if rc != 0:
        print(f"FAIL string {{rc}}")
        return rc
    rc = _check_time()
    if rc != 0:
        print(f"FAIL time {{rc}}")
        return rc
    rc = _check_hl()
    if rc != 0:
        print(f"FAIL hl {{rc}}")
        return rc
    print("OK")
    return 0
'''


def _render_batch1_pa(out_dir: str) -> str:
    escaped = out_dir.replace("\\", "/")
    return f'''
from libpa.bytes import as_bytes
from libpa.hash import sha1, sha1_hex
from libpa.io import (
    fs_is_dir,
    fs_mkdir_all,
    fs_read_bytes,
    fs_read_text,
    fs_write_bytes_atomic,
    fs_write_text_atomic,
)
from libpa.string import (
    str_char_count,
    str_codepoints,
    str_fold_width,
    str_fuzzy_substring_distance,
    str_split_lines,
    str_utf8_byte_len,
)
from libpa.time import (
    date_days_in_month,
    date_is_leap,
    date_parse_ymd,
    date_to_civil_days,
    date_weekday,
    date_ym_str,
    date_ymd,
    date_ymd_str,
    unix_to_ymd,
)
from libpa.trig import fexp2, flog2, ftanh, trig_selftest
from libpa.ui_calendar import (
    cal_days_in_month,
    cal_is_leap,
    cal_parse_ymd,
    cal_weekday,
    cal_ym_str,
    cal_ymd,
    cal_ymd_str,
)
from libpa.ui_highlight import DIFF_MODIFIED, code_hl_build
from libpa.ui_pab import (
    CLIP_FLAG_SCROLL_CHAT,
    CMD_FLAG_INLINE_CODE_TEXT,
    CMD_FLAG_INLINE_START,
    FRAME_FLAG_DOWNLOAD,
    pab_pack_text_style_ex,
    pab_unpack_text_mono,
)


def _check_hash() -> int:
    h0 = sha1_hex("")
    if h0 != "da39a3ee5e6b4b0d3255bfef95601890afd80709":
        return 1
    h1 = sha1_hex("abc")
    if h1 != "a9993e364706816aba3e25717850c26c9cd0d89d":
        return 2
    raw = sha1("abc")
    if len(raw) != 20:
        return 3
    if int(raw[0]) != 0xA9 or int(raw[19]) != 0x9D:
        return 4
    return 0


def _check_io() -> int:
    nested = "{escaped}/a/b/c"
    if fs_mkdir_all(nested) != 0:
        return 10
    if fs_mkdir_all(nested) != 0 or not fs_is_dir(nested):
        return 11
    tpath = "{escaped}/a/b/c/t.txt"
    if fs_write_text_atomic(tpath, "hello") != 0:
        return 12
    s1 = fs_read_text(tpath)
    if s1 != "hello":
        return 13
    if fs_write_text_atomic(tpath, "world!") != 0:
        return 14
    s2 = fs_read_text(tpath)
    if s2 != "world!":
        return 15
    bpath = "{escaped}/a/b/c/b.bin"
    payload = as_bytes("BIN42")
    if fs_write_bytes_atomic(bpath, payload) != 0:
        return 16
    got = fs_read_bytes(bpath)
    if len(got) != 5 or int(got[0]) != 66 or int(got[4]) != 50:
        return 17
    return 0


def _check_trig() -> int:
    rc = trig_selftest()
    if rc != 0:
        return 20 + rc
    if ftanh(0.0) != 0.0:
        return 21
    t1 = ftanh(1.0)
    if t1 < 0.761594 or t1 > 0.761595:
        return 22
    l2 = flog2(8.0)
    if l2 < 2.999999 or l2 > 3.000001:
        return 23
    e2 = fexp2(10.0)
    if e2 < 1023.999 or e2 > 1024.001:
        return 24
    return 0


def _check_string() -> int:
    if str_utf8_byte_len(65) != 1 or str_utf8_byte_len(228) != 3:
        return 30
    if str_char_count("日本語a") != 4:
        return 31
    cps = str_codepoints("日本語a")
    if len(cps) != 4 or cps[3] != 97:
        return 32
    folded = str_fold_width("ＡＢＣ　１２３")
    if folded != "ABC 123":
        return 33
    lines = str_split_lines("a\\r\\nb\\n")
    if len(lines) != 2 or len(lines[0]) != 1 or int(lines[0][0]) != 97 or len(lines[1]) != 1 or int(lines[1][0]) != 98:
        return 34
    empty_lines = str_split_lines("")
    if len(empty_lines) != 0:
        return 35
    d1 = str_fuzzy_substring_distance("kitten", "xx sitting yy")
    if d1 != 2:
        return 36
    d2 = str_fuzzy_substring_distance("abcdef", "x")
    if d2 != 6:
        return 37
    d3 = str_fuzzy_substring_distance("abcdef", "c")
    if d3 != 5:
        return 38
    return 0


def _check_time_and_cal() -> int:
    if not date_is_leap(2024) or date_is_leap(2026):
        return 40
    if date_days_in_month(2024, 2) != 29 or date_days_in_month(2026, 13) != 0:
        return 41
    if date_weekday(1970, 1, 1) != 4:
        return 42
    if date_to_civil_days(1970, 1, 1) != 0:
        return 43
    if date_to_civil_days(2026, 3, 5) - date_to_civil_days(2026, 3, 1) != 4:
        return 44
    if date_ymd(2026, 3, 5) != 20260305:
        return 45
    s_ymd = date_ymd_str(20260305)
    if s_ymd != "2026-03-05":
        return 46
    s_ym = date_ym_str(202603)
    if s_ym != "2026-03":
        return 47
    if date_parse_ymd("2026年3月5日") != 20260305:
        return 48
    if date_parse_ymd("2026-02-29") != 0:
        return 49
    if unix_to_ymd(0, 0) != 19700101:
        return 50
    if not cal_is_leap(2024) or cal_days_in_month(2024, 2) != 29:
        return 51
    if cal_weekday(1970, 1, 1) != 4 or cal_ymd(2026, 3, 5) != 20260305:
        return 52
    c_ymd = cal_ymd_str(20260305)
    c_ym = cal_ym_str(202603)
    if c_ymd != "2026-03-05" or c_ym != "2026-03" or cal_parse_ymd("2026/3/5") != 20260305:
        return 53
    return 0


def _check_ui() -> int:
    if FRAME_FLAG_DOWNLOAD != 256 or CLIP_FLAG_SCROLL_CHAT != 1:
        return 60
    if CMD_FLAG_INLINE_START != 1 or CMD_FLAG_INLINE_CODE_TEXT != 5:
        return 61
    st_mono = pab_pack_text_style_ex(tier=1, weight=0, align=0, mono=1)
    st_prop = pab_pack_text_style_ex(tier=1, weight=0, align=0, mono=0)
    if not pab_unpack_text_mono(st_mono) or pab_unpack_text_mono(st_prop):
        return 62
    cur_src = "def f():\\n    return 1\\n"
    old_src = "def f():\\n    return 0\\n"
    doc = code_hl_build(cur_src, old_src, ".pa")
    if doc.total_lines < 2 or len(doc.spans) == 0:
        return 63
    if doc.lines[1].diff_kind != DIFF_MODIFIED:
        return 64
    return 0


def main() -> int:
    rc = _check_hash()
    if rc != 0:
        print(f"FAIL hash {{rc}}")
        return rc
    rc = _check_io()
    if rc != 0:
        print(f"FAIL io {{rc}}")
        return rc
    rc = _check_trig()
    if rc != 0:
        print(f"FAIL trig {{rc}}")
        return rc
    rc = _check_string()
    if rc != 0:
        print(f"FAIL string {{rc}}")
        return rc
    rc = _check_time_and_cal()
    if rc != 0:
        print(f"FAIL time {{rc}}")
        return rc
    rc = _check_ui()
    if rc != 0:
        print(f"FAIL ui {{rc}}")
        return rc
    print("OK")
    return 0
'''


def test_libpa_batch1_llvm(tmp_path: Path) -> None:
    out_dir = tmp_path / "io_llvm"
    src = tmp_path / "batch1_llvm.pa"
    src.write_text(_render_core_pa(str(out_dir)).lstrip(), encoding="utf-8")
    exe = str(tmp_path / ("batch1_llvm.exe" if sys.platform == "win32" else "batch1_llvm"))
    built = compile_pa(str(src), out=exe, mode="dev")
    res = subprocess.run([built], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert res.returncode == 0, f"rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}"
    assert res.stdout.strip() == "OK"


@_REQUIRES_PAC_MINI
def test_libpa_batch1_fast(tmp_path: Path) -> None:
    assert PAC is not None
    out_dir = tmp_path / "io_fast"
    src = tmp_path / "batch1_fast.pa"
    src.write_text(_render_batch1_pa(str(out_dir)).lstrip(), encoding="utf-8")
    exe = tmp_path / "batch1_fast"
    b = subprocess.run(
        [str(PAC), "build", "--backend", "fast", "--stdlib", str(STDLIB), str(src), "-o", str(exe)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert b.returncode == 0, f"fast build failed:\nstdout={b.stdout}\nstderr={b.stderr}"
    res = subprocess.run([str(exe)], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert res.returncode == 0, f"rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}"
    assert res.stdout.strip() == "OK"
