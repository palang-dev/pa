"""Stage 23 + Stage 23.1 ARM64 (AArch64) NEON Columnar Engine v5 + Zone Map VM verification.

Cross-compiles real `libpa.table` programs using:
  1. ALL 18 Stage 23 Columnar v5 kernels (Radix Sort, 4-Way Merge, 2-Key Hash Join,
     Streaming CSV str+i64 + Dict Intern + Reserve + Pack i32 + Delta Chunk,
     Predicate Bitmaps i64/range/i32, Bitmap AND/OR/in-place, NEON CNT+ADDV Popcount,
     and Skip-0/NEON/RBIT+CLZ Masked Sum)
  2. End-to-end Stage 23.1 65,536-row Zone Map Pruning (`table_read_meta`, `table_has_zone_map`,
     `zone_classify_*`, `table_zone_stats_*`, `query_minmax_i64`, `query_range_agg_i64`,
     `query_filter_agg_i64`, `query_pred_bitmap_i64`, `query_pred_bitmap_range_i64`,
     plus legacy `zm_offset == 0` fallback)
to BOTH Linux `aarch64-linux` static ELF64 and macOS Apple Silicon `aarch64-macos` Mach-O64
with zero external toolchain, verifies LLVM-confirmed NEON/bit-op encodings, and executes
every emitted kernel and compiled Zone Map query instruction-by-instruction in a full
AArch64 + NEON VM against Python reference implementations.
"""

from __future__ import annotations

import struct
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STDLIB_DIR = ROOT / "pa_lang" / "stdlib"


@pytest.fixture(scope="module")
def pac_mini_bin() -> Path:
    """Locate or auto-build hash-verified `pac_mini` once per module."""
    from pa_lang.native_backend import find_or_build_pac_mini

    bin_path = find_or_build_pac_mini()
    assert bin_path is not None and bin_path.is_file(), "failed to locate or build pac_mini"
    return bin_path


def _exec_a64_vm_v5(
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
    max_steps: int = 2000000,
    return_steps: bool = False,
) -> int | tuple[int, int]:
    """Full AArch64 + NEON instruction VM covering Stage 18-23.1 kernels & pure-Pa codegen."""
    M64 = 0xFFFFFFFFFFFFFFFF
    M32 = 0xFFFFFFFF
    heap_cur = heap_start

    def s64(x: int) -> int:
        x &= M64
        return x - 0x10000000000000000 if x & 0x8000000000000000 else x

    def read_u64(addr: int) -> int:
        if rodata and rodata_vaddr <= addr < rodata_vaddr + len(rodata):
            return struct.unpack_from("<Q", rodata, addr - rodata_vaddr)[0]
        return struct.unpack_from("<Q", mem, addr)[0]

    def read_u8(addr: int) -> int:
        if rodata and rodata_vaddr <= addr < rodata_vaddr + len(rodata):
            return rodata[addr - rodata_vaddr]
        return mem[addr]

    def check_cond(cond: int, fl: tuple[int, int, int, int]) -> bool:
        N, Z, C, V = fl
        return {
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

    r = list(regs)
    if len(r) < 32:
        r.extend([0] * (32 - len(r)))
    r[30] = 0
    r[31] = stack_top

    pc = start_idx
    vregs = [[0, 0] for _ in range(32)]
    flags = (0, 0, 0, 0)

    for step in range(max_steps):
        w = code_words[pc]
        if w == 0xD65F03C0:  # RET
            if r[30] == 0:
                res = s64(r[0])
                return (res, step + 1) if return_steps else res
            pc = r[30]
            continue
        if (w & 0xFFFFFC1F) == 0xD63F0000:  # BLR Xn
            rn_b = (w >> 5) & 31
            tgt_vaddr = r[rn_b] & M64
            r[30] = pc + 1
            pc = (tgt_vaddr - code_vaddr) // 4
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
        if (w & 0xFFFFFFE0) == 0xF81F0FE0:  # STR Xt, [SP, #-16]!
            r[31] = (r[31] - 16) & M64
            struct.pack_into("<Q", mem, r[31], r[w & 31] & M64)
            pc += 1
            continue
        if (w & 0xFFFFFFE0) == 0xF84107E0:  # LDR Xt, [SP], #16
            r[w & 31] = struct.unpack_from("<Q", mem, r[31])[0]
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
            pc += imm if check_cond(w & 0xF, flags) else 1
            continue
        if (w & 0xFE000000) == 0xB4000000:  # CBZ / CBNZ
            imm = (w >> 5) & 0x7FFFF
            if imm & 0x40000:
                imm -= 0x80000
            is_nz = (w >> 24) & 1
            val = r[w & 31] & M64
            pc += imm if ((val != 0) if is_nz else (val == 0)) else 1
            continue

        rd, rn, rm = w & 31, (w >> 5) & 31, (w >> 16) & 31
        if (w & 0x9F000000) == 0x90000000:  # ADRP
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
        elif (w & 0xFFE0FC00) == 0xF8606800:  # LDR Xt, [Xn, Xm]
            r[rd] = read_u64(r[rn] + r[rm])
        elif (w & 0xFFE0FC00) == 0x78606800:  # LDRH Wt, [Xn, Xm]
            addr = r[rn] + r[rm]
            if rodata and rodata_vaddr <= addr < rodata_vaddr + len(rodata):
                r[rd] = struct.unpack_from("<H", rodata, addr - rodata_vaddr)[0]
            else:
                r[rd] = struct.unpack_from("<H", mem, addr)[0]
        elif (w & 0xFFE0FC00) == 0xB8A06800:  # LDRSW Xt, [Xn, Xm]
            r[rd] = struct.unpack_from("<i", mem, r[rn] + r[rm])[0] & M64
        elif (w & 0xFFC00000) == 0xB9400000:  # LDR Wt, [Xn, #uimm*4]
            r[rd] = struct.unpack_from("<I", mem, r[rn] + ((w >> 10) & 0xFFF) * 4)[0]
        elif (w & 0xFFC00000) == 0xB9000000:  # STR Wt, [Xn, #uimm*4]
            struct.pack_into("<I", mem, r[rn] + ((w >> 10) & 0xFFF) * 4, r[rd] & M32)
        elif (w & 0xFFC00000) == 0x39400000:  # LDRB Wt, [Xn, #uimm]
            r[rd] = read_u8(r[rn] + ((w >> 10) & 0xFFF))
        elif (w & 0xFFC00000) == 0x39000000:  # STRB Wt, [Xn, #uimm]
            mem[r[rn] + ((w >> 10) & 0xFFF)] = r[rd] & 0xFF
        elif (w & 0xFFE0FC00) == 0x38606800:  # LDRB Wt, [Xn, Xm]
            r[rd] = read_u8(r[rn] + r[rm])
        elif (w & 0xFFE0FC00) == 0x38206800:  # STRB Wt, [Xn, Xm]
            mem[r[rn] + r[rm]] = r[rd] & 0xFF
        elif (w & 0xFFC00000) == 0x3DC00000:  # LDR Qt, [Xn, #uimm*16]
            lo, hi = struct.unpack_from("<QQ", mem, r[rn] + ((w >> 10) & 0xFFF) * 16)
            vregs[rd] = [lo, hi]
        elif (w & 0xFFC00000) == 0x3D800000:  # STR Qt, [Xn, #uimm*16]
            struct.pack_into("<QQ", mem, r[rn] + ((w >> 10) & 0xFFF) * 16, vregs[rd][0] & M64, vregs[rd][1] & M64)
        elif (w & 0xFFC00000) == 0xFD400000:  # LDR Dt, [Xn, #uimm*8]
            vregs[rd] = [read_u64(r[rn] + ((w >> 10) & 0xFFF) * 8), 0]
        elif (w & 0xFFFFFC00) == 0x9E660000:  # FMOV Xd, Dn
            r[rd] = vregs[rn][0] & M64
        elif (w & 0xFFFFFC00) == 0x9E670000:  # FMOV Dd, Xn
            vregs[rd] = [r[rn] & M64, 0]
        elif (w & 0xFFFFFFE0) == 0x6F00E400:  # MOVI Vd.2D, #0
            vregs[rd] = [0, 0]
        elif (w & 0xFFFFFC00) == 0x4E080C00:  # DUP Vd.2D, Xn
            vregs[rd] = [r[rn] & M64, r[rn] & M64]
        elif (w & 0xFFFFFC00) == 0x4E040C00:  # DUP Vd.4S, Wn
            lane = r[rn] & M32
            packed = lane | (lane << 32)
            vregs[rd] = [packed, packed]
        elif (w & 0xFFFFFC00) == 0x4E010C00:  # DUP Vd.16B, Wn
            b = r[rn] & 0xFF
            q = int.from_bytes(bytes([b] * 8), "little")
            vregs[rd] = [q, q]
        elif (w & 0xFFE0FC00) == 0x4EE08400:  # ADD Vd.2D, Vn.2D, Vm.2D
            vregs[rd] = [(vregs[rn][0] + vregs[rm][0]) & M64, (vregs[rn][1] + vregs[rm][1]) & M64]
        elif (w & 0xFFE0FC00) == 0x6EE08400:  # SUB Vd.2D, Vn.2D, Vm.2D
            vregs[rd] = [(vregs[rn][0] - vregs[rm][0]) & M64, (vregs[rn][1] - vregs[rm][1]) & M64]
        elif (w & 0xFFE0FC00) == 0x6E208C00:  # CMEQ Vd.16B, Vn.16B, Vm.16B
            a = struct.pack("<QQ", vregs[rn][0], vregs[rn][1])
            b = struct.pack("<QQ", vregs[rm][0], vregs[rm][1])
            res = bytes(0xFF if x == y else 0 for x, y in zip(a, b))
            vregs[rd] = list(struct.unpack("<QQ", res))
        elif (w & 0xFFFFFC00) == 0x6E30A800:  # UMAXV Bd, Vn.16B
            a = struct.pack("<QQ", vregs[rn][0], vregs[rn][1])
            vregs[rd] = [max(a), 0]
        elif (w & 0xFFE0FC00) == 0x6EA08C00:  # CMEQ Vd.4S, Vn.4S, Vm.4S
            a = struct.unpack("<4I", struct.pack("<QQ", vregs[rn][0], vregs[rn][1]))
            b = struct.unpack("<4I", struct.pack("<QQ", vregs[rm][0], vregs[rm][1]))
            res = [M32 if x == y else 0 for x, y in zip(a, b)]
            vregs[rd] = list(struct.unpack("<QQ", struct.pack("<4I", *res)))
        elif (w & 0xFFE0FC00) == 0x6EE08C00:  # CMEQ Vd.2D, Vn.2D, Vm.2D
            vregs[rd] = [M64 if vregs[rn][0] == vregs[rm][0] else 0, M64 if vregs[rn][1] == vregs[rm][1] else 0]
        elif (w & 0xFFE0FC00) == 0x4EE03400:  # CMGT Vd.2D, Vn.2D, Vm.2D
            vregs[rd] = [M64 if s64(vregs[rn][0]) > s64(vregs[rm][0]) else 0, M64 if s64(vregs[rn][1]) > s64(vregs[rm][1]) else 0]
        elif (w & 0xFFE0FC00) == 0x4EE03C00:  # CMGE Vd.2D, Vn.2D, Vm.2D
            vregs[rd] = [M64 if s64(vregs[rn][0]) >= s64(vregs[rm][0]) else 0, M64 if s64(vregs[rn][1]) >= s64(vregs[rm][1]) else 0]
        elif (w & 0xFFE0FC00) == 0x4E201C00:  # AND Vd.16B, Vn.16B, Vm.16B
            vregs[rd] = [vregs[rn][0] & vregs[rm][0], vregs[rn][1] & vregs[rm][1]]
        elif (w & 0xFFE0FC00) == 0x4EA01C00:  # ORR Vd.16B, Vn.16B, Vm.16B
            vregs[rd] = [vregs[rn][0] | vregs[rm][0], vregs[rn][1] | vregs[rm][1]]
        elif (w & 0xFFE0FC00) == 0x6E201C00:  # EOR Vd.16B, Vn.16B, Vm.16B
            vregs[rd] = [vregs[rn][0] ^ vregs[rm][0], vregs[rn][1] ^ vregs[rm][1]]
        elif (w & 0xFFE0FC00) == 0x6EA01C00:  # BIT Vd.16B, Vn.16B, Vm.16B
            vregs[rd] = [
                (vregs[rn][0] & vregs[rm][0]) | (vregs[rd][0] & (~vregs[rm][0] & M64)),
                (vregs[rn][1] & vregs[rm][1]) | (vregs[rd][1] & (~vregs[rm][1] & M64)),
            ]
        elif (w & 0xFFFFFC00) == 0x4E205800:  # CNT Vd.16B, Vn.16B
            a = struct.pack("<QQ", vregs[rn][0], vregs[rn][1])
            res = bytes(bin(x).count("1") for x in a)
            vregs[rd] = list(struct.unpack("<QQ", res))
        elif (w & 0xFFFFFC00) == 0x0E205800:  # CNT Vd.8B, Vn.8B
            a = struct.pack("<Q", vregs[rn][0])
            res = bytes(bin(x).count("1") for x in a)
            vregs[rd] = [struct.unpack("<Q", res)[0], 0]
        elif (w & 0xFFFFFC00) == 0x4E31B800:  # ADDV Bd, Vn.16B
            a = struct.pack("<QQ", vregs[rn][0], vregs[rn][1])
            vregs[rd] = [sum(a) & 0xFF, 0]
        elif (w & 0xFFFFFC00) == 0x0E31B800:  # ADDV Bd, Vn.8B
            a = struct.pack("<Q", vregs[rn][0])
            vregs[rd] = [sum(a) & 0xFF, 0]
        elif (w & 0xFFFFFC00) == 0x4E183C00:  # UMOV Xd, Vn.D[1]
            r[rd] = vregs[rn][1] & M64
        elif (w & 0xFFFFFC00) == 0x5EF1B800:  # ADDP Dd, Vn.2D
            vregs[rd] = [(vregs[rn][0] + vregs[rn][1]) & M64, 0]
        elif (w & 0xFFFFFC00) == 0xDAC00000:  # RBIT Xd, Xn
            x = r[rn] & M64
            r[rd] = int(f"{x:064b}"[::-1], 2)
        elif (w & 0xFFFFFC00) == 0xDAC01000:  # CLZ Xd, Xn
            x = r[rn] & M64
            r[rd] = 64 if x == 0 else (64 - x.bit_length())
        elif (w & 0xFFC0FC00) == 0xD340FC00:  # LSR Xd, Xn, #sh
            r[rd] = (r[rn] & M64) >> ((w >> 16) & 63)
        elif (w & 0xFFC00000) == 0xD3400000:  # LSL Xd, Xn, #sh
            r[rd] = (r[rn] << ((64 - ((w >> 16) & 63)) & 63)) & M64
        elif (w & 0xFFC0FC00) == 0x9340FC00:  # ASR Xd, Xn, #sh
            r[rd] = (s64(r[rn]) >> ((w >> 16) & 63)) & M64
        elif (w & 0xFFE0FC00) == 0x9AC02000:  # LSLV
            r[rd] = ((r[rn] & M64) << (r[rm] & 63)) & M64
        elif (w & 0xFFE0FC00) == 0x9AC02400:  # LSRV
            r[rd] = (r[rn] & M64) >> (r[rm] & 63)
        elif (w & 0xFFE0FC00) == 0x9AC02800:  # ASRV
            r[rd] = (s64(r[rn]) >> (r[rm] & 63)) & M64
        elif (w & 0xFFE0FC00) == 0x9AC00C00:  # SDIV
            a, b = s64(r[rn]), s64(r[rm])
            r[rd] = 0 if b == 0 else (int(a / b) & M64)
        elif (w & 0xFFE0FC00) == 0x9AC00800:  # UDIV
            a, b = r[rn] & M64, r[rm] & M64
            r[rd] = 0 if b == 0 else ((a // b) & M64)
        elif (w & 0xFFE08000) == 0x9B008000:  # MSUB Xd, Xn, Xm, Xa
            ra = (w >> 10) & 31
            r[rd] = (r[ra] - r[rn] * r[rm]) & M64
        elif (w & 0xFFE0FC00) == 0x8A000000:  # AND
            r[rd] = (r[rn] & r[rm]) & M64
        elif (w & 0xFFE0FFE0) == 0xAA0003E0:  # MOV Xd, Xm
            r[rd] = r[rm] & M64
        elif (w & 0xFFE0FFE0) == 0xAA2003E0:  # MVN Xd, Xm
            r[rd] = (~r[rm]) & M64
        elif (w & 0xFFE0FC00) == 0xAA000000:  # ORR
            r[rd] = (r[rn] | r[rm]) & M64
        elif (w & 0xFFE0FC00) == 0xCA000000:  # EOR
            r[rd] = (r[rn] ^ r[rm]) & M64
        elif (w & 0xFFFF0FE0) == 0x9A9F07E0:  # CSET Xd, cond (encoded inverted)
            cond = ((w >> 12) & 15) ^ 1
            r[rd] = 1 if check_cond(cond, flags) else 0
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
        elif (w & 0xFFFFFC00) == 0x8B316000:  # ADD Xd, Xn, X17, UXTX (SP-safe)
            r[rd] = (r[rn] + r[17]) & M64
        elif (w & 0xFFE0FFE0) == 0xCB0003E0:  # NEG Xd, Xm
            r[rd] = (-r[rm]) & M64
        elif (w & 0xFFE0FC00) == 0xCB000000:  # SUB Xd, Xn, Xm
            r[rd] = (r[rn] - r[rm]) & M64
        elif (w & 0xFFE0FC00) == 0x9B007C00:  # MUL Xd, Xn, Xm
            r[rd] = (r[rn] * r[rm]) & M64
        elif (w & 0xFF80001F) == 0xF100001F or (w & 0xFFE0FC1F) == 0xEB00001F:  # CMP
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
    targets: list[int] = []
    i = fn_start
    while i < len(words):
        w = words[i]
        if (w & 0xFC000000) == 0x94000000:
            imm = w & 0x3FFFFFF
            if imm & 0x2000000:
                imm -= 0x4000000
            targets.append(i + imm)
        if w == 0xD65F03C0:
            break
        i += 1
    return targets


def _find_alloc_idx(words: list[int]) -> int:
    for i in range(len(words) - 4):
        if words[i] == 0xA9BF7BFD and words[i + 3] == 0x91001C00 and words[i + 4] == 0x928000E1:
            return i
    raise AssertionError("Could not locate __rt_alloc in ARM64 binary")


def _find_s23_kernel_entries(words: list[int]) -> dict[str, int]:
    """Locate all 18 Stage 23 kernel entries + `__rt_alloc` + `__rt_fault_oob` via BL dispatch."""
    alloc_idx = _find_alloc_idx(words)
    prologues = [i for i, w in enumerate(words) if w == 0xA9BF7BFD]
    g_sj: list[int] = []
    g_csv: list[int] = []
    g_dict: list[int] = []
    g_pack: list[int] = []
    g_bm: list[int] = []
    for p in prologues:
        bls = _extract_bl_targets_in_fn(words, p)
        if len(bls) == 4 and all(t > p for t in bls) and not g_sj:
            g_sj = bls
        elif len(bls) == 1 and all(t > p for t in bls) and g_sj and not g_csv:
            g_csv = bls
        elif len(bls) == 1 and all(t > p for t in bls) and g_csv and not g_dict:
            g_dict = bls
        elif len(bls) == 3 and all(t > p for t in bls) and g_dict and not g_pack:
            g_pack = bls
        elif len(bls) == 9 and all(t > p for t in bls) and g_pack and not g_bm:
            g_bm = bls
            break
    assert len(g_sj) == 4, f"Expected 4 Stage 23 sort/join BL targets, got {g_sj}"
    assert len(g_csv) == 1, f"Expected 1 Stage 23 csv BL target, got {g_csv}"
    assert len(g_dict) == 1, f"Expected 1 Stage 23 dict BL target, got {g_dict}"
    assert len(g_pack) == 3, f"Expected 3 Stage 23 pack/delta BL targets, got {g_pack}"
    assert len(g_bm) == 9, f"Expected 9 Stage 23 bitmap BL targets, got {g_bm}"
    entries = {
        "__rt_alloc": alloc_idx,
        "col_radix_sort_i64": g_sj[0],
        "col_merge4_i64": g_sj[1],
        "col_hash_join_2k_build_i64": g_sj[2],
        "col_hash_join_2k_probe_i64": g_sj[3],
        "csv_parse_chunk_str_i64": g_csv[0],
        "col_dict_intern_chunk": g_dict[0],
        "col_reserve_u8": g_pack[0],
        "col_pack_i32_chunk": g_pack[1],
        "col_encode_delta_i64_chunk": g_pack[2],
        "col_pred_bitmap_i64": g_bm[0],
        "col_pred_bitmap_range_i64": g_bm[1],
        "col_pred_bitmap_i32": g_bm[2],
        "col_bitmap_and": g_bm[3],
        "col_bitmap_or": g_bm[4],
        "col_bitmap_and_in": g_bm[5],
        "col_bitmap_or_in": g_bm[6],
        "col_bitmap_count": g_bm[7],
        "col_bitmap_sum_range_i64": g_bm[8],
    }
    # Locate __rt_fault_oob at the tail of col_bitmap_sum_range_i64 (after final RET)
    c_end = entries["col_bitmap_sum_range_i64"]
    rets = 0
    while c_end < len(words) and rets < 2:
        if words[c_end] == 0xD65F03C0:
            rets += 1
        c_end += 1
    oob_bl = words[c_end]
    assert (oob_bl & 0xFC000000) == 0x94000000
    imm = oob_bl & 0x3FFFFFF
    if imm & 0x2000000:
        imm -= 0x4000000
    entries["__rt_fault_oob"] = c_end + imm
    return entries


def _py_encode_delta_chunk(vals: list[int], n: int, prev: int) -> bytes:
    out = bytearray()
    for i in range(n):
        v = vals[i]
        d = ((v - prev) + (1 << 63)) % (1 << 64) - (1 << 63)
        prev = v
        u = ((d << 1) ^ (d >> 63)) & 0xFFFFFFFFFFFFFFFF
        while u >= 128:
            out.append((u & 127) | 128)
            u >>= 7
        out.append(u)
    return bytes(out)


def _run_all_18_s23_kernels_in_vm(
    words: list[int],
    entries: dict[str, int],
    *,
    code_vaddr: int,
    rodata: bytes,
    rodata_vaddr: int,
) -> None:
    kw = dict(
        code_vaddr=code_vaddr,
        rodata=rodata,
        rodata_vaddr=rodata_vaddr,
        alloc_idx=entries["__rt_alloc"],
        oob_idx=entries["__rt_fault_oob"],
    )
    I64_MIN = -(1 << 63)
    I64_MAX = (1 << 63) - 1

    # 1. col_radix_sort_i64 (ASC & DESC, negatives, INT64_MIN/MAX, constant-byte skip, empty & 1-elem)
    mem = bytearray(0x60000)
    vals = [42, -1000, I64_MAX, 0, I64_MIN, 42, -1, 1, 999999999999, -999999999999, 7, 7, -50]
    raw = struct.pack(f"<{len(vals)}q", *vals)
    mem[512 : 512 + len(raw)] = raw
    struct.pack_into("<QQQ", mem, 0, 512, len(raw), 0)
    for desc in (0, 1):
        hdr = _exec_a64_vm_v5(words, entries["col_radix_sort_i64"], mem, [0, 0, len(vals), desc], **kw)
        ptr, ln, _ = struct.unpack_from("<QQQ", mem, hdr)
        assert ln == len(vals)
        got = list(struct.unpack_from(f"<{ln}q", mem, ptr))
        assert got == sorted(vals, reverse=(desc == 1))
    # Constant-byte skip case (all values in 0..255 -> 7 passes skipped!)
    small = [200, 3, 15, 0, 255, 128, 3, 42, 19]
    mem[2048 : 2048 + len(small) * 8] = struct.pack(f"<{len(small)}q", *small)
    struct.pack_into("<QQQ", mem, 32, 2048, len(small) * 8, 0)
    hdr_s = _exec_a64_vm_v5(words, entries["col_radix_sort_i64"], mem, [32, 0, len(small), 0], **kw)
    ps, ls, _ = struct.unpack_from("<QQQ", mem, hdr_s)
    assert list(struct.unpack_from(f"<{ls}q", mem, ps)) == sorted(small)
    # Empty & 1-elem edge cases
    hdr_0 = _exec_a64_vm_v5(words, entries["col_radix_sort_i64"], mem, [32, 0, 0, 0], **kw)
    assert struct.unpack_from("<QQQ", mem, hdr_0)[1] == 0
    hdr_1 = _exec_a64_vm_v5(words, entries["col_radix_sort_i64"], mem, [32, 0, 1, 1], **kw)
    p1, l1, _ = struct.unpack_from("<QQQ", mem, hdr_1)
    assert l1 == 1 and struct.unpack_from("<q", mem, p1)[0] == 200

    # 2. col_merge4_i64 (ASC & DESC, including an empty partition!)
    mem = bytearray(0x60000)
    parts_asc = [[-10, 0, 5, 100], [], [-50, 5, 7], [I64_MIN, 1, 2, I64_MAX]]
    for desc in (0, 1):
        ps_list = [sorted(p, reverse=(desc == 1)) for p in parts_asc]
        hdrs = []
        off = 512
        for idx, p in enumerate(ps_list):
            h = 64 + idx * 32
            if p:
                mem[off : off + len(p) * 8] = struct.pack(f"<{len(p)}q", *p)
            struct.pack_into("<QQQ", mem, h, off, len(p), len(p))
            off += max(len(p), 1) * 8
            hdrs.append(h)
        m_hdr = _exec_a64_vm_v5(words, entries["col_merge4_i64"], mem, hdrs + [desc], **kw)
        mp, ml, _ = struct.unpack_from("<QQQ", mem, m_hdr)
        exp = sorted([x for p in ps_list for x in p], reverse=(desc == 1))
        assert ml == len(exp) and list(struct.unpack_from(f"<{ml}q", mem, mp)) == exp

    # 3 & 4. col_hash_join_2k_build_i64 + col_hash_join_2k_probe_i64 (composite 2-key + M:N)
    mem = bytearray(0x60000)
    rk1 = [1, 1, 2, -5, 1]
    rk2 = [10, 20, 10, 99, 10]
    rv = [100, 200, 300, 400, 50]
    lk1 = [1, 2, 1, 9, -5, 1]
    lk2 = [10, 10, 20, 10, 99, 10]
    lv = [2, 3, 4, 5, 6, 7]
    raw_r = struct.pack("<5q5q5q", *rk1, *rk2, *rv)
    mem[512 : 512 + len(raw_r)] = raw_r
    struct.pack_into("<QQQ", mem, 0, 512, len(raw_r), 0)
    raw_l = struct.pack("<6q6q6q", *lk1, *lk2, *lv)
    mem[1024 : 1024 + len(raw_l)] = raw_l
    struct.pack_into("<QQQ", mem, 32, 1024, len(raw_l), 0)
    # JoinCols2Spec: off_k1, off_k2, off_v
    struct.pack_into("<3Q", mem, 64, 0, 40, 80)   # right spec @ 64
    struct.pack_into("<3Q", mem, 96, 0, 48, 96)   # left spec @ 96
    cap = 32
    # HashJoinTable2K @ 2048: k1@0, k2@8, sums@16, cnts@24, used@32, mask@40
    for idx in range(5):
        vh = 2200 + idx * 32
        vd = 3000 + idx * (cap * 8)
        struct.pack_into("<QQQ", mem, vh, vd, cap, cap)
        struct.pack_into("<Q", mem, 2048 + idx * 8, vh)
    struct.pack_into("<Q", mem, 2048 + 40, cap - 1)
    struct.pack_into("<QQQ", mem, 2500, 2600, 3, 3)  # out3
    _exec_a64_vm_v5(words, entries["col_hash_join_2k_build_i64"], mem, [0, 64, len(rk1), 2048], **kw)
    _exec_a64_vm_v5(words, entries["col_hash_join_2k_probe_i64"], mem, [32, 96, len(lk1), 2048, 2500], **kw)
    mc, sl, sr = struct.unpack_from("<3q", mem, 2600)
    exp_mc = sum(1 for a1, a2 in zip(lk1, lk2) for b1, b2 in zip(rk1, rk2) if a1 == b1 and a2 == b2)
    exp_sl = sum(lv_i for a1, a2, lv_i in zip(lk1, lk2, lv) for b1, b2 in zip(rk1, rk2) if a1 == b1 and a2 == b2)
    exp_sr = sum(rv_i for a1, a2 in zip(lk1, lk2) for b1, b2, rv_i in zip(rk1, rk2, rv) if a1 == b1 and a2 == b2)
    assert (mc, sl, sr) == (exp_mc, exp_sl, exp_sr)

    # 5, 6, 7, 8, 9. Streaming CSV str+i64 + Dict Intern + Reserve + Pack i32 + Delta Chunk
    mem = bytearray(0x60000)
    csv_data = (
        b"alpha, -100\r\n"
        b"beta, +250\n"
        b"alpha, 300\n"
        b"\n"
        b"gamma_long_token_1234567890, 999999\r\n"
        b"beta, -1\n"
    )
    mem[512 : 512 + len(csv_data)] = csv_data
    struct.pack_into("<QQQ", mem, 0, 512, len(csv_data), 0)
    # CsvChunkSpec @ 64: start, end, delim=44, col_a=0, col_b=1
    struct.pack_into("<5Q", mem, 64, 0, len(csv_data), 44, 0, 1)
    struct.pack_into("<QQQ", mem, 128, 2000, 16, 16)  # out_s
    struct.pack_into("<QQQ", mem, 160, 2200, 16, 16)  # out_l
    struct.pack_into("<QQQ", mem, 192, 2400, 16, 16)  # out_i
    n_rows = _exec_a64_vm_v5(words, entries["csv_parse_chunk_str_i64"], mem, [0, 64, 128, 160, 192], **kw)
    assert n_rows == 5
    got_s = list(struct.unpack_from("<5q", mem, 2000))
    got_l = list(struct.unpack_from("<5q", mem, 2200))
    got_i = list(struct.unpack_from("<5q", mem, 2400))
    got_strs = [csv_data[s : s + ln].decode() for s, ln in zip(got_s, got_l)]
    assert got_strs == ["alpha", "beta", "alpha", "gamma_long_token_1234567890", "beta"]
    assert got_i == [-100, 250, 300, 999999, -1]

    # col_dict_intern_chunk (StreamDict: cap@0, n_dict@8, offs@16, lens@24, codes@32, vals_off@40, vals_len@48)
    cap_d = 16
    struct.pack_into("<QQ", mem, 3000, cap_d, 0)
    for idx, init_v in enumerate((-1, 0, 0, 0, 0)):
        vh = 3100 + idx * 32
        vd = 4000 + idx * (cap_d * 8)
        struct.pack_into("<QQQ", mem, vh, vd, cap_d, cap_d)
        struct.pack_into(f"<{cap_d}q", mem, vd, *([init_v] * cap_d))
        struct.pack_into("<Q", mem, 3000 + 16 + idx * 8, vh)
    struct.pack_into("<QQQ", mem, 3300, 5000, 16, 16)  # out_codes Vec[int]
    rc_ok = _exec_a64_vm_v5(words, entries["col_dict_intern_chunk"], mem, [0, 128, 160, n_rows, 3000, 3300], **kw)
    assert rc_ok == 1
    assert struct.unpack_from("<q", mem, 3008)[0] == 3  # sd.n_dict == 3
    got_codes = list(struct.unpack_from("<5q", mem, 5000))
    assert got_codes == [0, 1, 0, 2, 1]
    # Test 50% load-factor full return (0): cap=4 -> limit=2, 3 distinct strings must return 0!
    struct.pack_into("<QQ", mem, 3000, 4, 0)
    struct.pack_into("<4q", mem, 4000, -1, -1, -1, -1)
    assert _exec_a64_vm_v5(words, entries["col_dict_intern_chunk"], mem, [0, 128, 160, n_rows, 3000, 3300], **kw) == 0

    # col_reserve_u8 + col_pack_i32_chunk
    struct.pack_into("<QQQ", mem, 3400, 0, 0, 0)  # empty Vec[u8]
    _exec_a64_vm_v5(words, entries["col_reserve_u8"], mem, [3400, 256], **kw)
    rp, rl, rc = struct.unpack_from("<QQQ", mem, 3400)
    assert rl == 0 and rc >= 256 and rp > 0
    _exec_a64_vm_v5(words, entries["col_pack_i32_chunk"], mem, [3300, n_rows, 3400], **kw)
    rp, rl, _ = struct.unpack_from("<QQQ", mem, 3400)
    assert rl == n_rows * 4
    assert list(struct.unpack_from(f"<{n_rows}i", mem, rp)) == got_codes

    # col_encode_delta_i64_chunk (2 consecutive chunks sharing prev_box!)
    struct.pack_into("<QQQ", mem, 3450, 0, 0, 0)  # out Vec[u8]
    struct.pack_into("<q", mem, 3550, 0)          # prev_box data
    struct.pack_into("<QQQ", mem, 3520, 3550, 1, 1)  # prev_box Vec[int]
    _exec_a64_vm_v5(words, entries["col_reserve_u8"], mem, [3450, 128], **kw)
    _exec_a64_vm_v5(words, entries["col_encode_delta_i64_chunk"], mem, [192, 3, 3520, 3450], **kw)
    dp1, dl1, _ = struct.unpack_from("<QQQ", mem, 3450)
    assert bytes(mem[dp1 : dp1 + dl1]) == _py_encode_delta_chunk(got_i[:3], 3, 0)
    assert struct.unpack_from("<q", mem, 3550)[0] == got_i[2]
    # Chunk 2: remaining 2 values continuing seamlessly from prev_box[0] == got_i[2]
    struct.pack_into("<QQQ", mem, 3480, 2400 + 24, 2, 2)
    _exec_a64_vm_v5(words, entries["col_encode_delta_i64_chunk"], mem, [3480, 2, 3520, 3450], **kw)
    dp2, dl2, _ = struct.unpack_from("<QQQ", mem, 3450)
    assert bytes(mem[dp2 : dp2 + dl2]) == _py_encode_delta_chunk(got_i, 5, 0)
    assert struct.unpack_from("<q", mem, 3550)[0] == got_i[4]

    # 10-18. ALL 9 NEON 128-bit Predicate Bitmap, CNT+ADDV, and RBIT+CLZ Masked Sum kernels!
    mem = bytearray(0x60000)
    # 195 rows = 3 full 64-row words + 3-row tail -> exercises 128-row CNT.16B, odd word CNT.8B, masked tail!
    n_bm = 195
    col_v = [((i * 37) % 100) - 50 for i in range(n_bm)]
    col_v[0] = I64_MIN
    col_v[63] = I64_MAX
    col_v[64] = 10
    col_v[194] = 10
    col_c = [i % 5 for i in range(n_bm)]
    off_v = 0
    off_c = n_bm * 8 + 64
    mem[512 + off_v : 512 + off_v + n_bm * 8] = struct.pack(f"<{n_bm}q", *col_v)
    mem[512 + off_c : 512 + off_c + n_bm * 4] = struct.pack(f"<{n_bm}i", *col_c)
    struct.pack_into("<QQQ", mem, 0, 512, off_c + n_bm * 4, 0)

    def read_bm(hdr_addr: int) -> list[int]:
        p, ln, _ = struct.unpack_from("<QQQ", mem, hdr_addr)
        return list(struct.unpack_from(f"<{ln}Q", mem, p))

    def py_bm(preds: list[bool]) -> list[int]:
        nw = (len(preds) + 63) // 64
        ws = [0] * nw
        for idx, ok in enumerate(preds):
            if ok:
                ws[idx >> 6] |= 1 << (idx & 63)
        return ws

    # All 6 PRED_* ops on col_pred_bitmap_i64 (use distinct heap regions so bitmaps don't alias!)
    heap_cursor = 0x20000

    def vm_alloc_call(fn_name: str, call_regs: list[int]) -> int:
        nonlocal heap_cursor
        res = _exec_a64_vm_v5(words, entries[fn_name], mem, call_regs, heap_start=heap_cursor, **kw)
        heap_cursor += 0x1000
        return res

    op_fns = [
        lambda v, t: v == t,
        lambda v, t: v != t,
        lambda v, t: v > t,
        lambda v, t: v >= t,
        lambda v, t: v < t,
        lambda v, t: v <= t,
    ]
    bm_hdrs = []
    for op_i, fn in enumerate(op_fns):
        h = vm_alloc_call("col_pred_bitmap_i64", [0, off_v, n_bm, op_i, 10])
        got_w = read_bm(h)
        exp_w = py_bm([fn(v, 10) for v in col_v])
        assert got_w == exp_w, f"pred_bitmap_i64 mismatch for op={op_i}"
        cnt = _exec_a64_vm_v5(words, entries["col_bitmap_count"], mem, [h, n_bm], **kw)
        assert cnt == sum(1 for v in col_v if fn(v, 10))
        bm_hdrs.append(h)

    # col_pred_bitmap_range_i64 (including INT64_MIN..INT64_MAX overflow-free test!)
    for lo, hi in ((-20, 20), (I64_MIN, I64_MAX), (1000, 2000)):
        hr = vm_alloc_call(
            "col_pred_bitmap_range_i64",
            [0, off_v, n_bm, lo & 0xFFFFFFFFFFFFFFFF, hi & 0xFFFFFFFFFFFFFFFF],
        )
        assert read_bm(hr) == py_bm([lo <= v <= hi for v in col_v])
        assert _exec_a64_vm_v5(words, entries["col_bitmap_count"], mem, [hr, n_bm], **kw) == sum(
            1 for v in col_v if lo <= v <= hi
        )

    # col_pred_bitmap_i32
    hc = vm_alloc_call("col_pred_bitmap_i32", [0, off_c, n_bm, 2])
    exp_c = py_bm([c == 2 for c in col_c])
    assert read_bm(hc) == exp_c

    # col_bitmap_and & col_bitmap_or (verify inputs are distinct bitmaps!)
    h_ge = bm_hdrs[3]  # v >= 10
    w_ge = read_bm(h_ge)
    assert w_ge != exp_c
    h_and = vm_alloc_call("col_bitmap_and", [h_ge, hc])
    h_or = vm_alloc_call("col_bitmap_or", [h_ge, hc])
    assert read_bm(h_and) == [a & b for a, b in zip(w_ge, exp_c)]
    assert read_bm(h_or) == [a | b for a, b in zip(w_ge, exp_c)]

    # col_bitmap_and_in & col_bitmap_or_in (in-place NEON 128-bit)
    h_copy = vm_alloc_call("col_pred_bitmap_i64", [0, off_v, n_bm, 3, 10])
    _exec_a64_vm_v5(words, entries["col_bitmap_and_in"], mem, [h_copy, hc], **kw)
    assert read_bm(h_copy) == [a & b for a, b in zip(w_ge, exp_c)]
    _exec_a64_vm_v5(words, entries["col_bitmap_or_in"], mem, [h_copy, h_ge], **kw)
    assert read_bm(h_copy) == w_ge

    # col_bitmap_sum_range_i64: all-0 word (skip 64), all-1 word (NEON add.2d), sparse word (RBIT+CLZ), + tail!
    # Build custom bitmap: word 0 = 0 (skip-0), word 1 = all-1 (-1), word 2 = sparse, word 3 = tail 0b101
    custom_w = [0, 0xFFFFFFFFFFFFFFFF, (1 << 0) | (1 << 17) | (1 << 63), 0b101]
    struct.pack_into("<4Q", mem, 6000, *custom_w)
    struct.pack_into("<QQQ", mem, 5900, 6000, 4, 4)
    # Use clean non-overflowing int64 column at off_v2
    col_v2 = [(i + 1) * 3 - 50 for i in range(n_bm)]
    off_v2 = off_c + n_bm * 4 + 64
    mem[512 + off_v2 : 512 + off_v2 + n_bm * 8] = struct.pack(f"<{n_bm}q", *col_v2)
    struct.pack_into("<QQQ", mem, 0, 512, off_v2 + n_bm * 8, 0)
    got_sum = _exec_a64_vm_v5(words, entries["col_bitmap_sum_range_i64"], mem, [0, off_v2, 5900, 0, n_bm], **kw)
    exp_sum = sum(col_v2[i] for i in range(n_bm) if (custom_w[i >> 6] >> (i & 63)) & 1)
    assert got_sum == exp_sum
    # Sub-range starting at word_start=1 (n=131 rows: word 1 all-1, word 2 sparse, word 3 tail)
    got_sub = _exec_a64_vm_v5(
        words, entries["col_bitmap_sum_range_i64"], mem, [0, off_v2 + 64 * 8, 5900, 1, n_bm - 64], **kw
    )
    exp_sub = sum(col_v2[i] for i in range(64, n_bm) if (custom_w[i >> 6] >> (i & 63)) & 1)
    assert got_sub == exp_sub

    # OOB fault checks
    with pytest.raises(IndexError):
        _exec_a64_vm_v5(words, entries["col_bitmap_sum_range_i64"], mem, [0, off_v2, 5900, 2, 500], **kw)
    with pytest.raises(IndexError):
        _exec_a64_vm_v5(words, entries["col_pred_bitmap_i64"], mem, [0, off_v2, 99999, 0, 1], **kw)


def _compile_arm64(pac_mini_bin: Path, src_path: Path, out_path: Path, target: str) -> bytes:
    r = subprocess.run(
        [
            str(pac_mini_bin),
            "build",
            "--backend",
            "fast",
            "--target",
            target,
            "--stdlib",
            str(STDLIB_DIR),
            "-o",
            str(out_path),
            str(src_path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert r.returncode == 0, f"{target} build failed:\n{r.stderr}"
    return out_path.read_bytes()


def test_stage23_arm64_neon_columnar_v5_elf64_and_macho64_vm(
    pac_mini_bin: Path, tmp_path: Path
) -> None:
    """Verify ALL 18 Stage 23 Columnar v5 kernels on BOTH Linux ELF64 & macOS Mach-O64."""
    src_path = tmp_path / "arm64_col_v5.pa"
    src_path.write_text(
        "from libpa.io import fs_mmap_ro, fs_munmap_ro\n"
        "from libpa.table import (\n"
        "    CsvStreamSpec,\n"
        "    HashJoinTable2K,\n"
        "    JoinCols2Spec,\n"
        "    StreamDict,\n"
        "    col_bitmap_and,\n"
        "    col_bitmap_and_in,\n"
        "    col_bitmap_count,\n"
        "    col_bitmap_or,\n"
        "    col_bitmap_or_in,\n"
        "    col_bitmap_sum_range_i64,\n"
        "    col_dict_intern_chunk,\n"
        "    col_encode_delta_i64_chunk,\n"
        "    col_hash_join_2k_build_i64,\n"
        "    col_hash_join_2k_probe_i64,\n"
        "    col_merge4_i64,\n"
        "    col_pack_i32_chunk,\n"
        "    col_pred_bitmap_i32,\n"
        "    col_pred_bitmap_i64,\n"
        "    col_pred_bitmap_range_i64,\n"
        "    col_radix_sort_i64,\n"
        "    col_reserve_u8,\n"
        "    csv_parse_chunk_str_i64,\n"
        ")\n"
        "\n"
        "def _dispatch_s23_sj(buf, jspec, ht2, out3) -> int:\n"
        "    rs = col_radix_sort_i64(buf=buf, byte_off=0, n=8, desc=0)\n"
        "    mg = col_merge4_i64(a=rs, b=rs, c=rs, d=rs, desc=0)\n"
        "    col_hash_join_2k_build_i64(buf_r=buf, spec=jspec, nr=8, ht=mut(ht2))\n"
        "    col_hash_join_2k_probe_i64(buf_l=buf, spec=jspec, n=8, ht=ht2, out3=mut(out3))\n"
        "    return len(mg)\n"
        "\n"
        "def _dispatch_s23_csv(buf, cspec, os, ol, oi) -> int:\n"
        "    return csv_parse_chunk_str_i64(raw=buf, spec=mut(cspec), out_off=mut(os), out_len=mut(ol), out_i=mut(oi))\n"
        "\n"
        "def _dispatch_s23_dict(buf, os, ol, sd, oc) -> int:\n"
        "    return col_dict_intern_chunk(raw=buf, b_off=os, b_len=ol, n=8, sd=mut(sd), out_codes=mut(oc))\n"
        "\n"
        "def _dispatch_s23_pack(oi, oc, pb, ob) -> int:\n"
        "    col_reserve_u8(mut(ob), 64)\n"
        "    col_pack_i32_chunk(oc, 8, mut(ob))\n"
        "    col_encode_delta_i64_chunk(vals=oi, n=8, prev_box=mut(pb), out_bytes=mut(ob))\n"
        "    return len(ob)\n"
        "\n"
        "def _dispatch_s23_bm(buf) -> int:\n"
        "    b1 = col_pred_bitmap_i64(buf=buf, byte_off=0, n=8, op=0, target=1)\n"
        "    b2 = col_pred_bitmap_range_i64(buf=buf, byte_off=0, n=8, lo=0, hi=5)\n"
        "    b3 = col_pred_bitmap_i32(buf=buf, byte_off=0, n=8, target_code=1)\n"
        "    ba = col_bitmap_and(b1, b2)\n"
        "    bo = col_bitmap_or(b1, b3)\n"
        "    col_bitmap_and_in(mut(ba), bo)\n"
        "    col_bitmap_or_in(mut(bo), ba)\n"
        "    c = col_bitmap_count(bo, 8)\n"
        "    s = col_bitmap_sum_range_i64(buf=buf, byte_off=0, bm=bo, word_start=0, n=8)\n"
        "    return c + s\n"
        "\n"
        "def main() -> int:\n"
        "    v = fs_mmap_ro(\"/tmp/nonexistent_arm64_v5.pacol\")\n"
        "    if len(v) >= 256:\n"
        "        jspec = JoinCols2Spec(off_k1=0, off_k2=0, off_v=0)\n"
        "        ht2 = HashJoinTable2K(keys1=[0] * 16, keys2=[0] * 16, sums=[0] * 16, cnts=[0] * 16, used=[0] * 16, mask=15)\n"
        "        out3 = [0] * 3\n"
        "        cspec = CsvStreamSpec(pos=0, end=64, delim=44, col_s=0, col_i=1)\n"
        "        os = [0] * 8\n"
        "        ol = [0] * 8\n"
        "        oi = [0] * 8\n"
        "        oc = [0] * 8\n"
        "        pb = [0] * 1\n"
        "        ob: Vec[u8] = []\n"
        "        sd = StreamDict(cap=8, n_dict=0, offs=[-1] * 8, lens=[0] * 8, codes=[0] * 8, vals_off=[0] * 8, vals_len=[0] * 8)\n"
        "        a = _dispatch_s23_sj(buf=v, jspec=jspec, ht2=mut(ht2), out3=mut(out3))\n"
        "        c = _dispatch_s23_csv(buf=v, cspec=mut(cspec), os=mut(os), ol=mut(ol), oi=mut(oi))\n"
        "        e = _dispatch_s23_dict(buf=v, os=os, ol=ol, sd=mut(sd), oc=mut(oc))\n"
        "        d = _dispatch_s23_pack(oi=oi, oc=oc, pb=mut(pb), ob=mut(ob))\n"
        "        b = _dispatch_s23_bm(v)\n"
        "        print(a + b + c + d + e)\n"
        "    fs_munmap_ro(v)\n"
        "    return 0\n",
        encoding="utf-8",
    )

    for target, off, vaddr, check_hdr in (
        (
            "aarch64-linux",
            0x100,
            0x400100,
            lambda b: b[:4] == b"\x7fELF" and struct.unpack_from("<H", b, 18)[0] == 183,
        ),
        (
            "aarch64-macos",
            0x1000,
            0x100001000,
            lambda b: struct.unpack_from("<II", b, 0) == (0xFEEDFACF, 0x0100000C),
        ),
    ):
        raw = _compile_arm64(pac_mini_bin, src_path, tmp_path / f"v5_{target}", target)
        assert check_hdr(raw), f"Bad binary header for {target}"
        code_ro = raw[off:]
        words = list(struct.unpack_from(f"<{len(code_ro) // 4}I", code_ro, 0))
        wset = set(words)
        # Verify LLVM-confirmed NEON & bit-op encodings exist in BOTH ELF64 and Mach-O64
        assert 0x6E201C21 in wset, f"Missing NEON `eor v1.16b, v1.16b, v0.16b` in {target}"
        assert 0x4E205800 in wset, f"Missing NEON `cnt v0.16b, v0.16b` in {target}"
        assert 0x4E31B800 in wset, f"Missing NEON `addv b0, v0.16b` in {target}"
        assert 0x0E205800 in wset, f"Missing NEON `cnt v0.8b, v0.8b` in {target}"
        assert 0x0E31B800 in wset, f"Missing NEON `addv b0, v0.8b` in {target}"
        assert 0x4EE03C43 in wset, f"Missing NEON `cmge v3.2d, v2.2d, v0.2d` in {target}"
        assert 0x6E208C21 in wset, f"Missing NEON `cmeq v1.16b, v1.16b, v0.16b` in {target}"
        assert 0x6E30A822 in wset, f"Missing NEON `umaxv b2, v1.16b` in {target}"
        assert 0xDAC0018D in wset, f"Missing `rbit x13, x12` in {target}"
        assert 0xDAC011AD in wset, f"Missing `clz x13, x13` in {target}"

        entries = _find_s23_kernel_entries(words)
        _run_all_18_s23_kernels_in_vm(
            words,
            entries,
            code_vaddr=vaddr,
            rodata=code_ro,
            rodata_vaddr=vaddr,
        )


def _build_pacol_with_zone_maps(
    c0: list[int], c1: list[int], *, include_zm: bool = True
) -> bytes:
    """Build a valid PACOL001 v1 binary with 2 int64 columns and optional 65,536-row Zone Maps."""
    nrows = len(c0)
    assert len(c1) == nrows
    block_rows = 65536
    n_blocks = (nrows + block_rows - 1) // block_rows if nrows > 0 else 0

    # Header (32B) + 2 column descriptors (64B) + col0 data + col1 data + optional zm0 + zm1
    col0_off = 96
    col1_off = col0_off + nrows * 8
    zm0_off = (col1_off + nrows * 8) if include_zm else 0
    zm1_off = (zm0_off + n_blocks * 16) if include_zm else 0

    out = bytearray()
    out.extend(b"PACOL001")
    out.extend(struct.pack("<QQQ", nrows, 2, 0))
    # Col 0 descriptor: type=0 (COL_I64), idx=0, off, nbytes, zm_off
    out.extend(struct.pack("<IIQQQ", 0, 0, col0_off, nrows * 8, zm0_off))
    # Col 1 descriptor
    out.extend(struct.pack("<IIQQQ", 0, 1, col1_off, nrows * 8, zm1_off))
    out.extend(struct.pack(f"<{nrows}q", *c0))
    out.extend(struct.pack(f"<{nrows}q", *c1))
    if include_zm:
        for col in (c0, c1):
            for b in range(n_blocks):
                blk = col[b * block_rows : (b + 1) * block_rows]
                out.extend(struct.pack("<qq", min(blk), max(blk)))
    return bytes(out)


def test_stage23_1_arm64_zone_map_end_to_end_elf64_and_macho64_vm(
    pac_mini_bin: Path, tmp_path: Path
) -> None:
    """Compile real pure-Pa Stage 23.1 Zone Map queries to Linux ELF64 & macOS Mach-O64
    and execute them end-to-end on a 131,172-row (3-block) .pacol buffer + legacy buffer in the VM!"""
    src_path = tmp_path / "arm64_zm_e2e.pa"
    src_path.write_text(
        "from libpa.io import fs_mmap_ro, fs_munmap_ro\n"
        "from libpa.table import (\n"
        "    PRED_GE,\n"
        "    PRED_LT,\n"
        "    col_bitmap_count,\n"
        "    col_bitmap_sum_range_i64,\n"
        "    query_filter_agg_i64,\n"
        "    query_minmax_i64,\n"
        "    query_pred_bitmap_i64,\n"
        "    query_pred_bitmap_range_i64,\n"
        "    query_range_agg_i64,\n"
        "    table_has_zone_map,\n"
        "    table_read_meta,\n"
        "    table_zone_stats_pred,\n"
        "    table_zone_stats_range,\n"
        ")\n"
        "\n"
        "def _zm_probe_minmax(buf, out) -> int:\n"
        "    m = table_read_meta(buf)\n"
        "    mm = query_minmax_i64(buf, m, 0)\n"
        "    out[0] = 1 if table_has_zone_map(buf, m, 0) else 0\n"
        "    out[1] = mm.min_val\n"
        "    out[2] = mm.max_val\n"
        "    return mm.max_val - mm.min_val\n"
        "\n"
        "def _zm_probe_queries(buf, out) -> int:\n"
        "    m = table_read_meta(buf)\n"
        "    st_p = table_zone_stats_pred(buf=buf, meta=m, col_idx=0, op=PRED_GE, target=550)\n"
        "    st_r = table_zone_stats_range(buf=buf, meta=m, col_idx=0, lo=100, hi=550)\n"
        "    rg = query_range_agg_i64(buf=buf, meta=m, col_v=0, lo=550, hi=950)\n"
        "    fa = query_filter_agg_i64(buf=buf, meta=m, col_k=0, eq_k=920, col_v=1, gt_v=0)\n"
        "    bm1 = query_pred_bitmap_i64(buf=buf, meta=m, col_idx=0, op=PRED_LT, target=150)\n"
        "    bm2 = query_pred_bitmap_range_i64(buf=buf, meta=m, col_idx=0, lo=500, hi=950)\n"
        "    out[0] = st_p.total_blocks\n"
        "    out[1] = st_p.pruned_blocks\n"
        "    out[2] = st_p.all_pass_blocks\n"
        "    out[3] = st_r.pruned_blocks\n"
        "    out[4] = st_r.all_pass_blocks\n"
        "    out[5] = rg.count\n"
        "    out[6] = rg.total\n"
        "    out[7] = fa.count\n"
        "    out[8] = fa.total\n"
        "    out[9] = col_bitmap_count(bm1, m.n_rows)\n"
        "    out[10] = col_bitmap_sum_range_i64(buf=buf, byte_off=m.col_offs[1], bm=bm1, word_start=0, n=m.n_rows)\n"
        "    out[11] = col_bitmap_count(bm2, m.n_rows)\n"
        "    return out[0]\n"
        "\n"
        "def main() -> int:\n"
        "    v = fs_mmap_ro(\"/tmp/nonexistent_arm64_zm.pacol\")\n"
        "    if len(v) >= 256:\n"
        "        o1 = [0] * 4\n"
        "        o2 = [0] * 16\n"
        "        a = _zm_probe_minmax(v, mut(o1))\n"
        "        b = _zm_probe_queries(v, mut(o2))\n"
        "        print(a + b)\n"
        "    fs_munmap_ro(v)\n"
        "    return 0\n",
        encoding="utf-8",
    )

    # Construct 3-block (131,172 rows) dataset:
    # Block 0 (65,536 rows): c0 in [100..200], c1 = 10
    # Block 1 (65,536 rows): c0 in [500..600], c1 = 20
    # Block 2 (100 rows):    c0 in [900..999], c1 = 30
    b0 = [100 + (i % 101) for i in range(65536)]
    b1 = [500 + (i % 101) for i in range(65536)]
    b2 = [900 + i for i in range(100)]
    c0 = b0 + b1 + b2
    c1 = [10] * 65536 + [20] * 65536 + [30] * 100
    pacol_zm = _build_pacol_with_zone_maps(c0, c1, include_zm=True)
    # Also small 200-row legacy buffer (zm_offset == 0) to prove transparent fallback!
    c0_leg = [100 + (i % 100) for i in range(100)] + [500 + (i % 100) for i in range(50)] + [900 + i for i in range(50)]
    c1_leg = [10] * 100 + [20] * 50 + [30] * 50
    pacol_leg = _build_pacol_with_zone_maps(c0_leg, c1_leg, include_zm=False)

    exp_rg_cnt = sum(1 for x in c0 if 550 <= x <= 950)
    exp_rg_sum = sum(x for x in c0 if 550 <= x <= 950)
    exp_fa_cnt = sum(1 for x in c0 if x == 920)
    exp_fa_sum = sum(y for x, y in zip(c0, c1) if x == 920)
    exp_bm1_cnt = sum(1 for x in c0 if x < 150)
    exp_bm1_sum = sum(y for x, y in zip(c0, c1) if x < 150)
    exp_bm2_cnt = sum(1 for x in c0 if 500 <= x <= 950)

    for target, off, vaddr in (
        ("aarch64-linux", 0x100, 0x400100),
        ("aarch64-macos", 0x1000, 0x100001000),
    ):
        raw = _compile_arm64(pac_mini_bin, src_path, tmp_path / f"zm_{target}", target)
        code_ro = raw[off:]
        words = list(struct.unpack_from(f"<{len(code_ro) // 4}I", code_ro, 0))
        alloc_idx = _find_alloc_idx(words)
        # `_start` at word 0 calls `main` via its first BL; `main` calls `_zm_probe_minmax` and `_zm_probe_queries`
        # immediately before calling `print` / `fs_munmap_ro` (their prologues immediately precede `main`).
        start_bls = _extract_bl_targets_in_fn(words, 0)
        assert len(start_bls) >= 1, f"Could not locate main BL from _start in {target}"
        main_idx = start_bls[0]
        prologues = [i for i, w in enumerate(words) if w == 0xA9BF7BFD and i < main_idx]
        assert len(prologues) >= 2, f"Not enough prologues before main in {target}"
        fn_mm = prologues[-2]
        fn_q = prologues[-1]

        # 1. Execute on 131,172-row (3-block) Zone Map buffer!
        mem = bytearray(0x400000)  # 4 MB VM memory (2.1 MB .pacol + heap + stack)
        buf_base = 0x100000
        mem[buf_base : buf_base + len(pacol_zm)] = pacol_zm
        struct.pack_into("<QQQ", mem, 0, buf_base, len(pacol_zm), 0)  # Span[u8] @ 0
        struct.pack_into("<QQQ", mem, 32, 256, 16, 16)  # out Vec[int] @ 32 -> 256
        mm_diff, mm_steps = _exec_a64_vm_v5(
            words,
            fn_mm,
            mem,
            [0, 32],
            code_vaddr=vaddr,
            rodata=code_ro,
            rodata_vaddr=vaddr,
            alloc_idx=alloc_idx,
            heap_start=0x350000,
            stack_top=0xFFF00,
            max_steps=50000,
            return_steps=True,
        )
        o_mm = list(struct.unpack_from("<3q", mem, 256))
        assert o_mm == [1, 100, 999] and mm_diff == 899
        # Proof of O(blocks) Zone Map pruning: 131,172-row minmax took < 5,000 instructions (vs >300k full scan)!
        assert mm_steps < 5000, f"Expected O(blocks) Zone Map minmax (<5000 steps), took {mm_steps}"

        # Run all 5 Zone-Map-accelerated queries (filter/range/pred_bitmap/pred_bitmap_range + stats)!
        _exec_a64_vm_v5(
            words,
            fn_q,
            mem,
            [0, 32],
            code_vaddr=vaddr,
            rodata=code_ro,
            rodata_vaddr=vaddr,
            alloc_idx=alloc_idx,
            heap_start=0x350000,
            stack_top=0xFFF00,
            max_steps=8000000,
        )
        o_q = list(struct.unpack_from("<12q", mem, 256))
        # st_p (op=GE 550): blk0 [100..200] PRUNE, blk1 [500..600] MIXED, blk2 [900..999] ALL -> total=3, pruned=1, all=1
        # st_r (lo=100, hi=550): blk0 ALL, blk1 MIXED, blk2 PRUNE -> pruned=1, all=1
        assert o_q[0:5] == [3, 1, 1, 1, 1], f"Zone stats mismatch on {target}: {o_q[0:5]}"
        assert o_q[5] == exp_rg_cnt and o_q[6] == exp_rg_sum
        assert o_q[7] == exp_fa_cnt and o_q[8] == exp_fa_sum
        assert o_q[9] == exp_bm1_cnt and o_q[10] == exp_bm1_sum
        assert o_q[11] == exp_bm2_cnt

        # 2. Execute on legacy buffer (zm_offset == 0) to prove transparent fallback!
        mem_leg = bytearray(0x100000)
        mem_leg[0x10000 : 0x10000 + len(pacol_leg)] = pacol_leg
        struct.pack_into("<QQQ", mem_leg, 0, 0x10000, len(pacol_leg), 0)
        struct.pack_into("<QQQ", mem_leg, 32, 256, 16, 16)
        _exec_a64_vm_v5(
            words,
            fn_mm,
            mem_leg,
            [0, 32],
            code_vaddr=vaddr,
            rodata=code_ro,
            rodata_vaddr=vaddr,
            alloc_idx=alloc_idx,
            heap_start=0x50000,
            stack_top=0xFFF0,
            max_steps=200000,
        )
        assert list(struct.unpack_from("<3q", mem_leg, 256)) == [0, 100, 949]
        _exec_a64_vm_v5(
            words,
            fn_q,
            mem_leg,
            [0, 32],
            code_vaddr=vaddr,
            rodata=code_ro,
            rodata_vaddr=vaddr,
            alloc_idx=alloc_idx,
            heap_start=0x50000,
            stack_top=0xFFF0,
            max_steps=500000,
        )
        o_leg = list(struct.unpack_from("<12q", mem_leg, 256))
        assert o_leg[0:5] == [0, 0, 0, 0, 0]
        assert o_leg[5] == sum(1 for x in c0_leg if 550 <= x <= 950)
        assert o_leg[6] == sum(x for x in c0_leg if 550 <= x <= 950)
        assert o_leg[7] == sum(1 for x in c0_leg if x == 920)
        assert o_leg[8] == sum(y for x, y in zip(c0_leg, c1_leg) if x == 920)
        assert o_leg[9] == sum(1 for x in c0_leg if x < 150)
        assert o_leg[10] == sum(y for x, y in zip(c0_leg, c1_leg) if x < 150)
        assert o_leg[11] == sum(1 for x in c0_leg if 500 <= x <= 950)
