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


