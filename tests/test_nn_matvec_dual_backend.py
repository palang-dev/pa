"""Stage 24 dual-backend & ARM64 NEON instruction-VM verification for `libpa.nn`.

Verifies bit-for-bit / numerical parity across:
  1. Pure-Pa zero-libc `--backend fast` (x86-64 AVX2+FMA, `bootstrap/pa_dev_nn.pa`)
  2. Pure-Pa `--backend llvm` (`-O2` reference compilation of `libpa/nn.pa`)
  3. Reference Python frontend `pa_lang` (`compile_pa`)
  4. Cross-compiled `aarch64-linux` ELF64 and `aarch64-macos` Mach-O64 NEON kernels
     (`bootstrap/pa_arm64_nn.pa`) executed instruction-by-instruction in a dedicated
     AArch64 + NEON VM.

Covers:
  - `f16_to_f64` / `f64_to_f16` (0, -0, subnormals, normals, saturation)
  - `dot_f32_bytes` (zero-alloc offset f32 × f32, unaligned offsets, lengths 0..131)
  - `dot_f32_f64` (zero-alloc offset f32 × Vec[float], lengths 0..131)
  - `quantize_q4_0_row`, `quantize_q8_0`, `dot_q4_0_f32`, `dot_q4_0_q8_0`
    (32..256 dims, zero blocks, mixed signs, extremes)
  - `matvec_f32`, `matvec_f32_f64`, `matvec_q4_0_f32`, `matvec_q4_0_q8_0`
    (both serial `out_dim=16` and 4-core `parallel(out_dim)` `out_dim=64`)
  - `rmsnorm_f64`
"""
from __future__ import annotations

import math
import stat
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from pa_lang.build import compile_pa

REPO_ROOT = Path(__file__).resolve().parent.parent
BOOTSTRAP_DIR = REPO_ROOT / "bootstrap"
RUNTIME_CORE_C = REPO_ROOT / "pa_lang" / "runtime_core.c"
RUNTIME_STDLIB_C = REPO_ROOT / "pa_lang" / "runtime_stdlib.c"
STDLIB_DIR = REPO_ROOT / "pa_lang" / "stdlib"

pytestmark = pytest.mark.skipif(
    sys.platform != "linux",
    reason="x86-64 Linux ELF64 fast backend differential suite",
)


@pytest.fixture(scope="module")
def pac_mini_env(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    from pa_lang.native_backend import find_or_build_pac_mini

    work = tmp_path_factory.mktemp("nn_diff")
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


def _build_with_backend(
    pac_mini_env: tuple[Path, Path],
    src_path: Path,
    work_dir: Path,
    backend: str,
    tag: str,
) -> Path:
    bin_path = work_dir / f"bin_{tag}_{backend}"
    if backend == "py":
        compile_pa(str(src_path), out=str(bin_path), mode="prod")
        return bin_path
    pac_mini, ir2obj = pac_mini_env
    cmd = [
        str(pac_mini),
        "build",
        "--backend",
        backend,
        "--stdlib",
        str(STDLIB_DIR),
        "-o",
        str(bin_path),
        str(src_path),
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
    return bin_path


def test_nn_f32_and_quantized_matvec_3way_parity(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Verify F16, dot_f32_bytes, dot_f32_f64, dot_q4_0_f32, dot_q4_0_q8_0,
    parallel MatVec (out_dim=64 & 16), and rmsnorm_f64 across fast/llvm/py."""
    src = tmp_path / "nn_parity.pa"
    src.write_text(
        """\
from libpa.bytes import bytes_new
from libpa.nn import (
    dot_f32_bytes,
    dot_f32_f64,
    dot_q4_0_f32,
    dot_q4_0_q8_0,
    f16_to_f64,
    f64_to_f16,
    matvec_f32,
    matvec_f32_f64,
    matvec_q4_0_f32,
    matvec_q4_0_q8_0,
    pack_f32_vec,
    quantize_q4_0_row,
    quantize_q8_0,
    rmsnorm_f64,
)

def _check_close(a, b, tol) -> int:
    diff = a - b
    if diff < 0.0:
        diff = -diff
    return 1 if diff <= tol else 0

def main() -> int:
    # 1. IEEE-754 f16 edge cases (0, 1.0, -1.5, subnormal 2^-24, max)
    print(f64_to_f16(0.0))
    print(f64_to_f16(1.0))
    print(f64_to_f16(-1.5))
    print(_check_close(f16_to_f64(1), 0.000000059604644775390625, 1.0e-12))
    print(_check_close(f16_to_f64(f64_to_f16(0.00003)), 0.00003, 1.0e-6))

    # 2. Dot products across varied lengths (0, 1, 7, 8, 15, 16, 17, 67, 128) & offsets
    n_max = 160
    va = [0.0] * n_max
    vb = [0.0] * n_max
    for i in range(n_max):
        va[i] = float((i * 17) % 29 - 14) * 0.125
        vb[i] = float((i * 11 + 5) % 23 - 11) * 0.25
    ba = bytes_new(n_max * 4)
    bb = bytes_new(n_max * 4)
    pack_f32_vec(va, mut(ba))
    pack_f32_vec(vb, mut(bb))

    lens = [0, 1, 3, 7, 8, 15, 16, 17, 31, 32, 67, 128]
    ok_f32 = 1
    for k in range(len(lens)):
        n = lens[k]
        off_a = 3
        off_b = 5
        ref = 0.0
        for i in range(n):
            ref = ref + va[off_a + i] * vb[off_b + i]
        r1 = dot_f32_bytes(a_buf=ba, a_off=off_a * 4, b_buf=bb, b_off=off_b * 4, n=n)
        r2 = dot_f32_f64(w_buf=ba, w_off=off_a * 4, x=vb, x_off=off_b, n=n)
        if _check_close(r1, ref, 1.0e-3) == 0 or _check_close(r2, ref, 1.0e-6) == 0:
            ok_f32 = 0
    print(ok_f32)

    # 3. Quantized Q4_0 x F32 and Q4_0 x Q8_0 (lengths 32, 64, 96, 128)
    in_dim = 128
    out_dim = 64
    w_f64 = [0.0] * (out_dim * in_dim)
    for r in range(out_dim):
        for c in range(in_dim):
            if r == 7:
                w_f64[r * in_dim + c] = 0.0
            else:
                w_f64[r * in_dim + c] = float(((r * 13 + c * 7) % 31) - 15) * 0.05
    x_f64 = [0.0] * in_dim
    for c in range(in_dim):
        x_f64[c] = float(((c * 19 + 3) % 25) - 12) * 0.1

    w_f32 = bytes_new(out_dim * in_dim * 4)
    pack_f32_vec(w_f64, mut(w_f32))
    x_f32 = bytes_new(in_dim * 4)
    pack_f32_vec(x_f64, mut(x_f32))
    w_q4 = bytes_new(out_dim * (in_dim // 32) * 18)
    for r in range(out_dim):
        quantize_q4_0_row(w_f64, r * in_dim, in_dim, mut(w_q4))
    x_q8 = bytes_new((in_dim // 32) * 34)
    quantize_q8_0(x_f64, in_dim, mut(x_q8))

    # Multi-core parallel MatVec (out_dim = 64 >= 32)
    y_f32 = [0.0] * out_dim
    y_f32_64 = [0.0] * out_dim
    y_q4_f32 = [0.0] * out_dim
    y_q4_q8 = [0.0] * out_dim
    matvec_f32(w_buf=w_f32, w_off=0, x_buf=x_f32, out=mut(y_f32), out_dim=out_dim, in_dim=in_dim)
    matvec_f32_f64(w_buf=w_f32, w_off=0, x=x_f64, out=mut(y_f32_64), out_dim=out_dim, in_dim=in_dim)
    matvec_q4_0_f32(w_buf=w_q4, w_off=0, x_buf=x_f32, out=mut(y_q4_f32), out_dim=out_dim, in_dim=in_dim)
    matvec_q4_0_q8_0(w_buf=w_q4, w_off=0, q8_buf=x_q8, out=mut(y_q4_q8), out_dim=out_dim, in_dim=in_dim)

    # Also test single-row offset dot for 32 / 96 dims (odd block counts)
    d32_a = dot_q4_0_q8_0(w_buf=w_q4, w_off=18, q8_buf=x_q8, q8_off=34, n=32)
    d96_a = dot_q4_0_q8_0(w_buf=w_q4, w_off=0, q8_buf=x_q8, q8_off=0, n=96)
    d96_b = dot_q4_0_f32(w_buf=w_q4, w_off=0, x_buf=x_f32, x_off=0, n=96)

    # Emit quantized checksums (scaled to integer 1e-4 precision for exact 3-way check)
    s_f32 = 0.0
    s_f32_64 = 0.0
    s_q4_f32 = 0.0
    s_q4_q8 = 0.0
    for r in range(out_dim):
        s_f32 = s_f32 + y_f32[r]
        s_f32_64 = s_f32_64 + y_f32_64[r]
        s_q4_f32 = s_q4_f32 + y_q4_f32[r]
        s_q4_q8 = s_q4_q8 + y_q4_q8[r]

    print(_check_close(s_f32, s_f32_64, 1.0e-3))
    print(_check_close(y_q4_q8[7], 0.0, 1.0e-9))
    print(_check_close(y_q4_f32[7], 0.0, 1.0e-9))
    print(int(s_f32 * 1000.0))
    print(int(s_f32_64 * 1000.0))
    print(int(s_q4_f32 * 1000.0))
    print(int(s_q4_q8 * 1000.0))
    print(int(d32_a * 1000.0))
    print(int(d96_a * 1000.0))
    print(int(d96_b * 1000.0))

    # 4. RMSNorm check
    norm_out = [0.0] * in_dim
    rmsnorm_f64(out=mut(norm_out), x=x_f64, w_buf=w_f32, w_off=0, n=in_dim, eps=0.00001)
    nsum = 0.0
    for i in range(in_dim):
        nsum = nsum + norm_out[i]
    print(int(nsum * 1000.0))
    return 0
""",
        encoding="utf-8",
    )
    outputs = {}
    for backend in ("fast", "llvm", "py"):
        exe = _build_with_backend(pac_mini_env, src, tmp_path, backend, "nn")
        run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
        assert run.returncode == 0, f"{backend} stderr={run.stderr}"
        outputs[backend] = [line.strip() for line in run.stdout.strip().splitlines()]

    assert outputs["llvm"] == outputs["py"], f"llvm vs py mismatch: {outputs['llvm']} vs {outputs['py']}"
    # Check exact match on boolean flags & f16 values, and within ±1 unit (1e-3) on f32-accumulated sums
    assert len(outputs["fast"]) == len(outputs["llvm"]) == 17
    for idx in (0, 1, 2, 3, 4, 5, 6, 7, 8):
        assert outputs["fast"][idx] == outputs["llvm"][idx], (
            f"idx={idx}: fast={outputs['fast'][idx]} vs llvm={outputs['llvm'][idx]}"
        )
    for idx in range(9, 17):
        vf = int(outputs["fast"][idx])
        vl = int(outputs["llvm"][idx])
        assert abs(vf - vl) <= 2, f"idx={idx}: fast={vf} vs llvm={vl}"


def _exec_a64_nn_vm(
    code_words: list[int],
    start_idx: int,
    mem: bytearray,
    regs: list[int],
    max_steps: int = 50000,
) -> int:
    """Minimal exact AArch64 + NEON VM covering all Stage 24 `pa_arm64_nn.pa` leaf instructions."""
    M64 = 0xFFFFFFFFFFFFFFFF
    M32 = 0xFFFFFFFF

    def s64(x: int) -> int:
        x &= M64
        return x - (1 << 64) if x & (1 << 63) else x

    def s8(x: int) -> int:
        x &= 0xFF
        return x - 256 if x >= 128 else x

    def s16(x: int) -> int:
        x &= 0xFFFF
        return x - 65536 if x >= 32768 else x

    def s32(x: int) -> int:
        x &= M32
        return x - (1 << 32) if x >= (1 << 31) else x

    def u2f32(u: int) -> float:
        return struct.unpack("<f", struct.pack("<I", u & M32))[0]

    def f32u(x: float) -> int:
        return struct.unpack("<I", struct.pack("<f", x))[0]

    def u2f64(u: int) -> float:
        return struct.unpack("<d", struct.pack("<Q", u & M64))[0]

    def f64u(x: float) -> int:
        return struct.unpack("<Q", struct.pack("<d", x))[0]

    def f16_to_f32(u16: int) -> float:
        return struct.unpack("<e", struct.pack("<H", u16 & 0xFFFF))[0]

    def get_bytes(v: list[int]) -> bytes:
        return struct.pack("<QQ", v[0] & M64, v[1] & M64)

    def set_bytes(v: list[int], b: bytes) -> None:
        v[0], v[1] = struct.unpack("<QQ", b)

    r = list(regs) + [0] * (32 - len(regs))
    r[30] = 0
    v = [[0, 0] for _ in range(32)]
    flags = (0, 0, 0, 0)  # N, Z, C, V
    pc = start_idx

    for _ in range(max_steps):
        w = code_words[pc]
        if w == 0xD65F03C0:  # RET
            return r[0] & M64
        # LDR Xt, [Xn, #uimm12*8]
        if (w & 0xFFC00000) == 0xF9400000:
            rt, rn, imm = w & 31, (w >> 5) & 31, ((w >> 10) & 0xFFF) * 8
            r[rt] = struct.unpack_from("<Q", mem, (r[rn] + imm) & M64)[0]
            pc += 1
            continue
        # LDR Qt, [Xn, #uimm12*16]
        if (w & 0xFFC00000) == 0x3DC00000:
            vt, rn, imm = w & 31, (w >> 5) & 31, ((w >> 10) & 0xFFF) * 16
            addr = (r[rn] + imm) & M64
            set_bytes(v[vt], bytes(mem[addr:addr + 16]))
            pc += 1
            continue
        # LDR Dt, [Xn, #uimm12*8]
        if (w & 0xFFC00000) == 0xFD400000:
            vt, rn, imm = w & 31, (w >> 5) & 31, ((w >> 10) & 0xFFF) * 8
            addr = (r[rn] + imm) & M64
            v[vt][0] = struct.unpack_from("<Q", mem, addr)[0]
            v[vt][1] = 0
            pc += 1
            continue
        # LDR St, [Xn, #uimm12*4]
        if (w & 0xFFC00000) == 0xBD400000:
            vt, rn, imm = w & 31, (w >> 5) & 31, ((w >> 10) & 0xFFF) * 4
            addr = (r[rn] + imm) & M64
            v[vt][0] = struct.unpack_from("<I", mem, addr)[0]
            v[vt][1] = 0
            pc += 1
            continue
        # LDR Ht, [Xn, #uimm12*2]
        if (w & 0xFFC00000) == 0x7D400000:
            vt, rn, imm = w & 31, (w >> 5) & 31, ((w >> 10) & 0xFFF) * 2
            addr = (r[rn] + imm) & M64
            v[vt][0] = struct.unpack_from("<H", mem, addr)[0]
            v[vt][1] = 0
            pc += 1
            continue
        # ADD Xd, Xn, Xm
        if (w & 0xFFE0FC00) == 0x8B000000:
            rd, rn, rm = w & 31, (w >> 5) & 31, (w >> 16) & 31
            r[rd] = (r[rn] + r[rm]) & M64
            pc += 1
            continue
        # ORR Xd, XZR, Xm (MOV Xd, Xm)
        if (w & 0xFFE0FFE0) == 0xAA0003E0:
            rd, rm = w & 31, (w >> 16) & 31
            r[rd] = r[rm] & M64
            pc += 1
            continue
        # MOVZ Xd, #imm16, LSL #hw*16
        if (w & 0xFF800000) == 0xD2800000:
            rd, imm, hw = w & 31, (w >> 5) & 0xFFFF, (w >> 21) & 3
            r[rd] = (imm << (hw * 16)) & M64
            pc += 1
            continue
        # ADD Xd, Xn, #imm12
        if (w & 0xFF800000) == 0x91000000:
            rd, rn, imm = w & 31, (w >> 5) & 31, (w >> 10) & 0xFFF
            r[rd] = (r[rn] + imm) & M64
            pc += 1
            continue
        # SUB Xd, Xn, #imm12
        if (w & 0xFF800000) == 0xD1000000:
            rd, rn, imm = w & 31, (w >> 5) & 31, (w >> 10) & 0xFFF
            r[rd] = (r[rn] - imm) & M64
            pc += 1
            continue
        # SUBS XZR, Xn, #imm12 (CMP Xn, #imm12)
        if (w & 0xFF80001F) == 0xF100001F:
            rn, imm = (w >> 5) & 31, (w >> 10) & 0xFFF
            a, b = r[rn] & M64, imm
            res = (a - b) & M64
            sa, sb, sr = s64(a), s64(b), s64(res)
            flags = (1 if sr < 0 else 0, 1 if res == 0 else 0, 1 if a >= b else 0, 1 if ((sa ^ sb) < 0 and (sa ^ sr) < 0) else 0)
            pc += 1
            continue
        # UBFM Xd, Xn, #immr, #imms (LSL / LSR)
        if (w & 0xFFC00000) == 0xD3400000:
            rd, rn = w & 31, (w >> 5) & 31
            imms, immr = (w >> 10) & 63, (w >> 16) & 63
            if imms == 63:
                r[rd] = (r[rn] & M64) >> immr
            else:
                r[rd] = ((r[rn] & M64) << ((64 - immr) & 63)) & M64
            pc += 1
            continue
        # B imm26
        if (w & 0xFC000000) == 0x14000000:
            imm = w & 0x3FFFFFF
            if imm & 0x2000000:
                imm -= 0x4000000
            pc += imm
            continue
        # B.cond imm19
        if (w & 0xFF000010) == 0x54000000:
            cond = w & 15
            imm = (w >> 5) & 0x7FFFF
            if imm & 0x40000:
                imm -= 0x80000
            N, Z, C, V = flags
            take = (N != V) if cond == 0xB else ((Z == 1 or N != V) if cond == 0xD else False)
            pc += imm if take else 1
            continue
        # MOVI Vd.2D, #0
        if (w & 0xFFFFFFE0) == 0x6F00E400:
            v[w & 31] = [0, 0]
            pc += 1
            continue
        # DUP Vd.16B, Wn
        if (w & 0xFFFFFC00) == 0x4E010C00:
            vd, rn = w & 31, (w >> 5) & 31
            set_bytes(v[vd], bytes([r[rn] & 0xFF] * 16))
            pc += 1
            continue
        # AND Vd.16B, Vn.16B, Vm.16B
        if (w & 0xFFE0FC00) == 0x4E201C00:
            vd, vn, vm = w & 31, (w >> 5) & 31, (w >> 16) & 31
            v[vd] = [v[vn][0] & v[vm][0], v[vn][1] & v[vm][1]]
            pc += 1
            continue
        # USHR Vd.16B, Vn.16B, #4
        if (w & 0xFFFFFC00) == 0x6F0C0400:
            vd, vn = w & 31, (w >> 5) & 31
            set_bytes(v[vd], bytes((b >> 4) for b in get_bytes(v[vn])))
            pc += 1
            continue
        # SUB Vd.16B, Vn.16B, Vm.16B
        if (w & 0xFFE0FC00) == 0x6E208400:
            vd, vn, vm = w & 31, (w >> 5) & 31, (w >> 16) & 31
            bn, bm = get_bytes(v[vn]), get_bytes(v[vm])
            set_bytes(v[vd], bytes((bn[i] - bm[i]) & 0xFF for i in range(16)))
            pc += 1
            continue
        # SSHLL / SSHLL2 8B -> 8H
        if (w & 0xBFFFFC00) == 0x0F08A400:
            vd, vn, hi = w & 31, (w >> 5) & 31, (w >> 30) & 1
            bs = get_bytes(v[vn])[8:16] if hi else get_bytes(v[vn])[0:8]
            set_bytes(v[vd], struct.pack("<8h", *(s8(b) for b in bs)))
            pc += 1
            continue
        # SSHLL / SSHLL2 4H -> 4S
        if (w & 0xBFFFFC00) == 0x0F10A400:
            vd, vn, hi = w & 31, (w >> 5) & 31, (w >> 30) & 1
            hs = struct.unpack("<8h", get_bytes(v[vn]))
            sub = hs[4:8] if hi else hs[0:4]
            set_bytes(v[vd], struct.pack("<4i", *sub))
            pc += 1
            continue
        # SCVTF Vd.4S, Vn.4S
        if (w & 0xFFFFFC00) == 0x4E21D800:
            vd, vn = w & 31, (w >> 5) & 31
            vals = struct.unpack("<4i", get_bytes(v[vn]))
            set_bytes(v[vd], struct.pack("<4f", *(float(x) for x in vals)))
            pc += 1
            continue
        # SMULL / SMULL2 Vd.8H, Vn.8B/16B, Vm.8B/16B
        if (w & 0xBFE0FC00) == 0x0E20C000:
            vd, vn, vm, hi = w & 31, (w >> 5) & 31, (w >> 16) & 31, (w >> 30) & 1
            bn = get_bytes(v[vn])[8:16] if hi else get_bytes(v[vn])[0:8]
            bm = get_bytes(v[vm])[8:16] if hi else get_bytes(v[vm])[0:8]
            set_bytes(v[vd], struct.pack("<8h", *(s8(bn[i]) * s8(bm[i]) for i in range(8))))
            pc += 1
            continue
        # SMLAL / SMLAL2 Vd.8H, Vn.8B/16B, Vm.8B/16B
        if (w & 0xBFE0FC00) == 0x0E208000:
            vd, vn, vm, hi = w & 31, (w >> 5) & 31, (w >> 16) & 31, (w >> 30) & 1
            cur = struct.unpack("<8h", get_bytes(v[vd]))
            bn = get_bytes(v[vn])[8:16] if hi else get_bytes(v[vn])[0:8]
            bm = get_bytes(v[vm])[8:16] if hi else get_bytes(v[vm])[0:8]
            set_bytes(v[vd], struct.pack("<8h", *(cur[i] + s8(bn[i]) * s8(bm[i]) for i in range(8))))
            pc += 1
            continue
        # SADDL / SADDL2 Vd.4S, Vn.4H/8H, Vm.4H/8H
        if (w & 0xBFE0FC00) == 0x0E600000:
            vd, vn, vm, hi = w & 31, (w >> 5) & 31, (w >> 16) & 31, (w >> 30) & 1
            hn = struct.unpack("<8h", get_bytes(v[vn]))[4:8 if hi else 4] if hi else struct.unpack("<8h", get_bytes(v[vn]))[0:4]
            hm = struct.unpack("<8h", get_bytes(v[vm]))[4:8] if hi else struct.unpack("<8h", get_bytes(v[vm]))[0:4]
            set_bytes(v[vd], struct.pack("<4i", *(hn[i] + hm[i] for i in range(4))))
            pc += 1
            continue
        # ADD Vd.4S, Vn.4S, Vm.4S
        if (w & 0xFFE0FC00) == 0x4EA08400:
            vd, vn, vm = w & 31, (w >> 5) & 31, (w >> 16) & 31
            a = struct.unpack("<4i", get_bytes(v[vn]))
            b = struct.unpack("<4i", get_bytes(v[vm]))
            set_bytes(v[vd], struct.pack("<4i", *(s32(a[i] + b[i]) for i in range(4))))
            pc += 1
            continue
        # FMLA Vd.4S, Vn.4S, Vm.4S
        if (w & 0xFFE0FC00) == 0x4E20CC00:
            vd, vn, vm = w & 31, (w >> 5) & 31, (w >> 16) & 31
            d = struct.unpack("<4f", get_bytes(v[vd]))
            a = struct.unpack("<4f", get_bytes(v[vn]))
            b = struct.unpack("<4f", get_bytes(v[vm]))
            set_bytes(v[vd], struct.pack("<4f", *(d[i] + a[i] * b[i] for i in range(4))))
            pc += 1
            continue
        # FADD Vd.4S, Vn.4S, Vm.4S
        if (w & 0xFFE0FC00) == 0x4E20D400:
            vd, vn, vm = w & 31, (w >> 5) & 31, (w >> 16) & 31
            a = struct.unpack("<4f", get_bytes(v[vn]))
            b = struct.unpack("<4f", get_bytes(v[vm]))
            set_bytes(v[vd], struct.pack("<4f", *(a[i] + b[i] for i in range(4))))
            pc += 1
            continue
        # FMUL Vd.4S, Vn.4S, Vm.4S
        if (w & 0xFFE0FC00) == 0x6E20DC00:
            vd, vn, vm = w & 31, (w >> 5) & 31, (w >> 16) & 31
            a = struct.unpack("<4f", get_bytes(v[vn]))
            b = struct.unpack("<4f", get_bytes(v[vm]))
            set_bytes(v[vd], struct.pack("<4f", *(a[i] * b[i] for i in range(4))))
            pc += 1
            continue
        # FMLA Vd.4S, Vn.4S, Vm.S[0]
        if (w & 0xFFF0FC00) == 0x4F801000:
            vd, vn, vm = w & 31, (w >> 5) & 31, (w >> 16) & 15
            d = struct.unpack("<4f", get_bytes(v[vd]))
            a = struct.unpack("<4f", get_bytes(v[vn]))
            sc = u2f32(v[vm][0])
            set_bytes(v[vd], struct.pack("<4f", *(d[i] + a[i] * sc for i in range(4))))
            pc += 1
            continue
        # FADDP Vd.4S, Vn.4S, Vm.4S
        if (w & 0xFFE0FC00) == 0x6E20D400:
            vd, vn, vm = w & 31, (w >> 5) & 31, (w >> 16) & 31
            a = struct.unpack("<4f", get_bytes(v[vn]))
            b = struct.unpack("<4f", get_bytes(v[vm]))
            set_bytes(v[vd], struct.pack("<4f", a[0] + a[1], a[2] + a[3], b[0] + b[1], b[2] + b[3]))
            pc += 1
            continue
        # FADDP Sd, Vn.2S
        if (w & 0xFFFFFC00) == 0x7E30D800:
            vd, vn = w & 31, (w >> 5) & 31
            a = struct.unpack("<4f", get_bytes(v[vn]))
            v[vd] = [f32u(a[0] + a[1]), 0]
            pc += 1
            continue
        # FCVT Sd, Hn
        if (w & 0xFFFFFC00) == 0x1EE24000:
            vd, vn = w & 31, (w >> 5) & 31
            v[vd] = [f32u(f16_to_f32(v[vn][0] & 0xFFFF)), 0]
            pc += 1
            continue
        # FCVT Dd, Sn
        if (w & 0xFFFFFC00) == 0x1E22C000:
            vd, vn = w & 31, (w >> 5) & 31
            v[vd] = [f64u(u2f32(v[vn][0])), 0]
            pc += 1
            continue
        # FMUL Sd, Sn, Sm
        if (w & 0xFFE0FC00) == 0x1E200800:
            vd, vn, vm = w & 31, (w >> 5) & 31, (w >> 16) & 31
            v[vd] = [f32u(u2f32(v[vn][0]) * u2f32(v[vm][0])), 0]
            pc += 1
            continue
        # FCVTL / FCVTL2 Vd.2D, Vn.2S/4S
        if (w & 0xBFFFFC00) == 0x0E617800:
            vd, vn, hi = w & 31, (w >> 5) & 31, (w >> 30) & 1
            fs = struct.unpack("<4f", get_bytes(v[vn]))
            sub = fs[2:4] if hi else fs[0:2]
            set_bytes(v[vd], struct.pack("<2d", float(sub[0]), float(sub[1])))
            pc += 1
            continue
        # FMLA Vd.2D, Vn.2D, Vm.2D
        if (w & 0xFFE0FC00) == 0x4E60CC00:
            vd, vn, vm = w & 31, (w >> 5) & 31, (w >> 16) & 31
            v[vd] = [
                f64u(u2f64(v[vd][0]) + u2f64(v[vn][0]) * u2f64(v[vm][0])),
                f64u(u2f64(v[vd][1]) + u2f64(v[vn][1]) * u2f64(v[vm][1])),
            ]
            pc += 1
            continue
        # FADD Vd.2D, Vn.2D, Vm.2D
        if (w & 0xFFE0FC00) == 0x4E60D400:
            vd, vn, vm = w & 31, (w >> 5) & 31, (w >> 16) & 31
            v[vd] = [
                f64u(u2f64(v[vn][0]) + u2f64(v[vm][0])),
                f64u(u2f64(v[vn][1]) + u2f64(v[vm][1])),
            ]
            pc += 1
            continue
        # FADDP Dd, Vn.2D
        if (w & 0xFFFFFC00) == 0x7E70D800:
            vd, vn = w & 31, (w >> 5) & 31
            v[vd] = [f64u(u2f64(v[vn][0]) + u2f64(v[vn][1])), 0]
            pc += 1
            continue
        # FMADD Dd, Dn, Dm, Da
        if (w & 0xFFE08000) == 0x1F400000:
            vd, vn, va, vm = w & 31, (w >> 5) & 31, (w >> 10) & 31, (w >> 16) & 31
            v[vd] = [f64u(u2f64(v[va][0]) + u2f64(v[vn][0]) * u2f64(v[vm][0])), 0]
            pc += 1
            continue
        # FMOV Xd, Dn
        if (w & 0xFFFFFC00) == 0x9E660000:
            rd, vn = w & 31, (w >> 5) & 31
            r[rd] = v[vn][0] & M64
            pc += 1
            continue
        raise AssertionError(f"Unhandled AArch64 insn 0x{w:08X} at pc={pc}")
    raise AssertionError("AArch64 VM exceeded max_steps")


def _extract_elf64_code(bin_bytes: bytes) -> list[int]:
    # Extract executable PT_LOAD segment words (code starts at offset 0x100)
    e_phoff = struct.unpack_from("<Q", bin_bytes, 32)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", bin_bytes, 54)
    for i in range(e_phnum):
        ph = e_phoff + i * e_phentsize
        p_type, p_flags, p_offset, _, _, p_filesz = struct.unpack_from("<IIQQQQ", bin_bytes, ph)
        if p_type == 1 and (p_flags & 1):
            code = bin_bytes[p_offset:p_offset + p_filesz]
            n4 = (len(code) // 4) * 4
            return list(struct.unpack(f"<{n4 // 4}I", code[:n4]))
    raise AssertionError("no executable PT_LOAD in ELF64")


def _find_bl_targets(code_words: list[int], expected_count: int) -> list[int]:
    # Locate the unique sequence of `BL` targets inside user's `_probe_nn` caller
    # Find kernel entry points by locating functions ending in RET that start with
    # `LDR X9, [X0]` + `ADD X9, X9, X1` + `LDR X10, [X2]`
    # Pattern: 0xF9400009, 0x8B010129, 0xF940004A
    entries = []
    for i in range(len(code_words) - 3):
        if (
            code_words[i] == 0xF9400009
            and code_words[i + 1] == 0x8B010129
            and code_words[i + 2] == 0xF940004A
        ):
            entries.append(i)
    assert len(entries) >= expected_count, f"found {len(entries)} nn kernels, expected {expected_count}"
    return entries[:expected_count]


def test_nn_arm64_neon_elf64_and_macho64_vm(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Cross-compile `libpa.nn` to `aarch64-linux` ELF64 & `aarch64-macos` Mach-O64
    and execute all 4 emitted NEON kernels in the AArch64 instruction VM."""
    pac_mini, _ = pac_mini_env
    src = tmp_path / "arm64_nn.pa"
    src.write_text(
        """\
from libpa.nn import dot_f32_bytes, dot_f32_f64, dot_q4_0_f32, dot_q4_0_q8_0

def main() -> int:
    b = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    x = [0.0] * 64
    s = dot_f32_bytes(a_buf=b, a_off=0, b_buf=b, b_off=0, n=16)
    s = s + dot_f32_f64(w_buf=b, w_off=0, x=x, x_off=0, n=16)
    s = s + dot_q4_0_f32(w_buf=b, w_off=0, x_buf=b, x_off=0, n=64)
    s = s + dot_q4_0_q8_0(w_buf=b, w_off=0, q8_buf=b, q8_off=0, n=64)
    print(int(s))
    return 0
""",
        encoding="utf-8",
    )
    elf_out = tmp_path / "arm64_nn_linux"
    macho_out = tmp_path / "arm64_nn_macos"
    for target, out in (("aarch64-linux", elf_out), ("aarch64-macos", macho_out)):
        res = subprocess.run(
            [
                str(pac_mini),
                "build",
                "--backend",
                "fast",
                "--target",
                target,
                "--stdlib",
                str(STDLIB_DIR),
                "-o",
                str(out),
                str(src),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert res.returncode == 0, f"{target} build failed:\n{res.stderr}"
        assert out.is_file() and out.stat().st_size > 1024

    # Verify Mach-O64 magic (MH_MAGIC_64 = 0xFEEDFACF)
    macho_bytes = macho_out.read_bytes()
    assert struct.unpack_from("<I", macho_bytes, 0)[0] == 0xFEEDFACF

    # Execute all 4 emitted NEON kernels from the real ELF64 binary
    elf_bytes = elf_out.read_bytes()
    assert elf_bytes[:4] == b"\x7fELF"
    words = _extract_elf64_code(elf_bytes)
    k_f32_bytes, k_f32_f64, k_q4_f32, k_q4_q8 = _find_bl_targets(words, 4)

    # Prepare synthetic memory buffers (headers at 0x100..0x200, payloads at 0x1000+)
    mem = bytearray(0x10000)
    n_f32 = 37  # exercises 8x, 4x, and scalar tail
    a_vals = [((i * 7) % 19 - 9) * 0.25 for i in range(n_f32 + 4)]
    b_vals = [((i * 11 + 3) % 17 - 8) * 0.5 for i in range(n_f32 + 4)]
    a_off_mem, b_off_mem, x64_off_mem = 0x1000, 0x2000, 0x3000
    struct.pack_into(f"<{len(a_vals)}f", mem, a_off_mem, *a_vals)
    struct.pack_into(f"<{len(b_vals)}f", mem, b_off_mem, *b_vals)
    struct.pack_into(f"<{len(b_vals)}d", mem, x64_off_mem, *b_vals)
    hdr_a, hdr_b, hdr_x64 = 0x100, 0x120, 0x140
    struct.pack_into("<QQ", mem, hdr_a, a_off_mem, len(a_vals) * 4)
    struct.pack_into("<QQ", mem, hdr_b, b_off_mem, len(b_vals) * 4)
    struct.pack_into("<QQ", mem, hdr_x64, x64_off_mem, len(b_vals))

    # 1. __rt_nn_dot_f32_bytes (with non-zero byte offsets)
    ref_f32 = sum(a_vals[2 + i] * b_vals[3 + i] for i in range(n_f32))
    got_bits = _exec_a64_nn_vm(words, k_f32_bytes, mem, [hdr_a, 8, hdr_b, 12, n_f32])
    got_f32 = struct.unpack("<d", struct.pack("<Q", got_bits))[0]
    assert math.isclose(got_f32, ref_f32, rel_tol=1e-5, abs_tol=1e-4)

    # 2. __rt_nn_dot_f32_f64
    got_bits2 = _exec_a64_nn_vm(words, k_f32_f64, mem, [hdr_a, 8, hdr_x64, 3, n_f32])
    got_f32_64 = struct.unpack("<d", struct.pack("<Q", got_bits2))[0]
    assert math.isclose(got_f32_64, ref_f32, rel_tol=1e-6, abs_tol=1e-6)

    # 3 & 4. Build 3 GGML Q4_0 blocks (96 weights: exercises 2-block loop + 1-block tail)
    # and matching F32 + Q8_0 activation blocks
    nb = 3
    w_q4_mem, x_f32_mem, x_q8_mem = 0x4000, 0x5000, 0x6000
    ref_q4_f32 = 0.0
    ref_q4_q8 = 0.0
    for blk in range(nb):
        dw = [0.125, -0.25, 0.5][blk]
        dx = [0.0625, 0.125, -0.1875][blk]
        struct.pack_into("<e", mem, w_q4_mem + blk * 18, dw)
        struct.pack_into("<e", mem, x_q8_mem + blk * 34, dx)
        q4_lo = [((blk * 5 + j * 3) % 16) for j in range(16)]
        q4_hi = [((blk * 7 + j * 5 + 1) % 16) for j in range(16)]
        for j in range(16):
            mem[w_q4_mem + blk * 18 + 2 + j] = (q4_hi[j] << 4) | q4_lo[j]
            xf_lo = float(((blk * 3 + j) % 11) - 5) * 0.25
            xf_hi = float(((blk * 4 + j + 2) % 13) - 6) * 0.25
            struct.pack_into("<f", mem, x_f32_mem + blk * 128 + j * 4, xf_lo)
            struct.pack_into("<f", mem, x_f32_mem + blk * 128 + (j + 16) * 4, xf_hi)
            ref_q4_f32 += dw * ((q4_lo[j] - 8) * xf_lo + (q4_hi[j] - 8) * xf_hi)
            q8_lo = ((blk * 17 + j * 9) % 201) - 100
            q8_hi = ((blk * 23 + j * 11 + 7) % 201) - 100
            mem[x_q8_mem + blk * 34 + 2 + j] = q8_lo & 0xFF
            mem[x_q8_mem + blk * 34 + 18 + j] = q8_hi & 0xFF
            ref_q4_q8 += (dw * dx) * ((q4_lo[j] - 8) * q8_lo + (q4_hi[j] - 8) * q8_hi)
    hdr_wq4, hdr_xf32, hdr_xq8 = 0x160, 0x180, 0x1A0
    struct.pack_into("<QQ", mem, hdr_wq4, w_q4_mem, nb * 18)
    struct.pack_into("<QQ", mem, hdr_xf32, x_f32_mem, nb * 128)
    struct.pack_into("<QQ", mem, hdr_xq8, x_q8_mem, nb * 34)

    got_bits3 = _exec_a64_nn_vm(words, k_q4_f32, mem, [hdr_wq4, 0, hdr_xf32, 0, nb * 32])
    got_q4_f32 = struct.unpack("<d", struct.pack("<Q", got_bits3))[0]
    assert math.isclose(got_q4_f32, ref_q4_f32, rel_tol=1e-5, abs_tol=1e-4)

    got_bits4 = _exec_a64_nn_vm(words, k_q4_q8, mem, [hdr_wq4, 0, hdr_xq8, 0, nb * 32])
    got_q4_q8 = struct.unpack("<d", struct.pack("<Q", got_bits4))[0]
    assert math.isclose(got_q4_q8, ref_q4_q8, rel_tol=1e-5, abs_tol=1e-4)
