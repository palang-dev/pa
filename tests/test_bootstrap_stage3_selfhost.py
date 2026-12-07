"""Stage 3 Bootstrap tests: multi-module, libpa.*, Owned @struct RAII, and 3-generation fixed-point self-hosting."""

from __future__ import annotations

import hashlib
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from pa_lang.build import compile_pa

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="pac_mini POSIX linker / shebang PA_IR2OBJ targets POSIX (Linux/macOS)",
)

REPO_ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP_DIR = REPO_ROOT / "bootstrap"
PAC_MINI_PA = BOOTSTRAP_DIR / "pac_mini.pa"
PAC_PARSE_PA = BOOTSTRAP_DIR / "pac_parse.pa"
PAC_CHECK_PA = BOOTSTRAP_DIR / "pac_check.pa"
RUNTIME_CORE_C = REPO_ROOT / "pa_lang" / "runtime_core.c"
RUNTIME_STDLIB_C = REPO_ROOT / "pa_lang" / "runtime_stdlib.c"
STDLIB_DIR = REPO_ROOT / "pa_lang" / "stdlib"


@pytest.fixture(scope="module")
def stage3_env(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, Path]:
    """Build Stage 3 Gen 1 `pac_mini` once and create an llvmlite `.ll -> .o` helper."""
    work = tmp_path_factory.mktemp("stage3_selfhost")
    gen1_bin = Path(compile_pa(str(PAC_MINI_PA), out=str(work / "pac_mini_gen1"), mode="prod"))
    assert gen1_bin.is_file()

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
    return gen1_bin, ir2obj, work


def _mini_build(compiler_bin: Path, ir2obj: Path, src_pa: Path, out_exe: Path) -> None:
    res = subprocess.run(
        [
            str(compiler_bin),
            str(src_pa),
            "-o",
            str(out_exe),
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
    assert res.returncode == 0, f"{compiler_bin.name} failed building {src_pa.name}:\n{res.stderr}"
    assert out_exe.is_file()


def test_stage3_multimodule_libpa_and_owned_struct_raii(
    stage3_env: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    gen1_bin, ir2obj, _ = stage3_env
    (tmp_path / "helper_mod.pa").write_text(
        "from libpa.map import map_str_int\n"
        "from libpa.string import sb_new, sb_push, sb_push_int, sb_to_str\n\n"
        "MAGIC_OFFSET = 40\n\n"
        "@struct\n"
        "class Item:\n"
        "    id: int32\n"
        "    score: int32\n\n"
        "@struct\n"
        "class Store:\n"
        "    items: Vec[Item]\n"
        "    index: Map[str_view, int]\n"
        "    label: String\n\n"
        "def make_store(name) -> Store:\n"
        "    sb = sb_new(32)\n"
        "    sb_push(mut(sb), name)\n"
        "    sb_push(mut(sb), \"#\")\n"
        "    sb_push_int(mut(sb), MAGIC_OFFSET + 2)\n"
        "    return Store(items=[], index=map_str_int(), label=sb_to_str(sb))\n\n"
        "def add_item(st, key, id_v, sc_v) -> void:\n"
        "    idx = len(st.items)\n"
        "    st.items.append(Item(id=int32(id_v), score=int32(sc_v)))\n"
        "    st.index.set(key, idx)\n",
        encoding="utf-8",
    )
    entry_pa = tmp_path / "app.pa"
    entry_pa.write_text(
        "from helper_mod import MAGIC_OFFSET, add_item, make_store\n\n"
        "def main() -> int:\n"
        "    st = make_store(\"pa\")\n"
        "    add_item(mut(st), \"alpha\", 1, 10)\n"
        "    add_item(mut(st), \"beta\", 2, 25)\n"
        "    tot = 0\n"
        "    for it in st.items:\n"
        "        tot += int(it.score)\n"
        "    has_b = st.index.has(\"beta\")\n"
        "    b_idx = st.index[\"beta\"]\n"
        "    tag = st.label[0:2]\n"
        "    print(st.label, tag == \"pa\", tot + MAGIC_OFFSET, has_b, int(st.items[b_idx].id))\n"
        "    return 0\n",
        encoding="utf-8",
    )

    mini_exe = tmp_path / "app_mini"
    _mini_build(gen1_bin, ir2obj, entry_pa, mini_exe)
    py_exe = Path(compile_pa(str(entry_pa), out=str(tmp_path / "app_py"), mode="prod"))

    r_mini = subprocess.run([str(mini_exe)], capture_output=True, text=True, check=True)
    r_py = subprocess.run([str(py_exe)], capture_output=True, text=True, check=True)
    assert r_mini.stdout == r_py.stdout
    assert r_mini.stdout.strip() == "pa#42 True 75 True 2"


def test_stage3_self_compile_pac_parse_and_pac_check_parity(
    stage3_env: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    gen1_bin, ir2obj, _ = stage3_env
    sample_files = [str(p) for p in sorted(BOOTSTRAP_DIR.glob("*.pa"))]

    # 1. Self-compiled pac_parse vs Python-compiled pac_parse
    self_parse = tmp_path / "self_pac_parse"
    py_parse = Path(compile_pa(str(PAC_PARSE_PA), out=str(tmp_path / "py_pac_parse"), mode="prod"))
    _mini_build(gen1_bin, ir2obj, PAC_PARSE_PA, self_parse)

    r_self_p = subprocess.run([str(self_parse), *sample_files], capture_output=True, text=True, check=True)
    r_py_p = subprocess.run([str(py_parse), *sample_files], capture_output=True, text=True, check=True)
    assert r_self_p.stdout == r_py_p.stdout

    # 2. Self-compiled pac_check vs Python-compiled pac_check
    self_check = tmp_path / "self_pac_check"
    py_check = Path(compile_pa(str(PAC_CHECK_PA), out=str(tmp_path / "py_pac_check"), mode="prod"))
    _mini_build(gen1_bin, ir2obj, PAC_CHECK_PA, self_check)

    r_self_c = subprocess.run([str(self_check), *sample_files], capture_output=True, text=True, check=True)
    r_py_c = subprocess.run([str(py_check), *sample_files], capture_output=True, text=True, check=True)
    assert r_self_c.stdout == r_py_c.stdout


def test_stage3_three_generation_fixed_point_self_hosting(
    stage3_env: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    """Gen1 (Python-built) -> Gen2 (self-built) -> Gen3 (Gen2-built): assert exact IR & binary fixed point."""
    gen1_bin, ir2obj, _ = stage3_env
    gen2_bin = tmp_path / "pac_mini_gen2"
    gen3_bin = tmp_path / "pac_mini_gen3"
    gen2_ir = tmp_path / "gen2.ll"
    gen3_ir = tmp_path / "gen3.ll"

    # Gen 1 compiles pac_mini.pa (all 12 modules) -> Gen 2
    _mini_build(gen1_bin, ir2obj, PAC_MINI_PA, gen2_bin)
    # Gen 2 compiles pac_mini.pa -> Gen 3
    _mini_build(gen2_bin, ir2obj, PAC_MINI_PA, gen3_bin)

    # Emit IR of pac_mini.pa from both Gen 2 and Gen 3
    for comp, out_ll in ((gen2_bin, gen2_ir), (gen3_bin, gen3_ir)):
        r = subprocess.run(
            [str(comp), "--emit-ir", str(PAC_MINI_PA), "-o", str(out_ll), "--stdlib", str(STDLIB_DIR)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert r.returncode == 0, r.stderr

    # 1. Exact byte-for-byte LLVM IR fixed point
    ir2_bytes = gen2_ir.read_bytes()
    ir3_bytes = gen3_ir.read_bytes()
    assert len(ir2_bytes) > 1_000_000
    assert ir2_bytes == ir3_bytes

    # 2. Exact bit-for-bit native executable fixed point on Linux
    if sys.platform.startswith("linux"):
        h2 = hashlib.sha256(gen2_bin.read_bytes()).hexdigest()
        h3 = hashlib.sha256(gen3_bin.read_bytes()).hexdigest()
        assert h2 == h3, f"Gen2 ({h2}) != Gen3 ({h3})"
        ldd = subprocess.run(["ldd", str(gen3_bin)], capture_output=True, text=True, check=True)
        assert "libpython" not in ldd.stdout.lower()

    # 3. Gen 3 can compile and execute a user Pa program end-to-end
    hello_pa = tmp_path / "hello_gen3.pa"
    hello_pa.write_text(
        "def fib(n) -> int:\n"
        "    if n <= 1:\n"
        "        return n\n"
        "    return fib(n - 1) + fib(n - 2)\n\n"
        "def main() -> int:\n"
        "    print(\"gen3:\", fib(11))\n"
        "    return 0\n",
        encoding="utf-8",
    )
    hello_exe = tmp_path / "hello_gen3"
    _mini_build(gen3_bin, ir2obj, hello_pa, hello_exe)
    run_hello = subprocess.run([str(hello_exe)], capture_output=True, text=True, check=True)
    assert run_hello.stdout.strip() == "gen3: 89"
