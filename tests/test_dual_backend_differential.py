"""Stage 7 Differential Fuzzing & Strict Dual-Backend Hardening Suite.

Verifies bit-for-bit identical stdout and exit codes between:
  1. Pure-Pa zero-toolchain `--backend fast` (x86-64 ELF64)
  2. Full optimizing `--backend llvm` (LLVM IR -> clang -O2)

Also validates:
  - Strict whitelist fallback (`**`, `**=` rejected by `--backend fast`, routed cleanly under `--backend auto`)
  - All arithmetic & bitwise augmented assignments (`&=`, `|=`, `^=`, `<<=`, `>>=`)
  - Multi-module SourceMap diagnostics & fast undefined-name checks in `pac_mini`
"""
from __future__ import annotations

import json
import os
import random
import stat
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
    work = tmp_path_factory.mktemp("stage7_diff")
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
    out = work / "pac_mini"
    compile_pa(
        str(BOOTSTRAP_DIR / "pac_mini.pa"),
        out=str(out),
        mode="prod",
        include_dirs=[str(BOOTSTRAP_DIR)],
    )
    return out, ir2obj


def _build_and_run(
    pac_mini_env: tuple[Path, Path],
    src_path: Path,
    work_dir: Path,
    backend: str,
    tag: str,
) -> tuple[int, str, str]:
    pac_mini, ir2obj = pac_mini_env
    bin_path = work_dir / f"bin_{tag}_{backend}"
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
    assert res.returncode == 0, f"{backend} build failed for {tag}:\n{res.stderr}\n{res.stdout}"
    run = subprocess.run([str(bin_path)], capture_output=True, text=True, timeout=15)
    return run.returncode, run.stdout, run.stderr


def _assert_dual_parity(pac_mini_env: tuple[Path, Path], tmp_path: Path, name: str, src: str) -> str:
    p = tmp_path / f"{name}.pa"
    p.write_text(src, encoding="utf-8")
    rc_fast, out_fast, err_fast = _build_and_run(pac_mini_env, p, tmp_path, "fast", name)
    rc_llvm, out_llvm, err_llvm = _build_and_run(pac_mini_env, p, tmp_path, "llvm", name)
    assert rc_fast == rc_llvm, f"[{name}] exit code mismatch: fast={rc_fast} llvm={rc_llvm}"
    assert out_fast == out_llvm, f"[{name}] stdout mismatch:\n--- fast ---\n{out_fast}\n--- llvm ---\n{out_llvm}"
    assert err_fast == err_llvm, f"[{name}] stderr mismatch: fast={err_fast!r} llvm={err_llvm!r}"
    return out_fast


def test_bitwise_and_arithmetic_aug_assign_parity(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Regression test: `&=`, `|=`, `^=`, `<<=`, `>>=` must match LLVM bit-for-bit."""
    src = """
def main() -> int:
    x = 15
    x += 10
    print(x)
    x -= 3
    print(x)
    x *= 4
    print(x)
    x //= 3
    print(x)
    x %= 13
    print(x)
    x |= 0x40
    print(x)
    x &= 0x55
    print(x)
    x ^= 0x33
    print(x)
    x <<= 3
    print(x)
    x >>= 2
    print(x)
    xs = [12, 7, 3]
    xs[0] |= 16
    xs[1] &= 5
    xs[2] ^= 9
    print(xs[0])
    print(xs[1])
    print(xs[2])
    return 0
"""
    out = _assert_dual_parity(pac_mini_env, tmp_path, "aug_assign", src)
    assert out.strip().splitlines() == ["25", "22", "88", "29", "3", "67", "65", "114", "912", "228", "28", "5", "10"]


def test_structs_containers_and_stdlib_dual_parity(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Differential parity across structs, Vec, span, Map, Arena, StrBuf, and JSON."""
    src = """
from libpa.arena import arena_copy_str, arena_new, arena_used
from libpa.json import json_at, json_len, json_ok, json_parse, json_root, json_str, json_val_at
from libpa.map import map_int_int, map_str_int, map_str_str
from libpa.string import sb_new, sb_push, sb_push_int, sb_view

@struct
class Pair:
    a: int
    b: int

def bump_pair(p, d) -> void:
    p.a = p.a + d
    p.b = p.b * 2

def main() -> int:
    p = Pair(a=5, b=3)
    bump_pair(mut(p), 7)
    print(p.a)
    print(p.b)

    xs = [0] * 0
    for i in range(6):
        xs.append(i * i + 1)
    sv = span(xs, 1, 4)
    acc = 0
    for j in range(len(sv)):
        acc += sv[j]
    print(acc)

    m1 = map_str_int()
    m1.set("alpha", 11)
    m1.set("beta", 22)
    m1.set("alpha", 33)
    print(m1["alpha"] + m1.get("beta", 0) + m1.get("missing", 7))

    m2 = map_int_int()
    for k in range(8):
        m2.set(k * 10, k * k)
    print(m2.get(50, -1))
    print(m2.has(70))

    m3 = map_str_str()
    m3.set("k", "val")
    print(m3.get("k", "none"))

    ar = arena_new(256)
    s1 = arena_copy_str(mut(ar), "hello")
    s2 = arena_copy_str(mut(ar), "world")
    print(s1)
    print(s2)
    print(arena_used(ar) > 0)

    sb = sb_new(32)
    sb_push(mut(sb), "n=")
    sb_push_int(mut(sb), acc)
    print(sb_view(sb))

    doc = json_parse("{\\"k\\":[10,20,30]}")
    print(json_ok(doc))
    rt = json_root(doc)
    arr = json_val_at(doc, rt, 0)
    print(json_len(doc, arr))
    print(json_str(doc, json_at(doc, arr, 2)))
    return 0
"""
    _assert_dual_parity(pac_mini_env, tmp_path, "containers_stdlib", src)


def test_strict_whitelist_rejects_unsupported_and_auto_falls_back(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Unsupported ops (`**`, `**=`) must be rejected by `--backend fast` and work under `--backend auto`."""
    pac_mini_bin, ir2obj = pac_mini_env
    src = """
def main() -> int:
    a = 2 ** 10
    b = 3
    b **= 4
    print(a + b)
    return 0
"""
    p = tmp_path / "pow_fallback.pa"
    p.write_text(src, encoding="utf-8")

    # --backend fast must explicitly reject (exit 2), NEVER silently miscompile
    fast_res = subprocess.run(
        [
            str(pac_mini_bin),
            "build",
            "--backend",
            "fast",
            "--stdlib",
            str(STDLIB_DIR),
            "-o",
            str(tmp_path / "pow_fast"),
            str(p),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert fast_res.returncode == 2
    assert "does not support" in fast_res.stderr

    # --mode dev --backend auto must cleanly fall back to LLVM and compute 1024 + 81 = 1105
    auto_bin = tmp_path / "pow_auto"
    auto_res = subprocess.run(
        [
            str(pac_mini_bin),
            "build",
            "--mode",
            "dev",
            "--backend",
            "auto",
            "--ir2obj",
            str(ir2obj),
            "--runtime",
            str(RUNTIME_CORE_C),
            "--stdlib-rt",
            str(RUNTIME_STDLIB_C),
            "--stdlib",
            str(STDLIB_DIR),
            "-o",
            str(auto_bin),
            str(p),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert auto_res.returncode == 0, auto_res.stderr
    run = subprocess.run([str(auto_bin)], capture_output=True, text=True, timeout=15)
    assert run.returncode == 0
    assert run.stdout.strip() == "1105"


def _gen_fuzz_program(seed: int) -> str:
    """Deterministically generate a valid Pa program exercising arithmetic, bitwise, branches, loops, Vecs, and calls."""
    rng = random.Random(seed)
    int_ops = ["+", "-", "*", "&", "|", "^"]
    aug_ops = ["+=", "-=", "^=", "|="]
    cmp_ops = ["<", "<=", ">", ">=", "==", "!="]

    lines = [
        "def helper(a, b, c) -> int:",
        f"    t = (a {rng.choice(int_ops)} b) {rng.choice(int_ops)} c",
        f"    if (a & 3) {rng.choice(cmp_ops)} (b & 3):",
        "        t = t + ((a << 1) ^ (c >> 1))",
        "    elif (b & 1) == 0:",
        "        t = t - (b & 15)",
        "    else:",
        "        t = t ^ (c & 31)",
        "    return t",
        "",
        "def main() -> int:",
        f"    acc = {rng.randint(1, 50)}",
        f"    x = {rng.randint(5, 40)}",
        f"    y = {rng.randint(3, 30)}",
        "    vs = [0] * 0",
        "    for i in range(12):",
        "        vs.append(helper(i + x, i * 2 + y, acc & 63))",
        "    for i in range(len(vs)):",
        "        v = vs[i]",
    ]
    for _ in range(4):
        op = rng.choice(aug_ops)
        mask = rng.choice([7, 15, 31, 63])
        lines.append(f"        acc {op} (v & {mask})")
    lines.extend([
        f"        if v {rng.choice(cmp_ops)} {rng.randint(-10, 40)}:",
        f"            x = (x + (v & 7)) {rng.choice(int_ops)} {rng.randint(1, 9)}",
        "        else:",
        "            y = y + (1 if (v & 1) == 0 else -1)",
        "    s = 0",
        "    k = 0",
        "    while k < len(vs):",
        "        d = (k % 5) + 1",
        "        s += (vs[k] // d) + (vs[k] % d)",
        "        k += 1",
        "    print(acc)",
        "    print(x)",
        "    print(y)",
        "    print(s)",
        "    return 0",
    ])
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("seed", list(range(1, 21)))
def test_seeded_differential_fuzzer_fast_vs_llvm(pac_mini_env: tuple[Path, Path], tmp_path: Path, seed: int) -> None:
    """20 deterministic randomized programs must yield bit-for-bit identical output under fast & LLVM."""
    src = _gen_fuzz_program(seed)
    _assert_dual_parity(pac_mini_env, tmp_path, f"fuzz_{seed}", src)


def test_pac_mini_undef_name_and_multimodule_sourcemap(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Verify `pac_mini check` catches undefined identifiers and `pac_mini build` maps sub-module lines."""
    pac_mini_bin, _ir2obj = pac_mini_env
    bad_single = tmp_path / "undef.pa"
    bad_single.write_text("def main() -> int:\n    return MISSING_SYM + 1\n", encoding="utf-8")
    chk = subprocess.run(
        [str(pac_mini_bin), "check", str(bad_single)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert chk.returncode == 1
    payload = json.loads(chk.stdout)
    assert any(d["code"] == "PA_E001" and d["line"] == 2 for d in payload["diagnostics"])

    sub = tmp_path / "sub_err.pa"
    sub.write_text(
        "# comment 1\n"
        "# comment 2\n"
        "def sub_fn(x) -> int:\n"
        "    return x + NOT_IMPORTED_CONST\n",
        encoding="utf-8",
    )
    main_p = tmp_path / "entry_err.pa"
    main_p.write_text(
        "from sub_err import sub_fn\n\n"
        "def main() -> int:\n"
        "    return sub_fn(1)\n",
        encoding="utf-8",
    )
    bld = subprocess.run(
        [
            str(pac_mini_bin),
            "build",
            "--backend",
            "fast",
            "--stdlib",
            str(STDLIB_DIR),
            "-o",
            str(tmp_path / "should_fail"),
            str(main_p),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert bld.returncode == 1
    err_json = json.loads(bld.stderr)
    diags = err_json["diagnostics"]
    assert any(
        d["code"] == "PA_E001"
        and d["file"].endswith("sub_err.pa")
        and d["line"] == 4
        for d in diags
    ), f"Expected sub_err.pa:4 in diagnostics, got: {diags}"


def test_stage9_fast_codegen_optimizations_parity(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Differential parity for Stage 9 fast x86-64 optimizations (XMM8, symbolic BCE, frameless leaf, inline, static str, kw-reordering)."""
    src = """\
@struct
class Pair:
    a: int
    b: int

def is_even(x) -> bool:
    return (x & 1) == 0

def leaf_mix(a, b, c) -> int:
    t = (a * 3) ^ (b << 2)
    return (t | (c & 63)) + (a >> 1)

def kw_target(first, second, third) -> int:
    return first * 100 + second * 10 + third

def lut_byte(i) -> int:
    tbl = b"\\x03\\x07\\x0b\\x13\\x1d\\x25\\x29\\x35"
    return int(tbl[i & 7])

def main() -> int:
    n = 128
    xs = [1.25] * n
    ys = [0.75] * n
    s = 0.0
    for i in range(n):
        s = s + xs[i] * ys[i]
    print(int(s * 100.0))

    acc = 0
    for i in range(n):
        if is_even(i):
            acc = acc + leaf_mix(i, i + 1, lut_byte(i))
        else:
            acc = acc - (i & 7)
    print(acc)

    # Stress caller-saved register preservation across struct ctor, list literal, and reordered kwargs
    u = acc & 15
    v = (acc >> 4) & 15
    w = (acc >> 8) & 15
    p = Pair(b=u + 1, a=v + 2)
    arr = [u, v, w]
    r = kw_target(third=v, first=leaf_mix(u, v, w), second=p.a + p.b + arr[2])
    print(r)

    txt = "Stage9-fast-x86-64"
    h = 0
    for i in range(len(txt)):
        h = ((h ^ int(txt[i])) * 31) & 0x7FFFFFFF
    print(h)
    return 0
"""
    _assert_dual_parity(pac_mini_env, tmp_path, "stage9_opt", src)


def test_stage10_struct_copy_elision_and_fast_map_parity(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Differential parity for Stage 10 zero-copy read-only @struct elision (with alias/mut safety) & fast Map/str_eq."""
    src = """\
from libpa.map import map_int_int, map_str_int

@struct
class Box:
    a: int
    b: int

def sum_ro_boxes(arr) -> int:
    tot = 0
    for i in range(len(arr)):
        bx = arr[i]
        tot = tot + bx.a + bx.b
    return tot

def mutate_first(arr) -> void:
    arr[0].a = 999

def main() -> int:
    # 1. Pure read-only struct borrow (zero-copy eligible)
    arr = [Box(a=10, b=20), Box(a=30, b=40), Box(a=50, b=60)]
    print(sum_ro_boxes(arr))

    # 2. Source mutated directly after copy -> MUST preserve value semantics (clone NOT elided)
    snap1 = arr[0]
    arr[0].a = 777
    print(snap1.a)
    print(arr[0].a)

    # 3. Source mutated via mut(arr) helper -> MUST preserve value semantics
    snap2 = arr[0]
    mutate_first(mut(arr))
    print(snap2.a)
    print(arr[0].a)

    # 4. Copy mutated locally -> independent value copy
    c1 = Box(a=5, b=6)
    c2 = c1
    c2.b = 88
    print(c1.b)
    print(c2.b)

    # 5. Fast leaf Map[int, int] (empty lookup, insert, overwrite, delete + tombstone probe)
    mi = map_int_int()
    print(mi.get(42, -1))
    for k in range(32):
        mi.set(k * 7, k * k + 1)
    mi.delete(14)
    mi.set(14, 1234)
    s_i = 0
    for k in range(32):
        s_i = s_i + mi.get(k * 7, 0)
    print(s_i)

    # 6. Fast Map[str, int] + __rt_str_eq (ptr-eq, short, long >=16B keys)
    ms = map_str_int()
    print(ms.has("absent"))
    k1 = "short"
    k2 = "a_longer_key_over_sixteen_bytes_12345"
    ms.set(k1, 11)
    ms.set(k2, 22)
    ms.set("short", 33)
    print(ms.get(k1, 0) + ms.get(k2, 0) + ms.get("a_longer_key_over_sixteen_bytes_12345", 0))
    return 0
"""
    _assert_dual_parity(pac_mini_env, tmp_path, "stage10_ro_map", src)


def test_stage11_vec_data_hoist_and_llvm_dev_bce(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Verify Stage 11 Vec.data hoisting, reverse-eval call-safety, r = r <op> expr, and LLVM --mode dev static BCE."""
    pac_mini_bin, _ir2obj = pac_mini_env
    src = """\
def mix_call(x) -> int:
    return (x * 7 + 3) ^ (x >> 1)

def main() -> int:
    n = 64
    a = [1.25] * n
    b = [0.75] * n
    s = 0.0
    for i in range(n):
        s = s + a[i] * b[i]
    print(int(s * 100.0))

    # Exercise hoisted str.ptr + reverse-eval call safety (caller-saved reg vs call in RHS)
    msg = "stage11-hoist-and-reverse-eval-test"
    acc = 17
    for i in range(len(msg)):
        c = int(msg[i])
        acc = acc ^ (c + mix_call(i))
        acc = acc + (i & 7)
    print(acc)

    # Exercise string equality direct-arg + reverse-arg
    print(msg == "stage11-hoist-and-reverse-eval-test")
    print("other" == msg)
    return 0
"""
    _assert_dual_parity(pac_mini_env, tmp_path, "stage11_turbo", src)

    # Verify pac_mini --mode dev --emit-ir omits @pa_rt_index_fault on proven-safe BCE loop
    safe_p = tmp_path / "bce_safe.pa"
    safe_p.write_text(
        "def main() -> int:\n"
        "    n = 32\n"
        "    a = [2] * n\n"
        "    s = 0\n"
        "    for i in range(n):\n"
        "        s = s + a[i]\n"
        "    print(s)\n"
        "    return 0\n",
        encoding="utf-8",
    )
    ir_out = tmp_path / "bce_safe.ll"
    r = subprocess.run(
        [str(pac_mini_bin), "build", "--mode", "dev", "--backend", "llvm", "--emit-ir", "-o", str(ir_out), str(safe_p)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 0, r.stderr
    ir_txt = ir_out.read_text(encoding="utf-8")
    assert "call void @pa_rt_index_fault" not in ir_txt

    # Verify mutated Vec STILL emits @pa_rt_index_fault under --mode dev
    mut_p = tmp_path / "bce_mut.pa"
    mut_p.write_text(
        "def main() -> int:\n"
        "    a = [1, 2, 3]\n"
        "    s = 0\n"
        "    for i in range(len(a)):\n"
        "        a.pop()\n"
        "        s = s + a[i]\n"
        "    return s\n",
        encoding="utf-8",
    )
    ir_mut = tmp_path / "bce_mut.ll"
    r2 = subprocess.run(
        [str(pac_mini_bin), "build", "--mode", "dev", "--backend", "llvm", "--emit-ir", "-o", str(ir_mut), str(mut_p)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r2.returncode == 0, r2.stderr
    assert "call void @pa_rt_index_fault" in ir_mut.read_text(encoding="utf-8")


def test_stage12_simd_avx2_kernels_parity(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Differential parity for all Stage 12 AVX2+FMA SIMD kernels across short/exact/odd/large lengths."""
    src = """\
from libpa.stats import dot
from libpa.vec import axpy_f64, count_gt_f64, count_gt_i64, find_byte, matmul_f64, sum_f64, sum_i64

def run_len(n) -> void:
    ai = [0] * n
    af = [0.0] * n
    bf = [0.0] * n
    yf = [0.0] * n
    for i in range(n):
        ai[i] = ((i * 37) % 101) - 50
        af[i] = float(i + 1) * 0.25
        bf[i] = float((n - i) % 17 + 1) * 0.5
        yf[i] = float(i % 7) * 0.125
    print(sum_i64(ai))
    print(count_gt_i64(ai, 10))
    print(count_gt_i64(ai, -50))
    print(int(sum_f64(af) * 100.0 + 0.5))
    print(count_gt_f64(af, 2.0))
    print(int(dot(af, bf) * 100.0 + 0.5))
    print(int(l2_sq(af, bf) * 100.0 + 0.5))
    axpy_f64(2.5, af, mut(yf))
    print(int(sum_f64(yf) * 100.0 + 0.5))

def main() -> int:
    run_len(0)
    run_len(3)
    run_len(8)
    run_len(13)
    run_len(515)

    # matmul_f64: 13 x 11 * 11 x 19 (tests both AVX2 8-wide & scalar tail)
    m = 13
    k = 11
    n = 19
    ma = [0.0] * (m * k)
    mb = [0.0] * (k * n)
    mc = [9.0] * (m * n)
    for i in range(m * k):
        ma[i] = float((i % 9) - 4) * 0.5
    for i in range(k * n):
        mb[i] = float((i % 7) - 3) * 0.25
    matmul_f64(a=ma, b=mb, c=mut(mc), m=m, k=k, n=n)
    print(int(sum_f64(mc) * 1000.0))
    print(int(mc[0] * 1000.0))
    print(int(mc[m * n - 1] * 1000.0))

    # find_byte: 32B/iter AVX2 scan + tail + start offset + not found
    s = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa,bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb;ccc,end"
    p1 = find_byte(s, 44, 0)
    p2 = find_byte(s, 59, p1 + 1)
    p3 = find_byte(s, 44, p2 + 1)
    p4 = find_byte(s, 90, 0)
    p5 = find_byte("short,x", 44, 0)
    p6 = find_byte("short,x", 44, 6)
    print(p1)
    print(p2)
    print(p3)
    print(p4)
    print(p5)
    print(p6)
    return 0
"""
    _assert_dual_parity(pac_mini_env, tmp_path, "stage12_simd", src)


def test_stage12_unroll4_and_tail_recursion_parity(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Differential parity for 8x/4-acc loop unrolling, O(1)-stack tail recursion, and additive recursion."""
    src = """\
def sum_n(xs, stop) -> int:
    acc = 0
    for i in range(stop):
        acc += xs[i]
    return acc

def sum_n_binop(xs, stop) -> int:
    acc = 100
    for i in range(stop):
        acc = acc + xs[i]
    return acc

def gcd(a, b) -> int:
    if b == 0:
        return a
    return gcd(b, a % b)

def countdown_sum(n, acc) -> int:
    if n <= 0:
        return acc
    return countdown_sum(n - 1, acc + (n & 31))

def fib(n) -> int:
    if n <= 1:
        return n
    return fib(n - 1) + fib(n - 2)

def main() -> int:
    xs = [0] * 257
    for i in range(257):
        xs[i] = (i * 19 + 7) & 511
    print(sum_n(xs, 0))
    print(sum_n(xs, 1))
    print(sum_n(xs, 7))
    print(sum_n(xs, 8))
    print(sum_n(xs, 13))
    print(sum_n(xs, 257))
    print(sum_n_binop(xs, 17))
    print(gcd(1071, 462))
    print(gcd(999983, 123456))
    print(countdown_sum(200000, 0))
    print(fib(26))
    return 0
"""
    _assert_dual_parity(pac_mini_env, tmp_path, "stage12_unroll_tail", src)


def test_stage12_zero_libc_parallel_for_parity(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Differential parity for zero-libc multi-threaded `for i in parallel(...)` in fast backend vs LLVM."""
    src = """\
def main() -> int:
    n = 65536
    a = [0] * n
    b = [0] * n
    out = [0] * n
    for i in range(n):
        a[i] = (i * 13 + 5) & 1023
        b[i] = (i * 7 + 3) & 511
    scale = 3
    for i in parallel(n):
        out[i] = a[i] * scale + b[i]
    s1 = 0
    for i in range(n):
        s1 += out[i]
    print(s1)

    # Sub-range parallel(start, stop) + small serial fallback (< 1024)
    small = [0] * 64
    for i in parallel(10, 50):
        small[i] = i * i + scale
    s2 = 0
    for i in range(64):
        s2 += small[i]
    print(s2)
    return 0
"""
    _assert_dual_parity(pac_mini_env, tmp_path, "stage12_parallel_mt", src)


def test_stage12_tiered_auto_routing(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Verify `--mode auto` routes regular/SIMD programs to Tier 1 fast and triple-nested scalar compute to Tier 2 LLVM."""
    pac_mini_bin, ir2obj = pac_mini_env
    env = dict(os.environ)
    env["PA_TRACE_ROUTE"] = "1"

    # Case 1: SIMD / regular app -> Tier 1 fast (~4 ms)
    fast_pa = tmp_path / "auto_fast.pa"
    fast_pa.write_text(
        "def main() -> int:\n"
        "    a = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0]\n"
        "    b = [2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0]\n"
        "    print(int(dot(a, b)))\n"
        "    return 0\n",
        encoding="utf-8",
    )
    fast_bin = tmp_path / "auto_fast_bin"
    r1 = subprocess.run(
        [
            str(pac_mini_bin), "build", "--mode", "auto",
            "--stdlib", str(STDLIB_DIR), "--ir2obj", str(ir2obj),
            "-o", str(fast_bin), str(fast_pa),
        ],
        capture_output=True, text=True, env=env, timeout=30,
    )
    assert r1.returncode == 0, r1.stderr
    assert "route=tier1_fast" in r1.stderr, f"Expected tier1_fast, got: {r1.stderr}"
    run1 = subprocess.run([str(fast_bin)], capture_output=True, text=True, check=True, timeout=15)
    assert run1.stdout.strip() == "90"

    # Case 2: Triple-nested scalar compute -> Tier 2 LLVM -O2
    heavy_pa = tmp_path / "auto_heavy.pa"
    heavy_pa.write_text(
        "def main() -> int:\n"
        "    acc = 0\n"
        "    for i in range(12):\n"
        "        for j in range(12):\n"
        "            for k in range(12):\n"
        "                acc += (i + j + k)\n"
        "    print(acc)\n"
        "    return 0\n",
        encoding="utf-8",
    )
    heavy_bin = tmp_path / "auto_heavy_bin"
    r2 = subprocess.run(
        [
            str(pac_mini_bin), "build", "--mode", "auto",
            "--stdlib", str(STDLIB_DIR), "--ir2obj", str(ir2obj),
            "-o", str(heavy_bin), str(heavy_pa),
        ],
        capture_output=True, text=True, env=env, timeout=60,
    )
    assert r2.returncode == 0, r2.stderr
    assert "route=tier2_llvm" in r2.stderr, f"Expected tier2_llvm, got: {r2.stderr}"
    run2 = subprocess.run([str(heavy_bin)], capture_output=True, text=True, check=True, timeout=15)
    assert run2.stdout.strip() == "28512"


def test_stage14_swisstable_map_and_json_i64_parity(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Differential parity for SSE2 16B SwissTable Map (short/long keys, delete/rehash/clear) and zero-frame json_i64."""
    src = """\
from libpa.json import json_get, json_i64, json_len, json_parse
from libpa.map import map_int_int, map_str_int
from libpa.string import sb_new, sb_push, sb_push_int, sb_to_str

def _mk_key(prefix, idx) -> String:
    sb = sb_new(32)
    sb_push(mut(sb), prefix)
    sb_push_int(mut(sb), idx)
    return sb_to_str(sb)

def main() -> int:
    # 1. Map[str, int]: short (<=16B) & long (>16B) keys, updates, deletes, tombstone reuse, rehash
    m = map_str_int()
    for i in range(250):
        k1 = _mk_key("k", i)
        k2 = _mk_key("long_swisstable_key_", i)
        m.set(k1, i * 3 + 1)
        m.set(k2, i * 7 + 2)
    for i in range(0, 250, 3):
        dk1 = _mk_key("k", i)
        dk2 = _mk_key("long_swisstable_key_", i)
        m.delete(dk1)
        m.delete(dk2)
    for i in range(0, 250, 6):
        rk1 = _mk_key("k", i)
        m.set(rk1, i * 11 + 5)
    acc = 0
    hits = 0
    for i in range(260):
        k1 = _mk_key("k", i)
        if m.has(k1):
            acc += m.get(k1, 0)
            hits += 1
        k2 = _mk_key("long_swisstable_key_", i)
        if m.has(k2):
            acc += m.get(k2, 0)
            hits += 1
    print(len(m))
    print(hits)
    print(acc)
    m.clear()
    m.set("after_clear", 42)
    print(len(m))
    print(m.get("after_clear", -1))

    # 2. Map[int, int]: reserve + fast leaf path + delete + rehash
    mi = map_int_int()
    mi.reserve(128)
    for i in range(200):
        mi.set(i * 17 + 3, i * 5)
    for i in range(0, 200, 2):
        mi.delete(i * 17 + 3)
    s_i = 0
    for i in range(200):
        kk = i * 17 + 3
        if mi.has(kk):
            s_i += mi.get(kk, 0)
    print(len(mi))
    print(s_i)

    # 3. Zero-frame zero-alloc json_i64
    raw = "{\\"a\\":0,\\"b\\":42,\\"c\\":-9876543210,\\"d\\":1234567890123,\\"e\\":\\"str\\",\\"f\\":true}"
    doc = json_parse(raw)
    print(json_len(doc, 0))
    print(json_i64(doc, json_get(doc, 0, "a")))
    print(json_i64(doc, json_get(doc, 0, "b")))
    print(json_i64(doc, json_get(doc, 0, "c")))
    print(json_i64(doc, json_get(doc, 0, "d")))
    print(json_i64(doc, json_get(doc, 0, "e")))
    print(json_i64(doc, json_get(doc, 0, "f")))
    return 0
"""
    _assert_dual_parity(pac_mini_env, tmp_path, "stage14_swiss_json", src)


def test_stage14_fs_mmap_ro_parity(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Differential parity for zero-copy fs_mmap_ro / fs_munmap_ro + AVX2 find_byte + parallel(n)."""
    csv_path = tmp_path / "sample_mmap.csv"
    empty_path = tmp_path / "empty_mmap.csv"
    missing_path = tmp_path / "does_not_exist_mmap.csv"
    rows = [f"{i},cat{i % 7},{i * 13 + 5}\n" for i in range(2048)]
    csv_path.write_text("".join(rows), encoding="utf-8")
    empty_path.write_text("", encoding="utf-8")

    src = f"""\
from libpa.io import fs_mmap_ro, fs_munmap_ro
from libpa.vec import find_byte, sum_i64

def main() -> int:
    v = fs_mmap_ro("{csv_path}")
    n = len(v)
    print(n)
    # Count newlines via find_byte in 4 parallel chunks
    chunks = 4
    counts = [0] * chunks
    for t in parallel(chunks):
        c_start = (n * t) // chunks
        c_end = (n * (t + 1)) // chunks
        pos = c_start
        nl = 0
        while pos < c_end:
            p = find_byte(v, 10, pos)
            if p < 0 or p >= c_end:
                break
            nl += 1
            pos = p + 1
        counts[t] = nl
    print(sum_i64(counts))
    # Verify byte indexing on mmap bytes_view
    print(int(v[0]))
    print(int(v[n - 1]))
    fs_munmap_ro(v)

    # Empty & missing files return empty view cleanly
    ve = fs_mmap_ro("{empty_path}")
    print(len(ve))
    fs_munmap_ro(ve)
    vm = fs_mmap_ro("{missing_path}")
    print(len(vm))
    fs_munmap_ro(vm)
    return 0
"""
    _assert_dual_parity(pac_mini_env, tmp_path, "stage14_fs_mmap_ro", src)


def test_stage14_arm64_neon_simd_and_parallel_codegen(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Verify Stage 14 ARM64 cross-compilation emits valid ELF64 & Mach-O64 binaries with NEON SIMD & zero-libc MT."""
    import struct

    pac_mini_bin, ir2obj = pac_mini_env
    src_path = tmp_path / "arm64_neon_mt.pa"
    src_path.write_text(
        "from libpa.vec import axpy_f64, count_gt_f64, count_gt_i64, find_byte, matmul_f64, sum_f64, sum_i64\n"
        "\n"
        "def main() -> int:\n"
        "    a = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0]\n"
        "    b = [2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0]\n"
        "    d = dot(a, b) + l2_sq(a, b)\n"
        "    axpy_f64(2.0, a, mut(b))\n"
        "    vi = [1, 5, 9, 12, 3, 20, 7, 15]\n"
        "    s1 = sum_i64(vi) + count_gt_i64(vi, 6)\n"
        "    s2 = int(sum_f64(b)) + count_gt_f64(b, 5.0)\n"
        "    mc = [0.0] * 16\n"
        "    matmul_f64(a=a, b=b, c=mut(mc), m=4, k=2, n=4)\n"
        "    p = find_byte(\"0123456789abcdef,tail\", 44, 0)\n"
        "    out = [0] * 2048\n"
        "    for i in parallel(2048):\n"
        "        out[i] = i * 3 + s1\n"
        "    print(int(d) + s1 + s2 + p + out[2047])\n"
        "    return 0\n",
        encoding="utf-8",
    )

    # 1. Linux AArch64 static ELF64
    elf_out = tmp_path / "arm64_neon_mt_linux"
    r_lin = subprocess.run(
        [
            str(pac_mini_bin), "build", "--backend", "fast", "--target", "aarch64-linux",
            "--stdlib", str(STDLIB_DIR), "--ir2obj", str(ir2obj),
            "-o", str(elf_out), str(src_path),
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert r_lin.returncode == 0, f"aarch64-linux build failed: {r_lin.stderr}"
    elf_bytes = elf_out.read_bytes()
    assert elf_bytes[:4] == b"\x7fELF", "Invalid ELF magic"
    e_machine = struct.unpack_from("<H", elf_bytes, 18)[0]
    assert e_machine == 183, f"Expected EM_AARCH64 (183), got {e_machine}"
    # Extract 32-bit instruction words from code region (starts at 0x100)
    words_lin = set(struct.unpack_from(f"<{(len(elf_bytes) - 0x100) // 4}I", elf_bytes, 0x100))
    # Verify key ARMv8-A NEON & zero-libc MT opcodes are present
    assert 0x7E70D800 in words_lin, "Missing NEON `faddp d0, v0.2d`"
    assert 0x5EF1B800 in words_lin, "Missing NEON `addp d0, v0.2d`"
    assert 0x6E208C22 in words_lin, "Missing NEON `cmeq v2.16b, v1.16b, v0.16b`"
    assert 0x6E30A843 in words_lin, "Missing NEON `umaxv b3, v2.16b`"
    assert 0xD503203F in words_lin, "Missing `yield` spin-wait hint"
    assert 0xD2801B88 in words_lin, "Missing `mov x8, #220` (Linux AArch64 SYS_clone)"
    assert 0xD2800C48 in words_lin, "Missing `mov x8, #98` (Linux AArch64 SYS_futex)"

    # 2. macOS Apple Silicon Mach-O64
    macho_out = tmp_path / "arm64_neon_mt_macos"
    r_mac = subprocess.run(
        [
            str(pac_mini_bin), "build", "--backend", "fast", "--target", "aarch64-macos",
            "--stdlib", str(STDLIB_DIR), "--ir2obj", str(ir2obj),
            "-o", str(macho_out), str(src_path),
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert r_mac.returncode == 0, f"aarch64-macos build failed: {r_mac.stderr}"
    mac_bytes = macho_out.read_bytes()
    magic, cputype = struct.unpack_from("<II", mac_bytes, 0)
    assert magic == 0xFEEDFACF, f"Expected MH_MAGIC_64, got {hex(magic)}"
    assert cputype == 0x0100000C, f"Expected CPU_TYPE_ARM64, got {hex(cputype)}"
    words_mac = set(struct.unpack_from(f"<{(len(mac_bytes) - 0x1000) // 4}I", mac_bytes, 0x1000))
    assert 0x7E70D800 in words_mac, "Missing NEON `faddp d0, v0.2d` in Mach-O64"
    assert 0x6E208C22 in words_mac, "Missing NEON `cmeq v2.16b, v1.16b, v0.16b` in Mach-O64"


def test_stage15_python_native_map_in_ord_fstring_and_parse_i64_slice(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Differential parity for Stage 15 Python-native features: `in`/`not in`, `ord()`, f-strings, `parse_i64_slice`."""
    src = """\
from libpa.map import map_int_int, map_str_int
from libpa.string import parse_i64_slice

def _double(x) -> int:
    return x * 2

def main() -> int:
    # 1. Standard Python `ord()` (compile-time constant fold + dynamic str_view)
    print(ord("A"))
    print(ord(","))
    print(ord("\\n"))
    print(ord("\\t"))
    print(ord("0"))
    print(ord("\\\\"))
    dyn = "Z!"
    print(ord(dyn))

    # 2. Standard Python f-strings (`String`/`str_view`, `int`, `float`, `bool`, `{{}}`, exprs)
    m = map_str_int()
    for i in range(12):
        k = f"item_{i}"
        m[k] = _double(i) + 1
    found = 0
    miss = 0
    total = 0
    for i in range(15):
        k = f"item_{i}"
        if k in m:
            found += 1
            total += m[k]
        if k not in m:
            miss += 1
    flag = True
    fv = 3.5
    summary = f"found={found},miss={miss},total={total},ok={flag},v={fv},braces={{yes}}"
    print(summary)

    # 3. Standard Python `in` / `not in` on Map[int, int]
    mi = map_int_int()
    mi[10] = 100
    mi[20] = 200
    print(10 in mi)
    print(15 in mi)
    print(15 not in mi)
    print(20 not in mi)

    # 4. Zero-alloc `parse_i64_slice` with readable `ord(",")`
    csv = "  42,-98765,+123,0,tail"
    print(parse_i64_slice(csv, 0, 4))
    print(parse_i64_slice(csv, 5, 11))
    print(parse_i64_slice(csv, 12, 16))
    print(parse_i64_slice(csv, 17, 18))
    return 0
"""
    _assert_dual_parity(pac_mini_env, tmp_path, "stage15_py_native", src)

    # Also verify Python `compile_pa` (pa_lang/) compiles and produces identical output
    from pa_lang.build import compile_pa

    pa_file = tmp_path / "stage15_py_native.pa"
    py_bin = tmp_path / "bin_stage15_py_compiler"
    compile_pa(str(pa_file), out=str(py_bin), mode="prod")
    r_py = subprocess.run([str(py_bin)], capture_output=True, text=True, check=True, timeout=15)
    r_fast = subprocess.run([str(tmp_path / "bin_stage15_py_native_fast")], capture_output=True, text=True, check=True, timeout=15)
    assert r_py.stdout == r_fast.stdout, f"Python compiler vs Fast mismatch:\n{r_py.stdout}\nvs\n{r_fast.stdout}"


def test_stage15_pac_mini_compact_diagnostics(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Verify `pac_mini build --compact` emits compact 1-line diagnostics while default remains JSON."""
    pac_mini_bin, _ = pac_mini_env
    bad_pa = tmp_path / "bad_compact.pa"
    bad_pa.write_text("def main() -> int:\n    d = {1: 2}\n    return 0\n", encoding="utf-8")

    # Compact flag
    r_cmp = subprocess.run(
        [str(pac_mini_bin), "build", "--compact", "--backend", "fast", "--stdlib", str(STDLIB_DIR), "-o", str(tmp_path / "x1"), str(bad_pa)],
        capture_output=True, text=True, timeout=30,
    )
    assert r_cmp.returncode != 0
    assert ":2:" in r_cmp.stderr and "error PA_E031" in r_cmp.stderr
    assert not r_cmp.stderr.strip().startswith("{"), f"Expected compact line, got JSON: {r_cmp.stderr}"

    # Default JSON remains backward compatible
    r_js = subprocess.run(
        [str(pac_mini_bin), "build", "--backend", "fast", "--stdlib", str(STDLIB_DIR), "-o", str(tmp_path / "x2"), str(bad_pa)],
        capture_output=True, text=True, timeout=30,
    )
    assert r_js.returncode != 0
    payload = json.loads(r_js.stderr)
    assert payload["errors"] >= 1 and payload["diagnostics"][0]["code"] == "PA_E031"


def test_stage16_persistent_pool_bytes_at_and_parse_i64_slice_parity(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Differential parity for persistent futex pool (`N>=32` & 50x reuse), zero-copy LE bytes readers, and native parse_i64_slice + SSE2 find_byte."""
    import struct

    bin_path = tmp_path / "stage16_le_records.bin"
    payload = struct.pack(
        "<HHHHiiiiifffddd",
        0, 1, 0x1234, 65535,
        0, 42, -123456, 2147483647, -2147483648,
        0.0, 1.5, -3.25,
        0.0, 3.141592653589793, -42.5,
    )
    bin_path.write_bytes(payload)

    src = f"""\
from libpa.bytes import bytes_f32_at, bytes_f64_at, bytes_i32_at, bytes_u16_at
from libpa.io import fs_mmap_ro, fs_munmap_ro
from libpa.string import parse_i64_slice
from libpa.vec import find_byte, sum_i64

def main() -> int:
    # 1. Persistent zero-libc futex thread pool: 50 consecutive parallel(64) dispatches + parallel(4096)
    buf = [0] * 64
    total_small = 0
    for r in range(50):
        bias = r * 3 + 1
        for i in parallel(64):
            buf[i] = i * 2 + bias
        total_small += sum_i64(buf)
    print(total_small)

    big = [0] * 4096
    for i in parallel(4096):
        big[i] = (i * 5 + 7) % 997
    print(sum_i64(big))

    # 2. Zero-copy little-endian numeric readers over mmap bytes_view
    v = fs_mmap_ro("{bin_path}")
    print(len(v))
    print(bytes_u16_at(v, 0))
    print(bytes_u16_at(v, 2))
    print(bytes_u16_at(v, 4))
    print(bytes_u16_at(v, 6))
    print(bytes_i32_at(v, 8))
    print(bytes_i32_at(v, 12))
    print(bytes_i32_at(v, 16))
    print(bytes_i32_at(v, 20))
    print(bytes_i32_at(v, 24))
    print(int(bytes_f32_at(v, 28) * 100.0))
    print(int(bytes_f32_at(v, 32) * 100.0))
    print(int(bytes_f32_at(v, 36) * 100.0))
    print(int(bytes_f64_at(v, 40) * 1000.0))
    print(int(bytes_f64_at(v, 48) * 1000000.0))
    print(int(bytes_f64_at(v, 56) * 100.0))
    fs_munmap_ro(v)

    # 3. Native leaf parse_i64_slice + SSE2 16B first-chunk & AVX2 32B find_byte edge cases
    csv = "  42,-9876543210,+123,\\t0,abc,999999999999,0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ;Z"
    p1 = find_byte(csv, ord(","), 0)
    p2 = find_byte(csv, ord(","), p1 + 1)
    p3 = find_byte(csv, ord(","), p2 + 1)
    p4 = find_byte(csv, ord(","), p3 + 1)
    p5 = find_byte(csv, ord(","), p4 + 1)
    p6 = find_byte(csv, ord(","), p5 + 1)
    p7 = find_byte(csv, ord(";"), p6 + 1)
    p_miss = find_byte(csv, ord("@"), 0)
    print(p1)
    print(p2)
    print(p7)
    print(p_miss)
    print(parse_i64_slice(csv, 0, p1))
    print(parse_i64_slice(csv, p1 + 1, p2))
    print(parse_i64_slice(csv, p2 + 1, p3))
    print(parse_i64_slice(csv, p3 + 1, p4))
    print(parse_i64_slice(csv, p4 + 1, p5))
    print(parse_i64_slice(csv, p5 + 1, p6))
    print(parse_i64_slice(csv, -5, 4))
    print(parse_i64_slice(csv, p5 + 1, 9999))
    return 0
"""
    _assert_dual_parity(pac_mini_env, tmp_path, "stage16_pool_bytes_parse", src)

    from pa_lang.build import compile_pa

    pa_file = tmp_path / "stage16_pool_bytes_parse.pa"
    py_bin = tmp_path / "bin_stage16_py_compiler"
    compile_pa(str(pa_file), out=str(py_bin), mode="prod")
    r_py = subprocess.run([str(py_bin)], capture_output=True, text=True, check=True, timeout=15)
    r_fast = subprocess.run(
        [str(tmp_path / "bin_stage16_pool_bytes_parse_fast")],
        capture_output=True, text=True, check=True, timeout=15,
    )
    assert r_py.stdout == r_fast.stdout, f"Python compiler vs Fast mismatch:\\n{r_py.stdout}\\nvs\\n{r_fast.stdout}"


def test_stage16_arm64_mmap_fstring_and_persistent_pool_codegen(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Verify Stage 16 ARM64 cross-compilation emits persistent futex pool (`dmb ish`), `fs_mmap_ro`, and f-strings."""
    import struct

    pac_mini_bin, ir2obj = pac_mini_env
    src_path = tmp_path / "arm64_stage16.pa"
    src_path.write_text(
        "from libpa.io import fs_mmap_ro, fs_munmap_ro\n"
        "from libpa.vec import sum_i64\n"
        "\n"
        "def main() -> int:\n"
        "    v = fs_mmap_ro(\"/tmp/nonexistent_s16.bin\")\n"
        "    n = len(v)\n"
        "    fs_munmap_ro(v)\n"
        "    out = [0] * 64\n"
        "    for i in parallel(64):\n"
        "        out[i] = i + 1\n"
        "    s = sum_i64(out)\n"
        "    ok = s > 0\n"
        "    msg = f\"n={n},s={s},ok={ok}\"\n"
        "    print(msg)\n"
        "    return 0\n",
        encoding="utf-8",
    )

    # 1. Linux AArch64 static ELF64
    elf_out = tmp_path / "arm64_stage16_linux"
    r_lin = subprocess.run(
        [
            str(pac_mini_bin), "build", "--backend", "fast", "--target", "aarch64-linux",
            "--stdlib", str(STDLIB_DIR), "--ir2obj", str(ir2obj),
            "-o", str(elf_out), str(src_path),
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert r_lin.returncode == 0, f"aarch64-linux build failed: {r_lin.stderr}"
    elf_bytes = elf_out.read_bytes()
    assert elf_bytes[:4] == b"\x7fELF", "Invalid ELF magic"
    e_machine = struct.unpack_from("<H", elf_bytes, 18)[0]
    assert e_machine == 183, f"Expected EM_AARCH64 (183), got {e_machine}"
    words_lin = set(struct.unpack_from(f"<{(len(elf_bytes) - 0x100) // 4}I", elf_bytes, 0x100))
    assert 0xD5033BBF in words_lin, "Missing `dmb ish` barrier for persistent futex pool"
    assert 0xD2801B88 in words_lin, "Missing `mov x8, #220` (Linux AArch64 SYS_clone)"
    assert 0xD2800C48 in words_lin, "Missing `mov x8, #98` (Linux AArch64 SYS_futex)"
    assert 0xD2800708 in words_lin, "Missing `mov x8, #56` (Linux AArch64 SYS_openat)"
    assert 0xD2801BC8 in words_lin, "Missing `mov x8, #222` (Linux AArch64 SYS_mmap)"

    # 2. macOS Apple Silicon Mach-O64
    macho_out = tmp_path / "arm64_stage16_macos"
    r_mac = subprocess.run(
        [
            str(pac_mini_bin), "build", "--backend", "fast", "--target", "aarch64-macos",
            "--stdlib", str(STDLIB_DIR), "--ir2obj", str(ir2obj),
            "-o", str(macho_out), str(src_path),
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert r_mac.returncode == 0, f"aarch64-macos build failed: {r_mac.stderr}"
    mac_bytes = macho_out.read_bytes()
    magic, cputype = struct.unpack_from("<II", mac_bytes, 0)
    assert magic == 0xFEEDFACF, f"Expected MH_MAGIC_64, got {hex(magic)}"
    assert cputype == 0x0100000C, f"Expected CPU_TYPE_ARM64, got {hex(cputype)}"


def test_stage17_columnar_table_and_csv_batch_parity(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Differential parity for Stage 17 libpa.table (PaCol zero-copy AVX2 filter/sum/GroupBy),
    libpa.csv (csv_next_row_cols & csv_next_batch_i64_2), bytes_i64_at, and thread-safe parallel allocs."""
    import struct

    col_path = tmp_path / "stage17_demo.pacol"
    f64_path = tmp_path / "stage17_f64.bin"
    f64_vals = [float(i) * 0.5 - 10.25 for i in range(1031)]
    f64_path.write_bytes(struct.pack(f"<{len(f64_vals)}d", *f64_vals))

    csv_path = tmp_path / "stage17_batch.csv"
    rows = [f"{i},{(i * 7 + 3) & 7},{((i * 131 + 17) % 10000) - (10000 if i % 11 == 0 else 0)},payload_{i}\n" for i in range(512)]
    csv_path.write_text("".join(rows), encoding="utf-8")

    src = f"""\
from libpa.bytes import bytes_i64_at
from libpa.csv import csv_batch2_new, csv_next_batch_i64_2, csv_next_row_cols
from libpa.io import fs_mmap_ro, fs_munmap_ro
from libpa.string import parse_i64_slice
from libpa.table import (
    col_filter_count_i64,
    col_filter_sum_i64,
    col_groupby_sum_i64,
    col_sum_f64,
    col_sum_i64,
    table_read_meta,
    table_write_i64_2,
)
from libpa.vec import find_byte, sum_i64

def main() -> int:
    # 1. Write & zero-copy mmap read a 64B-aligned PaCol table (2051 rows — exercises AVX2 + scalar tail)
    n = 2051
    c0 = [0] * n
    c1 = [0] * n
    for i in range(n):
        c0[i] = (i * 7 + 3) & 7
        c1[i] = (i * 131 + 17) % 10000
    table_write_i64_2("{col_path}", c0, c1)

    buf = fs_mmap_ro("{col_path}")
    meta = table_read_meta(buf)
    print(meta.valid, meta.n_rows, meta.n_cols)
    off0 = meta.col_offs[0]
    off1 = meta.col_offs[1]
    print(bytes_i64_at(buf, off0), bytes_i64_at(buf, off1 + (n - 1) * 8))
    print(col_sum_i64(buf, off1, n))
    print(col_filter_sum_i64(buf=buf, off_a=off0, off_b=off1, eq_a=3, gt_b=5000, n=n))
    print(col_filter_count_i64(buf=buf, off_a=off0, off_b=off1, eq_a=3, gt_b=5000, n=n))

    # Parallel GroupBy + thread-safe worker allocations inside parallel(32)
    chunks = 32
    g3_s = [0] * chunks
    g3_c = [0] * chunks
    for c in parallel(chunks):
        s = (n * c) // chunks
        e = (n * (c + 1)) // chunks
        ls = [0] * 8
        lc = [0] * 8
        col_groupby_sum_i64(buf=buf, off_k=off0 + s * 8, off_v=off1 + s * 8, n=e - s, sums=mut(ls), counts=mut(lc))
        g3_s[c] = ls[3]
        g3_c[c] = lc[3]
    print(sum_i64(g3_s), sum_i64(g3_c))
    fs_munmap_ro(buf)

    # 2. Zero-copy AVX2 col_sum_f64 over binary f64 file
    fb = fs_mmap_ro("{f64_path}")
    print(int(col_sum_f64(fb, 0, 1031) * 100.0))
    fs_munmap_ro(fb)

    # 3. Streaming csv_next_row_cols & CsvBatch2 (csv_next_batch_i64_2) with negative ints + parallel(32)
    raw = fs_mmap_ro("{csv_path}")
    rn = len(raw)
    cols = [0] * 3
    le0 = csv_next_row_cols(raw, 0, rn, ord(","), mut(cols))
    print(le0, cols[0], cols[1], cols[2], parse_i64_slice(raw, cols[1] + 1, cols[2]))

    starts = [0] * chunks
    ends = [0] * chunks
    prev = 0
    for c in range(chunks):
        tgt = rn if c == chunks - 1 else (rn * (c + 1)) // chunks
        if tgt < prev:
            tgt = prev
        if tgt < rn:
            nl = find_byte(raw, ord("\\n"), tgt)
            tgt = nl + 1 if nl >= 0 else rn
        starts[c] = prev
        ends[c] = tgt
        prev = tgt
    p_rows = [0] * chunks
    p_sum = [0] * chunks
    for c in parallel(chunks):
        batch = csv_batch2_new(start=starts[c], end=ends[c], delim=ord(","), col_a=1, col_b=2, batch_size=32)
        rc = 0
        sc = 0
        while batch.pos < batch.end:
            nr = csv_next_batch_i64_2(raw, mut(batch))
            rc += nr
            oa = batch.out_a
            ob = batch.out_b
            for i in range(nr):
                if oa[i] == 3:
                    sc += ob[i]
        p_rows[c] = rc
        p_sum[c] = sc
    print(sum_i64(p_rows), sum_i64(p_sum))
    fs_munmap_ro(raw)
    return 0
"""
    _assert_dual_parity(pac_mini_env, tmp_path, "stage17_col_csv", src)

    from pa_lang.build import compile_pa

    pa_file = tmp_path / "stage17_col_csv.pa"
    py_bin = tmp_path / "bin_stage17_py"
    compile_pa(str(pa_file), out=str(py_bin), mode="prod")
    r_py = subprocess.run([str(py_bin)], capture_output=True, text=True, check=True, timeout=15)
    r_fast = subprocess.run([str(tmp_path / "bin_stage17_col_csv_fast")], capture_output=True, text=True, check=True, timeout=15)
    assert r_py.stdout == r_fast.stdout, f"Python compiler vs Fast mismatch:\\n{r_py.stdout}\\nvs\\n{r_fast.stdout}"


def _exec_a64_leaf(code_words: list[int], start_idx: int, mem: bytearray, regs: list[int]) -> int:
    """Minimal exact AArch64 + NEON leaf-kernel VM to execute real emitted ELF64 bytes in tests."""
    import struct

    M64 = 0xFFFFFFFFFFFFFFFF

    def s64(x: int) -> int:
        x &= M64
        return x - 0x10000000000000000 if x & 0x8000000000000000 else x

    def u2f64(u: int) -> float:
        return struct.unpack("<d", struct.pack("<Q", u & M64))[0]

    def f64u(x: float) -> int:
        return struct.unpack("<Q", struct.pack("<d", x))[0]

    pc = start_idx
    vregs = [[0, 0] for _ in range(32)]  # 128-bit [lo_u64, hi_u64]
    flags = (0, 0, 0, 0)  # N, Z, C, V
    for _ in range(20000):
        w = code_words[pc]
        if w == 0xD65F03C0:  # RET
            return s64(regs[0])
        if (w & 0xFC000000) == 0x14000000:  # B imm26
            imm = w & 0x3FFFFFF
            if imm & 0x2000000:
                imm -= 0x4000000
            pc += imm
            continue
        if (w & 0xFF000010) == 0x54000000:  # B.cond imm19
            imm = (w >> 5) & 0x7FFFF
            if imm & 0x40000:
                imm -= 0x80000
            cond = w & 0xF
            N, Z, C, V = flags
            take = {
                0: Z == 1, 1: Z == 0, 2: C == 1, 3: C == 0,
                8: C == 1 and Z == 0, 9: C == 0 or Z == 1,
                10: N == V, 11: N != V, 12: Z == 0 and N == V, 13: Z == 1 or N != V,
            }[cond]
            pc += imm if take else 1
            continue
        if (w & 0xFF000000) == 0xB4000000:  # CBZ
            imm = (w >> 5) & 0x7FFFF
            if imm & 0x40000:
                imm -= 0x80000
            pc += imm if (regs[w & 31] & M64) == 0 else 1
            continue
        rd, rn, rm = w & 31, (w >> 5) & 31, (w >> 16) & 31
        if (w & 0xFFC00000) == 0xF9400000:  # LDR Xt, [Xn, #uimm*8]
            regs[rd] = struct.unpack_from("<Q", mem, regs[rn] + ((w >> 10) & 0xFFF) * 8)[0]
        elif (w & 0xFFC00000) == 0xF9000000:  # STR Xt, [Xn, #uimm*8]
            struct.pack_into("<Q", mem, regs[rn] + ((w >> 10) & 0xFFF) * 8, regs[rd] & M64)
        elif (w & 0xFFE0FC00) == 0xF8607800:  # LDR Xt, [Xn, Xm, LSL #3]
            regs[rd] = struct.unpack_from("<Q", mem, regs[rn] + regs[rm] * 8)[0]
        elif (w & 0xFFE0FC00) == 0xF8207800:  # STR Xt, [Xn, Xm, LSL #3]
            struct.pack_into("<Q", mem, regs[rn] + regs[rm] * 8, regs[rd] & M64)
        elif (w & 0xFFE0FC00) == 0x78606800:  # LDRH Wt, [Xn, Xm]
            regs[rd] = struct.unpack_from("<H", mem, regs[rn] + regs[rm])[0]
        elif (w & 0xFFE0FC00) == 0xB8A06800:  # LDRSW Xt, [Xn, Xm]
            regs[rd] = struct.unpack_from("<i", mem, regs[rn] + regs[rm])[0] & M64
        elif (w & 0xFFE0FC00) == 0xF8606800:  # LDR Xt, [Xn, Xm]
            regs[rd] = struct.unpack_from("<Q", mem, regs[rn] + regs[rm])[0]
        elif (w & 0xFFE0FC00) == 0x38606800:  # LDRB Wt, [Xn, Xm]
            regs[rd] = mem[regs[rn] + regs[rm]]
        elif (w & 0xFFE0FC00) == 0xBC606800:  # LDR St, [Xn, Xm]
            vregs[rd] = [struct.unpack_from("<I", mem, regs[rn] + regs[rm])[0], 0]
        elif (w & 0xFFC00000) == 0x3DC00000:  # LDR Qt, [Xn, #uimm*16]
            lo, hi = struct.unpack_from("<QQ", mem, regs[rn] + ((w >> 10) & 0xFFF) * 16)
            vregs[rd] = [lo, hi]
        elif (w & 0xFFC00000) == 0xFD400000:  # LDR Dt, [Xn, #uimm*8]
            vregs[rd] = [struct.unpack_from("<Q", mem, regs[rn] + ((w >> 10) & 0xFFF) * 8)[0], 0]
        elif (w & 0xFFFFFC00) == 0x1E22C000:  # FCVT Dd, Sn
            f = struct.unpack("<f", struct.pack("<I", vregs[rn][0] & 0xFFFFFFFF))[0]
            vregs[rd] = [f64u(float(f)), 0]
        elif (w & 0xFFFFFC00) == 0x9E660000:  # FMOV Xd, Dn
            regs[rd] = vregs[rn][0] & M64
        elif (w & 0xFFFFFC00) == 0x9E670000:  # FMOV Dd, Xn
            vregs[rd] = [regs[rn] & M64, 0]
        elif (w & 0xFFFFFFE0) == 0x6F00E400:  # MOVI Vd.2D, #0
            vregs[rd] = [0, 0]
        elif (w & 0xFFFFFC00) == 0x4E080C00:  # DUP Vd.2D, Xn
            vregs[rd] = [regs[rn] & M64, regs[rn] & M64]
        elif (w & 0xFFE0FC00) == 0x4EE08400:  # ADD Vd.2D, Vn.2D, Vm.2D
            vregs[rd] = [(vregs[rn][0] + vregs[rm][0]) & M64, (vregs[rn][1] + vregs[rm][1]) & M64]
        elif (w & 0xFFE0FC00) == 0x6EE08400:  # SUB Vd.2D, Vn.2D, Vm.2D
            vregs[rd] = [(vregs[rn][0] - vregs[rm][0]) & M64, (vregs[rn][1] - vregs[rm][1]) & M64]
        elif (w & 0xFFE0FC00) == 0x4E60D400:  # FADD Vd.2D, Vn.2D, Vm.2D
            vregs[rd] = [f64u(u2f64(vregs[rn][0]) + u2f64(vregs[rm][0])), f64u(u2f64(vregs[rn][1]) + u2f64(vregs[rm][1]))]
        elif (w & 0xFFE0FC00) == 0x6EE08C00:  # CMEQ Vd.2D, Vn.2D, Vm.2D
            vregs[rd] = [M64 if vregs[rn][0] == vregs[rm][0] else 0, M64 if vregs[rn][1] == vregs[rm][1] else 0]
        elif (w & 0xFFE0FC00) == 0x4EE03400:  # CMGT Vd.2D, Vn.2D, Vm.2D (signed)
            vregs[rd] = [M64 if s64(vregs[rn][0]) > s64(vregs[rm][0]) else 0, M64 if s64(vregs[rn][1]) > s64(vregs[rm][1]) else 0]
        elif (w & 0xFFE0FC00) == 0x4EE03C00:  # CMGE Vd.2D, Vn.2D, Vm.2D (signed)
            vregs[rd] = [M64 if s64(vregs[rn][0]) >= s64(vregs[rm][0]) else 0, M64 if s64(vregs[rn][1]) >= s64(vregs[rm][1]) else 0]
        elif (w & 0xFFE0FC00) == 0x6EE0E400:  # FCMGT Vd.2D, Vn.2D, Vm.2D
            vregs[rd] = [M64 if u2f64(vregs[rn][0]) > u2f64(vregs[rm][0]) else 0, M64 if u2f64(vregs[rn][1]) > u2f64(vregs[rm][1]) else 0]
        elif (w & 0xFFE0FC00) == 0x4E201C00:  # AND Vd.16B, Vn.16B, Vm.16B
            vregs[rd] = [vregs[rn][0] & vregs[rm][0], vregs[rn][1] & vregs[rm][1]]
        elif (w & 0xFFE0FC00) == 0x6EA01C00:  # BIT Vd.16B, Vn.16B, Vm.16B
            vregs[rd] = [
                (vregs[rn][0] & vregs[rm][0]) | (vregs[rd][0] & (~vregs[rm][0] & M64)),
                (vregs[rn][1] & vregs[rm][1]) | (vregs[rd][1] & (~vregs[rm][1] & M64)),
            ]
        elif (w & 0xFFFFFC00) == 0x4E183C00:  # UMOV Xd, Vn.D[1]
            regs[rd] = vregs[rn][1] & M64
        elif (w & 0xFFFFFC00) == 0x0F20A400:  # SSHLL Vd.2D, Vn.2S, #0 (sxtl)
            a, b = struct.unpack("<ii", struct.pack("<Q", vregs[rn][0] & M64))
            vregs[rd] = [a & M64, b & M64]
        elif (w & 0xFFFFFC00) == 0x0E617800:  # FCVTL Vd.2D, Vn.2S
            a, b = struct.unpack("<ff", struct.pack("<Q", vregs[rn][0] & M64))
            vregs[rd] = [f64u(float(a)), f64u(float(b))]
        elif (w & 0xFFFFFC00) == 0x5EF1B800:  # ADDP Dd, Vn.2D
            vregs[rd] = [(vregs[rn][0] + vregs[rn][1]) & M64, 0]
        elif (w & 0xFFFFFC00) == 0x7E70D800:  # FADDP Dd, Vn.2D
            vregs[rd] = [f64u(u2f64(vregs[rn][0]) + u2f64(vregs[rn][1])), 0]
        elif (w & 0xFFE0FC00) == 0x1E602800:  # FADD Dd, Dn, Dm
            vregs[rd] = [f64u(u2f64(vregs[rn][0]) + u2f64(vregs[rm][0])), 0]
        elif (w & 0xFFE0FC1F) == 0x1E602000:  # FCMP Dn, Dm
            a, b = u2f64(vregs[rn][0]), u2f64(vregs[rm][0])
            if a == b:
                flags = (0, 1, 1, 0)
            elif a < b:
                flags = (1, 0, 0, 0)
            elif a > b:
                flags = (0, 0, 1, 0)
            else:
                flags = (0, 0, 1, 1)  # NaN
        elif (w & 0xFFC00000) == 0xD3400000:  # LSL Xd, Xn, #sh (UBFM)
            sh = (64 - ((w >> 16) & 63)) & 63
            regs[rd] = (regs[rn] << sh) & M64
        elif (w & 0xFFE0FC00) == 0x8A000000:  # AND Xd, Xn, Xm
            regs[rd] = (regs[rn] & regs[rm]) & M64
        elif (w & 0xFF800000) == 0xD2800000:  # MOVZ Xd, #imm16, lsl hw*16
            hw = (w >> 21) & 3
            regs[rd] = ((w >> 5) & 0xFFFF) << (hw * 16)
        elif (w & 0xFFE0FFE0) == 0xAA0003E0:  # MOV Xd, Xm (ORR Xd, XZR, Xm)
            regs[rd] = regs[rm]
        elif (w & 0xFF800000) == 0x91000000:  # ADD Xd, Xn, #imm12
            regs[rd] = (regs[rn] + ((w >> 10) & 0xFFF)) & M64
        elif (w & 0xFF800000) == 0xD1000000:  # SUB Xd, Xn, #imm12
            regs[rd] = (regs[rn] - ((w >> 10) & 0xFFF)) & M64
        elif (w & 0xFFE0FC00) == 0x8B000000:  # ADD Xd, Xn, Xm
            regs[rd] = (regs[rn] + regs[rm]) & M64
        elif (w & 0xFFE0FFE0) == 0xCB0003E0:  # NEG Xd, Xm (SUB Xd, XZR, Xm)
            regs[rd] = (-regs[rm]) & M64
        elif (w & 0xFFE0FC00) == 0x9B007C00:  # MUL Xd, Xn, Xm
            regs[rd] = (regs[rn] * regs[rm]) & M64
        elif (w & 0xFF80001F) == 0xF100001F or (w & 0xFFE0FC1F) == 0xEB00001F:  # CMP imm/reg
            a = regs[rn] & M64
            b = ((w >> 10) & 0xFFF) if (w & 0xFF80001F) == 0xF100001F else (regs[rm] & M64)
            r = (a - b) & M64
            N = 1 if (r >> 63) else 0
            Z = 1 if r == 0 else 0
            C = 1 if a >= b else 0
            V = 1 if (((a ^ b) & (a ^ r)) >> 63) else 0
            flags = (N, Z, C, V)
        else:
            raise AssertionError(f"Unexpected AArch64 opcode at idx {pc}: {hex(w)}")
        pc += 1
    raise AssertionError("AArch64 VM step limit exceeded")


def test_stage17_arm64_bytes_at_parse_i64_and_instruction_vm(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Verify Stage 17 ARM64 bytes_*_at & parse_i64_slice in Linux ELF64 & macOS Mach-O64,
    plus real instruction-level execution of emitted AArch64 bytes (and qemu-aarch64 if available)."""
    import shutil
    import struct

    pac_mini_bin, ir2obj = pac_mini_env
    src_path = tmp_path / "arm64_stage17.pa"
    src_path.write_text(
        "from libpa.bytes import bytes_f32_at, bytes_f64_at, bytes_i32_at, bytes_i64_at, bytes_u16_at\n"
        "from libpa.io import fs_mmap_ro, fs_munmap_ro\n"
        "from libpa.string import parse_i64_slice\n"
        "\n"
        "def main() -> int:\n"
        "    v = fs_mmap_ro(\"/tmp/nonexistent_s17.bin\")\n"
        "    if len(v) >= 24:\n"
        "        a = bytes_u16_at(v, 0) + bytes_i32_at(v, 2) + bytes_i64_at(v, 16)\n"
        "        b = int(bytes_f32_at(v, 6) * 100.0) + int(bytes_f64_at(v, 10) * 100.0)\n"
        "        print(a + b)\n"
        "    fs_munmap_ro(v)\n"
        "    s = \"  42,-9876543210,+123\"\n"
        "    print(parse_i64_slice(s, 0, 4), parse_i64_slice(s, 5, 16), parse_i64_slice(s, 17, 21))\n"
        "    return 0\n",
        encoding="utf-8",
    )

    elf_out = tmp_path / "arm64_stage17_linux"
    r_lin = subprocess.run(
        [
            str(pac_mini_bin), "build", "--backend", "fast", "--target", "aarch64-linux",
            "--stdlib", str(STDLIB_DIR), "--ir2obj", str(ir2obj),
            "-o", str(elf_out), str(src_path),
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert r_lin.returncode == 0, f"aarch64-linux build failed: {r_lin.stderr}"
    elf_bytes = elf_out.read_bytes()
    assert elf_bytes[:4] == b"\x7fELF" and struct.unpack_from("<H", elf_bytes, 18)[0] == 183
    words_lin = list(struct.unpack_from(f"<{(len(elf_bytes) - 0x100) // 4}I", elf_bytes, 0x100))
    wset = set(words_lin)
    # Verify exact LLVM-22-confirmed ARM64 encodings for all 5 zero-copy readers
    assert 0x78616920 in wset, "Missing `ldrh w0, [x9, x1]`"
    assert 0xB8A16920 in wset, "Missing `ldrsw x0, [x9, x1]`"
    assert 0xBC616920 in wset, "Missing `ldr s0, [x9, x1]`"
    assert 0x1E22C000 in wset, "Missing `fcvt d0, s0`"
    assert 0xF8616920 in wset, "Missing `ldr x0, [x9, x1]`"

    # Execute the REAL emitted AArch64 leaf kernels directly from the ELF64 binary!
    def find_fn_start(sig_word: int, back: int) -> int:
        idx = words_lin.index(sig_word)
        return idx - back

    mem = bytearray(512)
    payload = struct.pack("<Hifq", 0x1234, -123456, -3.25, -9876543210987)
    mem[64 : 64 + len(payload)] = payload
    struct.pack_into("<QQQ", mem, 0, 64, len(payload), 0)  # bytes_view header @ 0

    u16_idx = find_fn_start(0x78616920, 7)
    i32_idx = find_fn_start(0xB8A16920, 7)
    f32_idx = find_fn_start(0xBC616920, 7)
    f64_idx = find_fn_start(0xF8616920, 7)
    assert _exec_a64_leaf(words_lin, u16_idx, mem, [0, 0] + [0] * 30) == 0x1234
    assert _exec_a64_leaf(words_lin, i32_idx, mem, [0, 2] + [0] * 30) == -123456
    f32_bits = _exec_a64_leaf(words_lin, f32_idx, mem, [0, 6] + [0] * 30) & 0xFFFFFFFFFFFFFFFF
    assert struct.unpack("<d", struct.pack("<Q", f32_bits))[0] == -3.25
    assert _exec_a64_leaf(words_lin, f64_idx, mem, [0, 10] + [0] * 30) == -9876543210987

    # Also execute REAL emitted __rt_parse_i64_slice (signature: `mul x0, x0, x13` = 0x9B0D7C00)
    mul_idx = words_lin.index(0x9B0D7C00)
    # Locate function start (first `ldr x9, [x0, #0]` = 0xF9400009 before mul_idx)
    p_start = mul_idx
    while p_start > 0 and words_lin[p_start] != 0xF9400009:
        p_start -= 1
    csv_b = b"  42,-9876543210,+123"
    mem[256 : 256 + len(csv_b)] = csv_b
    struct.pack_into("<QQQ", mem, 128, 256, len(csv_b), 0)  # str_view header @ 128
    assert _exec_a64_leaf(words_lin, p_start, mem, [128, 0, 4] + [0] * 29) == 42
    assert _exec_a64_leaf(words_lin, p_start, mem, [128, 5, 16] + [0] * 29) == -9876543210
    assert _exec_a64_leaf(words_lin, p_start, mem, [128, 17, 21] + [0] * 29) == 123

    # Optional real qemu-aarch64 full-binary parity check when installed on host/CI
    qemu = shutil.which("qemu-aarch64") or shutil.which("qemu-aarch64-static")
    if qemu:
        rq = subprocess.run([qemu, str(elf_out)], capture_output=True, text=True, check=True, timeout=15)
        assert rq.stdout.strip() == "42 -9876543210 123"

    # macOS Apple Silicon Mach-O64
    macho_out = tmp_path / "arm64_stage17_macos"
    r_mac = subprocess.run(
        [
            str(pac_mini_bin), "build", "--backend", "fast", "--target", "aarch64-macos",
            "--stdlib", str(STDLIB_DIR), "--ir2obj", str(ir2obj),
            "-o", str(macho_out), str(src_path),
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert r_mac.returncode == 0, f"aarch64-macos build failed: {r_mac.stderr}"
    mac_bytes = macho_out.read_bytes()
    magic, cputype = struct.unpack_from("<II", mac_bytes, 0)
    assert magic == 0xFEEDFACF and cputype == 0x0100000C
    words_mac = set(struct.unpack_from(f"<{(len(mac_bytes) - 0x1000) // 4}I", mac_bytes, 0x1000))
    assert 0x78616920 in words_mac and 0xBC616920 in words_mac and 0x1E22C000 in words_mac


def test_stage18_table_multitype_sql_pipeline_and_csv_to_pacol_parity(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Verify Stage 18 multi-type libpa.table (i32/f32/f64), SQL-style parallel query
    pipelines, and zero-copy table_from_csv_i64_2 across Fast, LLVM, and Python compilers."""
    import struct
    from pa_lang.build import compile_pa

    pac_mini_bin, ir2obj = pac_mini_env

    # 1. Build a multi-type PaCol v1 ("PACOL001") file (i64, f64, i32, f32) with 13 rows
    n = 13
    c0_i64 = [i % 3 for i in range(n)]
    c1_f64 = [float(i * 10 - 35) + 0.5 for i in range(n)]
    c2_i32 = [-(i * 100000) + 333333 for i in range(n)]
    c3_f32 = [float(i - 5) * 0.25 for i in range(n)]
    b0 = struct.pack(f"<{n}q", *c0_i64)
    b1 = struct.pack(f"<{n}d", *c1_f64)
    b2 = struct.pack(f"<{n}i", *c2_i32)
    b3 = struct.pack(f"<{n}f", *c3_f32)
    def align64(x: int) -> int:
        return ((x + 63) // 64) * 64
    off_i64 = align64(32 + 4 * 32)
    off_f64 = align64(off_i64 + len(b0))
    off_i32 = align64(off_f64 + len(b1))
    off_f32 = align64(off_i32 + len(b2))
    buf_mt = bytearray(off_f32 + len(b3))
    buf_mt[0:8] = b"PACOL001"
    struct.pack_into("<QQQ", buf_mt, 8, n, 4, 0)
    for ci, (dt, off, blen) in enumerate([(1, off_i64, len(b0)), (2, off_f64, len(b1)), (3, off_i32, len(b2)), (4, off_f32, len(b3))]):
        struct.pack_into("<IIQQQ", buf_mt, 32 + ci * 32, dt, ci, off, blen, 0)
    buf_mt[off_i64 : off_i64 + len(b0)] = b0
    buf_mt[off_f64 : off_f64 + len(b1)] = b1
    buf_mt[off_i32 : off_i32 + len(b2)] = b2
    buf_mt[off_f32 : off_f32 + len(b3)] = b3
    mt_path = tmp_path / "multi_s18.pacol"
    mt_path.write_bytes(bytes(buf_mt))

    # 2. Build a real multi-column CSV to test table_from_csv_i64_2 + zero-copy __rt_col_write_i64_2
    csv_lines: list[str] = []
    exp_sum_a = 0
    exp_sum_b = 0
    exp_flt_sum = 0
    exp_flt_cnt = 0
    for i in range(25):
        cat = i % 4
        val = (i * 17) - 100
        csv_lines.append(f"{i},{cat},k{i},{val}\n")
        exp_sum_a += cat
        exp_sum_b += val
        if cat == 2 and val > 50:
            exp_flt_sum += val
            exp_flt_cnt += 1
    csv_path = tmp_path / "in_s18.csv"
    csv_path.write_text("".join(csv_lines), encoding="utf-8")
    out_col = tmp_path / "conv_s18.pacol"

    exp_i32 = sum(c2_i32)
    exp_f32_100 = int(sum(c3_f32) * 100.0)
    exp_flt_f64_10 = int(sum(v for k, v in zip(c0_i64, c1_f64) if k == 1 and v > 0.0) * 10.0)
    exp_grp_f64 = [0.0, 0.0, 0.0]
    exp_grp_cnt = [0, 0, 0]
    for k, v in zip(c0_i64, c1_f64):
        exp_grp_f64[k] += v
        exp_grp_cnt[k] += 1

    src = (
        "from libpa.io import fs_mmap_ro, fs_munmap_ro\n"
        "from libpa.table import (\n"
        "    col_filter_sum_f64, col_groupby_sum_f64, col_sum_f32, col_sum_i32,\n"
        "    col_sum_i64, query_filter_agg_i64, query_filter_sum_f64, query_groupby_i64,\n"
        "    table_from_csv_i64_2, table_read_meta,\n"
        ")\n"
        "\n"
        "def main() -> int:\n"
        f"    v = fs_mmap_ro(\"{mt_path}\")\n"
        "    mm = table_read_meta(v)\n"
        f"    si32 = col_sum_i32(v, mm.col_offs[2], mm.n_rows)\n"
        f"    sf32 = col_sum_f32(v, mm.col_offs[3], mm.n_rows)\n"
        f"    ff64 = col_filter_sum_f64(buf=v, off_k=mm.col_offs[0], off_v=mm.col_offs[1], eq_k=1, gt_v=0.0, n=mm.n_rows)\n"
        f"    pf64 = query_filter_sum_f64(buf=v, meta=mm, col_k=0, eq_k=1, col_v=1, gt_v=0.0)\n"
        "    gs = [0.0] * 3\n"
        "    gc = [0] * 3\n"
        "    col_groupby_sum_f64(buf=v, off_k=mm.col_offs[0], off_v=mm.col_offs[1], n=mm.n_rows, sums=mut(gs), counts=mut(gc))\n"
        "    fs_munmap_ro(v)\n"
        "    print(si32, int(sf32 * 100.0), int(ff64 * 10.0), int(pf64 * 10.0))\n"
        "    print(int(gs[0] * 10.0), gc[0], int(gs[1] * 10.0), gc[1], int(gs[2] * 10.0), gc[2])\n"
        f"    nr = table_from_csv_i64_2(csv_path=\"{csv_path}\", out_path=\"{out_col}\", delim=44, col_a=1, col_b=3)\n"
        f"    vc = fs_mmap_ro(\"{out_col}\")\n"
        "    meta = table_read_meta(vc)\n"
        "    sa = col_sum_i64(vc, meta.col_offs[0], meta.n_rows)\n"
        "    sb = col_sum_i64(vc, meta.col_offs[1], meta.n_rows)\n"
        "    qa = query_filter_agg_i64(buf=vc, meta=meta, col_k=0, eq_k=2, col_v=1, gt_v=50)\n"
        "    qg = query_groupby_i64(buf=vc, meta=meta, col_k=0, col_v=1, n_groups=4)\n"
        "    fs_munmap_ro(vc)\n"
        "    print(nr, meta.n_rows, meta.n_cols, sa, sb, qa.total, qa.count)\n"
        "    print(qg.sums[0], qg.counts[0], qg.sums[2], qg.counts[2])\n"
        "    return 0\n"
    )
    expected = (
        f"{exp_i32} {exp_f32_100} {exp_flt_f64_10} {exp_flt_f64_10}\n"
        f"{int(exp_grp_f64[0] * 10.0)} {exp_grp_cnt[0]} {int(exp_grp_f64[1] * 10.0)} {exp_grp_cnt[1]} {int(exp_grp_f64[2] * 10.0)} {exp_grp_cnt[2]}\n"
        f"25 25 2 {exp_sum_a} {exp_sum_b} {exp_flt_sum} {exp_flt_cnt}\n"
        f"{sum((i * 17) - 100 for i in range(25) if i % 4 == 0)} {sum(1 for i in range(25) if i % 4 == 0)} "
        f"{sum((i * 17) - 100 for i in range(25) if i % 4 == 2)} {sum(1 for i in range(25) if i % 4 == 2)}\n"
    )
    _assert_dual_parity(pac_mini_env, tmp_path, "stage18_table_sql", src)
    r_fast = subprocess.run(
        [str(tmp_path / "bin_stage18_table_sql_fast")], capture_output=True, text=True, check=True, timeout=15
    )
    assert r_fast.stdout == expected, f"Fast output mismatch:\n{r_fast.stdout}\nvs\n{expected}"

    py_bin = tmp_path / "bin_stage18_py"
    compile_pa(str(tmp_path / "stage18_table_sql.pa"), out=str(py_bin), mode="prod")
    r_py = subprocess.run([str(py_bin)], capture_output=True, text=True, check=True, timeout=15)
    assert r_py.stdout == expected, f"Python compiler mismatch:\n{r_py.stdout}\nvs\n{expected}"


def test_stage18_arm64_neon_columnar_and_csv_batch_vm(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Verify Stage 18 ARM64 NEON 128-bit columnar kernels & csv_next_batch_i64_2 in both
    Linux ELF64 & macOS Mach-O64, executing ALL 9 real emitted AArch64 machine-code kernels."""
    import struct

    pac_mini_bin, ir2obj = pac_mini_env
    src_path = tmp_path / "arm64_stage18.pa"
    src_path.write_text(
        "from libpa.csv import csv_batch2_new, csv_next_batch_i64_2\n"
        "from libpa.io import fs_mmap_ro, fs_munmap_ro\n"
        "from libpa.table import (\n"
        "    col_filter_count_i64, col_filter_sum_f64, col_filter_sum_i64,\n"
        "    col_groupby_sum_i64, col_sum_f32, col_sum_f64, col_sum_i32, col_sum_i64,\n"
        ")\n"
        "\n"
        "def main() -> int:\n"
        "    v = fs_mmap_ro(\"/tmp/nonexistent_s18.pacol\")\n"
        "    if len(v) >= 64:\n"
        "        a = col_sum_i64(v, 0, 2) + col_sum_i32(v, 0, 2)\n"
        "        b = col_sum_f64(v, 0, 2) + col_sum_f32(v, 0, 2)\n"
        "        c = col_filter_sum_i64(buf=v, off_a=0, off_b=0, eq_a=1, gt_b=0, n=2) + col_filter_count_i64(buf=v, off_a=0, off_b=0, eq_a=1, gt_b=0, n=2)\n"
        "        d = col_filter_sum_f64(buf=v, off_k=0, off_v=0, eq_k=1, gt_v=0.0, n=2)\n"
        "        gs = [0] * 4\n"
        "        gc = [0] * 4\n"
        "        col_groupby_sum_i64(buf=v, off_k=0, off_v=0, n=2, sums=mut(gs), counts=mut(gc))\n"
        "        bt = csv_batch2_new(start=0, end=len(v), delim=44, col_a=0, col_b=1, batch_size=8)\n"
        "        nr = csv_next_batch_i64_2(v, mut(bt))\n"
        "        print(a + c + nr + int(b + d))\n"
        "    fs_munmap_ro(v)\n"
        "    return 0\n",
        encoding="utf-8",
    )

    elf_out = tmp_path / "arm64_stage18_linux"
    r_lin = subprocess.run(
        [
            str(pac_mini_bin), "build", "--backend", "fast", "--target", "aarch64-linux",
            "--stdlib", str(STDLIB_DIR), "--ir2obj", str(ir2obj),
            "-o", str(elf_out), str(src_path),
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert r_lin.returncode == 0, f"aarch64-linux build failed: {r_lin.stderr}"
    elf_bytes = elf_out.read_bytes()
    assert elf_bytes[:4] == b"\x7fELF" and struct.unpack_from("<H", elf_bytes, 18)[0] == 183
    words = list(struct.unpack_from(f"<{(len(elf_bytes) - 0x100) // 4}I", elf_bytes, 0x100))
    wset = set(words)
    # Verify LLVM-22-confirmed NEON 128-bit opcodes in emitted Linux ELF64
    assert 0x0F20A442 in wset, "Missing `sshll v2.2d, v2.2s, #0` (col_sum_i32)"
    assert 0x0E617842 in wset, "Missing `fcvtl v2.2d, v2.2s` (col_sum_f32)"
    assert 0x6EE48C42 in wset, "Missing `cmeq v2.2d, v2.2d, v4.2d` (col_filter_*)"
    assert 0x4E211C42 in wset, "Missing `and v2.16b, v2.16b, v1.16b` (col_filter_*)"
    assert 0x6EE5E461 in wset, "Missing `fcmgt v1.2d, v3.2d, v5.2d` (col_filter_sum_f64)"

    def prev_entry(idx: int, cmp_w: int) -> int:
        i = idx
        while i >= 0:
            if words[i] == cmp_w and i + 2 < len(words) and words[i + 2] == 0xF9400009:
                return i
            i -= 1
        raise AssertionError(f"entry for {hex(cmp_w)} not found before {idx}")

    # Locate all 9 emitted kernels directly inside the real ELF64 code stream
    i32_start = prev_entry(words.index(0x0F20A442), 0xF100005F)
    f32_start = prev_entry(words.index(0x0E617842), 0xF100005F)
    f64_start = prev_entry(i32_start - 1, 0xF100005F)
    i64_start = prev_entry(f64_start - 1, 0xF100005F)
    cmeq_idxs = [i for i, w in enumerate(words) if w == 0x6EE48C42]
    assert len(cmeq_idxs) == 5
    fsum_i64_start = prev_entry(cmeq_idxs[0], 0xF10000BF)
    fcnt_i64_start = prev_entry(cmeq_idxs[1], 0xF10000BF)
    fsum_f64_start = prev_entry(cmeq_idxs[2], 0xF10000BF)
    grp_start = prev_entry(words.index(0xF82C792E), 0xF100007F)
    csv_start = words.index(0x9B0E7C00)
    while csv_start > 0 and words[csv_start] != 0xF9400002:
        csv_start -= 1
    assert words[csv_start] == 0xF9400002

    # Build real test memory layout for VM execution (7 rows -> exercises NEON 4x/2x + scalar tails)
    mem = bytearray(4096)
    n = 7
    keys = [1, 2, 1, 0, 1, 2, 1]
    vals_i64 = [50, 200, 120, 300, -10, 400, 80]
    vals_f64 = [1.5, 20.0, 12.25, 30.0, -5.0, 40.0, 8.75]
    vals_i32 = [100, -50, 200, -25, 300, -10, 7]
    vals_f32 = [1.5, -0.5, 2.25, 0.75, -3.0, 4.5, 0.25]
    raw = (
        struct.pack(f"<{n}q", *keys)
        + struct.pack(f"<{n}q", *vals_i64)
        + struct.pack(f"<{n}d", *vals_f64)
        + struct.pack(f"<{n}i", *vals_i32)
        + struct.pack(f"<{n}f", *vals_f32)
    )
    buf_data = 256
    mem[buf_data : buf_data + len(raw)] = raw
    struct.pack_into("<QQQ", mem, 0, buf_data, len(raw), 0)  # bytes_view @ 0
    off_k = 0
    off_vi = n * 8
    off_vf = off_vi + n * 8
    off_i32 = off_vf + n * 8
    off_f32 = off_i32 + n * 4

    assert _exec_a64_leaf(words, i64_start, mem, [0, off_vi, n] + [0] * 29) == sum(vals_i64)
    f64_bits = _exec_a64_leaf(words, f64_start, mem, [0, off_vf, n] + [0] * 29) & 0xFFFFFFFFFFFFFFFF
    assert struct.unpack("<d", struct.pack("<Q", f64_bits))[0] == sum(vals_f64)
    assert _exec_a64_leaf(words, i32_start, mem, [0, off_i32, n] + [0] * 29) == sum(vals_i32)
    f32_bits = _exec_a64_leaf(words, f32_start, mem, [0, off_f32, n] + [0] * 29) & 0xFFFFFFFFFFFFFFFF
    assert struct.unpack("<d", struct.pack("<Q", f32_bits))[0] == sum(vals_f32)

    assert _exec_a64_leaf(words, fsum_i64_start, mem, [0, off_k, off_vi, 1, 60, n] + [0] * 26) == 200
    assert _exec_a64_leaf(words, fcnt_i64_start, mem, [0, off_k, off_vi, 1, 60, n] + [0] * 26) == 2
    gt_bits = struct.unpack("<Q", struct.pack("<d", 5.0))[0]
    ff_bits = _exec_a64_leaf(words, fsum_f64_start, mem, [0, off_k, off_vf, 1, gt_bits, n] + [0] * 26) & 0xFFFFFFFFFFFFFFFF
    assert struct.unpack("<d", struct.pack("<Q", ff_bits))[0] == 21.0

    # Execute __rt_col_groupby_sum_i64 (sums Vec @ 64, counts Vec @ 96)
    struct.pack_into("<QQQ", mem, 64, 1024, 3, 3)
    struct.pack_into("<QQQ", mem, 96, 1088, 3, 3)
    _exec_a64_leaf(words, grp_start, mem, [0, off_k, off_vi, n, 64, 96] + [0] * 26)
    assert list(struct.unpack_from("<3q", mem, 1024)) == [300, 240, 600]
    assert list(struct.unpack_from("<3q", mem, 1088)) == [1, 4, 2]

    # Execute __rt_simd_csv_batch2 (CSV text @ 2048, CsvBatch2 @ 1536, out_a/out_b @ 1600/1632)
    csv_raw = b"10,2,alpha,-55\n11,0,beta,1234\n12,1,gamma,+99\n"
    mem[2048 : 2048 + len(csv_raw)] = csv_raw
    struct.pack_into("<QQQ", mem, 1500, 2048, len(csv_raw), 0)  # buf bytes_view @ 1500
    struct.pack_into("<QQQ", mem, 1600, 1700, 8, 8)  # out_a Vec @ 1600 -> data @ 1700
    struct.pack_into("<QQQ", mem, 1632, 1800, 8, 8)  # out_b Vec @ 1632 -> data @ 1800
    # CsvBatch2 fields: pos=0, end=len, delim=44, col_a=1, col_b=3, out_a=1600, out_b=1632
    struct.pack_into("<QQQQQQQ", mem, 1536, 0, len(csv_raw), 44, 1, 3, 1600, 1632)
    got_rows = _exec_a64_leaf(words, csv_start, mem, [1500, 1536] + [0] * 30)
    assert got_rows == 3
    assert struct.unpack_from("<Q", mem, 1536)[0] == len(csv_raw)
    assert list(struct.unpack_from("<3q", mem, 1700)) == [2, 0, 1]
    assert list(struct.unpack_from("<3q", mem, 1800)) == [-55, 1234, 99]

    # macOS Apple Silicon Mach-O64
    macho_out = tmp_path / "arm64_stage18_macos"
    r_mac = subprocess.run(
        [
            str(pac_mini_bin), "build", "--backend", "fast", "--target", "aarch64-macos",
            "--stdlib", str(STDLIB_DIR), "--ir2obj", str(ir2obj),
            "-o", str(macho_out), str(src_path),
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert r_mac.returncode == 0, f"aarch64-macos build failed: {r_mac.stderr}"
    mac_bytes = macho_out.read_bytes()
    magic, cputype = struct.unpack_from("<II", mac_bytes, 0)
    assert magic == 0xFEEDFACF and cputype == 0x0100000C
    wmac = set(struct.unpack_from(f"<{(len(mac_bytes) - 0x1000) // 4}I", mac_bytes, 0x1000))
    assert 0x0F20A442 in wmac and 0x0E617842 in wmac and 0x6EE48C42 in wmac and 0x6EE5E461 in wmac


def test_stage19_columnar_v2_range_typed_dict_and_parallel_csv_parity(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Verify Stage 19 across all 3 compilers (Fast x86-64 AVX2, LLVM -O2, Python compile_pa):
    - col_filter_sum_i32 / col_filter_sum_f32 / query_filter_sum_i32 / query_filter_sum_f32
    - col_range_sum_i64 / col_range_count_i64 / query_range_agg_i64 (incl. INT64_MIN/MAX edge cases)
    - table_write_i64_cols / table_write_i32_cols multi-column writers
    - DictCol string dictionary encoding (col_dict_encode / col_dict_lookup_code / col_dict_count_eq)
    - 4-core parallel Pass 2 table_from_csv_i64_2 + zero-copy table_write_i64_chunks_2
    - Fast backend JSON buffer recycler stress loop (500x json_parse with local reassignment)."""
    import struct
    from pa_lang.build import compile_pa

    # 1. Mixed-type PaCol v1 ("PACOL001") (13 rows -> exercises AVX2 4x/8x + scalar tail + INT64 edge values)
    n = 13
    keys = [i % 3 for i in range(n)]
    i32_vals = [-50, 10, 200, -100, 350, 5, 420, 75, -1, 600, 15, 90, 500]
    f32_vals = [-2.5, 1.0, 12.5, 0.5, 30.25, -4.0, 8.75, 22.5, 3.0, 40.0, 1.5, 15.5, 11.25]
    # Edge i64 column: includes INT64_MIN and INT64_MAX to verify overflow-free range check!
    i64_min = -(1 << 63)
    i64_max = (1 << 63) - 1
    rng_vals = [i64_min, -100, 0, 50, 100, 150, 200, 250, 300, i64_max, 75, 125, -1]

    b0 = struct.pack(f"<{n}q", *keys)
    b1 = struct.pack(f"<{n}i", *i32_vals)
    b2 = struct.pack(f"<{n}f", *f32_vals)
    b3 = struct.pack(f"<{n}q", *rng_vals)
    def align64(x: int) -> int:
        return ((x + 63) // 64) * 64
    off0 = align64(32 + 4 * 32)
    off1 = align64(off0 + len(b0))
    off2 = align64(off1 + len(b1))
    off3 = align64(off2 + len(b2))
    buf_m = bytearray(off3 + len(b3))
    buf_m[0:8] = b"PACOL001"
    struct.pack_into("<QQQ", buf_m, 8, n, 4, 0)
    for ci, (dt, off, blen) in enumerate([(1, off0, len(b0)), (3, off1, len(b1)), (4, off2, len(b2)), (1, off3, len(b3))]):
        struct.pack_into("<IIQQQ", buf_m, 32 + ci * 32, dt, ci, off, blen, 0)
    buf_m[off0 : off0 + len(b0)] = b0
    buf_m[off1 : off1 + len(b1)] = b1
    buf_m[off2 : off2 + len(b2)] = b2
    buf_m[off3 : off3 + len(b3)] = b3
    pacol_mix = tmp_path / "mix19.pacol"
    pacol_mix.write_bytes(bytes(buf_m))

    # 2. CSV file with 200 rows -> tests multi-threaded Pass 2 chunks + zero-copy chunk writer
    csv_path = tmp_path / "par19.csv"
    csv_rows = []
    for i in range(200):
        csv_rows.append(f"r{i},{i % 5},tag{i % 7},{(i * 19) - 400}")
    csv_path.write_text("\n".join(csv_rows) + "\n", encoding="utf-8")
    pacol_csv = tmp_path / "par19.pacol"
    pacol_mc64 = tmp_path / "mc64.pacol"
    pacol_mc32 = tmp_path / "mc32.pacol"

    exp_fi32 = sum(v for k, v in zip(keys, i32_vals) if k == 0 and v > 50)
    exp_ff32_100 = int(round(sum(v for k, v in zip(keys, f32_vals) if k == 0 and v > 10.0) * 100.0))
    exp_rng_sum = sum(v for v in rng_vals if 50 <= v <= 200)
    exp_rng_cnt = sum(1 for v in rng_vals if 50 <= v <= 200)
    exp_edge_cnt = sum(1 for v in rng_vals if i64_min <= v <= -1)
    exp_csv_a = sum(i % 5 for i in range(200))
    exp_csv_b = sum((i * 19) - 400 for i in range(200))

    src = (
        "from libpa.io import fs_mmap_ro, fs_munmap_ro\n"
        "from libpa.json import json_get, json_i64, json_parse, json_root\n"
        "from libpa.table import (\n"
        "    col_dict_count_eq, col_dict_encode, col_dict_lookup_code,\n"
        "    col_filter_sum_f32, col_filter_sum_i32,\n"
        "    col_range_count_i64, col_range_sum_i64,\n"
        "    col_sum_i32, col_sum_i64,\n"
        "    query_filter_sum_f32, query_filter_sum_i32, query_range_agg_i64,\n"
        "    table_from_csv_i64_2, table_read_meta, table_write_i32_cols, table_write_i64_cols,\n"
        ")\n"
        "\n"
        "def main() -> int:\n"
        f"    v = fs_mmap_ro(\"{pacol_mix}\")\n"
        "    m = table_read_meta(v)\n"
        "    fi32 = col_filter_sum_i32(buf=v, off_k=m.col_offs[0], off_v=m.col_offs[1], eq_k=0, gt_v=50, n=m.n_rows)\n"
        "    qfi32 = query_filter_sum_i32(buf=v, meta=m, col_k=0, eq_k=0, col_v=1, gt_v=50)\n"
        "    ff32 = col_filter_sum_f32(buf=v, off_k=m.col_offs[0], off_v=m.col_offs[2], eq_k=0, gt_v=10.0, n=m.n_rows)\n"
        "    qff32 = query_filter_sum_f32(buf=v, meta=m, col_k=0, eq_k=0, col_v=2, gt_v=10.0)\n"
        "    rs = col_range_sum_i64(buf=v, off_v=m.col_offs[3], lo=50, hi=200, n=m.n_rows)\n"
        "    rc = col_range_count_i64(buf=v, off_v=m.col_offs[3], lo=50, hi=200, n=m.n_rows)\n"
        "    qr = query_range_agg_i64(buf=v, meta=m, col_v=3, lo=50, hi=200)\n"
        "    imin = (-9223372036854775807) - 1\n"
        "    ec = col_range_count_i64(buf=v, off_v=m.col_offs[3], lo=imin, hi=-1, n=m.n_rows)\n"
        "    fs_munmap_ro(v)\n"
        "\n"
        f"    nr = table_from_csv_i64_2(csv_path=\"{csv_path}\", out_path=\"{pacol_csv}\", col_a=1, col_b=3, delim=44)\n"
        f"    vc = fs_mmap_ro(\"{pacol_csv}\")\n"
        "    mc = table_read_meta(vc)\n"
        "    sa = col_sum_i64(vc, mc.col_offs[0], mc.n_rows)\n"
        "    sb = col_sum_i64(vc, mc.col_offs[1], mc.n_rows)\n"
        "    fs_munmap_ro(vc)\n"
        "\n"
        "    c64 = [10, 20, 30, 40, -5, 15, -25, 35, 1, 2, 3, 4]\n"
        f"    ok64 = table_write_i64_cols(path=\"{pacol_mc64}\", flat_cols=c64, n_rows=4, n_cols=3)\n"
        f"    v64 = fs_mmap_ro(\"{pacol_mc64}\")\n"
        "    m64 = table_read_meta(v64)\n"
        "    s64 = col_sum_i64(v64, m64.col_offs[0], m64.n_rows) + col_sum_i64(v64, m64.col_offs[1], m64.n_rows) + col_sum_i64(v64, m64.col_offs[2], m64.n_rows)\n"
        "    fs_munmap_ro(v64)\n"
        "\n"
        "    c32 = [100, -20, 50, 7, 8, 9]\n"
        f"    ok32 = table_write_i32_cols(path=\"{pacol_mc32}\", flat_cols=c32, n_rows=3, n_cols=2)\n"
        f"    v32 = fs_mmap_ro(\"{pacol_mc32}\")\n"
        "    m32 = table_read_meta(v32)\n"
        "    s32 = col_sum_i32(v32, m32.col_offs[0], m32.n_rows) + col_sum_i32(v32, m32.col_offs[1], m32.n_rows)\n"
        "    fs_munmap_ro(v32)\n"
        "\n"
        "    svals = [\"us\", \"eu\", \"us\", \"jp\", \"eu\", \"us\", \"cn\"]\n"
        "    dc = col_dict_encode(svals)\n"
        "    us_code = col_dict_lookup_code(dc, \"us\")\n"
        "    miss_code = col_dict_lookup_code(dc, \"kr\")\n"
        "    us_cnt = col_dict_count_eq(dc, \"us\")\n"
        "    eu_cnt = col_dict_count_eq(dc, \"eu\")\n"
        "\n"
        "    jacc = 0\n"
        "    for it in range(500):\n"
        "        doc = json_parse(\"{\\\"a\\\":11,\\\"b\\\":22,\\\"c\\\":[1,2,3]}\")\n"
        "        rt = json_root(doc)\n"
        "        jacc = jacc + json_i64(doc, json_get(doc, rt, \"a\")) + json_i64(doc, json_get(doc, rt, \"b\"))\n"
        "\n"
        "    print(fi32, qfi32, int(ff32 * 100.0 + 0.5), int(qff32 * 100.0 + 0.5))\n"
        "    print(rs, rc, qr.total, qr.count, ec)\n"
        "    print(nr, sa, sb, ok64, s64, ok32, s32)\n"
        "    print(len(dc.dict_vals), us_code, miss_code, us_cnt, eu_cnt, jacc)\n"
        "    return 0\n"
    )
    expected = (
        f"{exp_fi32} {exp_fi32} {exp_ff32_100} {exp_ff32_100}\n"
        f"{exp_rng_sum} {exp_rng_cnt} {exp_rng_sum} {exp_rng_cnt} {exp_edge_cnt}\n"
        f"200 {exp_csv_a} {exp_csv_b} 0 130 0 154\n"
        f"4 0 -1 3 2 {500 * 33}\n"
    )
    _assert_dual_parity(pac_mini_env, tmp_path, "stage19_col_v2", src)
    r_fast = subprocess.run(
        [str(tmp_path / "bin_stage19_col_v2_fast")], capture_output=True, text=True, check=True, timeout=15
    )
    assert r_fast.stdout == expected, f"Fast output mismatch:\n{r_fast.stdout}\nvs\n{expected}"

    py_bin = tmp_path / "bin_stage19_py"
    compile_pa(str(tmp_path / "stage19_col_v2.pa"), out=str(py_bin), mode="prod")
    r_py = subprocess.run([str(py_bin)], capture_output=True, text=True, check=True, timeout=15)
    assert r_py.stdout == expected, f"Python compiler mismatch:\n{r_py.stdout}\nvs\n{expected}"


def test_stage19_arm64_neon_columnar_v2_vm(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Verify Stage 19 ARM64 NEON 128-bit kernels (col_filter_sum_i32, col_filter_sum_f32,
    col_range_sum_i64, col_range_count_i64 incl. INT64_MIN/MAX) in Linux ELF64 & macOS Mach-O64."""
    import struct

    pac_mini_bin, ir2obj = pac_mini_env
    src_path = tmp_path / "arm64_stage19.pa"
    src_path.write_text(
        "from libpa.io import fs_mmap_ro, fs_munmap_ro\n"
        "from libpa.table import (\n"
        "    col_filter_sum_f32, col_filter_sum_i32,\n"
        "    col_range_count_i64, col_range_sum_i64,\n"
        ")\n"
        "\n"
        "def main() -> int:\n"
        "    v = fs_mmap_ro(\"/tmp/nonexistent_s19.pacol\")\n"
        "    if len(v) >= 64:\n"
        "        a = col_filter_sum_i32(buf=v, off_k=0, off_v=0, eq_k=1, gt_v=0, n=2)\n"
        "        b = col_filter_sum_f32(buf=v, off_k=0, off_v=0, eq_k=1, gt_v=0.0, n=2)\n"
        "        c = col_range_sum_i64(buf=v, off_v=0, lo=0, hi=100, n=2)\n"
        "        d = col_range_count_i64(buf=v, off_v=0, lo=0, hi=100, n=2)\n"
        "        print(a + c + d + int(b))\n"
        "    fs_munmap_ro(v)\n"
        "    return 0\n",
        encoding="utf-8",
    )

    elf_out = tmp_path / "arm64_stage19_linux"
    r_lin = subprocess.run(
        [
            str(pac_mini_bin), "build", "--backend", "fast", "--target", "aarch64-linux",
            "--stdlib", str(STDLIB_DIR), "--ir2obj", str(ir2obj),
            "-o", str(elf_out), str(src_path),
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert r_lin.returncode == 0, f"aarch64-linux build failed: {r_lin.stderr}"
    elf_bytes = elf_out.read_bytes()
    words = list(struct.unpack_from(f"<{(len(elf_bytes) - 0x100) // 4}I", elf_bytes, 0x100))
    wset = set(words)
    # Verify LLVM-22-confirmed `cmge v1.2d, v2.2d, v4.2d` (0x4EE43C41) in emitted ARM64 binary
    assert 0x4EE43C41 in wset, "Missing `cmge v1.2d, v2.2d, v4.2d` (col_range_*_i64)"

    def prev_entry(idx: int, cmp_w: int) -> int:
        i = idx
        while i >= 0:
            if words[i] == cmp_w and i + 2 < len(words) and words[i + 2] == 0xF9400009:
                return i
            i -= 1
        raise AssertionError(f"entry for {hex(cmp_w)} not found before {idx}")

    cmeq_idxs = [i for i, w in enumerate(words) if w == 0x6EE48C42]
    assert len(cmeq_idxs) == 5
    fsum_i32_start = prev_entry(cmeq_idxs[3], 0xF10000BF)
    fsum_f32_start = prev_entry(cmeq_idxs[4], 0xF10000BF)
    cmge_idxs = [i for i, w in enumerate(words) if w == 0x4EE43C41]
    assert len(cmge_idxs) == 2
    rsum_i64_start = prev_entry(cmge_idxs[0], 0xF100009F)
    rcnt_i64_start = prev_entry(cmge_idxs[1], 0xF100009F)

    mem = bytearray(4096)
    n = 7
    keys = [1, 2, 1, 0, 1, 2, 1]
    vals_i32 = [100, -50, 200, -25, 300, -10, 7]
    vals_f32 = [1.5, -0.5, 12.25, 0.75, -3.0, 4.5, 8.75]
    i64_min = -(1 << 63)
    i64_max = (1 << 63) - 1
    rng_i64 = [i64_min, 50, 100, 201, 200, i64_max, 75]
    raw = (
        struct.pack(f"<{n}q", *keys)
        + struct.pack(f"<{n}i", *vals_i32)
        + struct.pack(f"<{n}f", *vals_f32)
        + struct.pack(f"<{n}q", *rng_i64)
    )
    buf_data = 256
    mem[buf_data : buf_data + len(raw)] = raw
    struct.pack_into("<QQQ", mem, 0, buf_data, len(raw), 0)
    off_k = 0
    off_i32 = n * 8
    off_f32 = off_i32 + n * 4
    off_rng = off_f32 + n * 4

    assert _exec_a64_leaf(words, fsum_i32_start, mem, [0, off_k, off_i32, 1, 50, n] + [0] * 26) == 600
    gt_bits = struct.unpack("<Q", struct.pack("<d", 5.0))[0]
    ff32_bits = _exec_a64_leaf(words, fsum_f32_start, mem, [0, off_k, off_f32, 1, gt_bits, n] + [0] * 26) & 0xFFFFFFFFFFFFFFFF
    assert struct.unpack("<d", struct.pack("<Q", ff32_bits))[0] == 21.0
    assert _exec_a64_leaf(words, rsum_i64_start, mem, [0, off_rng, 50, 200, n] + [0] * 27) == 425
    assert _exec_a64_leaf(words, rcnt_i64_start, mem, [0, off_rng, 50, 200, n] + [0] * 27) == 4
    assert _exec_a64_leaf(words, rcnt_i64_start, mem, [0, off_rng, i64_min & 0xFFFFFFFFFFFFFFFF, (-1) & 0xFFFFFFFFFFFFFFFF, n] + [0] * 27) == 1

    # macOS Apple Silicon Mach-O64
    macho_out = tmp_path / "arm64_stage19_macos"
    r_mac = subprocess.run(
        [
            str(pac_mini_bin), "build", "--backend", "fast", "--target", "aarch64-macos",
            "--stdlib", str(STDLIB_DIR), "--ir2obj", str(ir2obj),
            "-o", str(macho_out), str(src_path),
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert r_mac.returncode == 0, f"aarch64-macos build failed: {r_mac.stderr}"
    mac_bytes = macho_out.read_bytes()
    wmac = set(struct.unpack_from(f"<{(len(mac_bytes) - 0x1000) // 4}I", mac_bytes, 0x1000))
    assert 0x4EE43C41 in wmac


def test_stage20_token_ergonomics_t1_to_t5_and_raii_parity(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Verify Stage 20 Pillars 1-3: T1 (zero-alloc sb.push(f'...')), T2 (StrBuf/ProcCmd methods),
    T3 (x: Vec[T] = [] PEP 526 without PA_E005), T4 (native str methods + in/not in),
    T5 (String -> str_view auto-borrow), and Fast scope-exit RAII memory reuse across all 3 compilers."""
    import shutil
    from pa_lang.build import compile_pa

    pac_mini_bin, ir2obj = pac_mini_env

    # 1. Confirm T3 preserves PA_E005 on non-empty-Vec body annotations & PA_E050 on mutating StrBuf param
    bad_ann = tmp_path / "bad_ann.pa"
    bad_ann.write_text("def main() -> int:\n    x: int = 1\n    return x\n", encoding="utf-8")
    r_bad_ann = subprocess.run([str(pac_mini_bin), "check", str(bad_ann)], capture_output=True, text=True, timeout=15)
    assert "PA_E005" in r_bad_ann.stdout, f"Expected PA_E005 on x: int = 1, got: {r_bad_ann.stdout}"

    bad_mut = tmp_path / "bad_mut.pa"
    bad_mut.write_text(
        "from libpa.string import sb_new\n"
        "def f(sb) -> int:\n    sb.push(\"hi\")\n    return sb.len()\n"
        "def main() -> int:\n    s = sb_new(16)\n    return f(s)\n",
        encoding="utf-8",
    )
    r_bad_mut = subprocess.run([str(pac_mini_bin), "check", str(bad_mut)], capture_output=True, text=True, timeout=15)
    assert "PA_E050" in r_bad_mut.stdout, f"Expected PA_E050 on non-mut StrBuf param, got: {r_bad_mut.stdout}"

    # 2. Full T1-T5 + Scope-Exit RAII 3-compiler parity program
    src = (
        "from libpa.map import map_int_int\n"
        "from libpa.process import proc_cmd, proc_stdout\n"
        "from libpa.string import sb_new, sb_push\n"
        "\n"
        "@struct\n"
        "class Box:\n"
        "    data: Vec[int]\n"
        "\n"
        "def make_box(n) -> Box:\n"
        "    v = [1] * n\n"
        "    return Box(data=v)\n"
        "\n"
        "def accept_view(v) -> int:\n"
        "    return len(v) + v.find(\"pa\")\n"
        "\n"
        "def raii_iter(k) -> int:\n"
        "    v = [k] * 2048\n"
        "    sb = sb_new(2048)\n"
        "    sb.push(f\"iter={k} len={len(v)}\")\n"
        "    m = map_int_int()\n"
        "    for i in range(64):\n"
        "        m.set(i, i + k)\n"
        "    b = make_box(2048)\n"
        "    return v[0] + sb.len() + m.get(32, 0) + b.data[0]\n"
        "\n"
        "def main() -> int:\n"
        "    # T3: typed empty list initialization without PA_E005\n"
        "    nums: Vec[int] = []\n"
        "    views: Vec[str_view] = []\n"
        "    for i in range(4):\n"
        "        nums.append(i * 5)\n"
        "    # T1 + T2: StrBuf methods & zero-alloc fused f-string push\n"
        "    sb = sb_new(32)\n"
        "    sb.push(\"  hello_pa\")\n"
        "    sb.push_int(42)\n"
        "    sb_push(mut(sb), f\"_{nums[3]}  \")\n"
        "    owned = sb.to_str()\n"
        "    sb.clear()\n"
        "    n_clr = sb.len()\n"
        "    sb.push(f\"cleared={n_clr}\")\n"
        "    # T4 + T5: String -> str_view auto-borrow + native str methods + in/not in\n"
        "    v = \"init\"\n"
        "    v = owned\n"
        "    views.append(owned)\n"
        "    tr = v.strip()\n"
        "    has_pa = \"pa42\" in tr\n"
        "    no_zz = \"zz\" not in tr\n"
        "    sw = tr.startswith(\"hello\")\n"
        "    ew = tr.endswith(\"_15\")\n"
        "    av = accept_view(owned)\n"
        "    # T2: ProcCmd method syntax\n"
        "    cmd = proc_cmd(\"/bin/echo\")\n"
        "    cmd.arg(\"t2_proc_ok\")\n"
        "    res = cmd.run()\n"
        "    out_p = proc_stdout(res).strip()\n"
        "    # Pillar 3: 500x RAII allocation loop (500 * ~34KB = ~17MB raw if leaked; <2MB with RAII)\n"
        "    tot = 0\n"
        "    for k in range(500):\n"
        "        tot += raii_iter(k)\n"
        "    print(f\"{len(views[0])} {tr.find('42')} {av} {has_pa} {no_zz} {sw} {ew} {sb.view()} {out_p} {tot}\")\n"
        "    return 0\n"
    )
    out_fast = _assert_dual_parity(pac_mini_env, tmp_path, "stage20_t1_t5_raii", src)
    # Also verify exact parity against Python compiler + low Fast RSS
    py_bin = tmp_path / "bin_stage20_py"
    compile_pa(str(tmp_path / "stage20_t1_t5_raii.pa"), str(py_bin))
    r_py = subprocess.run([str(py_bin)], capture_output=True, text=True, check=True, timeout=15)
    fast_bin = tmp_path / "bin_stage20_t1_t5_raii_fast"
    assert r_py.stdout == out_fast
    assert "true true true true cleared=0 t2_proc_ok" in out_fast
    # Measure Peak RSS of Fast binary via /usr/bin/time -v (if available)
    if shutil.which("/usr/bin/time"):
        r_tm = subprocess.run(["/usr/bin/time", "-v", str(fast_bin)], capture_output=True, text=True, check=True, timeout=15)
        rss_lines = [ln for ln in r_tm.stderr.splitlines() if "Maximum resident set size" in ln]
        assert rss_lines
        rss_kb = int(rss_lines[0].split(":")[-1].strip())
        assert rss_kb < 8192, f"Expected RAII loop Peak RSS < 8 MB, got {rss_kb} KB"


def test_stage20_columnar_v3_minmax_topk_join_typed_csv_and_arm64_vm(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Verify Stage 20 Pillar 4: AVX2/NEON col_min_i64 & col_max_i64, parallel query_minmax_i64,
    O(N log K) col_top_k_i64, M:N parallel query_hash_join_sum_i64, one-step table_from_csv_i64_f64
    across all 3 compilers, plus real ARM64 NEON ELF64/Mach-O64 instruction-level VM execution."""
    import struct
    from pa_lang.build import compile_pa

    pac_mini_bin, ir2obj = pac_mini_env
    l_path = tmp_path / "s20_left.pacol"
    r_path = tmp_path / "s20_right.pacol"
    csv_path = tmp_path / "s20_mixed.csv"
    m_path = tmp_path / "s20_mixed.pacol"

    src = (
        "from libpa.io import fs_mmap_ro, fs_munmap_ro, fs_write_text\n"
        "from libpa.table import (\n"
        "    col_max_i64, col_min_i64, col_sum_f64, col_top_k_i64,\n"
        "    query_hash_join_sum_i64, query_minmax_i64, table_from_csv_i64_f64,\n"
        "    table_read_meta, table_write_i64_2,\n"
        ")\n"
        "\n"
        "def main() -> int:\n"
        "    lk: Vec[int] = []\n"
        "    lv: Vec[int] = []\n"
        "    for i in range(4105):\n"
        "        lk.append(i % 100)\n"
        "        v = ((i * 37 + 13) % 1000) - 500\n"
        "        if i == 1001:\n"
        "            v = -9876543210\n"
        "        elif i == 3003:\n"
        "            v = 9876543210\n"
        "        lv.append(v)\n"
        f"    table_write_i64_2(\"{l_path}\", lk, lv)\n"
        "    rk: Vec[int] = []\n"
        "    rv: Vec[int] = []\n"
        "    for i in range(120):\n"
        "        rk.append(i % 50 if i < 100 else i % 20)\n"
        "        rv.append(i * 10 + 1)\n"
        f"    table_write_i64_2(\"{r_path}\", rk, rv)\n"
        f"    bl = fs_mmap_ro(\"{l_path}\")\n"
        "    ml = table_read_meta(bl)\n"
        f"    br = fs_mmap_ro(\"{r_path}\")\n"
        "    mr = table_read_meta(br)\n"
        "    mn = col_min_i64(bl, ml.col_offs[1], ml.n_rows)\n"
        "    mx = col_max_i64(bl, ml.col_offs[1], ml.n_rows)\n"
        "    mm = query_minmax_i64(bl, ml, 1)\n"
        "    mn5 = col_min_i64(bl, ml.col_offs[1], 5)\n"
        "    mx5 = col_max_i64(bl, ml.col_offs[1], 5)\n"
        "    top5 = col_top_k_i64(bl, ml.col_offs[1], ml.n_rows, 5)\n"
        "    jn = query_hash_join_sum_i64(buf_l=bl, meta_l=ml, col_lk=0, col_lv=1, buf_r=br, meta_r=mr, col_rk=0, col_rv=1)\n"
        "    fs_munmap_ro(bl)\n"
        "    fs_munmap_ro(br)\n"
        f"    fs_write_text(\"{csv_path}\", \"id,score,tag\\n10,1.5,a\\n20,-2.25,b\\n30,4.75,c\\n40,0.0,d\\n\")\n"
        f"    nr = table_from_csv_i64_f64(csv_path=\"{csv_path}\", out_path=\"{m_path}\", col_i64=0, col_f64=1, delim=44)\n"
        f"    bm = fs_mmap_ro(\"{m_path}\")\n"
        "    mm2 = table_read_meta(bm)\n"
        "    c0_max = col_max_i64(bm, mm2.col_offs[0], mm2.n_rows)\n"
        "    c1_sum = col_sum_f64(bm, mm2.col_offs[1], mm2.n_rows)\n"
        "    fs_munmap_ro(bm)\n"
        "    print(f\"{mn} {mx} {mm.min_val} {mm.max_val} {mn5} {mx5} {top5[0]} {top5[1]} {top5[4]} {jn.match_count} {jn.sum_left} {jn.sum_right} {nr} {mm2.col_types[0]} {mm2.col_types[1]} {c0_max} {int(c1_sum * 100.0 + 0.5)}\")\n"
        "    return 0\n"
    )
    out_fast = _assert_dual_parity(pac_mini_env, tmp_path, "stage20_col3", src)
    py_bin = tmp_path / "bin_stage20_col3_py"
    compile_pa(str(tmp_path / "stage20_col3.pa"), str(py_bin))
    r_py = subprocess.run([str(py_bin)], capture_output=True, text=True, check=True, timeout=15)
    assert r_py.stdout == out_fast
    assert out_fast.startswith("-9876543210 9876543210 -9876543210 9876543210")

    # ARM64 NEON 128-bit col_min_i64 & col_max_i64 VM verification (Linux ELF64 + macOS Mach-O64)
    a64_src = tmp_path / "arm64_stage20.pa"
    a64_src.write_text(
        "from libpa.io import fs_mmap_ro, fs_munmap_ro\n"
        "from libpa.table import col_max_i64, col_min_i64\n"
        "def main() -> int:\n"
        "    v = fs_mmap_ro(\"/tmp/nonexistent_s20.pacol\")\n"
        "    if len(v) >= 64:\n"
        "        print(col_min_i64(v, 0, 8) + col_max_i64(v, 0, 8))\n"
        "    fs_munmap_ro(v)\n"
        "    return 0\n",
        encoding="utf-8",
    )
    elf_out = tmp_path / "arm64_stage20_linux"
    r_lin = subprocess.run(
        [
            str(pac_mini_bin), "build", "--backend", "fast", "--target", "aarch64-linux",
            "--stdlib", str(STDLIB_DIR), "--ir2obj", str(ir2obj),
            "-o", str(elf_out), str(a64_src),
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert r_lin.returncode == 0, f"aarch64-linux build failed: {r_lin.stderr}"
    elf_bytes = elf_out.read_bytes()
    words = list(struct.unpack_from(f"<{(len(elf_bytes) - 0x100) // 4}I", elf_bytes, 0x100))
    umov_idxs = [i for i, w in enumerate(words) if w == 0x4E183C0B]
    assert len(umov_idxs) == 2, f"Expected 2 UMOV X11, V0.D[1] (min & max), found {len(umov_idxs)}"
    assert 0x6EA41C40 in set(words), "Missing LLVM-confirmed `bit v0.16b, v2.16b, v4.16b`"

    def prev_entry_x2(idx: int) -> int:
        i = idx
        while i >= 0:
            if words[i] == 0xF100005F and i + 2 < len(words) and words[i + 2] == 0xF9400009:
                return i
            i -= 1
        raise AssertionError(f"entry not found before {idx}")

    min_start = prev_entry_x2(umov_idxs[0])
    max_start = prev_entry_x2(umov_idxs[1])
    mem = bytearray(4096)
    vals = [100, -500, 42, 9999999999, -9999999999, 7, -1, 123456, 88]
    raw = struct.pack(f"<{len(vals)}q", *vals)
    mem[256 : 256 + len(raw)] = raw
    struct.pack_into("<QQQ", mem, 0, 256, len(raw), 0)
    # n=9 (NEON 4x loop + scalar tail) & n=3 (scalar init + tail)
    assert _exec_a64_leaf(words, min_start, mem, [0, 0, 9] + [0] * 29) == -9999999999
    assert _exec_a64_leaf(words, max_start, mem, [0, 0, 9] + [0] * 29) == 9999999999
    assert _exec_a64_leaf(words, min_start, mem, [0, 0, 3] + [0] * 29) == -500
    assert _exec_a64_leaf(words, max_start, mem, [0, 0, 3] + [0] * 29) == 100

    macho_out = tmp_path / "arm64_stage20_macos"
    r_mac = subprocess.run(
        [
            str(pac_mini_bin), "build", "--backend", "fast", "--target", "aarch64-macos",
            "--stdlib", str(STDLIB_DIR), "--ir2obj", str(ir2obj),
            "-o", str(macho_out), str(a64_src),
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert r_mac.returncode == 0, f"aarch64-macos build failed: {r_mac.stderr}"
    mac_bytes = macho_out.read_bytes()
    wmac = set(struct.unpack_from(f"<{(len(mac_bytes) - 0x1000) // 4}I", mac_bytes, 0x1000))
    assert 0x4E183C0B in wmac and 0x6EA41C40 in wmac


def test_stage21_columnar_v3_avx2_mt_and_i32_packed_raii_parity(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Verify Stage 21 AVX2 col_top_k_i64, native+MT hash join, parallel table_from_csv_i64_f64,
    pure-int32 packed @struct layout, and str_view RAII recycling across all 3 compilers."""
    from pa_lang.build import compile_pa

    # Write a >80 KB CSV so parallel multi-chunk table_from_csv_i64_f64 triggers all 4 workers!
    csv_path = tmp_path / "stage21_mix.csv"
    out_tbl = tmp_path / "stage21_mix.pacol"
    rows = ["id,price,tag"]
    for i in range(4500):
        k = (i * 37) % 1000 - 500
        p = f"{'-' if i % 5 == 0 else ''}{(i * 13) % 997}.{(i * 7) % 10000:04d}"
        rows.append(f"{k},{p},r{i}")
    csv_path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    src = (
        "from libpa.io import fs_mmap_ro, fs_munmap_ro\n"
        "from libpa.table import (\n"
        "    col_sum_f64,\n"
        "    col_sum_i64,\n"
        "    col_top_k_i64,\n"
        "    query_hash_join_sum_i64,\n"
        "    table_from_csv_i64_f64,\n"
        "    table_read_meta,\n"
        ")\n"
        "\n"
        "@struct\n"
        "class PackedTok:\n"
        "    kind: int32\n"
        "    start: int32\n"
        "    length: int32\n"
        "    line: int32\n"
        "    col: int32\n"
        "\n"
        "@struct\n"
        "class TokBag:\n"
        "    items: Vec[PackedTok]\n"
        "\n"
        "def _slice_tok(src, t) -> str_view:\n"
        "    s = int(t.start)\n"
        "    return src[s:s + int(t.length)]\n"
        "\n"
        "def _exercise_packed_and_sv(src) -> int:\n"
        "    acc = 0\n"
        "    for it in range(120):\n"
        "        bag = TokBag(items=[])\n"
        "        for j in range(16):\n"
        "            pt = PackedTok(kind=int32(j - 8), start=int32(j % 4), length=int32(3), line=int32(it), col=int32(-j - 1))\n"
        "            pt.col = int32(int(pt.col) + 2)\n"
        "            bag.items.append(pt)\n"
        "        t0 = bag.items[0]\n"
        "        t15 = bag.items[15]\n"
        "        sv = _slice_tok(src, t0)\n"
        "        if sv == \"abc\" and _slice_tok(src, t15) == \"def\":\n"
        "            acc = acc + int(t0.kind) + int(t15.col)\n"
        "    return acc\n"
        "\n"
        "def main() -> int:\n"
        f"    n = table_from_csv_i64_f64(csv_path=\"{csv_path}\", out_path=\"{out_tbl}\", col_i64=0, col_f64=1, delim=44)\n"
        f"    bm = fs_mmap_ro(\"{out_tbl}\")\n"
        "    mm = table_read_meta(bm)\n"
        "    top5 = col_top_k_i64(bm, mm.col_offs[0], mm.n_rows, 5)\n"
        "    top1 = col_top_k_i64(bm, mm.col_offs[0], mm.n_rows, 1)\n"
        "    jn = query_hash_join_sum_i64(buf_l=bm, meta_l=mm, col_lk=0, col_lv=0, buf_r=bm, meta_r=mm, col_rk=0, col_rv=0)\n"
        "    f_chk = int(col_sum_f64(bm, mm.col_offs[1], mm.n_rows) * 10000.0 + 0.5)\n"
        "    i_chk = col_sum_i64(bm, mm.col_offs[0], mm.n_rows)\n"
        "    fs_munmap_ro(bm)\n"
        "    p_acc = _exercise_packed_and_sv(\"abcdefg\")\n"
        "    print(f\"{n} {top1[0]} {top5[0]} {top5[4]} {jn.match_count} {jn.sum_left} {jn.sum_right} {f_chk} {i_chk} {p_acc}\")\n"
        "    return 0\n"
    )

    out_fast = _assert_dual_parity(pac_mini_env, tmp_path, "stage21_all", src)
    py_bin = tmp_path / "bin_s21_all_py"
    compile_pa(str(tmp_path / "stage21_all.pa"), str(py_bin))
    r_py = subprocess.run([str(py_bin)], capture_output=True, text=True, check=True, timeout=15)
    assert r_py.stdout == out_fast, f"Fast vs Python mismatch:\nFast: {out_fast}\nPy: {r_py.stdout}"
    parts = out_fast.strip().split()
    assert int(parts[0]) == 4500
    assert int(parts[1]) == 499 and int(parts[2]) == 499
    assert int(parts[4]) > 4500 and int(parts[5]) == int(parts[6])
    assert int(parts[9]) == 120 * (-8 + (-16 + 2))


def test_stage22_columnar_v4_dict_groupby_and_compression_parity(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Verify Stage 22 Columnar Engine v4 (COL_DICT_STR storage, AVX2 dictionary-pushdown filter,
    4-core parallel Dict GroupBy COUNT/SUM/MIN/MAX, 4-core arbitrary-key Hash GroupBy with auto-resize,
    Delta+ZigZag+LEB128 & RLE compression) across Fast, LLVM, and Python compilers."""
    from pa_lang.build import compile_pa

    dict_path = tmp_path / "s22_dict.pacol"
    grp_path = tmp_path / "s22_grp.pacol"
    cmp_path = tmp_path / "s22_cmp.pacol"

    src = (
        "from libpa.io import fs_mmap_ro, fs_munmap_ro\n"
        "from libpa.table import (\n"
        "    col_decode_delta_i64,\n"
        "    col_decode_rle_i32,\n"
        "    col_encode_delta_i64,\n"
        "    col_encode_rle_i32,\n"
        "    col_rle_count_eq,\n"
        "    query_dict_filter_sum_i64,\n"
        "    query_group_agg_dict_i64,\n"
        "    query_group_sum_i64,\n"
        "    table_dict_info,\n"
        "    table_dict_lookup,\n"
        "    table_dict_str_at,\n"
        "    table_read_col_i64,\n"
        "    table_read_meta,\n"
        "    table_write_compressed_dict_i64,\n"
        "    table_write_dict_i64,\n"
        "    table_write_i64_2,\n"
        ")\n"
        "\n"
        "def main() -> int:\n"
        "    # 1. 17003 rows (>16384 triggers 4-core parallel + non-multiple-of-16 AVX2 tail)\n"
        "    n = 17003\n"
        "    names = [\"north\", \"south\", \"east\", \"west\", \"central\", \"pacific\", \"atlantic\"]\n"
        "    strs = [\"\"] * n\n"
        "    vals = [0] * n\n"
        "    for i in range(n):\n"
        "        strs[i] = names[(i * 5) % 7]\n"
        "        vals[i] = ((i * 19) % 2001) - 1000\n"
        f"    table_write_dict_i64(\"{dict_path}\", strs, vals)\n"
        f"    bd = fs_mmap_ro(\"{dict_path}\")\n"
        "    md = table_read_meta(bd)\n"
        "    dm = table_dict_info(bd, md, 0)\n"
        "    f_hit = query_dict_filter_sum_i64(bd, md, 0, \"west\", 1)\n"
        "    f_miss = query_dict_filter_sum_i64(bd, md, 0, \"missing\", 1)\n"
        "    ga = query_group_agg_dict_i64(bd, md, 0, 1)\n"
        "    w_code = table_dict_lookup(bd, dm, \"west\")\n"
        "    w_name = table_dict_str_at(bd, dm, w_code)\n"
        "    ga_sum_all = 0\n"
        "    for g in range(len(ga.sums)):\n"
        "        ga_sum_all += ga.sums[g]\n"
        "\n"
        "    # 2. Arbitrary int64 Hash GroupBy (17003 rows x 137 keys, small hint=4 forces auto-resize!)\n"
        "    ks = [0] * n\n"
        "    for i in range(n):\n"
        "        ks[i] = ((i * 23) % 137) * 1000000007 - 60000000000\n"
        f"    table_write_i64_2(\"{grp_path}\", ks, vals)\n"
        f"    bg = fs_mmap_ro(\"{grp_path}\")\n"
        "    mg = table_read_meta(bg)\n"
        "    hg = query_group_sum_i64(bg, mg, 0, 1, 4)\n"
        "    fs_munmap_ro(bg)\n"
        "    hg_cnt = 0\n"
        "    hg_sum = 0\n"
        "    for i in range(len(hg.keys)):\n"
        "        hg_cnt += hg.counts[i]\n"
        "        hg_sum += hg.sums[i]\n"
        "\n"
        "    # 3. Compressed .pacol (COL_DICT_STR + COL_I64_DELTA) + edge int64 delta round-trip\n"
        "    ts = [0] * n\n"
        "    cur = 1700000000000\n"
        "    for i in range(n):\n"
        "        cur = cur + ((i * 7) & 31) - 4\n"
        "        ts[i] = cur\n"
        f"    table_write_compressed_dict_i64(\"{cmp_path}\", strs, ts)\n"
        f"    bc = fs_mmap_ro(\"{cmp_path}\")\n"
        "    mc = table_read_meta(bc)\n"
        "    dec = table_read_col_i64(bc, mc, 1)\n"
        "    fs_munmap_ro(bc)\n"
        "    delta_ok = 1\n"
        "    for i in range(n):\n"
        "        if dec[i] != ts[i]:\n"
        "            delta_ok = 0\n"
        "    edge = [0, -1, 1, -2147483648, 2147483647, -4000000000000, 4000000000000]\n"
        "    e_enc = col_encode_delta_i64(edge)\n"
        "    e_dec = col_decode_delta_i64(e_enc, 0, len(e_enc), len(edge))\n"
        "    edge_ok = 1\n"
        "    for i in range(len(edge)):\n"
        "        if e_dec[i] != edge[i]:\n"
        "            edge_ok = 0\n"
        "\n"
        "    # 4. RLE with >128 multi-byte run length & negative values + compressed-domain count\n"
        "    rcodes = [0] * 305\n"
        "    for i in range(200):\n"
        "        rcodes[i] = -7\n"
        "    for i in range(200, 300):\n"
        "        rcodes[i] = 42\n"
        "    for i in range(300, 305):\n"
        "        rcodes[i] = -7\n"
        "    r_enc = col_encode_rle_i32(rcodes)\n"
        "    r_cnt = col_rle_count_eq(r_enc, 0, len(r_enc), -7)\n"
        "    r_dec = col_decode_rle_i32(r_enc, 0, len(r_enc), 305)\n"
        "    r_ok = 1\n"
        "    for i in range(305):\n"
        "        if r_dec[i] != rcodes[i]:\n"
        "            r_ok = 0\n"
        "\n"
        "    print(f\"{w_name} {f_hit.count} {f_hit.total} {f_miss.count} {ga.counts[w_code]} {ga.sums[w_code]} {ga.mins[w_code]} {ga.maxs[w_code]} {ga_sum_all} {len(hg.keys)} {hg_cnt} {hg_sum} {delta_ok} {edge_ok} {r_cnt} {r_ok} {len(r_enc)}\")\n"
        "    fs_munmap_ro(bd)\n"
        "    return 0\n"
    )

    out_fast = _assert_dual_parity(pac_mini_env, tmp_path, "stage22_v4", src)
    py_bin = tmp_path / "bin_s22_v4_py"
    compile_pa(str(tmp_path / "stage22_v4.pa"), str(py_bin))
    r_py = subprocess.run([str(py_bin)], capture_output=True, text=True, check=True, timeout=15)
    assert r_py.stdout == out_fast, f"Fast vs Python mismatch:\nFast: {out_fast}\nPy: {r_py.stdout}"
    parts = out_fast.strip().split()
    assert parts[0] == "west"
    assert int(parts[1]) == int(parts[4]) and int(parts[2]) == int(parts[5])
    assert int(parts[3]) == 0
    assert int(parts[8]) == int(parts[11])
    assert int(parts[9]) == 137 and int(parts[10]) == 17003
    assert int(parts[12]) == 1 and int(parts[13]) == 1
    assert int(parts[14]) == 205 and int(parts[15]) == 1 and int(parts[16]) < 25
    assert cmp_path.stat().st_size < dict_path.stat().st_size


def test_stage23_columnar_v5_sort_join2k_bitmaps_streaming_csv_parity(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Verify Stage 23 Columnar Engine v5 (4-core parallel LSD Radix Sort + 4-way merge ORDER BY,
    multi-column 2-key Hash Join, AVX2 256-bit predicate bitmaps AND/OR/NOT/POPCNT/BSF masked agg,
    and bounded-batch streaming CSV -> compressed COL_DICT_STR + COL_I64_DELTA .pacol)
    across Fast x86-64, Pure-Pa LLVM, and Python LLVM compilers."""
    from pa_lang.build import compile_pa

    t3_l = tmp_path / "s23_l.pacol"
    t3_r = tmp_path / "s23_r.pacol"
    t_small = tmp_path / "s23_small.pacol"
    t_const = tmp_path / "s23_const.pacol"
    csv_path = tmp_path / "s23_stream.csv"
    stream_pacol = tmp_path / "s23_stream.pacol"

    # Generate 70,005-row CSV (> 65536 batch size -> tests multi-batch streaming + header skip + CRLF)
    regions = ["tokyo", "osaka", "nagoya", "fukuoka", "sapporo", "sendai"]
    lines = ["id,region,ts\r\n"]
    cur_ts = 1700000000000
    exp_ts_sum = 0
    exp_osaka_cnt = 0
    for i in range(70005):
        reg = regions[(i * 7 + 3) % 6]
        if reg == "osaka":
            exp_osaka_cnt += 1
        cur_ts += ((i * 13) & 31) - 5
        exp_ts_sum += cur_ts
        eol = "\r\n" if (i & 3) == 0 else "\n"
        lines.append(f"{i},{reg},{cur_ts}{eol}")
    csv_path.write_text("".join(lines), encoding="utf-8")

    src = (
        "from libpa.io import fs_mmap_ro, fs_munmap_ro\n"
        "from libpa.table import (\n"
        "    PRED_EQ,\n"
        "    PRED_GE,\n"
        "    PRED_GT,\n"
        "    PRED_LE,\n"
        "    PRED_LT,\n"
        "    PRED_NE,\n"
        "    col_bitmap_and,\n"
        "    col_bitmap_and_in,\n"
        "    col_bitmap_count,\n"
        "    col_bitmap_not,\n"
        "    col_bitmap_or,\n"
        "    col_bitmap_or_in,\n"
        "    col_radix_sort_i64,\n"
        "    query_bitmap_agg_i64,\n"
        "    query_dict_bitmap,\n"
        "    query_hash_join_2k_sum_i64,\n"
        "    query_order_by_i64,\n"
        "    query_pred_bitmap_i64,\n"
        "    query_pred_bitmap_range_i64,\n"
        "    table_from_csv_compressed_dict_i64,\n"
        "    table_read_col_i64,\n"
        "    table_read_meta,\n"
        "    table_write_i64_2,\n"
        "    table_write_i64_3,\n"
        ")\n"
        "\n"
        "def _check_order_and_edges(bl, ml, n) -> int:\n"
        "    i64_min = -9223372036854775807 - 1\n"
        "    i64_max = 9223372036854775807\n"
        "    s_asc = query_order_by_i64(bl, ml, 2, 0)\n"
        "    s_desc = query_order_by_i64(bl, ml, 2, 1)\n"
        "    ok = 1 if (len(s_asc) == n and len(s_desc) == n and s_asc[0] == i64_min and s_asc[n - 1] == i64_max) else 0\n"
        "    for i in range(n - 1):\n"
        "        if s_asc[i] > s_asc[i + 1] or s_asc[i] != s_desc[n - 1 - i]:\n"
        "            ok = 0\n"
        "    sm = [5, -100, 0, i64_max, i64_min, 42, -1, 5, 17, 17, -999, 1000, 3]\n"
        f"    table_write_i64_2(\"{t_small}\", sm, sm)\n"
        f"    bs = fs_mmap_ro(\"{t_small}\")\n"
        "    ms = table_read_meta(bs)\n"
        "    sm_s = col_radix_sort_i64(bs, ms.col_offs[0], ms.n_rows, 0)\n"
        "    sm_1 = col_radix_sort_i64(bs, ms.col_offs[0], 1, 1)\n"
        "    fs_munmap_ro(bs)\n"
        "    cs = [777777] * 300\n"
        f"    table_write_i64_2(\"{t_const}\", cs, cs)\n"
        f"    bc = fs_mmap_ro(\"{t_const}\")\n"
        "    mc = table_read_meta(bc)\n"
        "    cs_s = col_radix_sort_i64(bc, mc.col_offs[0], mc.n_rows, 0)\n"
        "    fs_munmap_ro(bc)\n"
        "    eok = 1 if (sm_s[0] == i64_min and sm_s[12] == i64_max and sm_1[0] == 5 and cs_s[0] == 777777 and cs_s[299] == 777777) else 0\n"
        "    return ok * 10 + eok\n"
        "\n"
        "def _check_bitmaps(bl, ml, n) -> Vec[int]:\n"
        "    b_eq = query_pred_bitmap_i64(buf=bl, meta=ml, col_idx=0, op=PRED_EQ, target=5)\n"
        "    b_ne = query_pred_bitmap_i64(buf=bl, meta=ml, col_idx=0, op=PRED_NE, target=5)\n"
        "    b_gt = query_pred_bitmap_i64(buf=bl, meta=ml, col_idx=1, op=PRED_GT, target=0)\n"
        "    b_le = query_pred_bitmap_i64(buf=bl, meta=ml, col_idx=1, op=PRED_LE, target=0)\n"
        "    b_lt = query_pred_bitmap_i64(buf=bl, meta=ml, col_idx=1, op=PRED_LT, target=0)\n"
        "    b_ge = query_pred_bitmap_i64(buf=bl, meta=ml, col_idx=1, op=PRED_GE, target=0)\n"
        "    b_rng = query_pred_bitmap_range_i64(buf=bl, meta=ml, col_idx=0, lo=-10, hi=10)\n"
        "    b_cmp = col_bitmap_or(col_bitmap_and(b_rng, b_gt), b_eq)\n"
        "    b_in = query_pred_bitmap_range_i64(buf=bl, meta=ml, col_idx=0, lo=-10, hi=10)\n"
        "    col_bitmap_and_in(mut(b_in), b_gt)\n"
        "    col_bitmap_or_in(mut(b_in), b_eq)\n"
        "    b_not = col_bitmap_not(b_cmp, n)\n"
        "    id_ok = 1\n"
        "    if col_bitmap_count(b_in, n) != col_bitmap_count(b_cmp, n):\n"
        "        id_ok = 0\n"
        "    if col_bitmap_count(b_eq, n) + col_bitmap_count(b_ne, n) != n:\n"
        "        id_ok = 0\n"
        "    if col_bitmap_count(b_gt, n) + col_bitmap_count(b_le, n) != n:\n"
        "        id_ok = 0\n"
        "    if col_bitmap_count(b_lt, n) + col_bitmap_count(b_ge, n) != n:\n"
        "        id_ok = 0\n"
        "    if col_bitmap_count(b_cmp, n) + col_bitmap_count(b_not, n) != n:\n"
        "        id_ok = 0\n"
        "    agg_cmp = query_bitmap_agg_i64(bl, ml, 0, b_cmp)\n"
        "    b_all = query_pred_bitmap_i64(buf=bl, meta=ml, col_idx=0, op=PRED_GE, target=-1000)\n"
        "    agg_all = query_bitmap_agg_i64(bl, ml, 0, b_all)\n"
        "    res: Vec[int] = []\n"
        "    res.append(id_ok)\n"
        "    res.append(agg_cmp.count)\n"
        "    res.append(agg_cmp.total)\n"
        "    res.append(agg_all.count)\n"
        "    res.append(agg_all.total)\n"
        "    return res\n"
        "\n"
        "def _check_stream_csv() -> Vec[int]:\n"
        f"    n_st = table_from_csv_compressed_dict_i64(csv_path=\"{csv_path}\", out_path=\"{stream_pacol}\", col_str=1, col_i64=2, delim=44)\n"
        f"    bst = fs_mmap_ro(\"{stream_pacol}\")\n"
        "    mst = table_read_meta(bst)\n"
        "    bm_osaka = query_dict_bitmap(bst, mst, 0, \"osaka\")\n"
        "    osaka_cnt = col_bitmap_count(bm_osaka, mst.n_rows)\n"
        "    dec_ts = table_read_col_i64(bst, mst, 1)\n"
        "    ts_sum = 0\n"
        "    for i in range(len(dec_ts)):\n"
        "        ts_sum += dec_ts[i]\n"
        "    ord_ts = query_order_by_i64(bst, mst, 1, 0)\n"
        "    ord_ts_ok = 1 if (len(ord_ts) == n_st and ord_ts[0] <= ord_ts[n_st - 1]) else 0\n"
        "    for i in range(len(ord_ts) - 1):\n"
        "        if ord_ts[i] > ord_ts[i + 1]:\n"
        "            ord_ts_ok = 0\n"
        "    fs_munmap_ro(bst)\n"
        "    res: Vec[int] = []\n"
        "    res.append(n_st)\n"
        "    res.append(osaka_cnt)\n"
        "    res.append(ts_sum)\n"
        "    res.append(ord_ts_ok)\n"
        "    return res\n"
        "\n"
        "def main() -> int:\n"
        "    n = 17003\n"
        "    i64_min = -9223372036854775807 - 1\n"
        "    i64_max = 9223372036854775807\n"
        "    lk1 = [0] * n\n"
        "    lk2 = [0] * n\n"
        "    lv = [0] * n\n"
        "    for i in range(n):\n"
        "        lk1[i] = ((i * 17) % 89) - 44\n"
        "        lk2[i] = ((i * 31) % 53) - 26\n"
        "        lv[i] = ((i * 97) % 4001) - 2000\n"
        "    lv[0] = i64_min\n"
        "    lv[n - 1] = i64_max\n"
        "    lv[1234] = i64_min\n"
        "    lv[7777] = i64_max\n"
        f"    table_write_i64_3(\"{t3_l}\", lk1, lk2, lv)\n"
        "    nr = 1200\n"
        "    rk1 = [0] * nr\n"
        "    rk2 = [0] * nr\n"
        "    rv = [0] * nr\n"
        "    for i in range(nr):\n"
        "        rk1[i] = ((i * 13) % 41) - 20\n"
        "        rk2[i] = ((i * 19) % 29) - 14\n"
        "        rv[i] = (i % 101) - 50\n"
        f"    table_write_i64_3(\"{t3_r}\", rk1, rk2, rv)\n"
        f"    bl = fs_mmap_ro(\"{t3_l}\")\n"
        "    ml = table_read_meta(bl)\n"
        f"    br = fs_mmap_ro(\"{t3_r}\")\n"
        "    mr = table_read_meta(br)\n"
        "    o_code = _check_order_and_edges(bl, ml, n)\n"
        "    j2 = query_hash_join_2k_sum_i64(buf_l=bl, meta_l=ml, lk1=0, lk2=1, lv=2, buf_r=br, meta_r=mr, rk1=0, rk2=1, rv=2)\n"
        "    fs_munmap_ro(br)\n"
        "    bm = _check_bitmaps(bl, ml, n)\n"
        "    fs_munmap_ro(bl)\n"
        "    st = _check_stream_csv()\n"
        "    print(f\"{o_code // 10} {o_code % 10} {j2.match_count} {j2.sum_left} {j2.sum_right} {bm[0]} {bm[1]} {bm[2]} {bm[3]} {bm[4]} {st[0]} {st[1]} {st[2]} {st[3]}\")\n"
        "    return 0\n"
    )

    out_fast = _assert_dual_parity(pac_mini_env, tmp_path, "stage23_v5", src)
    py_bin = tmp_path / "bin_s23_v5_py"
    compile_pa(str(tmp_path / "stage23_v5.pa"), str(py_bin))
    r_py = subprocess.run([str(py_bin)], capture_output=True, text=True, check=True, timeout=15)
    assert r_py.stdout == out_fast, f"Fast vs Python mismatch:\nFast: {out_fast}\nPy: {r_py.stdout}"
    parts = out_fast.strip().split()
    assert int(parts[0]) == 1 and int(parts[1]) == 1
    assert int(parts[2]) > 0
    assert int(parts[5]) == 1
    assert int(parts[6]) > 0 and int(parts[8]) == 17003
    assert int(parts[10]) == 70005
    assert int(parts[11]) == exp_osaka_cnt
    assert int(parts[12]) == exp_ts_sum
    assert int(parts[13]) == 1
    # Verify compression: 70,005 rows x (4B dict code + ~1B delta) << 70,005 x 12B uncompressed
    assert stream_pacol.stat().st_size < 70005 * 7


def test_stage23_zone_map_pruning_and_compat_parity(
    pac_mini_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """Verify 65,536-row Zone Map emission across writers (including Fast __rt_col_write_i64_2
    and streaming compressed CSV), 3-state PRUNE/MIXED/ALL block pruning across query_minmax_i64,
    query_range_agg_i64, query_filter_agg_i64, query_pred_bitmap_i64/range_i64, and 100%
    backwards compatibility with legacy no-Zone-Map .pacol files across all 3 compilers."""
    from pa_lang.build import compile_pa

    zm_path = tmp_path / "s23_zm.pacol"
    legacy_path = tmp_path / "s23_legacy.pacol"
    csv_path = tmp_path / "s23_zm_stream.csv"
    stream_path = tmp_path / "s23_zm_stream.pacol"

    # Build a 70,005-row CSV (2 Zone Map blocks) with monotonic timestamps
    lines = ["id,reg,ts\n"]
    ts_min = 1700000000000
    cur = ts_min
    for i in range(70005):
        cur += (i & 7) + 1
        lines.append(f"{i},r{i % 4},{cur}\n")
    ts_max = cur
    csv_path.write_text("".join(lines), encoding="utf-8")

    src = (
        "from libpa.io import fs_append_bytes, fs_mmap_ro, fs_munmap_ro, fs_write_bytes\n"
        "from libpa.string import sb_new, sb_push_byte, sb_view\n"
        "from libpa.table import (\n"
        "    PRED_EQ,\n"
        "    PRED_GE,\n"
        "    PRED_GT,\n"
        "    PRED_LE,\n"
        "    PRED_LT,\n"
        "    PRED_NE,\n"
        "    col_bitmap_count,\n"
        "    col_pred_bitmap_i64,\n"
        "    col_pred_bitmap_range_i64,\n"
        "    query_bitmap_agg_i64,\n"
        "    query_filter_agg_i64,\n"
        "    query_minmax_i64,\n"
        "    query_pred_bitmap_i64,\n"
        "    query_pred_bitmap_range_i64,\n"
        "    query_range_agg_i64,\n"
        "    table_from_csv_compressed_dict_i64,\n"
        "    table_has_zone_map,\n"
        "    table_read_meta,\n"
        "    table_write_i64_2,\n"
        "    table_zone_blocks,\n"
        "    table_zone_max,\n"
        "    table_zone_min,\n"
        "    table_zone_stats_pred,\n"
        "    table_zone_stats_range,\n"
        ")\n"
        "\n"
        "def _bm_eq(a, b) -> int:\n"
        "    if len(a) != len(b):\n"
        "        return 0\n"
        "    for i in range(len(a)):\n"
        "        if a[i] != b[i]:\n"
        "            return 0\n"
        "    return 1\n"
        "\n"
        "def _verify_all_bitmaps(buf, meta, n) -> int:\n"
        "    off0 = meta.col_offs[0]\n"
        "    ok = 1\n"
        "    ops = [PRED_EQ, PRED_NE, PRED_GT, PRED_GE, PRED_LT, PRED_LE]\n"
        "    tgts = [25, 25, 15, 30, 5, 19]\n"
        "    for k in range(6):\n"
        "        zbm = query_pred_bitmap_i64(buf=buf, meta=meta, col_idx=0, op=ops[k], target=tgts[k])\n"
        "        rbm = col_pred_bitmap_i64(buf=buf, byte_off=off0, n=n, op=ops[k], target=tgts[k])\n"
        "        if _bm_eq(zbm, rbm) == 0:\n"
        "            ok = 0\n"
        "    zrg = query_pred_bitmap_range_i64(buf=buf, meta=meta, col_idx=0, lo=15, hi=39)\n"
        "    rrg = col_pred_bitmap_range_i64(buf=buf, byte_off=off0, n=n, lo=15, hi=39)\n"
        "    if _bm_eq(zrg, rrg) == 0:\n"
        "        ok = 0\n"
        "    zempty = query_pred_bitmap_range_i64(buf=buf, meta=meta, col_idx=0, lo=100, hi=200)\n"
        "    if col_bitmap_count(zempty, n) != 0:\n"
        "        ok = 0\n"
        "    return ok\n"
        "\n"
        "def _write_legacy_copy(src_p, dst_p) -> void:\n"
        "    raw = fs_mmap_ro(src_p)\n"
        "    hdr = sb_new(128)\n"
        "    for i in range(128):\n"
        "        z = (i >= 56 and i < 64) or (i >= 88 and i < 96)\n"
        "        sb_push_byte(mut(hdr), u8(0) if z else raw[i])\n"
        "    fs_write_bytes(dst_p, sb_view(hdr))\n"
        "    fs_append_bytes(dst_p, span(raw, 128, len(raw) - 128))\n"
        "    fs_munmap_ro(raw)\n"
        "\n"
        "def main() -> int:\n"
        "    # 4 Zone Map blocks: 65536 + 65536 + 65536 + 3397 = 200005 rows\n"
        "    n = 200005\n"
        "    c0 = [0] * n\n"
        "    c1 = [0] * n\n"
        "    for i in range(65536):\n"
        "        c0[i] = i % 10\n"
        "        c1[i] = 1000 + (i % 500)\n"
        "    for i in range(65536, 131072):\n"
        "        c0[i] = 10 + (i % 10)\n"
        "        c1[i] = 2000 + (i % 500)\n"
        "    for i in range(131072, 196608):\n"
        "        c0[i] = 25\n"
        "        c1[i] = 3000 + (i % 500)\n"
        "    for i in range(196608, n):\n"
        "        c0[i] = 30 + (i % 10)\n"
        "        c1[i] = 4000 + (i % 500)\n"
        f"    table_write_i64_2(\"{zm_path}\", c0, c1)\n"
        f"    _write_legacy_copy(\"{zm_path}\", \"{legacy_path}\")\n"
        f"    bz = fs_mmap_ro(\"{zm_path}\")\n"
        "    mz = table_read_meta(bz)\n"
        f"    bl = fs_mmap_ro(\"{legacy_path}\")\n"
        "    ml = table_read_meta(bl)\n"
        "    has_z = 1 if (table_has_zone_map(bz, mz, 0) and not table_has_zone_map(bl, ml, 0)) else 0\n"
        "    nb = table_zone_blocks(mz)\n"
        "    st_eq = table_zone_stats_pred(buf=bz, meta=mz, col_idx=0, op=PRED_EQ, target=25)\n"
        "    st_rg = table_zone_stats_range(buf=bz, meta=mz, col_idx=0, lo=15, hi=39)\n"
        "    mm_z = query_minmax_i64(bz, mz, 1)\n"
        "    mm_l = query_minmax_i64(bl, ml, 1)\n"
        "    rg_z = query_range_agg_i64(buf=bz, meta=mz, col_v=0, lo=15, hi=39)\n"
        "    rg_l = query_range_agg_i64(buf=bl, meta=ml, col_v=0, lo=15, hi=39)\n"
        "    rg_0 = query_range_agg_i64(buf=bz, meta=mz, col_v=0, lo=100, hi=200)\n"
        "    fa_z = query_filter_agg_i64(buf=bz, meta=mz, col_k=0, eq_k=25, col_v=1, gt_v=2500)\n"
        "    fa_l = query_filter_agg_i64(buf=bl, meta=ml, col_k=0, eq_k=25, col_v=1, gt_v=2500)\n"
        "    bm_ok = _verify_all_bitmaps(bz, mz, n)\n"
        "    eq_ok = 1 if (mm_z.min_val == mm_l.min_val and mm_z.max_val == mm_l.max_val and rg_z.count == rg_l.count and rg_z.total == rg_l.total and fa_z.count == fa_l.count and fa_z.total == fa_l.total and rg_0.count == 0) else 0\n"
        "    fs_munmap_ro(bz)\n"
        "    fs_munmap_ro(bl)\n"
        f"    table_from_csv_compressed_dict_i64(csv_path=\"{csv_path}\", out_path=\"{stream_path}\", col_str=1, col_i64=2, delim=44)\n"
        f"    bs = fs_mmap_ro(\"{stream_path}\")\n"
        "    ms = table_read_meta(bs)\n"
        "    s_has = 1 if table_has_zone_map(bs, ms, 1) else 0\n"
        "    s_mm = query_minmax_i64(bs, ms, 1)\n"
        "    fs_munmap_ro(bs)\n"
        "    print(f\"{has_z} {nb} {st_eq.pruned_blocks} {st_eq.all_pass_blocks} {st_rg.pruned_blocks} {st_rg.all_pass_blocks} {st_rg.scanned_blocks} {bm_ok} {eq_ok} {mm_z.min_val} {mm_z.max_val} {fa_z.count} {s_has} {s_mm.min_val} {s_mm.max_val}\")\n"
        "    return 0\n"
    )

    out_fast = _assert_dual_parity(pac_mini_env, tmp_path, "stage23_zm", src)
    py_bin = tmp_path / "bin_s23_zm_py"
    compile_pa(str(tmp_path / "stage23_zm.pa"), str(py_bin))
    r_py = subprocess.run([str(py_bin)], capture_output=True, text=True, check=True, timeout=15)
    assert r_py.stdout == out_fast, f"Fast vs Python mismatch:\nFast: {out_fast}\nPy: {r_py.stdout}"
    parts = out_fast.strip().split()
    assert int(parts[0]) == 1 and int(parts[1]) == 4
    # PRED_EQ 25: blocks 0,1,3 pruned (3), block 2 all-pass (1)
    assert int(parts[2]) == 3 and int(parts[3]) == 1
    # RANGE [15, 39]: block 0 pruned (1), blocks 2 & 3 all-pass (2), block 1 scanned (1)
    assert int(parts[4]) == 1 and int(parts[5]) == 2 and int(parts[6]) == 1
    assert int(parts[7]) == 1 and int(parts[8]) == 1
    assert int(parts[9]) == 1000 and int(parts[10]) == 4499
    assert int(parts[11]) == 65536
    assert int(parts[12]) == 1
    assert int(parts[13]) == ts_min + 1 and int(parts[14]) == ts_max



