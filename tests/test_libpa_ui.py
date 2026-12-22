"""Verification & performance benchmark suite for `libpa.ui` (zero-libc PAB1 UI library)."""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STDLIB = ROOT / "pa_lang" / "stdlib"
UI_DIR = STDLIB / "libpa"


def _find_pac_mini() -> Path | None:
    """Locate the `pac_mini` (fast backend) driver, or return None when unavailable."""
    env_bin = os.environ.get("PA_NATIVE_BIN")
    if env_bin:
        return Path(env_bin)
    candidates = (
        ROOT.parent / "pa-core" / "dist" / "pac-standalone" / "bin" / "pac_mini",
        ROOT.parent.parent / "pa-core" / "dist" / "pac-standalone" / "bin" / "pac_mini",
    )
    for cand in candidates:
        if cand.exists():
            return cand
    found = shutil.which("pac_mini")
    return Path(found) if found is not None else None


PAC = _find_pac_mini()
_REQUIRES_PAC_MINI = pytest.mark.skipif(PAC is None or not PAC.exists(), reason="pac_mini (fast backend) not found")


def test_libpa_ui_pai_index() -> None:
    """`libpa/UI_INDEX.pai` must exist and declare every public `libpa.ui` symbol (no pac_mini needed)."""
    pai = UI_DIR / "UI_INDEX.pai"
    assert pai.exists(), "missing libpa/UI_INDEX.pai"
    txt = pai.read_text(encoding="utf-8")
    for sym in (
        "ui_card",
        "ui_bubble",
        "ui_chip",
        "ui_button",
        "ui_sidebar_item",
        "ui_input",
        "ui_table",
        "ui_modal_frame",
        "ui_banner",
        "ui_tab",
        "ui_calendar",
        "code_hl_build",
        "md_render_pooled",
        "iconpack_open",
    ):
        assert sym in txt, f"missing {sym} in libpa/UI_INDEX.pai"


@_REQUIRES_PAC_MINI
def test_libpa_ui_check() -> None:
    """Every `libpa.ui_*` module must pass `pac_mini check` with 0 errors and 0 warnings."""
    assert PAC is not None and PAC.exists(), f"missing pac_mini at {PAC}"
    for name in ("ui_tokens.pa", "ui_pab.pa", "ui_layout.pa", "ui_primitives.pa", "ui_components.pa", "ui_calendar.pa", "ui_highlight.pa", "ui_markdown.pa", "pab_icon.pa", "ui.pa"):
        res = subprocess.run(
            [str(PAC), "check", "--stdlib", str(STDLIB), str(UI_DIR / name)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert res.returncode == 0, f"check failed for {name}: {res.stdout}\n{res.stderr}"
        assert '"errors":0' in res.stdout, f"errors in {name}: {res.stdout}"
        assert '"warnings":0' in res.stdout, f"warnings in {name}: {res.stdout}"


@_REQUIRES_PAC_MINI
def test_libpa_ui_components_zero_libc_and_latency(tmp_path: Path) -> None:
    """Compile a full showcase frame using every `libpa.ui` component, verify PAB1 binary & latency."""
    src = tmp_path / "ui_showcase.pa"
    exe = tmp_path / "ui_showcase"
    out_frame = tmp_path / "frame.pab1"
    src.write_text(
        f"""
from libpa.io import fs_write_text
from libpa.string import sb_new, sb_to_str
from libpa.time import now_ns
from libpa.ui_components import (
    UiSidebarMeta,
    ui_badge,
    ui_banner,
    ui_bubble,
    ui_bubble_width,
    ui_button,
    ui_callout,
    ui_card,
    ui_card_titled,
    ui_chip,
    ui_chip_width,
    ui_icon_button,
    ui_input,
    ui_input_capsule,
    ui_modal_frame,
    ui_sidebar_header,
    ui_sidebar_item,
    ui_tab,
    ui_table,
)
from libpa.ui_layout import HitRegion, Rect, hit_test, rect_make
from libpa.ui_pab import (
    ALIGN_LEFT,
    ALIGN_RIGHT,
    BP_EXPANDED,
    db_clear,
    db_finish_into,
    db_new,
    db_reset,
)
from libpa.ui_primitives import ui_divider_h, ui_scrollbar
from libpa.ui_tokens import (
    UI_BG_CANVAS,
    UI_BTN_DANGER,
    UI_BTN_PRIMARY,
    UI_BTN_SECONDARY,
    UI_BUBBLE_USER,
    UI_H_CHIP,
    UI_H_HEADER,
    UI_H_MD,
    UI_H_SM,
    UI_RADIUS_LG,
    UI_RADIUS_XL,
    UI_SPACE_2,
    UI_SPACE_3,
    UI_SPACE_4,
    UI_SUCCESS,
    UI_SURFACE_ELEVATED,
    UI_SURFACE_OUTLINED,
    UI_TONE_ACCENT,
    UI_TONE_SUCCESS,
    UI_TONE_VIOLET,
    UI_TONE_WARNING,
)

def render_showcase(b, hits, scratch, out_sb, show_modal) -> int:
    hits.clear()
    db_reset(mut(b))
    db_clear(mut(b), UI_BG_CANVAS)

    # Sidebar
    ui_sidebar_header(b=mut(b), r=rect_make(0, 0, 240, UI_H_HEADER), title="Pa Workspace", title_left_pad=UI_SPACE_4, scratch_sb=mut(scratch))
    clip = rect_make(0, UI_H_HEADER, 240, 700)
    m0 = UiSidebarMeta(dot_color=UI_SUCCESS, active=1, unread=1, right_pad=0, action=10, param=0)
    ui_sidebar_item(b=mut(b), hits=mut(hits), clip_r=clip, r=rect_make(8, 56, 224, UI_H_MD), title="Design System", meta=m0, scratch_sb=mut(scratch))

    # Cards & Callout
    body1 = ui_card(b=mut(b), r=rect_make(260, 16, 480, 92), surface_kind=UI_SURFACE_OUTLINED, radius=UI_RADIUS_LG)
    _ = ui_card_titled(b=mut(b), r=rect_make(260, 120, 480, 120), surface_kind=UI_SURFACE_ELEVATED, title="System Metrics", scratch_sb=mut(scratch))
    _ = ui_callout(b=mut(b), r=rect_make(260, 252, 480, 56), tone=UI_TONE_VIOLET)

    # Bubble, Chips, Badges, Buttons, Tabs
    bw = ui_bubble_width("Hello from libpa.ui!", 480, 70)
    _ = ui_bubble(b=mut(b), r=rect_make(740 - bw, 320, bw, 44), role=UI_BUBBLE_USER)
    cw = ui_chip_width("RAG: ON", UI_SPACE_2)
    ui_chip(b=mut(b), hits=mut(hits), r=rect_make(body1.x, body1.y, cw, UI_H_CHIP), label="RAG: ON", tone=UI_TONE_SUCCESS, action=20, param=1)
    ui_badge(b=mut(b), r=rect_make(body1.x + cw + UI_SPACE_2, body1.y, 72, UI_H_CHIP), label="v2.0", tone=UI_TONE_ACCENT)
    ui_button(b=mut(b), hits=mut(hits), r=rect_make(260, 380, 88, UI_H_MD), label="Deploy", variant=UI_BTN_PRIMARY, action=30, param=0)
    ui_button(b=mut(b), hits=mut(hits), r=rect_make(356, 380, 88, UI_H_MD), label="Cancel", variant=UI_BTN_SECONDARY, action=31, param=0)
    ui_icon_button(b=mut(b), hits=mut(hits), r=rect_make(452, 380, 32, UI_H_MD), glyph="+", variant=UI_BTN_DANGER, action=32, param=0)
    ui_tab(b=mut(b), hits=mut(hits), r=rect_make(492, 380, 84, UI_H_SM), label="Overview", active=1, action=40, param=0)
    ui_tab(b=mut(b), hits=mut(hits), r=rect_make(582, 380, 84, UI_H_SM), label="Logs", active=0, action=40, param=1)

    # Input & Capsule & Banner
    ui_input(b=mut(b), r=rect_make(260, 424, 320, 38), placeholder="Search tokens...", mode=1, multiline=0, focus=0, submit_action=1)
    _ = ui_input_capsule(b=mut(b), r=rect_make(260, 472, 480, 64), radius=UI_RADIUS_XL)
    _ = ui_banner(b=mut(b), r=rect_make(260, 548, 480, 32), text="Zero-libc compile-time tokens active", tone=UI_TONE_WARNING, scratch_sb=mut(scratch))

    # Data Table
    hdrs = ["Service", "Latency", "Status"]
    rows = ["pa-console", "0.22 ms", "OK", "pa-ragd", "0.41 ms", "OK", "pa-server", "0.18 ms", "OK"]
    wts = [3, 2, 1]
    als = [ALIGN_LEFT, ALIGN_RIGHT, ALIGN_RIGHT]
    _ = ui_table(b=mut(b), r=rect_make(760, 16, 480, 220), headers=hdrs, rows_flat=rows, weights=wts, aligns=als, scratch_sb=mut(scratch))
    ui_divider_h(b=mut(b), x=760, y=248, w=480)
    ui_scrollbar(b=mut(b), box=rect_make(760, 260, 480, 200), scroll=40, content_h=800, view_h=200)

    if show_modal != 0:
        _ = ui_modal_frame(b=mut(b), hits=mut(hits), lw=1280, lh=800, r=rect_make(280, 120, 720, 560), title="Settings", close_action=99)

    db_finish_into(
        b=b, out=mut(out_sb), bp=BP_EXPANDED, font_mode=0, frame_flags=0,
        lw=1280, lh=800, dpi=1000, seq=1, solve_us=0, query_us=0, bg_argb=UI_BG_CANVAS,
    )
    return b.cmd_count

def main() -> int:
    b = db_new(256, 2048)
    hits = [HitRegion(id=0, action=0, param=0, x=0, y=0, w=0, h=0)] * 0
    scratch = sb_new(128)
    out_sb = sb_new(8192)

    cmds = render_showcase(b=mut(b), hits=mut(hits), scratch=mut(scratch), out_sb=mut(out_sb), show_modal=0)
    if cmds < 40:
        return 11
    # Verify hit tests on sidebar item and primary button
    hi_sb = hit_test(hits, 40, 66)
    if hi_sb < 0 or hits[hi_sb].action != 10:
        return 12
    hi_btn = hit_test(hits, 280, 390)
    if hi_btn < 0 or hits[hi_btn].action != 30:
        return 13

    # Write one serialized PAB1 frame for Python binary validation
    frame_str = sb_to_str(out_sb)
    if fs_write_text("{out_frame}", frame_str) != 0:
        return 14

    # Benchmark 500 consecutive full frames (zero-alloc reuse via db_reset)
    t0 = now_ns()
    for it in range(500):
        _ = render_showcase(b=mut(b), hits=mut(hits), scratch=mut(scratch), out_sb=mut(out_sb), show_modal=1 if (it & 7) == 0 else 0)
    dt_us = (now_ns() - t0) // 1000
    avg_us = dt_us // 500
    print(avg_us)
    if avg_us > 1000:
        return 15
    return 0
""",
        encoding="utf-8",
    )
    res = subprocess.run(
        [str(PAC), "build", "--backend", "fast", "--stdlib", str(STDLIB), "-o", str(exe), str(src)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, f"build failed:\n{res.stdout}\n{res.stderr}"

    # Verify zero-libc static binary (ldd is Linux-only; skip the probe elsewhere)
    if shutil.which("ldd") is not None:
        ldd = subprocess.run(["ldd", str(exe)], capture_output=True, text=True)
        combined = ldd.stdout + ldd.stderr
        assert "not a dynamic executable" in combined or "statically linked" in combined, combined

    # Run benchmark + self-assertions
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, f"showcase failed (rc={run.returncode}): {run.stdout}\n{run.stderr}"
    avg_us = int(run.stdout.strip().splitlines()[-1])
    assert avg_us < 1000, f"frame too slow: {avg_us} us"

    # Inspect serialized PAB1 frame header
    raw = out_frame.read_bytes()
    assert len(raw) >= 64
    magic, ver, bp, fmode, fflags = struct.unpack_from("<4sBBBB", raw, 0)
    assert magic == b"PAB1"
    assert ver == 1
    assert bp == 2
    lw, lh, dpi, seq, cmd_cnt, str_cnt, tbl_off, blob_off, blob_len = struct.unpack_from("<iiiiiiiii", raw, 8)
    assert (lw, lh) == (1280, 800)
    assert cmd_cnt >= 40
    assert tbl_off == 64 + cmd_cnt * 32
    assert blob_off == tbl_off + str_cnt * 8
    assert blob_off + blob_len == len(raw)


@_REQUIRES_PAC_MINI
def test_libpa_ui_calendar(tmp_path: Path) -> None:
    """ui_calendar: date helpers, grid layout (Sunday first), hits, month/year nav, range picking."""
    src = tmp_path / "cal.pa"
    exe = tmp_path / "cal"
    src.write_text(
        """
from libpa.ui_calendar import (
    CAL_DAYS, CAL_MONTHS, CAL_NAV_MODE, CAL_NAV_NEXT, CAL_NAV_PREV, CalView,
    cal_days_in_month, cal_nav, cal_parse_ymd, cal_pick, cal_range_add, cal_view, cal_weekday,
    cal_ym_str, cal_ymd_str, ui_calendar,
)
from libpa.ui_layout import HitRegion, hit_test, rect_make
from libpa.ui_pab import db_new


def check(cond, code) -> int:
    if not cond:
        print(f"fail {code}")
        return 1
    return 0


def t_helpers() -> int:
    bad = 0
    bad = bad + check(cal_days_in_month(2024, 2) == 29 and cal_days_in_month(1900, 2) == 28 and cal_days_in_month(2000, 2) == 29, 1)
    bad = bad + check(cal_weekday(2026, 3, 1) == 0 and cal_weekday(2026, 12, 19) == 6 and cal_weekday(2000, 1, 1) == 6, 2)
    bad = bad + check(cal_parse_ymd("2026-03-05") == 20260305 and cal_parse_ymd("2026/3/5") == 20260305, 3)
    bad = bad + check(cal_parse_ymd("2026年3月5日") == 20260305 and cal_parse_ymd("2026.03.05") == 20260305, 4)
    bad = bad + check(cal_parse_ymd("2026-02-30") == 0 and cal_parse_ymd("26-3-5") == 0 and cal_parse_ymd("2026-03-05x") == 0, 5)
    s1 = cal_ymd_str(20260305)
    s2 = cal_ym_str(202603)
    bad = bad + check(s1 == "2026-03-05" and s2 == "2026-03", 6)
    return bad


def t_grid() -> int:
    bad = 0
    cv = cal_view(year=2026, month=3, today=20260310, act_nav=41, act_pick=42)
    b = db_new(256, 1024)
    hits: Vec[HitRegion] = []
    ui_calendar(b=mut(b), hits=mut(hits), r=rect_make(x=100, y=50, w=0, h=0), cv=cv)
    # 2026-03-01 is a Sunday: first cell (x 113.., y 50+8+34+22) is the 1st
    h = hit_test(hits, 120, 120)
    bad = bad + check(h >= 0 and hits[h].action == 42 and hits[h].param == 20260301, 7)
    # last cell of row 6 spills into April
    h = hit_test(hits, 113 + 6 * 34 + 5, 114 + 5 * 30 + 5)
    bad = bad + check(h >= 0 and hits[h].param == 20260411, 8)
    cv.week_start = 1
    hits3: Vec[HitRegion] = []
    ui_calendar(b=mut(b), hits=mut(hits3), r=rect_make(x=0, y=0, w=0, h=0), cv=cv)
    h = hit_test(hits3, 20, 70)
    bad = bad + check(h >= 0 and hits3[h].param == 20260223, 18)
    return bad


def t_nav() -> int:
    bad = 0
    cv = cal_view(year=2026, month=3, today=20260310, act_nav=41, act_pick=42)
    b = db_new(256, 1024)
    cal_nav(cv=mut(cv), param=CAL_NAV_PREV)
    bad = bad + check(cv.year == 2026 and cv.month == 2, 9)
    cal_nav(cv=mut(cv), param=CAL_NAV_PREV)
    cal_nav(cv=mut(cv), param=CAL_NAV_PREV)
    bad = bad + check(cv.year == 2025 and cv.month == 12, 10)
    cal_nav(cv=mut(cv), param=CAL_NAV_MODE)
    cal_nav(cv=mut(cv), param=CAL_NAV_NEXT)
    bad = bad + check(cv.mode == CAL_MONTHS and cv.year == 2026, 11)
    hits2: Vec[HitRegion] = []
    ui_calendar(b=mut(b), hits=mut(hits2), r=rect_make(x=0, y=0, w=0, h=0), cv=cv)
    h = hit_test(hits2, 20, 60)
    bad = bad + check(h >= 0 and hits2[h].param == 202601, 12)
    v = cal_pick(cv=mut(cv), param=202607)
    bad = bad + check(v == 0 and cv.mode == CAL_DAYS and cv.month == 7, 13)
    cv.mode = CAL_MONTHS
    cv.months_pick = 1
    bad = bad + check(cal_pick(cv=mut(cv), param=202605) == 202605, 14)
    bad = bad + check(not cal_range_add(cv=mut(cv), v=20260310), 15)
    bad = bad + check(cal_range_add(cv=mut(cv), v=20260302) and cv.sel_a == 20260302 and cv.sel_b == 20260310, 16)
    bad = bad + check(not cal_range_add(cv=mut(cv), v=20260401) and cv.sel_a == 20260401 and cv.sel_b == 0, 17)
    return bad


def main() -> int:
    bad = t_helpers() + t_grid() + t_nav()
    if bad == 0:
        print("ok")
    return bad
""",
        encoding="utf-8",
    )
    res = subprocess.run(
        [str(PAC), "build", "--backend", "fast", "--stdlib", str(STDLIB), "-o", str(exe), str(src)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, f"build failed:\n{res.stdout}\n{res.stderr}"
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0 and run.stdout.strip().endswith("ok"), run.stdout + run.stderr
