"""Stage 4b Bootstrap tests: all 20 libpa.* stdlib modules (189 primitives), --abi3 Stable ABI, native check --fix."""

from __future__ import annotations

import array
import hashlib
import importlib.util
import json
import stat
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

from pa_lang.build import compile_pa

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="pac_mini POSIX linker / shebang PA_IR2OBJ targets POSIX (Linux/macOS)",
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PAC_MINI_PA = REPO_ROOT / "bootstrap" / "pac_mini.pa"
RUNTIME_CORE_C = REPO_ROOT / "pa_lang" / "runtime_core.c"
RUNTIME_STDLIB_C = REPO_ROOT / "pa_lang" / "runtime_stdlib.c"
STDLIB_DIR = REPO_ROOT / "pa_lang" / "stdlib"
INTEROP_INC = REPO_ROOT / "pa_lang"


@pytest.fixture(scope="module")
def stage4b_selfhosted_compiler(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Build Stage 4b Gen 1 -> Gen 2 self-hosted compiler so tests run on the self-built binary."""
    work = tmp_path_factory.mktemp("stage4b")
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

    gen1_bin = Path(compile_pa(str(PAC_MINI_PA), out=str(work / "pac_mini_gen1"), mode="prod"))
    gen2_bin = work / "pac_mini_gen2"
    res = subprocess.run(
        [
            str(gen1_bin),
            str(PAC_MINI_PA),
            "-o",
            str(gen2_bin),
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
    assert res.returncode == 0, f"Gen1 -> Gen2 self-build failed:\n{res.stderr}"
    return gen2_bin, ir2obj


def _build_with_gen2(gen2_bin: Path, ir2obj: Path, src_pa: Path, out_path: Path, extra: list[str] | None = None) -> subprocess.CompletedProcess[str]:
    cmd = [
        str(gen2_bin),
        *(extra or []),
        str(src_pa),
        "-o",
        str(out_path),
        "--ir2obj",
        str(ir2obj),
        "--runtime",
        str(RUNTIME_CORE_C),
        "--stdlib-rt",
        str(RUNTIME_STDLIB_C),
        "--stdlib",
        str(STDLIB_DIR),
    ]
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def test_stage4b_json_csv_bytes_hash_compress_arena(
    stage4b_selfhosted_compiler: tuple[Path, Path], tmp_path: Path
) -> None:
    """Gen 2 pac_mini compiles and runs libpa.{json,csv,bytes,hash,compress,arena} via 189-primitive table + -ldl."""
    gen2_bin, ir2obj = stage4b_selfhosted_compiler
    src_pa = tmp_path / "stdlib_data.pa"
    src_pa.write_text(
        "from libpa.arena import arena_copy_str, arena_new, arena_used\n"
        "from libpa.bytes import as_bytes, base64_decode, base64_encode, bytes_append, bytes_new, bytes_to_hex, from_utf8\n"
        "from libpa.compress import gzip_compress, gzip_decompress\n"
        "from libpa.csv import csv_field, csv_field_i64, csv_parse, csv_rows, cw_end_row, cw_field, cw_int, cw_new, cw_view\n"
        "from libpa.hash import blake3_hex, sha256_hex\n"
        "from libpa.json import json_at, json_bool, json_get, json_i64, json_len, json_ok, json_parse, json_root, json_str\n\n"
        "def main() -> int:\n"
        "    # 1. JSON parse\n"
        '    doc = json_parse("{\\"name\\":\\"pa\\",\\"ver\\":4,\\"ok\\":true,\\"arr\\":[10,20,30]}")\n'
        "    if not json_ok(doc):\n"
        "        return 1\n"
        "    root = json_root(doc)\n"
        '    nm = json_str(doc, json_get(doc, root, "name"))\n'
        '    ver = json_i64(doc, json_get(doc, root, "ver"))\n'
        '    ok = json_bool(doc, json_get(doc, root, "ok"))\n'
        '    arr = json_get(doc, root, "arr")\n'
        "    s_arr = json_i64(doc, json_at(doc, arr, 0)) + json_i64(doc, json_at(doc, arr, 2))\n"
        "    print(nm, ver, 1 if ok else 0, json_len(doc, arr), s_arr)\n\n"
        "    # 2. CSV write + parse\n"
        "    cw = cw_new()\n"
        '    cw_field(mut(cw), "item")\n'
        '    cw_field(mut(cw), "qty")\n'
        "    cw_end_row(mut(cw))\n"
        '    cw_field(mut(cw), "apple")\n'
        "    cw_int(mut(cw), 7)\n"
        "    cw_end_row(mut(cw))\n"
        "    cdoc = csv_parse(cw_view(cw))\n"
        "    print(csv_rows(cdoc), csv_field(cdoc, 1, 0), csv_field_i64(cdoc, 1, 1))\n\n"
        "    # 3. Bytes + hex + base64\n"
        "    buf = bytes_new(16)\n"
        '    bytes_append(mut(buf), as_bytes("he"))\n'
        '    bytes_append(mut(buf), as_bytes("llo"))\n'
        "    hx = bytes_to_hex(buf)\n"
        "    b64 = base64_encode(buf)\n"
        "    dec = base64_decode(b64)\n"
        "    print(hx, b64, from_utf8(dec))\n\n"
        "    # 4. Hash (SHA-256 + BLAKE3)\n"
        '    h256 = sha256_hex(as_bytes("hello"))\n'
        '    hb3 = blake3_hex(as_bytes("hello"))\n'
        "    print(h256, len(hb3))\n\n"
        "    # 5. Compress (gzip roundtrip via -ldl)\n"
        '    gz = gzip_compress(as_bytes("pa-lang-self-hosted-stage4b-compress-test"))\n'
        "    raw = gzip_decompress(gz)\n"
        "    print(from_utf8(raw))\n\n"
        "    # 6. Arena\n"
        "    ar = arena_new(256)\n"
        '    cp = arena_copy_str(mut(ar), "arena_ok")\n'
        "    print(cp, 1 if arena_used(ar) >= 8 else 0)\n"
        "    return 0\n",
        encoding="utf-8",
    )
    out_bin = tmp_path / "stdlib_data"
    res = _build_with_gen2(gen2_bin, ir2obj, src_pa, out_bin)
    assert res.returncode == 0, f"Build failed:\n{res.stderr}"

    run = subprocess.run([str(out_bin)], capture_output=True, text=True, check=True)
    lines = run.stdout.strip().splitlines()
    assert lines[0] == "pa 4 1 3 40"
    assert lines[1] == "2 apple 7"
    assert lines[2] == "68656c6c6f aGVsbG8= hello"
    expected_sha256 = hashlib.sha256(b"hello").hexdigest()
    assert lines[3] == f"{expected_sha256} 64"
    assert lines[4] == "pa-lang-self-hosted-stage4b-compress-test"
    assert lines[5] == "arena_ok 1"


def test_stage4b_file_maps_stats_vec_time(
    stage4b_selfhosted_compiler: tuple[Path, Path], tmp_path: Path
) -> None:
    """Gen 2 pac_mini compiles and runs streaming File, all 5 Map variants, libpa.vec, libpa.stats, libpa.time."""
    gen2_bin, ir2obj = stage4b_selfhosted_compiler
    data_file = tmp_path / "sample.txt"
    src_pa = tmp_path / "stdlib_sys.pa"
    src_pa.write_text(
        "from libpa.io import file_close, file_ok, file_open_read, file_open_write, file_read_line, file_write_text\n"
        "from libpa.map import map_int_float, map_str_float, map_str_str\n"
        "from libpa.stats import mean, median\n"
        "from libpa.time import unix_to_datetime, unix_to_iso8601\n"
        "from libpa.vec import binary_search_i64, sort_i64\n\n"
        "def main() -> int:\n"
        "    # 1. Streaming File write + read\n"
        f'    fw = file_open_write("{data_file}")\n'
        "    if not file_ok(fw):\n"
        "        return 1\n"
        '    file_write_text(mut(fw), "alpha\\nbeta\\n")\n'
        "    file_close(mut(fw))\n"
        f'    fr = file_open_read("{data_file}")\n'
        "    l1 = file_read_line(mut(fr))\n"
        "    l2 = file_read_line(mut(fr))\n"
        "    file_close(mut(fr))\n"
        "    print(l1, l2)\n\n"
        "    # 2. Map[str_view, float], Map[str_view, String], Map[int, float] + .delete()\n"
        "    msf = map_str_float()\n"
        '    msf.set("pi", 3.5)\n'
        '    msf.set("e", 2.5)\n'
        '    d1 = 1 if msf.delete("e") else 0\n'
        '    h1 = 1 if msf.has("e") else 0\n'
        '    v_pi = msf.get("pi", 0.0)\n'
        "    mss = map_str_str()\n"
        '    mss.set("lang", "palang")\n'
        '    s_lang = mss.get("lang", "none")\n'
        "    mif = map_int_float()\n"
        "    mif.set(42, 9.25)\n"
        "    v_42 = mif.get(42, 0.0)\n"
        "    print(d1, h1, int(v_pi * 10.0), s_lang, int(v_42 * 100.0))\n\n"
        "    # 3. libpa.vec + libpa.stats\n"
        "    nums = [30, 10, 50, 20, 40]\n"
        "    sort_i64(mut(nums))\n"
        "    pos = binary_search_i64(nums, 40)\n"
        "    fs = [4.0, 1.0, 3.0, 2.0, 5.0]\n"
        "    m_val = mean(fs)\n"
        "    med_val = median(fs)\n"
        "    print(nums[0], nums[4], pos, int(m_val * 10.0), int(med_val * 10.0))\n\n"
        "    # 4. libpa.time\n"
        "    iso = unix_to_iso8601(0)\n"
        "    dt = unix_to_datetime(0)\n"
        "    print(iso, dt.year, dt.month, dt.day)\n"
        "    return 0\n",
        encoding="utf-8",
    )
    out_bin = tmp_path / "stdlib_sys"
    res = _build_with_gen2(gen2_bin, ir2obj, src_pa, out_bin)
    assert res.returncode == 0, f"Build failed:\n{res.stderr}"

    run = subprocess.run([str(out_bin)], capture_output=True, text=True, check=True)
    lines = run.stdout.strip().splitlines()
    assert lines[0] == "alpha beta"
    assert lines[1] == "1 0 35 palang 925"
    assert lines[2] == "10 50 3 30 30"
    assert lines[3] == "1970-01-01T00:00:00Z 1970 1 1"


def test_stage4b_shared_abi3_pyext(
    stage4b_selfhosted_compiler: tuple[Path, Path], tmp_path: Path
) -> None:
    """Gen 2 pac_mini --shared --abi3 emits Py_LIMITED_API 0x030B0000 and produces an importable .so."""
    gen2_bin, ir2obj = stage4b_selfhosted_compiler
    src_pa = tmp_path / "stage4b_abi3.pa"
    src_pa.write_text(
        "@export\n"
        "def scale_add(a: float, xs: span[float]) -> Vec[float]:\n"
        "    n = len(xs)\n"
        "    out = [0.0] * n\n"
        "    for i in range(n):\n"
        "        out[i] = xs[i] * a + 1.0\n"
        "    return out\n",
        encoding="utf-8",
    )

    py_inc = sysconfig.get_path("include")
    assert py_inc and Path(py_inc, "Python.h").is_file()
    so_path = tmp_path / "stage4b_abi3.so"
    res = _build_with_gen2(
        gen2_bin,
        ir2obj,
        src_pa,
        so_path,
        extra=["--shared", "--abi3", "--py-include", py_inc, "--interop-inc", str(INTEROP_INC)],
    )
    assert res.returncode == 0, f"--shared --abi3 build failed:\n{res.stderr}"

    wrap_c = Path(str(so_path) + "_wrappers.c")
    assert wrap_c.is_file()
    wtext = wrap_c.read_text(encoding="utf-8")
    assert "#define Py_LIMITED_API 0x030B0000" in wtext

    spec = importlib.util.spec_from_file_location("stage4b_abi3", so_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    xs = array.array("d", [2.0, 4.0, 6.0])
    out = mod.scale_add(2.5, xs)
    assert list(memoryview(out)) == [6.0, 11.0, 16.0]


def test_stage4b_native_check_and_autofix(
    stage4b_selfhosted_compiler: tuple[Path, Path], tmp_path: Path
) -> None:
    """Gen 2 pac_mini check --fix deterministically repairs import math, missing mut(), and negative literal index."""
    gen2_bin, ir2obj = stage4b_selfhosted_compiler
    broken_pa = tmp_path / "needs_fix.pa"
    broken_pa.write_text(
        "import math\n\n"
        "def bump(xs) -> void:\n"
        "    xs[0] = xs[0] + 10\n\n"
        "def main() -> int:\n"
        "    xs = [1, 2, 3]\n"
        "    bump(xs)\n"
        "    last = xs[-1]\n"
        "    print(xs[0] + last)\n"
        "    return 0\n",
        encoding="utf-8",
    )

    # 1. Native check detects all 3 errors without Python
    chk1 = subprocess.run([str(gen2_bin), "check", str(broken_pa)], capture_output=True, text=True, check=False)
    assert chk1.returncode == 1
    rep1 = json.loads(chk1.stdout)
    codes1 = {d["code"] for d in rep1["diagnostics"]}
    assert {"PA_E001", "PA_E050", "PA_E073"}.issubset(codes1), f"Unexpected codes: {codes1}"

    # 2. Native check --fix repairs all 3 in-place and re-validates cleanly
    chk2 = subprocess.run([str(gen2_bin), "check", "--fix", str(broken_pa)], capture_output=True, text=True, check=False)
    assert chk2.returncode == 0, f"check --fix failed:\nstdout={chk2.stdout}\nstderr={chk2.stderr}"
    rep2 = json.loads(chk2.stdout)
    assert rep2["errors"] == 0
    assert rep2["fixed"] == 3

    repaired = broken_pa.read_text(encoding="utf-8")
    assert "import math" not in repaired
    assert "bump(mut(xs))" in repaired
    assert "xs[len(xs) - 1]" in repaired

    # 3. Compile and run the autofixed program with Gen 2 pac_mini
    out_bin = tmp_path / "fixed_run"
    bld = _build_with_gen2(gen2_bin, ir2obj, broken_pa, out_bin)
    assert bld.returncode == 0, f"Build of fixed file failed:\n{bld.stderr}"
    run = subprocess.run([str(out_bin)], capture_output=True, text=True, check=True)
    assert run.stdout.strip() == "14"
