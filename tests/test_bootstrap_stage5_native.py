"""Stage 4c & Stage 5 tests: pac_mini full CLI (build/run/test/sig/init), `pac --native` integration, and Python vs self-hosted differential parity."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from pa_lang.build import compile_pa
from pa_lang.native_backend import has_paw_dependency, needs_python_backend

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="pac_mini POSIX linker / shebang PA_IR2OBJ targets POSIX (Linux/macOS)",
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PAC_MINI_PA = REPO_ROOT / "bootstrap" / "pac_mini.pa"
RUNTIME_CORE_C = REPO_ROOT / "pa_lang" / "runtime_core.c"
RUNTIME_STDLIB_C = REPO_ROOT / "pa_lang" / "runtime_stdlib.c"
STDLIB_DIR = REPO_ROOT / "pa_lang" / "stdlib"


@pytest.fixture(scope="module")
def stage5_gen2_compiler(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Build Gen 1 -> Gen 2 self-hosted pac_mini binary for Stage 4c/5 tests."""
    work = tmp_path_factory.mktemp("stage5_native")
    ir2obj = work / "ir2obj.py"
    ir2obj.write_text(
        f"#!{sys.executable}\n"
        "import sys, llvmlite.binding as llvm\n"
        "llvm.initialize_native_target()\n"
        "llvm.initialize_native_asmprinter()\n"
        "mod = llvm.parse_assembly(open(sys.argv[1], encoding='utf-8').read())\n"
        "mod.verify()\n"
        "tm = llvm.Target.from_default_triple().create_target_machine(opt=2, reloc='pic')\n"
        "open(sys.argv[2], 'wb').write(tm.emit_object(mod))\n",
        encoding="utf-8",
    )
    ir2obj.chmod(ir2obj.stat().st_mode | stat.S_IXUSR)

    gen1 = Path(compile_pa(str(PAC_MINI_PA), out=str(work / "pac_mini_g1"), mode="prod"))
    gen2 = work / "pac_mini_g2"
    res = subprocess.run(
        [
            str(gen1),
            "build",
            "--mode",
            "prod",
            str(PAC_MINI_PA),
            "-o",
            str(gen2),
            "--ir2obj",
            str(ir2obj),
            "--runtime",
            str(RUNTIME_CORE_C),
            "--stdlib-rt",
            str(RUNTIME_STDLIB_C),
            "--stdlib",
            str(STDLIB_DIR),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Gen1 -> Gen2 build failed:\n{res.stderr}"
    return gen2, ir2obj


def test_stage4c_pac_mini_init_run_test_sig_version(
    stage5_gen2_compiler: tuple[Path, Path], tmp_path: Path
) -> None:
    """Gen 2 pac_mini supports --version, init, run (with `--` args), test, and sig (--json)."""
    gen2, ir2obj = stage5_gen2_compiler
    tc = [
        "--ir2obj",
        str(ir2obj),
        "--runtime",
        str(RUNTIME_CORE_C),
        "--stdlib-rt",
        str(RUNTIME_STDLIB_C),
        "--stdlib",
        str(STDLIB_DIR),
    ]

    # 1. --version
    v = subprocess.run([str(gen2), "--version"], capture_output=True, text=True, check=True)
    assert "pac_mini 0.2.0" in v.stdout

    # 2. init + run starter project
    proj = tmp_path / "starter_app"
    ini = subprocess.run([str(gen2), "init", str(proj)], capture_output=True, text=True, check=True)
    assert (proj / "main.pa").is_file()
    assert (proj / ".gitignore").is_file()
    assert "created" in ini.stdout

    run1 = subprocess.run([str(gen2), "run", *tc, str(proj / "main.pa")], capture_output=True, text=True, check=True)
    assert run1.stdout.strip() == "Hello from Pa! 42"
    # Temp build artifacts cleaned up
    assert not (proj / "main.pa.__pac_run").exists()

    # 3. run with `--` program arguments
    echo_pa = tmp_path / "echo_args.pa"
    echo_pa.write_text(
        "from libpa.cli import cli_arg, cli_argc\n\n"
        "def main() -> int:\n"
        "    print(cli_argc() - 1, cli_arg(1), cli_arg(2))\n"
        "    return 0\n",
        encoding="utf-8",
    )
    run2 = subprocess.run(
        [str(gen2), "run", "--mode", "dev", *tc, str(echo_pa), "--", "hello", "world"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert run2.stdout.strip() == "2 hello world"

    # 4. test subcommand (passing + failing test_*)
    test_ok = tmp_path / "unit_ok.pa"
    test_ok.write_text(
        "def test_add() -> int:\n"
        "    return 0 if (2 + 2 == 4) else 1\n\n"
        "def test_flag() -> bool:\n"
        "    return 10 > 3\n\n"
        "def test_void() -> void:\n"
        "    x = 1 + 1\n",
        encoding="utf-8",
    )
    t_res = subprocess.run([str(gen2), "test", *tc, str(test_ok)], capture_output=True, text=True, check=True)
    assert "PASS test_add" in t_res.stdout
    assert "PASS test_flag" in t_res.stdout
    assert "PASS test_void" in t_res.stdout
    assert "Summary: 3 passed, 0 failed" in t_res.stdout

    test_fail = tmp_path / "unit_fail.pa"
    test_fail.write_text(
        "def test_bad() -> bool:\n"
        "    return False\n",
        encoding="utf-8",
    )
    tf_res = subprocess.run([str(gen2), "test", *tc, str(test_fail)], capture_output=True, text=True, check=False)
    assert tf_res.returncode == 1
    assert "FAIL test_bad" in tf_res.stdout
    assert "Summary: 0 passed, 1 failed" in tf_res.stdout

    # 5. sig plain + --json
    sig_plain = subprocess.run(
        [str(gen2), "sig", "--stdlib", str(STDLIB_DIR), "libpa.arena"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "def arena_new(cap) -> Arena" in sig_plain.stdout

    sig_json = subprocess.run(
        [str(gen2), "sig", "--json", "--stdlib", str(STDLIB_DIR), str(proj / "main.pa")],
        capture_output=True,
        text=True,
        check=True,
    )
    syms = json.loads(sig_json.stdout)
    assert [s["name"] for s in syms] == ["add", "main"]


def test_stage5_pac_cli_native_integration_and_paw_fallback(
    stage5_gen2_compiler: tuple[Path, Path], tmp_path: Path
) -> None:
    """`pac --native` routes check/build/run/sig/test/init through pac_mini and auto-falls back on .paw."""
    gen2, _ = stage5_gen2_compiler
    env = dict(os.environ)
    env["PA_NATIVE_BIN"] = str(gen2)

    # .paw dependency detection works on real repository examples
    assert has_paw_dependency(str(REPO_ROOT / "examples" / "pipeline_demo" / "main.pa")) is True
    assert has_paw_dependency(str(REPO_ROOT / "examples" / "raytracer" / "main.pa")) is True
    assert has_paw_dependency(str(REPO_ROOT / "examples" / "hover_demo" / "main.pa")) is False

    # `pac init` + `pac check --native` + `pac build --native` + `pac run --native` + `pac sig --native`
    app_dir = tmp_path / "cli_app"
    r_init = subprocess.run([sys.executable, "-m", "pa_lang.cli", "init", str(app_dir)], env=env, capture_output=True, text=True, check=True)
    assert "created" in r_init.stdout

    main_pa = app_dir / "main.pa"
    r_chk = subprocess.run([sys.executable, "-m", "pa_lang.cli", "check", "--native", str(main_pa)], env=env, capture_output=True, text=True, check=True)
    assert r_chk.returncode == 0

    out_bin = tmp_path / "cli_app_bin"
    r_bld = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "build", "--native", "--mode", "prod", str(main_pa), "-o", str(out_bin)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert str(out_bin) in r_bld.stdout
    assert subprocess.run([str(out_bin)], capture_output=True, text=True, check=True).stdout.strip() == "Hello from Pa! 42"

    r_run = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "run", "--native", str(main_pa)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert r_run.stdout.strip() == "Hello from Pa! 42"

    r_sig = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "sig", "--native", "libpa.arena"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "def arena_new(cap) -> Arena" in r_sig.stdout


@pytest.mark.parametrize(
    "case_name,source",
    [
        (
            "hover_demo_example",
            (REPO_ROOT / "examples" / "hover_demo" / "main.pa").read_text(encoding="utf-8"),
        ),
        (
            "raii_struct_and_maps",
            "from libpa.map import map_str_int, map_str_float\n"
            "from libpa.string import sb_new, sb_push, sb_to_str\n\n"
            "@struct\n"
            "class Bag:\n"
            "    nums: Vec[int]\n"
            "    label: String\n"
            "    counts: Map[str_view, int]\n\n"
            "def make_bag() -> Bag:\n"
            "    sb = sb_new(16)\n"
            '    sb_push(mut(sb), "pa-v0.2")\n'
            "    b = Bag(nums=[], label=sb_to_str(sb), counts=map_str_int())\n"
            '    b.counts.set("a", 7)\n'
            '    b.counts.set("b", 13)\n'
            "    for i in range(1, 6):\n"
            "        b.nums.append(i * i)\n"
            "    return b\n\n"
            "def main() -> int:\n"
            "    b = make_bag()\n"
            "    s = 0\n"
            "    for v in b.nums:\n"
            "        s = s + v\n"
            "    mf = map_str_float()\n"
            '    mf.set("k", 2.5)\n'
            '    print(b.label, s, b.counts.get("a", 0) + b.counts.get("b", 0), int(mf.get("k", 0.0) * 10.0))\n'
            "    return 0\n",
        ),
        (
            "parallel_math_and_simd",
            "def main() -> int:\n"
            "    n = 64\n"
            "    a = [0.0] * n\n"
            "    b = [0.0] * n\n"
            "    for i in parallel(n):\n"
            "        a[i] = float(i + 1) * 0.5\n"
            "        b[i] = 2.0\n"
            "    d = dot(a, b)\n"
            "    q = l2_sq(a, b)\n"
            "    print(int(round(d)), int(round(sqrt(q) * 100.0)), int(floor(3.9)), int(ceil(3.1)))\n"
            "    return 0\n",
        ),
        (
            "stdlib_json_csv_hash_vec_stats",
            "from libpa.bytes import as_bytes, base64_encode\n"
            "from libpa.csv import csv_field, csv_parse, csv_rows\n"
            "from libpa.hash import sha256_hex\n"
            "from libpa.json import json_get, json_i64, json_parse, json_root\n"
            "from libpa.stats import mean\n"
            "from libpa.vec import sort_i64\n\n"
            "def main() -> int:\n"
            '    doc = json_parse("{\\"x\\":42}")\n'
            '    x = json_i64(doc, json_get(doc, json_root(doc), "x"))\n'
            '    cd = csv_parse("k,v\\none,1\\n")\n'
            "    arr = [5, 1, 4, 2, 3]\n"
            "    sort_i64(mut(arr))\n"
            "    fs = [1.0, 2.0, 3.0, 4.0]\n"
            '    b64 = base64_encode(as_bytes("pa"))\n'
            '    hx = sha256_hex(as_bytes("pa"))\n'
            "    print(x, csv_rows(cd), csv_field(cd, 1, 0), arr[0], arr[4], int(mean(fs) * 10.0), b64, hx[0:12])\n"
            "    return 0\n",
        ),
    ],
)
def test_stage5_differential_parity_python_vs_selfhosted(
    stage5_gen2_compiler: tuple[Path, Path], tmp_path: Path, case_name: str, source: str
) -> None:
    """Compile and execute each corpus program with BOTH Python `pac` and Gen 2 `pac --native`; outputs must match bit-for-bit."""
    gen2, _ = stage5_gen2_compiler
    env = dict(os.environ)
    env["PA_NATIVE_BIN"] = str(gen2)

    src_pa = tmp_path / f"{case_name}.pa"
    src_pa.write_text(source, encoding="utf-8")

    bin_py = tmp_path / f"{case_name}_py"
    bin_nat = tmp_path / f"{case_name}_nat"

    r_py_b = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "build", "--python-backend", "--mode", "prod", str(src_pa), "-o", str(bin_py)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_py_b.returncode == 0, f"Python pac build failed for {case_name}:\n{r_py_b.stderr}"

    r_nat_b = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "build", "--native", "--mode", "prod", str(src_pa), "-o", str(bin_nat)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_nat_b.returncode == 0, f"Native pac build failed for {case_name}:\n{r_nat_b.stderr}"

    run_py = subprocess.run([str(bin_py)], capture_output=True, text=True, check=False)
    run_nat = subprocess.run([str(bin_nat)], capture_output=True, text=True, check=False)
    assert run_py.returncode == run_nat.returncode == 0
    assert run_nat.stdout == run_py.stdout, (
        f"Differential mismatch in {case_name}:\nPython: {run_py.stdout!r}\nNative: {run_nat.stdout!r}"
    )


def test_stage5_corpus_parity_features_and_runtime_guards(
    stage5_gen2_compiler: tuple[Path, Path], tmp_path: Path
) -> None:
    """Gen 2 pac_mini matches Python pac on b'\\xHH', 0x/u64, **, Vec deep-copy, Map key_at/val_at, 3-arg range, and dev bounds/div0 faults."""
    gen2, _ = stage5_gen2_compiler
    env = dict(os.environ)
    env["PA_NATIVE_BIN"] = str(gen2)

    src_pa = tmp_path / "corpus_features.pa"
    src_pa.write_text(
        "from libpa.map import map_int_int\n\n"
        "K = 2 ** 10\n\n"
        "def main() -> int:\n"
        '    raw = b"\\x00\\x01\\xff"\n'
        "    big = u64(0xFFFFFFFFFFFFFFF0)\n"
        "    hi = (u64(1) << u64(63)) >> u64(63)\n"
        "    x = 2\n"
        "    x **= 5\n"
        '    s = "ab"\n'
        '    s += "cd"\n'
        "    ch_sum = 0\n"
        '    for ch in "abc":\n'
        "        ch_sum += int(ch)\n"
        "    a = [10, 20, 30]\n"
        "    b = a\n"
        "    b[0] = 99\n"
        "    m = map_int_int()\n"
        "    m.reserve(16)\n"
        "    for i in range(0, 10, 2):\n"
        "        m[i] = i * i\n"
        "    m_sum = 0\n"
        "    for j in range(len(m)):\n"
        "        m_sum += m.key_at(j) + m.val_at(j)\n"
        "    print(K, len(raw), int(raw[2]), big == u64(0xFFFFFFFFFFFFFFF0), hi, x, s[-3:], ch_sum, a[0], b[0], m_sum)\n"
        "    return 0\n",
        encoding="utf-8",
    )

    assert needs_python_backend(str(src_pa)) is False

    bin_py = tmp_path / "corpus_py"
    bin_nat = tmp_path / "corpus_nat"
    subprocess.run([sys.executable, "-m", "pa_lang.cli", "build", "--python-backend", "--mode", "dev", str(src_pa), "-o", str(bin_py)], check=True)
    subprocess.run([sys.executable, "-m", "pa_lang.cli", "build", "--native", "--mode", "dev", str(src_pa), "-o", str(bin_nat)], env=env, check=True)
    out_py = subprocess.run([str(bin_py)], capture_output=True, text=True, check=True).stdout
    out_nat = subprocess.run([str(bin_nat)], capture_output=True, text=True, check=True).stdout
    assert out_nat == out_py
    assert out_nat.strip() == "1024 3 255 True 1 32 bcd 294 10 99 140"

    # Runtime ZeroDivisionError and dev-mode IndexError faults exit cleanly with code 70 (no SIGFPE/SIGSEGV)
    div0_pa = tmp_path / "div0.pa"
    div0_pa.write_text("def f(d) -> int:\n    return 10 // d\n\ndef main() -> int:\n    return f(0)\n", encoding="utf-8")
    div0_bin = tmp_path / "div0_nat"
    subprocess.run([sys.executable, "-m", "pa_lang.cli", "build", "--native", "--mode", "dev", str(div0_pa), "-o", str(div0_bin)], env=env, check=True)
    r_div0 = subprocess.run([str(div0_bin)], capture_output=True, text=True, check=False)
    assert r_div0.returncode == 70 and "ZeroDivisionError" in r_div0.stderr

    oob_pa = tmp_path / "oob.pa"
    oob_pa.write_text("def main() -> int:\n    xs = [1, 2]\n    return xs[9]\n", encoding="utf-8")
    oob_bin = tmp_path / "oob_nat"
    subprocess.run([sys.executable, "-m", "pa_lang.cli", "build", "--native", "--mode", "dev", str(oob_pa), "-o", str(oob_bin)], env=env, check=True)
    r_oob = subprocess.run([str(oob_bin)], capture_output=True, text=True, check=False)
    assert r_oob.returncode == 70 and "IndexError" in r_oob.stderr


def test_stage5_default_native_and_python_backend_opt_out(
    stage5_gen2_compiler: tuple[Path, Path], tmp_path: Path
) -> None:
    """Plain `pac build/run/check/sig` defaults to self-hosted native; `--python-backend` / `PA_NATIVE=0` opts out."""
    gen2, _ = stage5_gen2_compiler
    env = dict(os.environ)
    env["PA_NATIVE_BIN"] = str(gen2)
    env.pop("PA_NATIVE", None)

    src_pa = tmp_path / "default_nat.pa"
    src_pa.write_text(
        "def sq(x) -> int:\n    return x * x\n\ndef main() -> int:\n    print(sq(7))\n    return 0\n",
        encoding="utf-8",
    )

    # 1. Default `pac build --emit-ir` (no --native, no PA_NATIVE) emits pac_mini IR
    r_def = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "build", "--emit-ir", str(src_pa)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "pac_mini" in r_def.stdout

    # 2. `--python-backend` opts out to the Python compiler backend
    r_py_flag = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "build", "--python-backend", "--emit-ir", str(src_pa)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "pac_mini" not in r_py_flag.stdout and "pa_user_main" in r_py_flag.stdout

    # 3. `PA_NATIVE=0` opts out to the Python compiler backend
    env_off = dict(env, PA_NATIVE="0")
    r_env_off = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "build", "--emit-ir", str(src_pa)],
        env=env_off,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "pac_mini" not in r_env_off.stdout and "pa_user_main" in r_env_off.stdout

    # 4. Plain `pac run` / `pac check` / `pac sig` all succeed under default native mode
    r_run = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "run", str(src_pa)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert r_run.stdout.strip() == "49"
    r_chk = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "check", str(src_pa)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert r_chk.returncode == 0
    r_sig = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "sig", "libpa.arena"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "arena_new" in r_sig.stdout


def test_stage5_native_map_items_enumerate_and_rich_ai_diagnostics(
    stage5_gen2_compiler: tuple[Path, Path], tmp_path: Path
) -> None:
    """Gen 2 pac_mini compiles Map .items()/.keys()/.values()/bare-map & enumerate() loops and emits rich AI/compact diagnostics."""
    gen2, _ = stage5_gen2_compiler
    env = dict(os.environ)
    env["PA_NATIVE_BIN"] = str(gen2)

    # 1. Native Map .items() / .keys() / .values() / bare-map + enumerate(xs[, start])
    iter_pa = tmp_path / "map_enum_iter.pa"
    iter_pa.write_text(
        "from libpa.map import map_int_float, map_str_int\n\n"
        "def main() -> int:\n"
        "    ms = map_str_int()\n"
        '    ms["a"] = 10\n'
        '    ms["bb"] = 20\n'
        '    ms["ccc"] = 30\n'
        "    klen_sum = 0\n"
        "    v_sum = 0\n"
        "    for k, v in ms.items():\n"
        "        klen_sum += len(k)\n"
        "        v_sum += v\n"
        "    bare_klen = 0\n"
        "    for k2 in ms:\n"
        "        bare_klen += len(k2)\n"
        "    keys_len = 0\n"
        "    for k3 in ms.keys():\n"
        "        keys_len += len(k3)\n"
        "    vals_sum = 0\n"
        "    for v2 in ms.values():\n"
        "        vals_sum += v2\n"
        "    mf = map_int_float()\n"
        "    mf[2] = 1.5\n"
        "    mf[4] = 2.5\n"
        "    f_acc = 0.0\n"
        "    for ik, fv in mf.items():\n"
        "        f_acc += float(ik) * fv\n"
        "    xs = [100, 200, 300]\n"
        "    e_sum = 0\n"
        "    for idx, val in enumerate(xs):\n"
        "        e_sum += idx * val\n"
        "    s_acc = 0\n"
        '    for pos, ch in enumerate("ab", 10):\n'
        "        s_acc += pos + int(ch)\n"
        "    print(klen_sum, v_sum, bare_klen, keys_len, vals_sum, int(f_acc), e_sum, s_acc)\n"
        "    return 0\n",
        encoding="utf-8",
    )
    assert needs_python_backend(str(iter_pa)) is False

    r_run = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "run", "--native", str(iter_pa)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    # klen=1+2+3=6, v=60, bare=6, keys=6, vals=60, f_acc=2*1.5+4*2.5=13, e_sum=0*100+1*200+2*300=800, s_acc=(10+97)+(11+98)=216
    assert r_run.stdout.strip() == "6 60 6 6 60 13 800 216"

    # 2. Native rich --compact & --ai-diagnostic tickets (with root-cause priority & rule_doc)
    bad_pa = tmp_path / "bad_diag.pa"
    bad_pa.write_text(
        "import math\n\n"
        "def f(xs) -> int:\n"
        "    return xs[-1]\n",
        encoding="utf-8",
    )
    # Direct standalone pac_mini --compact defaults to --max-tickets 1 and picks upstream PA_E001 over PA_E073
    r_comp = subprocess.run(
        [str(gen2), "check", "--compact", str(bad_pa)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_comp.returncode == 1
    comp_items = json.loads(r_comp.stdout)
    assert len(comp_items) == 1
    assert comp_items[0]["code"] == "PA_E001"
    assert comp_items[0]["rule_doc"] == "skills/rules/PA_E001_host_isolation.md"
    assert len(comp_items[0]["summary"]) > 10

    # Standalone pac_mini --ai-diagnostic returns full structured tickets for all diagnostics
    r_ai = subprocess.run(
        [str(gen2), "check", "--ai-diagnostic", str(bad_pa)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_ai.returncode == 1
    ai_items = json.loads(r_ai.stdout)
    assert {t["code"] for t in ai_items} == {"PA_E001", "PA_E073"}
    assert all("location" in t and "repair_plan" in t and "category" in t for t in ai_items)

    # CLI `pac check --native --ai-diagnostic --compact` matches compact schema
    r_cli = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "check", "--native", "--ai-diagnostic", "--compact", str(bad_pa)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_cli.returncode == 1
    cli_items = json.loads(r_cli.stdout)
    assert len(cli_items) == 1 and cli_items[0]["code"] == "PA_E001" and "rule_doc" in cli_items[0]

    # 3. Default `pac sig --json` runs natively via pac_mini and emits [{"module", "symbols"}]
    r_sig_j = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "sig", "--json", str(iter_pa)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    sig_payload = json.loads(r_sig_j.stdout)
    assert len(sig_payload) == 1 and sig_payload[0]["module"] == "map_enum_iter"
    assert [s["name"] for s in sig_payload[0]["symbols"]] == ["main"]


def test_stage5_standalone_out_of_repo_bundle(
    stage5_gen2_compiler: tuple[Path, Path], tmp_path: Path
) -> None:
    """Standalone `bin/pac_mini` + `share/pa/` runs from an unrelated CWD with zero --runtime/--stdlib flags."""
    gen2, ir2obj = stage5_gen2_compiler
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    from build_standalone_pac import stage_standalone_prefix

    prefix = tmp_path / "standalone_prefix"
    standalone_bin = stage_standalone_prefix(prefix, pac_mini_bin=gen2)

    work = tmp_path / "unrelated_cwd"
    work.mkdir()

    env = {
        "PATH": f"{prefix / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}",
        "HOME": str(tmp_path),
        "PA_IR2OBJ": str(ir2obj),
    }

    # Invoked via bare `pac_mini` on PATH from unrelated CWD, ZERO --runtime/--stdlib flags
    r_ver = subprocess.run(["pac_mini", "--version"], cwd=work, env=env, capture_output=True, text=True, check=True)
    assert "pac_mini 0.2.0" in r_ver.stdout

    r_sig = subprocess.run(["pac_mini", "sig", "libpa.arena"], cwd=work, env=env, capture_output=True, text=True, check=True)
    assert "def arena_new(cap) -> Arena" in r_sig.stdout

    # Run a program using bundled libpa.map + libpa.json from unrelated CWD with zero path flags
    app = work / "standalone_app.pa"
    app.write_text(
        "from libpa.json import jw_begin_obj, jw_end_obj, jw_int_field, jw_new, jw_view\n"
        "from libpa.map import map_str_int\n\n"
        "def main() -> int:\n"
        "    m = map_str_int()\n"
        '    m["ok"] = 42\n'
        "    jw = jw_new(64)\n"
        "    jw_begin_obj(mut(jw))\n"
        '    jw_int_field(mut(jw), "ans", m["ok"])\n'
        "    jw_end_obj(mut(jw))\n"
        "    print(jw_view(jw))\n"
        "    return 0\n",
        encoding="utf-8",
    )
    r_run = subprocess.run(
        [str(standalone_bin), "run", "--mode", "prod", str(app)],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(r_run.stdout.strip()) == {"ans": 42}




