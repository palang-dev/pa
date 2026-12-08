"""Stage 21 + Stage 22 ARM64 (AArch64) NEON Columnar Engine v3+v4 instruction-VM verification.

Cross-compiles a real `libpa.table` program using ALL 10 Stage 21 & Stage 22 columnar kernels
to BOTH:
  1. Linux `aarch64-linux` static ELF64
  2. macOS Apple Silicon `aarch64-macos` Mach-O64
with zero external toolchain, verifies native ARM64 codegen dispatch (`BL` -> runtime kernels),
checks LLVM-22-verified NEON instruction encodings, and executes ALL 10 emitted AArch64 kernels
instruction-by-instruction in a full AArch64 + NEON VM against Python reference implementations
(including edge cases: empty inputs, negative values, INT64_MIN/MAX, multi-byte LEB128 varints,
hash collisions, load-factor overflow, CRLF/blank CSV lines, and `ADRP+ADD` `.rodata` pow10).
"""

from __future__ import annotations

import math
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP_DIR = ROOT / "bootstrap"
STDLIB_DIR = ROOT / "pa_lang" / "stdlib"


@pytest.fixture(scope="module")
def pac_mini_bin() -> Path:
    """Locate or auto-build hash-verified `pac_mini` once per module."""
    from pa_lang.native_backend import find_or_build_pac_mini

    bin_path = find_or_build_pac_mini()
    assert bin_path is not None and bin_path.is_file(), "failed to locate or build pac_mini"
    return bin_path


def _exec_a64_vm(
    code_words: list[int],
    start_idx: int,
    mem: bytearray,
    regs: list[int],
    *,
    code_vaddr: int = 0x400100,
    rodata: bytes = b"",
    rodata_vaddr: int = 0,
    alloc_idx: int = -1,
    oob_idx: int = -1,
    heap_start: int = 0x20000,
    stack_top: int = 0x1FFF0,
    max_steps: int = 200000,
) -> int:
    """Exact AArch64 + NEON instruction-level VM supporting leaf & non-leaf kernels,
    `STP/LDP`, `BL/RET`, `ADRP+ADD` `.rodata`, and bump `__rt_alloc`."""
    M64 = 0xFFFFFFFFFFFFFFFF
    M32 = 0xFFFFFFFF
    heap_cur = heap_start

    def s64(x: int) -> int:
        x &= M64
        return x - 0x10000000000000000 if x & 0x8000000000000000 else x

    def s32(x: int) -> int:
        x &= M32
        return x - 0x100000000 if x & 0x80000000 else x

    def u2f64(u: int) -> float:
        return struct.unpack("<d", struct.pack("<Q", u & M64))[0]

    def f64u(x: float) -> int:
        return struct.unpack("<Q", struct.pack("<d", x))[0]

    def read_u64(addr: int) -> int:
        if rodata and rodata_vaddr <= addr < rodata_vaddr + len(rodata):
            return struct.unpack_from("<Q", rodata, addr - rodata_vaddr)[0]
        return struct.unpack_from("<Q", mem, addr)[0]

    r = list(regs)
    if len(r) < 32:
        r.extend([0] * (32 - len(r)))
    r[30] = 0  # LR sentinel for top-level RET
    r[31] = stack_top  # SP

    pc = start_idx
    vregs = [[0, 0] for _ in range(32)]
    flags = (0, 0, 0, 0)  # N, Z, C, V

    for _ in range(max_steps):
        w = code_words[pc]
        if w == 0xD65F03C0:  # RET
            if r[30] == 0:
                return s64(r[0])
            pc = r[30]
            continue
        if w == 0xA9BF7BFD:  # STP X29, X30, [SP, #-16]!
            r[31] = (r[31] - 16) & M64
            struct.pack_into("<QQ", mem, r[31], r[29] & M64, r[30] & M64)
            pc += 1
            continue
        if w == 0xA8C17BFD:  # LDP X29, X30, [SP], #16
            r[29], r[30] = struct.unpack_from("<QQ", mem, r[31])
            r[31] = (r[31] + 16) & M64
            pc += 1
            continue
        if (w & 0xFC000000) == 0x14000000:  # B imm26
            imm = w & 0x3FFFFFF
            if imm & 0x2000000:
                imm -= 0x4000000
            pc += imm
            continue
        if (w & 0xFC000000) == 0x94000000:  # BL imm26
            imm = w & 0x3FFFFFF
            if imm & 0x2000000:
                imm -= 0x4000000
            tgt = pc + imm
            if tgt == alloc_idx:
                nbytes = ((r[0] & M64) + 7) & ~7
                if nbytes == 0:
                    nbytes = 8
                ptr = heap_cur
                heap_cur += nbytes
                assert heap_cur <= len(mem), f"VM heap overflow: {heap_cur} > {len(mem)}"
                r[0] = ptr
                pc += 1
                continue
            if tgt == oob_idx:
                raise IndexError("AArch64 VM hit __rt_fault_oob")
            r[30] = pc + 1
            pc = tgt
            continue
        if (w & 0xFF000010) == 0x54000000:  # B.cond imm19
            imm = (w >> 5) & 0x7FFFF
            if imm & 0x40000:
                imm -= 0x80000
            cond = w & 0xF
            N, Z, C, V = flags
            take = {
                0: Z == 1,
                1: Z == 0,
                2: C == 1,
                3: C == 0,
                8: C == 1 and Z == 0,
                9: C == 0 or Z == 1,
                10: N == V,
                11: N != V,
                12: Z == 0 and N == V,
                13: Z == 1 or N != V,
            }[cond]
            pc += imm if take else 1
            continue
        if (w & 0xFE000000) == 0xB4000000:  # CBZ / CBNZ
            imm = (w >> 5) & 0x7FFFF
            if imm & 0x40000:
                imm -= 0x80000
            is_nz = (w >> 24) & 1
            val = r[w & 31] & M64
            take = (val != 0) if is_nz else (val == 0)
            pc += imm if take else 1
            continue

        rd, rn, rm = w & 31, (w >> 5) & 31, (w >> 16) & 31
        if (w & 0x9F000000) == 0x90000000:  # ADRP Xd, #page_delta
            immlo = (w >> 29) & 3
            immhi = (w >> 5) & 0x7FFFF
            imm21 = (immhi << 2) | immlo
            if imm21 & (1 << 20):
                imm21 -= 1 << 21
            pc_page = (code_vaddr + pc * 4) & ~0xFFF
            r[rd] = (pc_page + (imm21 << 12)) & M64
        elif (w & 0xFFC00000) == 0xF9400000:  # LDR Xt, [Xn, #uimm*8]
            r[rd] = read_u64(r[rn] + ((w >> 10) & 0xFFF) * 8)
        elif (w & 0xFFC00000) == 0xF9000000:  # STR Xt, [Xn, #uimm*8]
            struct.pack_into("<Q", mem, r[rn] + ((w >> 10) & 0xFFF) * 8, r[rd] & M64)
        elif (w & 0xFFE00C00) == 0xF8400000:  # LDUR Xt, [Xn, #simm9]
            simm9 = (w >> 12) & 0x1FF
            if simm9 & 0x100:
                simm9 -= 0x200
            r[rd] = read_u64(r[rn] + simm9)
        elif (w & 0xFFE00C00) == 0xF8000000:  # STUR Xt, [Xn, #simm9]
            simm9 = (w >> 12) & 0x1FF
            if simm9 & 0x100:
                simm9 -= 0x200
            struct.pack_into("<Q", mem, r[rn] + simm9, r[rd] & M64)
        elif (w & 0xFFE0FC00) == 0xF8607800:  # LDR Xt, [Xn, Xm, LSL #3]
            r[rd] = read_u64(r[rn] + r[rm] * 8)
        elif (w & 0xFFE0FC00) == 0xF8207800:  # STR Xt, [Xn, Xm, LSL #3]
            struct.pack_into("<Q", mem, r[rn] + r[rm] * 8, r[rd] & M64)
        elif (w & 0xFFE0FC00) == 0xB8A06800:  # LDRSW Xt, [Xn, Xm]
            r[rd] = struct.unpack_from("<i", mem, r[rn] + r[rm])[0] & M64
        elif (w & 0xFFC00000) == 0x39400000:  # LDRB Wt, [Xn, #uimm]
            r[rd] = mem[r[rn] + ((w >> 10) & 0xFFF)]
        elif (w & 0xFFC00000) == 0x39000000:  # STRB Wt, [Xn, #uimm]
            mem[r[rn] + ((w >> 10) & 0xFFF)] = r[rd] & 0xFF
        elif (w & 0xFFE0FC00) == 0x38606800:  # LDRB Wt, [Xn, Xm]
            r[rd] = mem[r[rn] + r[rm]]
        elif (w & 0xFFE0FC00) == 0x38206800:  # STRB Wt, [Xn, Xm]
            mem[r[rn] + r[rm]] = r[rd] & 0xFF
        elif (w & 0xFFC00000) == 0x3DC00000:  # LDR Qt, [Xn, #uimm*16]
            lo, hi = struct.unpack_from("<QQ", mem, r[rn] + ((w >> 10) & 0xFFF) * 16)
            vregs[rd] = [lo, hi]
        elif (w & 0xFFC00000) == 0xFD400000:  # LDR Dt, [Xn, #uimm*8]
            vregs[rd] = [read_u64(r[rn] + ((w >> 10) & 0xFFF) * 8), 0]
        elif (w & 0xFFE0FC00) == 0xFC607800:  # LDR Dt, [Xn, Xm, LSL #3]
            vregs[rd] = [read_u64(r[rn] + r[rm] * 8), 0]
        elif (w & 0xFFFFFC00) == 0x9E660000:  # FMOV Xd, Dn
            r[rd] = vregs[rn][0] & M64
        elif (w & 0xFFFFFC00) == 0x9E670000:  # FMOV Dd, Xn
            vregs[rd] = [r[rn] & M64, 0]
        elif (w & 0xFFFFFC00) == 0x9E620000:  # SCVTF Dd, Xn
            vregs[rd] = [f64u(float(s64(r[rn]))), 0]
        elif (w & 0xFFE0FC00) == 0x1E601800:  # FDIV Dd, Dn, Dm
            vregs[rd] = [f64u(u2f64(vregs[rn][0]) / u2f64(vregs[rm][0])), 0]
        elif (w & 0xFFFFFFE0) == 0x6F00E400:  # MOVI Vd.2D, #0
            vregs[rd] = [0, 0]
        elif (w & 0xFFFFFC00) == 0x4E080C00:  # DUP Vd.2D, Xn
            vregs[rd] = [r[rn] & M64, r[rn] & M64]
        elif (w & 0xFFFFFC00) == 0x4E040C00:  # DUP Vd.4S, Wn
            lane = r[rn] & M32
            packed = lane | (lane << 32)
            vregs[rd] = [packed, packed]
        elif (w & 0xFFE0FC00) == 0x4EE08400:  # ADD Vd.2D, Vn.2D, Vm.2D
            vregs[rd] = [(vregs[rn][0] + vregs[rm][0]) & M64, (vregs[rn][1] + vregs[rm][1]) & M64]
        elif (w & 0xFFE0FC00) == 0x6EE08400:  # SUB Vd.2D, Vn.2D, Vm.2D
            vregs[rd] = [(vregs[rn][0] - vregs[rm][0]) & M64, (vregs[rn][1] - vregs[rm][1]) & M64]
        elif (w & 0xFFE0FC00) == 0x6EA08400:  # SUB Vd.4S, Vn.4S, Vm.4S
            a = struct.unpack("<4I", struct.pack("<QQ", vregs[rn][0], vregs[rn][1]))
            b = struct.unpack("<4I", struct.pack("<QQ", vregs[rm][0], vregs[rm][1]))
            res = [(x - y) & M32 for x, y in zip(a, b)]
            vregs[rd] = list(struct.unpack("<QQ", struct.pack("<4I", *res)))
        elif (w & 0xFFE0FC00) == 0x6EA08C00:  # CMEQ Vd.4S, Vn.4S, Vm.4S
            a = struct.unpack("<4I", struct.pack("<QQ", vregs[rn][0], vregs[rn][1]))
            b = struct.unpack("<4I", struct.pack("<QQ", vregs[rm][0], vregs[rm][1]))
            res = [M32 if x == y else 0 for x, y in zip(a, b)]
            vregs[rd] = list(struct.unpack("<QQ", struct.pack("<4I", *res)))
        elif (w & 0xFFFFFC00) == 0x6EA02800:  # UADDLP Vd.2D, Vn.4S
            a = struct.unpack("<4I", struct.pack("<QQ", vregs[rn][0], vregs[rn][1]))
            vregs[rd] = [(a[0] + a[1]) & M64, (a[2] + a[3]) & M64]
        elif (w & 0xFFE0FC00) == 0x6EE08C00:  # CMEQ Vd.2D, Vn.2D, Vm.2D
            vregs[rd] = [M64 if vregs[rn][0] == vregs[rm][0] else 0, M64 if vregs[rn][1] == vregs[rm][1] else 0]
        elif (w & 0xFFE0FC00) == 0x4EE03400:  # CMGT Vd.2D, Vn.2D, Vm.2D
            vregs[rd] = [M64 if s64(vregs[rn][0]) > s64(vregs[rm][0]) else 0, M64 if s64(vregs[rn][1]) > s64(vregs[rm][1]) else 0]
        elif (w & 0xFFE0FC00) == 0x4E201C00:  # AND Vd.16B, Vn.16B, Vm.16B
            vregs[rd] = [vregs[rn][0] & vregs[rm][0], vregs[rn][1] & vregs[rm][1]]
        elif (w & 0xFFE0FC00) == 0x4EA01C00:  # ORR Vd.16B, Vn.16B, Vm.16B
            vregs[rd] = [vregs[rn][0] | vregs[rm][0], vregs[rn][1] | vregs[rm][1]]
        elif (w & 0xFFFFFC00) == 0x4E183C00:  # UMOV Xd, Vn.D[1]
            r[rd] = vregs[rn][1] & M64
        elif (w & 0xFFFFFC00) == 0x0F20A400:  # SSHLL Vd.2D, Vn.2S, #0 (sxtl)
            a, b = struct.unpack("<ii", struct.pack("<Q", vregs[rn][0] & M64))
            vregs[rd] = [a & M64, b & M64]
        elif (w & 0xFFFFFC00) == 0x5EF1B800:  # ADDP Dd, Vn.2D
            vregs[rd] = [(vregs[rn][0] + vregs[rn][1]) & M64, 0]
        elif (w & 0xFFC0FC00) == 0xD340FC00:  # LSR Xd, Xn, #sh
            sh = (w >> 16) & 63
            r[rd] = (r[rn] & M64) >> sh
        elif (w & 0xFFC00000) == 0xD3400000:  # LSL Xd, Xn, #sh
            sh = (64 - ((w >> 16) & 63)) & 63
            r[rd] = (r[rn] << sh) & M64
        elif (w & 0xFFC0FC00) == 0x9340FC00:  # ASR Xd, Xn, #sh
            sh = (w >> 16) & 63
            r[rd] = (s64(r[rn]) >> sh) & M64
        elif (w & 0xFFE0FC00) == 0x9AC02000:  # LSLV Xd, Xn, Xm
            r[rd] = ((r[rn] & M64) << (r[rm] & 63)) & M64
        elif (w & 0xFFE0FC00) == 0x8A000000:  # AND Xd, Xn, Xm
            r[rd] = (r[rn] & r[rm]) & M64
        elif (w & 0xFFE0FFE0) == 0xAA0003E0:  # MOV Xd, Xm
            r[rd] = r[rm] & M64
        elif (w & 0xFFE0FC00) == 0xAA000000:  # ORR Xd, Xn, Xm
            r[rd] = (r[rn] | r[rm]) & M64
        elif (w & 0xFFE0FC00) == 0xCA000000:  # EOR Xd, Xn, Xm
            r[rd] = (r[rn] ^ r[rm]) & M64
        elif (w & 0xFF800000) == 0xD2800000:  # MOVZ
            hw = (w >> 21) & 3
            r[rd] = ((w >> 5) & 0xFFFF) << (hw * 16)
        elif (w & 0xFF800000) == 0x92800000:  # MOVN
            hw = (w >> 21) & 3
            r[rd] = (~(((w >> 5) & 0xFFFF) << (hw * 16))) & M64
        elif (w & 0xFF800000) == 0xF2800000:  # MOVK
            hw = (w >> 21) & 3
            shift = hw * 16
            r[rd] = (r[rd] & ~(0xFFFF << shift)) | (((w >> 5) & 0xFFFF) << shift)
        elif (w & 0xFF800000) == 0x91000000:  # ADD Xd, Xn, #imm12
            r[rd] = (r[rn] + ((w >> 10) & 0xFFF)) & M64
        elif (w & 0xFF800000) == 0xD1000000:  # SUB Xd, Xn, #imm12
            r[rd] = (r[rn] - ((w >> 10) & 0xFFF)) & M64
        elif (w & 0xFFE0FC00) == 0x8B000000:  # ADD Xd, Xn, Xm
            r[rd] = (r[rn] + r[rm]) & M64
        elif (w & 0xFFE0FFE0) == 0xCB0003E0:  # NEG Xd, Xm
            r[rd] = (-r[rm]) & M64
        elif (w & 0xFFE0FC00) == 0xCB000000:  # SUB Xd, Xn, Xm
            r[rd] = (r[rn] - r[rm]) & M64
        elif (w & 0xFFE0FC00) == 0x9B007C00:  # MUL Xd, Xn, Xm
            r[rd] = (r[rn] * r[rm]) & M64
        elif (w & 0xFF80001F) == 0xF100001F or (w & 0xFFE0FC1F) == 0xEB00001F:  # CMP imm/reg
            a = r[rn] & M64
            b = ((w >> 10) & 0xFFF) if (w & 0xFF80001F) == 0xF100001F else (r[rm] & M64)
            res = (a - b) & M64
            N = 1 if (res >> 63) else 0
            Z = 1 if res == 0 else 0
            C = 1 if a >= b else 0
            V = 1 if (((a ^ b) & (a ^ res)) >> 63) else 0
            flags = (N, Z, C, V)
        else:
            raise AssertionError(f"Unexpected AArch64 opcode at idx {pc}: {hex(w)}")
        pc += 1
    raise AssertionError("AArch64 VM step limit exceeded")


def _extract_bl_targets_in_fn(words: list[int], fn_start: int) -> list[int]:
    """Scan a compiled Pa function from its prologue to its epilogue RET and return all BL targets."""
    targets: list[int] = []
    i = fn_start
    while i < len(words):
        w = words[i]
        if (w & 0xFC000000) == 0x94000000:
            imm = w & 0x3FFFFFF
            if imm & 0x2000000:
                imm -= 0x4000000
            targets.append(i + imm)
        if w == 0xD65F03C0:  # RET
            break
        i += 1
    return targets


def _find_v34_kernel_entries(words: list[int]) -> dict[str, int]:
    """Locate all 10 Stage 21+22 kernel entry indices + `__rt_alloc` + `__rt_fault_oob`
    by walking the BL dispatch targets of `_dispatch_s21` and `_dispatch_s22`."""
    # Find `__rt_alloc` (prologue + ADD X0, X0, #7; MOVN X1, #7) and `__rt_fault_oob`
    alloc_idx = -1
    for i in range(len(words) - 4):
        if words[i] == 0xA9BF7BFD and words[i + 3] == 0x91001C00 and words[i + 4] == 0x928000E1:
            alloc_idx = i
            break
    assert alloc_idx >= 0, "Could not locate __rt_alloc in ARM64 binary"

    # Find `_dispatch_s21` (first user fn with exactly 4 BLs) and `_dispatch_s22` (next fn with 6 BLs)
    # Every user function starts with STP X29, X30, [SP, #-16]! (`0xA9BF7BFD`)
    prologues = [i for i, w in enumerate(words) if w == 0xA9BF7BFD]
    s21_targets: list[int] = []
    s22_targets: list[int] = []
    for p in prologues:
        bls = _extract_bl_targets_in_fn(words, p)
        # Filter out internal runtime helpers (like __rt_alloc) that precede user functions
        if len(bls) == 4 and all(t > p for t in bls) and not s21_targets:
            s21_targets = bls
        elif len(bls) == 6 and all(t > p for t in bls) and s21_targets and not s22_targets:
            s22_targets = bls
            break

    assert len(s21_targets) == 4, f"Expected 4 Stage 21 BL targets, got {s21_targets}"
    assert len(s22_targets) == 6, f"Expected 6 Stage 22 BL targets, got {s22_targets}"

    entries = {
        "__rt_alloc": alloc_idx,
        "col_top_k_i64": s21_targets[0],
        "col_hash_join_build_i64": s21_targets[1],
        "col_hash_join_probe_i64": s21_targets[2],
        "csv_parse_chunk_i64_f64": s21_targets[3],
        "col_i32_filter_count_i64": s22_targets[0],
        "col_i32_filter_sum_i64": s22_targets[1],
        "col_group_agg_i32_i64": s22_targets[2],
        "col_group_hash_i64": s22_targets[3],
        "col_encode_delta_i64": s22_targets[4],
        "col_decode_delta_i64": s22_targets[5],
    }
    # Locate `__rt_fault_oob`: the final BL at the tail of `col_i32_filter_count_i64`
    c_end = entries["col_i32_filter_count_i64"]
    while words[c_end] != 0xD65F03C0:
        c_end += 1
    oob_bl = words[c_end + 1]
    assert (oob_bl & 0xFC000000) == 0x94000000
    imm = oob_bl & 0x3FFFFFF
    if imm & 0x2000000:
        imm -= 0x4000000
    entries["__rt_fault_oob"] = (c_end + 1) + imm
    return entries


def _py_encode_delta(vals: list[int]) -> bytes:
    out = bytearray()
    prev = 0
    for v in vals:
        d = ((v - prev) + (1 << 63)) % (1 << 64) - (1 << 63)
        prev = v
        u = ((d << 1) ^ (d >> 63)) & 0xFFFFFFFFFFFFFFFF
        while u >= 128:
            out.append((u & 127) | 128)
            u >>= 7
        out.append(u)
    return bytes(out)


def _run_all_10_kernels_in_vm(
    words: list[int],
    entries: dict[str, int],
    *,
    code_vaddr: int,
    rodata: bytes,
    rodata_vaddr: int,
) -> None:
    """Execute ALL 10 real emitted ARM64 Stage 21 + Stage 22 kernels in the instruction VM."""
    kw = dict(
        code_vaddr=code_vaddr,
        rodata=rodata,
        rodata_vaddr=rodata_vaddr,
        alloc_idx=entries["__rt_alloc"],
        oob_idx=entries["__rt_fault_oob"],
    )

    # 1. col_top_k_i64 (NEON 4-lane pre-filter + min-heap + descending heapsort)
    mem = bytearray(0x40000)
    vals = [10, -500, 999999999, 42, -999999999, 1000, 7, 1000, 55, 8888, -1, 77777, 3]
    raw = struct.pack(f"<{len(vals)}q", *vals)
    mem[512 : 512 + len(raw)] = raw
    struct.pack_into("<QQQ", mem, 0, 512, len(raw), 0)
    hdr = _exec_a64_vm(words, entries["col_top_k_i64"], mem, [0, 0, len(vals), 5], **kw)
    ptr, length, _cap = struct.unpack_from("<QQQ", mem, hdr)
    assert length == 5
    got_top5 = list(struct.unpack_from("<5q", mem, ptr))
    assert got_top5 == sorted(vals, reverse=True)[:5]
    # Edge cases: k > n, k == 0
    hdr_all = _exec_a64_vm(words, entries["col_top_k_i64"], mem, [0, 0, 3, 10], **kw)
    p_all, l_all, _ = struct.unpack_from("<QQQ", mem, hdr_all)
    assert l_all == 3 and list(struct.unpack_from("<3q", mem, p_all)) == sorted(vals[:3], reverse=True)
    hdr_z = _exec_a64_vm(words, entries["col_top_k_i64"], mem, [0, 0, len(vals), 0], **kw)
    assert struct.unpack_from("<QQQ", mem, hdr_z)[1] == 0

    # 2 & 3. col_hash_join_build_i64 + col_hash_join_probe_i64 (including negative keys + M:N duplicates)
    mem = bytearray(0x40000)
    rk = [-5, 10, -5, 20, 9999999999, 10]
    rv = [100, 200, 50, 300, -7, 25]
    lk = [10, -5, 777, 20, 10, 9999999999, -5]
    lv = [2, 3, 99, 4, 5, 10, 1]
    off_rk, off_rv = 0, len(rk) * 8
    raw_r = struct.pack(f"<{len(rk)}q", *rk) + struct.pack(f"<{len(rv)}q", *rv)
    mem[512 : 512 + len(raw_r)] = raw_r
    struct.pack_into("<QQQ", mem, 0, 512, len(raw_r), 0)  # buf_r @ 0
    off_lk, off_lv = 0, len(lk) * 8
    raw_l = struct.pack(f"<{len(lk)}q", *lk) + struct.pack(f"<{len(lv)}q", *lv)
    mem[1024 : 1024 + len(raw_l)] = raw_l
    struct.pack_into("<QQQ", mem, 32, 1024, len(raw_l), 0)  # buf_l @ 32
    cap = 32
    # HashJoinTable @ 2048: keys@0, sums@8, cnts@16, used@24, mask@32
    for idx in range(4):
        vec_hdr = 2200 + idx * 32
        vec_data = 3000 + idx * (cap * 8)
        struct.pack_into("<QQQ", mem, vec_hdr, vec_data, cap, cap)
        struct.pack_into("<Q", mem, 2048 + idx * 8, vec_hdr)
    struct.pack_into("<Q", mem, 2048 + 32, cap - 1)
    # out3 @ 2400 -> data @ 2500
    struct.pack_into("<QQQ", mem, 2400, 2500, 3, 3)

    _exec_a64_vm(words, entries["col_hash_join_build_i64"], mem, [0, off_rk, off_rv, len(rk), 2048], **kw)
    _exec_a64_vm(words, entries["col_hash_join_probe_i64"], mem, [32, off_lk, off_lv, len(lk), 2048, 2400], **kw)
    mc, sl, sr = struct.unpack_from("<3q", mem, 2500)
    exp_mc = sum(1 for k in lk for rk_i in rk if k == rk_i)
    exp_sl = sum(lv_i for k, lv_i in zip(lk, lv) for rk_i in rk if k == rk_i)
    exp_sr = sum(rv_i for k in lk for rk_i, rv_i in zip(rk, rv) if k == rk_i)
    assert (mc, sl, sr) == (exp_mc, exp_sl, exp_sr)

    # 4. csv_parse_chunk_i64_f64 (including negative ints/floats, CRLF, blank line, pow10 in .rodata!)
    mem = bytearray(0x40000)
    csv_bytes = b"foo,  -42 , 3.125\r\n\nbar, +1000, -0.0025\nbaz,0,123456.789012\r\n"
    mem[512 : 512 + len(csv_bytes)] = csv_bytes
    struct.pack_into("<QQQ", mem, 0, 512, len(csv_bytes), 0)  # raw @ 0
    # CsvChunkSpec @ 64: start, end, delim=44(','), col_a=1, col_b=2
    struct.pack_into("<5Q", mem, 64, 0, len(csv_bytes), 44, 1, 2)
    struct.pack_into("<QQQ", mem, 128, 2000, 8, 8)  # out_i @ 128 -> 2000
    struct.pack_into("<QQQ", mem, 160, 2200, 8, 8)  # out_f @ 160 -> 2200
    n_parsed = _exec_a64_vm(words, entries["csv_parse_chunk_i64_f64"], mem, [0, 64, 128, 160], **kw)
    assert n_parsed == 3
    got_i = list(struct.unpack_from("<3q", mem, 2000))
    got_f = list(struct.unpack_from("<3d", mem, 2200))
    assert got_i == [-42, 1000, 0]
    assert math.isclose(got_f[0], 3.125, rel_tol=1e-12)
    assert math.isclose(got_f[1], -0.0025, rel_tol=1e-12)
    assert math.isclose(got_f[2], 123456.789012, rel_tol=1e-12)

    # 5 & 6. col_i32_filter_count_i64 (NEON 8x i32) & col_i32_filter_sum_i64 (NEON 4x i32+i64)
    mem = bytearray(0x40000)
    codes = [2, 0, 2, -1, 1, 2, 2, 3, 2, 0, -1, 2, 1, 2, 2, 2, 0, 2, -1]  # 19 rows (2x8 + 3 tail)
    vals64 = [(i + 1) * 100 * (-1 if i % 3 == 0 else 1) for i in range(len(codes))]
    off_c = 0
    off_v = 128
    mem[512 + off_c : 512 + off_c + len(codes) * 4] = struct.pack(f"<{len(codes)}i", *codes)
    mem[512 + off_v : 512 + off_v + len(vals64) * 8] = struct.pack(f"<{len(vals64)}q", *vals64)
    struct.pack_into("<QQQ", mem, 0, 512, off_v + len(vals64) * 8, 0)
    for target in (2, -1, 0, 99):
        got_cnt = _exec_a64_vm(
            words, entries["col_i32_filter_count_i64"], mem, [0, off_c, target & 0xFFFFFFFFFFFFFFFF, len(codes)], **kw
        )
        got_sum = _exec_a64_vm(
            words, entries["col_i32_filter_sum_i64"], mem, [0, off_c, off_v, target & 0xFFFFFFFFFFFFFFFF, len(codes)], **kw
        )
        assert got_cnt == sum(1 for c in codes if c == target)
        assert got_sum == sum(v for c, v in zip(codes, vals64) if c == target)

    # 7. col_group_agg_i32_i64 (COUNT/SUM/MIN/MAX, ignoring out-of-range codes like -1 and 99)
    n_groups = 4
    i64_max = (1 << 63) - 1
    i64_min = -(1 << 63)
    # DictGroupAgg @ 2048: counts@0, sums@8, mins@16, maxs@24
    for idx, init_v in enumerate((0, 0, i64_max, i64_min)):
        vhdr = 2200 + idx * 32
        vdata = 3000 + idx * 64
        struct.pack_into("<QQQ", mem, vhdr, vdata, n_groups, n_groups)
        struct.pack_into(f"<{n_groups}q", mem, vdata, *([init_v] * n_groups))
        struct.pack_into("<Q", mem, 2048 + idx * 8, vhdr)
    _exec_a64_vm(words, entries["col_group_agg_i32_i64"], mem, [0, off_c, off_v, len(codes), n_groups, 2048], **kw)
    g_cnt = list(struct.unpack_from(f"<{n_groups}q", mem, 3000))
    g_sum = list(struct.unpack_from(f"<{n_groups}q", mem, 3064))
    g_min = list(struct.unpack_from(f"<{n_groups}q", mem, 3128))
    g_max = list(struct.unpack_from(f"<{n_groups}q", mem, 3192))
    for g in range(n_groups):
        gv = [v for c, v in zip(codes, vals64) if c == g]
        assert g_cnt[g] == len(gv)
        assert g_sum[g] == sum(gv)
        if gv:
            assert g_min[g] == min(gv) and g_max[g] == max(gv)

    # 8. col_group_hash_i64 (normal grouping + 75% load-factor overflow -> -1)
    mem = bytearray(0x40000)
    gk = [100, -50, 100, 9999999999, -50, 42, 100, 42]
    gv = [10, 20, 30, -5, 15, 7, 1, 3]
    mem[512 : 512 + len(gk) * 8] = struct.pack(f"<{len(gk)}q", *gk)
    mem[1024 : 1024 + len(gv) * 8] = struct.pack(f"<{len(gv)}q", *gv)
    struct.pack_into("<QQQ", mem, 0, 512, 1024, 0)
    hcap = 16
    # GroupHashTable @ 2048: cap@0, keys@8, states@16, counts@24, sums@32
    struct.pack_into("<Q", mem, 2048, hcap)
    for idx in range(4):
        vhdr = 2200 + idx * 32
        vdata = 3000 + idx * (hcap * 8)
        struct.pack_into("<QQQ", mem, vhdr, vdata, hcap, hcap)
        struct.pack_into("<Q", mem, 2048 + 8 + idx * 8, vhdr)
    used = _exec_a64_vm(words, entries["col_group_hash_i64"], mem, [0, 0, 512, len(gk), 2048], **kw)
    assert used == 4
    keys_arr = struct.unpack_from(f"<{hcap}q", mem, 3000)
    states_arr = struct.unpack_from(f"<{hcap}q", mem, 3000 + hcap * 8)
    cnts_arr = struct.unpack_from(f"<{hcap}q", mem, 3000 + 2 * hcap * 8)
    sums_arr = struct.unpack_from(f"<{hcap}q", mem, 3000 + 3 * hcap * 8)
    got_map = {keys_arr[i]: (cnts_arr[i], sums_arr[i]) for i in range(hcap) if states_arr[i] != 0}
    assert got_map == {100: (3, 41), -50: (2, 35), 9999999999: (1, -5), 42: (2, 10)}
    # Load-factor overflow check: cap=4 -> limit=3, inserting 4 distinct keys must return -1
    struct.pack_into("<Q", mem, 2048, 4)
    for idx in range(4):
        vdata = 3000 + idx * (hcap * 8)
        mem[vdata : vdata + hcap * 8] = b"\x00" * (hcap * 8)
    assert _exec_a64_vm(words, entries["col_group_hash_i64"], mem, [0, 0, 512, len(gk), 2048], **kw) == -1

    # 9 & 10. col_encode_delta_i64 + col_decode_delta_i64 (1B fast path + multi-byte + INT64_MIN/MAX!)
    mem = bytearray(0x40000)
    delta_vals = [0, 1, 2, 1, -1, 1000, -1000, (1 << 63) - 1, -(1 << 63), 0, 42, 42, 43]
    mem[512 : 512 + len(delta_vals) * 8] = struct.pack(f"<{len(delta_vals)}q", *delta_vals)
    struct.pack_into("<QQQ", mem, 0, 512, len(delta_vals), len(delta_vals))
    enc_hdr = _exec_a64_vm(words, entries["col_encode_delta_i64"], mem, [0], **kw)
    enc_ptr, enc_len, _enc_cap = struct.unpack_from("<QQQ", mem, enc_hdr)
    got_enc = bytes(mem[enc_ptr : enc_ptr + enc_len])
    assert got_enc == _py_encode_delta(delta_vals)

    # Place encoded bytes in static buffer (so VM bump heap at 0x20000 does not overlap input)
    mem[4096 : 4096 + enc_len] = got_enc
    struct.pack_into("<QQQ", mem, 64, 4096, enc_len, enc_len)
    dec_hdr = _exec_a64_vm(words, entries["col_decode_delta_i64"], mem, [64, 0, enc_len, len(delta_vals)], **kw)
    dec_ptr, dec_len, _dec_cap = struct.unpack_from("<QQQ", mem, dec_hdr)
    assert dec_len == len(delta_vals)
    got_dec = list(struct.unpack_from(f"<{len(delta_vals)}q", mem, dec_ptr))
    assert got_dec == delta_vals

    # Edge case: empty delta encode & decode
    struct.pack_into("<QQQ", mem, 96, 512, 0, 0)
    eh0 = _exec_a64_vm(words, entries["col_encode_delta_i64"], mem, [96], **kw)
    assert struct.unpack_from("<QQQ", mem, eh0)[1] == 0
    dh0 = _exec_a64_vm(words, entries["col_decode_delta_i64"], mem, [64, 0, 0, 0], **kw)
    assert struct.unpack_from("<QQQ", mem, dh0)[1] == 0

    # OOB fault verification
    with pytest.raises(IndexError):
        _exec_a64_vm(words, entries["col_i32_filter_count_i64"], mem, [64, 0, 1, 999999], **kw)


def test_stage21_22_arm64_neon_columnar_v3_v4_elf64_and_macho64_vm(
    pac_mini_bin: Path, tmp_path: Path
) -> None:
    """Verify Stage 21 + Stage 22 ARM64 NEON columnar v3+v4 parity in BOTH Linux ELF64
    and macOS Apple Silicon Mach-O64 via full instruction-level VM execution of all 10 kernels."""
    src_path = tmp_path / "arm64_col_v34.pa"
    src_path.write_text(
        "from libpa.io import fs_mmap_ro, fs_munmap_ro\n"
        "from libpa.table import (\n"
        "    CsvChunkSpec,\n"
        "    DictGroupAgg,\n"
        "    GroupHashTable,\n"
        "    HashJoinTable,\n"
        "    col_decode_delta_i64,\n"
        "    col_encode_delta_i64,\n"
        "    col_group_agg_i32_i64,\n"
        "    col_group_hash_i64,\n"
        "    col_hash_join_build_i64,\n"
        "    col_hash_join_probe_i64,\n"
        "    col_i32_filter_count_i64,\n"
        "    col_i32_filter_sum_i64,\n"
        "    col_top_k_i64,\n"
        "    csv_parse_chunk_i64_f64,\n"
        ")\n"
        "\n"
        "def _dispatch_s21(buf, ht, out3, spec, out_i, out_f) -> int:\n"
        "    tk = col_top_k_i64(buf, 0, 8, 3)\n"
        "    col_hash_join_build_i64(buf_r=buf, off_rk=0, off_rv=0, nr=8, ht=mut(ht))\n"
        "    col_hash_join_probe_i64(buf_l=buf, off_lk=0, off_lv=0, n=8, ht=ht, out3=mut(out3))\n"
        "    np = csv_parse_chunk_i64_f64(buf, spec, mut(out_i), mut(out_f))\n"
        "    return len(tk) + np\n"
        "\n"
        "def _dispatch_s22(buf, vals, agg, ht_g) -> int:\n"
        "    c1 = col_i32_filter_count_i64(buf, 0, 1, 8)\n"
        "    s1 = col_i32_filter_sum_i64(buf=buf, off_code=0, off_v=0, target_code=1, n=8)\n"
        "    col_group_agg_i32_i64(buf=buf, off_code=0, off_v=0, n=8, n_groups=4, out_agg=mut(agg))\n"
        "    ug = col_group_hash_i64(buf=buf, off_k=0, off_v=0, n=8, ht=mut(ht_g))\n"
        "    enc = col_encode_delta_i64(vals)\n"
        "    dec = col_decode_delta_i64(buf, 0, 8, 4)\n"
        "    return c1 + s1 + ug + len(enc) + len(dec)\n"
        "\n"
        "def main() -> int:\n"
        "    v = fs_mmap_ro(\"/tmp/nonexistent_arm64_v34.pacol\")\n"
        "    if len(v) >= 256:\n"
        "        ht = HashJoinTable(keys=[0] * 16, sums=[0] * 16, cnts=[0] * 16, used=[0] * 16, mask=15)\n"
        "        out3 = [0] * 3\n"
        "        spec = CsvChunkSpec(start=0, end=64, delim=44, col_a=0, col_b=1)\n"
        "        out_i = [0] * 8\n"
        "        out_f = [0.0] * 8\n"
        "        a = _dispatch_s21(buf=v, ht=mut(ht), out3=mut(out3), spec=spec, out_i=mut(out_i), out_f=mut(out_f))\n"
        "        agg = DictGroupAgg(counts=[0] * 4, sums=[0] * 4, mins=[0] * 4, maxs=[0] * 4)\n"
        "        ht_g = GroupHashTable(cap=16, keys=[0] * 16, states=[0] * 16, counts=[0] * 16, sums=[0] * 16)\n"
        "        b = _dispatch_s22(buf=v, vals=out_i, agg=mut(agg), ht_g=mut(ht_g))\n"
        "        print(a + b)\n"
        "    fs_munmap_ro(v)\n"
        "    return 0\n",
        encoding="utf-8",
    )

    # 1. Linux aarch64 static ELF64
    elf_out = tmp_path / "arm64_v34_linux"
    r_lin = subprocess.run(
        [
            str(pac_mini_bin),
            "build",
            "--backend",
            "fast",
            "--target",
            "aarch64-linux",
            "--stdlib",
            str(STDLIB_DIR),
            "-o",
            str(elf_out),
            str(src_path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert r_lin.returncode == 0, f"aarch64-linux build failed:\n{r_lin.stderr}"
    elf_bytes = elf_out.read_bytes()
    assert elf_bytes[:4] == b"\x7fELF"
    e_machine = struct.unpack_from("<H", elf_bytes, 18)[0]
    assert e_machine == 183  # EM_AARCH64
    # Entire RX segment after 0x100 contains code followed by rodata; ADRP resolves rodata_vaddr directly
    elf_code_ro = elf_bytes[0x100:]
    elf_words = list(struct.unpack_from(f"<{len(elf_code_ro) // 4}I", elf_code_ro, 0))
    # Verify LLVM-22-confirmed NEON instructions exist in emitted ELF64
    wset_elf = set(elf_words)
    assert 0x4EA31C42 in wset_elf, "Missing NEON `orr v2.16b, v2.16b, v3.16b` (top_k)"
    assert 0x4E040C42 in wset_elf, "Missing NEON `dup v2.4s, w2` (i32_filter_count)"
    assert 0x6EA28C63 in wset_elf, "Missing NEON `cmeq v3.4s, v3.4s, v2.4s` (i32_filter_count)"
    assert 0x6EA02800 in wset_elf, "Missing NEON `uaddlp v0.2d, v0.4s` (i32_filter_count)"
    assert 0x1E611800 in wset_elf, "Missing FP64 `fdiv d0, d0, d1` (csv_parse_chunk_i64_f64)"

    elf_entries = _find_v34_kernel_entries(elf_words)
    _run_all_10_kernels_in_vm(
        elf_words,
        elf_entries,
        code_vaddr=0x400100,
        rodata=elf_code_ro,
        rodata_vaddr=0x400100,
    )

    # 2. macOS Apple Silicon arm64 Mach-O64
    macho_out = tmp_path / "arm64_v34_macos"
    r_mac = subprocess.run(
        [
            str(pac_mini_bin),
            "build",
            "--backend",
            "fast",
            "--target",
            "aarch64-macos",
            "--stdlib",
            str(STDLIB_DIR),
            "-o",
            str(macho_out),
            str(src_path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert r_mac.returncode == 0, f"aarch64-macos build failed:\n{r_mac.stderr}"
    mac_bytes = macho_out.read_bytes()
    magic, cputype = struct.unpack_from("<II", mac_bytes, 0)
    assert magic == 0xFEEDFACF and cputype == 0x0100000C  # MH_MAGIC_64, CPU_TYPE_ARM64
    mac_code_ro = mac_bytes[0x1000:]
    mac_words = list(struct.unpack_from(f"<{len(mac_code_ro) // 4}I", mac_code_ro, 0))
    wset_mac = set(mac_words)
    assert 0x4EA31C42 in wset_mac, "Missing NEON `orr v2.16b, v2.16b, v3.16b` in Mach-O64"
    assert 0x4E040C42 in wset_mac, "Missing NEON `dup v2.4s, w2` in Mach-O64"
    assert 0x6EA28C63 in wset_mac, "Missing NEON `cmeq v3.4s, v3.4s, v2.4s` in Mach-O64"
    assert 0x6EA02800 in wset_mac, "Missing NEON `uaddlp v0.2d, v0.4s` in Mach-O64"
    assert 0x1E611800 in wset_mac, "Missing FP64 `fdiv d0, d0, d1` in Mach-O64"

    mac_entries = _find_v34_kernel_entries(mac_words)
    _run_all_10_kernels_in_vm(
        mac_words,
        mac_entries,
        code_vaddr=0x100001000,
        rodata=mac_code_ro,
        rodata_vaddr=0x100001000,
    )
