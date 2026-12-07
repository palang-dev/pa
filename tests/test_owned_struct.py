"""Tests for Phase 1 RAII @structs owning Vec, String, Map, StrBuf, and nested owned @structs."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from pa_lang.build import compile_pa
from pa_lang.validator import check_source


def _run_pa(tmp_path: Path, src: str, name: str = "prog") -> str:
    p = tmp_path / f"{name}.pa"
    p.write_text(src, encoding="utf-8")
    exe = compile_pa(str(p), out=str(tmp_path / name), mode="dev")
    res = subprocess.run([str(exe)], capture_output=True, text=True, encoding="utf-8", check=True)
    return res.stdout.strip()


def test_owned_struct_vec_map_strbuf_end_to_end(tmp_path: Path) -> None:
    out = _run_pa(
        tmp_path,
        """
from libpa.map import map_str_int
from libpa.string import sb_new, sb_push, sb_push_int, sb_view

@struct
class Item:
    k: int
    v: int

@struct
class CompilerCtx:
    items: Vec[Item]
    nums: Vec[int]
    symtab: Map[str_view, int]
    out: StrBuf
    label: String
    count: int

def record_entry(ctx, name, val) -> void:
    ctx.items.append(Item(k=ctx.count, v=val))
    ctx.nums.append(val)
    ctx.symtab.set(name, val)
    sb_push(mut(ctx.out), name)
    sb_push(mut(ctx.out), "=")
    sb_push_int(mut(ctx.out), val)
    sb_push(mut(ctx.out), ";")
    ctx.count = ctx.count + 1

def summarize(ctx) -> int:
    total = 0
    for it in ctx.items:
        total = total + it.v
    return total + ctx.symtab["beta"]

def main() -> int:
    ctx = CompilerCtx(
        items=[],
        nums=[0] * 0,
        symtab=map_str_int(),
        out=sb_new(64),
        label="ctx:" + "v1",
        count=0,
    )
    record_entry(ctx=mut(ctx), name="alpha", val=10)
    record_entry(ctx=mut(ctx), name="beta", val=25)
    print(summarize(ctx))
    print(sb_view(ctx.out))
    print(ctx.label)
    print(len(ctx.nums))
    return 0
""",
    )
    assert out.splitlines() == ["60", "alpha=10;beta=25;", "ctx:v1", "2"]


def test_owned_struct_nested_loop_reassign_and_vec_deep_copy(tmp_path: Path) -> None:
    out = _run_pa(
        tmp_path,
        """
from libpa.string import sb_new, sb_push, sb_view

@struct
class Inner:
    buf: StrBuf
    nums: Vec[int]

@struct
class Outer:
    inner: Inner
    tag: int

def push_outer(o, x) -> void:
    o.inner.nums.append(x)
    sb_push(mut(o.inner.buf), "x")

def main() -> int:
    seed = [0] * 0
    seed.append(7)
    o = Outer(inner=Inner(buf=sb_new(16), nums=seed), tag=1)
    push_outer(mut(o), 9)
    # seed must remain independent (value-copy semantics for Vec)
    print(len(seed))
    print(len(o.inner.nums))
    print(sb_view(o.inner.buf))

    # Re-assigning owned struct in a loop must free prior fields without leaking or crashing
    last_len = 0
    for i in range(50):
        o = Outer(inner=Inner(buf=sb_new(16), nums=[]), tag=i)
        push_outer(mut(o), i)
        last_len = len(o.inner.nums) + o.tag
    print(last_len)
    return 0
""",
    )
    assert out.splitlines() == ["1", "2", "x", "50"]


def test_owned_struct_shared_longjmp_fault_unwinds_cleanly(tmp_path: Path) -> None:
    src = """
from libpa.map import map_str_int
from libpa.string import sb_new, sb_push

@struct
class WorkCtx:
    nums: Vec[int]
    symtab: Map[str_view, int]
    out: StrBuf

@export
def trigger_or_sum(idx: int) -> int:
    ctx = WorkCtx(nums=[], symtab=map_str_int(), out=sb_new(64))
    ctx.nums.append(11)
    ctx.nums.append(22)
    ctx.symtab.set("k", 5)
    sb_push(mut(ctx.out), "hello")
    return ctx.nums[idx] + ctx.symtab["k"]
"""
    p = tmp_path / "owned_unwind.pa"
    p.write_text(src, encoding="utf-8")
    ext = ".pyd" if sys.platform == "win32" else ".so"
    so_path = compile_pa(str(p), out=str(tmp_path / f"owned_unwind{ext}"), mode="dev", shared=True)
    spec = importlib.util.spec_from_file_location("owned_unwind", str(so_path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    assert mod.trigger_or_sum(1) == 27
    with pytest.raises(RuntimeError, match="IndexError"):
        mod.trigger_or_sum(99)
    # Must remain healthy after TLS RAII unwind
    assert mod.trigger_or_sum(0) == 16


def test_owned_struct_static_safety_rules() -> None:
    # 1. Missing mut(ctx) when callee calls ctx.nums.append() -> PA_E050
    s_mut = (
        "@struct\nclass C:\n    nums: Vec[int]\n\n"
        "def add(c, x) -> void:\n    c.nums.append(x)\n\n"
        "def main() -> int:\n    c = C(nums=[])\n    add(c, 1)\n    return len(c.nums)\n"
    )
    assert any(d.code == "PA_E050" for d in check_source(s_mut, "mut.pa"))

    # 2. Aliasing owned struct or extracting/passing existing HandleT -> PA_E070
    s_alias = (
        "from libpa.map import map_str_int\n\n"
        "@struct\nclass C:\n    m: Map[str_view, int]\n\n"
        "def f() -> int:\n"
        "    c1 = C(m=map_str_int())\n"
        "    c2 = c1\n"
        "    m_ext = c1.m\n"
        "    m_loc = map_str_int()\n"
        "    c3 = C(m=m_loc)\n"
        "    return len(c1.m) + len(c2.m) + len(m_ext) + len(c3.m)\n"
    )
    e070 = [d for d in check_source(s_alias, "alias.pa") if d.code == "PA_E070"]
    assert len(e070) >= 3

    # 3. Returning borrowed param or extracted field of owned struct -> PA_E070
    s_ret = (
        "@struct\nclass Inner:\n    nums: Vec[int]\n\n"
        "@struct\nclass Outer:\n    inner: Inner\n\n"
        "def bad_param(c) -> Inner:\n    return c\n\n"
        "def bad_field(o) -> Inner:\n    return o.inner\n\n"
        "def main() -> int:\n"
        "    x = Inner(nums=[])\n"
        "    y = Outer(inner=Inner(nums=[]))\n"
        "    a = bad_param(x)\n"
        "    b = bad_field(y)\n"
        "    return len(a.nums) + len(b.nums)\n"
    )
    e070_ret = [d for d in check_source(s_ret, "ret.pa") if d.code == "PA_E070"]
    assert len(e070_ret) >= 2

    # 4. Vec / list of owned struct -> PA_E031
    s_vec = (
        "@struct\nclass C:\n    nums: Vec[int]\n\n"
        "@struct\nclass Bad:\n    cs: Vec[C]\n\n"
        "def f() -> int:\n    return 0\n"
    )
    assert any(d.code == "PA_E031" for d in check_source(s_vec, "vec.pa"))

    # 5. Unbound owned struct temp & temp String into str_view field -> PA_E072
    s_temp = (
        "@struct\nclass C:\n    nums: Vec[int]\n\n"
        "@struct\nclass V:\n    s: str_view\n\n"
        "def use_c(c) -> int:\n    return len(c.nums)\n\n"
        "def f() -> int:\n"
        "    v = V(s=\"hi\" + \"!\")\n"
        "    return use_c(C(nums=[])) + len(v.s)\n"
    )
    e072 = [d for d in check_source(s_temp, "temp.pa") if d.code == "PA_E072"]
    assert len(e072) == 2

    # 6. Escaping view over local owned struct field -> PA_E040
    s_esc = (
        "from libpa.string import sb_new, sb_push, sb_view\n\n"
        "@struct\nclass C:\n    out: StrBuf\n\n"
        "def bad() -> str_view:\n"
        "    c = C(out=sb_new(16))\n"
        "    sb_push(mut(c.out), \"hi\")\n"
        "    return sb_view(c.out)\n"
    )
    assert any(d.code == "PA_E040" for d in check_source(s_esc, "esc.pa"))

    # 7. View invalidation on owned struct field mutation -> PA_E041
    s_inv = (
        "@struct\nclass C:\n    nums: Vec[int]\n\n"
        "def bad() -> int:\n"
        "    c = C(nums=[])\n"
        "    c.nums.append(1)\n"
        "    s = span(c.nums, 0, 1)\n"
        "    c.nums.append(2)\n"
        "    return s[0]\n"
    )
    assert any(d.code == "PA_E041" for d in check_source(s_inv, "inv.pa"))

    # 8. Unbound call returning owned struct -> PA_E072
    s_unbound_ret = (
        "@struct\nclass C:\n    nums: Vec[int]\n\n"
        "def mk() -> C:\n    return C(nums=[])\n\n"
        "def use_c(c) -> int:\n    return len(c.nums)\n\n"
        "def main() -> int:\n    return use_c(mk())\n"
    )
    assert any(d.code == "PA_E072" for d in check_source(s_unbound_ret, "unbound.pa"))


def test_owned_struct_phase2_return_move_out_and_forwarding(tmp_path: Path) -> None:
    out = _run_pa(
        tmp_path,
        """
from libpa.map import map_str_int
from libpa.string import sb_new, sb_push, sb_view

@struct
class Inner:
    nums: Vec[int]
    out: StrBuf

@struct
class Outer:
    inner: Inner
    symtab: Map[str_view, int]
    tag: int

def make_inner_branch(flag) -> Inner:
    ctx = Inner(nums=[], out=sb_new(32))
    if flag:
        ctx.nums.append(10)
        sb_push(mut(ctx.out), "yes")
        return ctx
    ctx.nums.append(20)
    ctx.nums.append(30)
    sb_push(mut(ctx.out), "no")
    return ctx

def make_inner_inline() -> Inner:
    return Inner(nums=[0] * 0, out=sb_new(16))

def forward_inner(flag) -> Inner:
    return make_inner_branch(flag)

def make_outer(tag) -> Outer:
    return Outer(inner=forward_inner(tag > 0), symtab=map_str_int(), tag=tag)

def main() -> int:
    a = make_inner_branch(True)
    b = make_inner_inline()
    b.nums.append(7)
    o = make_outer(0)
    o.symtab.set("k", 99)
    print(a.nums[0])
    print(sb_view(a.out))
    print(b.nums[0])
    print(len(o.inner.nums))
    print(sb_view(o.inner.out))
    print(o.symtab["k"])

    # Loop reassignment from returning factory must not leak or double-free
    acc = 0
    for i in range(40):
        o = make_outer(i)
        acc = acc + o.inner.nums[0]
    print(acc)
    return 0
""",
    )
    assert out.splitlines() == ["10", "yes", "7", "2", "no", "99", "410"]

