"""Tripwire: fast-backend machine code for ct_eq / secure_zero must stay branch-free-on-data / not elided.

The fast backend has no dead-store elimination today. If a future optimisation pass deletes the
secure_zero loop or turns ct_eq into an early-exit compare, this test fails and the codegen must be
re-inspected (see libpa/crypto.pa). Needs binutils `objdump`; skipped otherwise.
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import struct
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
PAC = pathlib.Path(os.environ.get("PA_NATIVE_BIN", ROOT.parent / "pa-core/dist/pac-standalone/bin/pac_mini"))
pytestmark = pytest.mark.skipif(not PAC.exists() or shutil.which("objdump") is None, reason="pac_mini/objdump missing")

PROBE = """
from libpa.crypto import ct_eq, secure_zero

def main() -> int:
    a = [u8(1)] * 32
    b = [u8(1)] * 32
    r = 0
    if ct_eq(a, b):
        r = 1
    k = [u8(7)] * 32
    secure_zero(mut(k))
    return r
"""


CALL = re.compile(r"call 0x([0-9a-f]+)")


def _disasm(exe: pathlib.Path):
    """Flat list of (addr, instruction) over the executable segment, starting at the ELF entry."""
    data = exe.read_bytes()
    entry = struct.unpack_from("<Q", data, 24)[0]
    phoff = struct.unpack_from("<Q", data, 32)[0]
    phentsize, phnum = struct.unpack_from("<HH", data, 54)
    code_end = 0
    for i in range(phnum):
        p_type, p_flags = struct.unpack_from("<II", data, phoff + i * phentsize)
        if p_type == 1 and p_flags & 1:
            code_end = struct.unpack_from("<Q", data, phoff + i * phentsize + 32)[0]
    out = subprocess.run(["objdump", "-D", "-b", "binary", "-mi386:x86-64", "-M", "intel",
                          f"--start-address={entry & 0xFFF}", f"--stop-address={code_end}", str(exe)],
                         capture_output=True, text=True, check=True).stdout
    ins = []
    for ln in out.splitlines():
        m = re.match(r"\s*([0-9a-f]+):\t[0-9a-f ]+?\s*\t(.*)", ln)
        if m:
            ins.append((int(m[1], 16), re.sub(r"\s+", " ", m[2]).strip()))
    return ins


def _body(ins, start):
    """Instructions from `start` up to and including the first ret."""
    idx = next(k for k, (a, _) in enumerate(ins) if a == start)
    out = []
    for a, i in ins[idx:]:
        out.append((a, i))
        if i == "ret":
            break
    return out


def _build(tmp_path, src_text):
    src = tmp_path / "p.pa"
    src.write_text(src_text)
    exe = tmp_path / "p"
    r = subprocess.run([str(PAC), "build", "--backend", "fast", "--stdlib", str(ROOT / "pa_lang/stdlib"),
                        "-o", str(exe), str(src)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    ins = _disasm(exe)
    main = next(int(m[1], 16) for _, i in ins if (m := CALL.match(i)))  # entry stub calls main first
    # main may span several `ret`-free blocks; take its full extent up to the next prologue
    idx = next(k for k, (a, _) in enumerate(ins) if a == main)
    end = next((k for k in range(idx + 1, len(ins)) if ins[k][1] == "push rbp"), len(ins))
    callees = [int(m[1], 16) for _, i in ins[idx:end] if (m := CALL.match(i))]
    return ins, callees


def _check_ct_eq(ins, callees) -> None:
    """Among main's callees: an xor/or accumulate loop ending in setcc, with no jump/call/ret between xor and or."""
    found = []
    for c in callees:
        ops = [i for _, i in _body_to_epilogue(ins, c)]
        if any(i.startswith("xor r") and "," in i for i in ops) and any(i.startswith("or r") for i in ops):
            found.append(ops)
    assert len(found) == 1, f"ct_eq (xor/or accumulate) not found among main's callees ({len(found)})"
    ops = found[0]
    last_or = max(j for j, x in enumerate(ops) if x.startswith("or r"))
    ix = max(k for k, x in enumerate(ops[:last_or]) if x.startswith("xor r") and "," in x)
    bad = [i for i in ops[ix:last_or + 1] if i.startswith(("j", "ret", "call"))]
    assert not bad, f"data-dependent control flow in ct_eq: {bad}"
    assert any(i.startswith(("sete", "setz")) for i in ops[last_or:]), "ct_eq result not produced by setcc"


def _body_to_epilogue(ins, start):
    """Whole function: from `start` to the next function prologue (the code has several `ret`s)."""
    idx = next(k for k, (a, _) in enumerate(ins) if a == start)
    end = next((k for k in range(idx + 1, len(ins)) if ins[k][1] == "push rbp"), len(ins))
    return ins[idx:end]


def _check_secure_zero(ins, callees) -> None:
    """Among main's callees: a small loop (backward jmp) calling a helper that does a byte store."""
    for c in callees:
        body = _body_to_epilogue(ins, c)
        loops = any(i.startswith("jmp 0x") and int(i.split("0x")[1], 16) < a for a, i in body)
        stores = any((m := CALL.match(i)) and
                     any("mov BYTE PTR [rax],dl" in x for _, x in _body(ins, int(m[1], 16)))
                     for _, i in body)
        if loops and stores and len(body) < 60:
            return
    raise AssertionError("no byte-store loop among main's callees (secure_zero elided?)")


def test_ct_eq_and_secure_zero_codegen(tmp_path):
    ins, callees = _build(tmp_path, PROBE)
    _check_ct_eq(ins, callees)
    _check_secure_zero(ins, callees)


def test_tripwire_detects_early_exit_compare(tmp_path):
    early = PROBE.replace("from libpa.crypto import ct_eq, secure_zero", "from libpa.crypto import secure_zero")
    early = early.replace("if ct_eq(a, b)", "if early_eq(a, b)") + """
def early_eq(a, b) -> bool:
    for i in range(len(a)):
        if a[i] != b[i]:
            return False
    return True
"""
    ins, callees = _build(tmp_path, early)
    with pytest.raises(AssertionError):
        _check_ct_eq(ins, callees)


def test_tripwire_detects_elided_zeroing(tmp_path):
    elided = PROBE.replace("    secure_zero(mut(k))\n", "")
    ins, callees = _build(tmp_path, elided)
    with pytest.raises(AssertionError):
        _check_secure_zero(ins, callees)
