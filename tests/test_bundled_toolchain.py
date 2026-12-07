"""Tests for vendored pure-Python IR builder, bundled trimmed LLVM toolchain, and platform wheel gate."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from pa_lang.build import build_core, find_c_compiler
from pa_lang.doctor import check_environment
from pa_lang.toolchain import clean_ir_header_for_clang, find_bundled_toolchain

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_mock_toolchain(root: Path, *, llvm_size: int = 128) -> Path:
    exe = ".exe" if sys.platform == "win32" else ""
    obj = ".obj" if sys.platform == "win32" else ".o"
    (root / "bin").mkdir(parents=True, exist_ok=True)
    (root / "lib" / "clang" / "19" / "include").mkdir(parents=True, exist_ok=True)
    (root / "sysroot" / "include").mkdir(parents=True, exist_ok=True)
    (root / "sysroot" / "lib").mkdir(parents=True, exist_ok=True)

    llvm_bin = root / "bin" / f"llvm{exe}"
    llvm_bin.write_bytes(b"\x7fELF" + b"\0" * max(0, llvm_size - 4))
    llvm_bin.chmod(0o755)
    clang_shim = root / "bin" / f"clang{exe}"
    clang_shim.write_text('#!/bin/sh\nexec "$(dirname "$0")/llvm" clang "$@"\n', encoding="utf-8")
    clang_shim.chmod(0o755)
    lld_shim = root / "bin" / f"ld.lld{exe}"
    lld_shim.write_text('#!/bin/sh\nexec "$(dirname "$0")/llvm" ld.lld "$@"\n', encoding="utf-8")
    lld_shim.chmod(0o755)

    (root / "lib" / "clang" / "19" / "include" / "stddef.h").write_text("/* stddef */\n", encoding="utf-8")
    (root / "lib" / f"runtime_core_dev{obj}").write_bytes(b"OBJDEV")
    (root / "lib" / f"runtime_core_prod{obj}").write_bytes(b"OBJPROD")
    (root / "sysroot" / "include" / "stdio.h").write_text("/* stdio */\n", encoding="utf-8")
    (root / "sysroot" / "lib" / "crt1.o").write_bytes(b"CRT")
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "llvm_version": "19.1.7",
                "target": "X86",
                "triple": "",
                "platform": sys.platform,
                "multicall": True,
                "has_sysroot": True,
                "precompiled_core": True,
            }
        ),
        encoding="utf-8",
    )
    return root


def test_codegen_and_emit_ir_work_without_llvmlite_installed(tmp_path):
    """pa_lang.codegen + compile_pa(..., emit_ir=True) must have zero runtime dependency on llvmlite."""
    pa_file = tmp_path / "hello.pa"
    pa_file.write_text("def add(a, b) -> int:\n    return a + b\n\ndef main() -> int:\n    print(add(20, 22))\n    return 0\n")
    probe = f"""
import sys
sys.modules["llvmlite"] = None
sys.modules["llvmlite.ir"] = None
sys.modules["llvmlite.binding"] = None
from pa_lang.build import compile_pa
ir = compile_pa({str(pa_file)!r}, emit_ir=True)
assert "pa_user_main" in ir and "add" in ir
print("OK_NO_LLVMLITE")
"""
    r = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, cwd=str(REPO_ROOT))
    assert r.returncode == 0 and "OK_NO_LLVMLITE" in r.stdout, (r.stdout, r.stderr)


def test_bundled_toolchain_discovery_flags_precompiled_core_and_doctor(tmp_path, monkeypatch):
    tc_root = _make_mock_toolchain(tmp_path / "mock_tc")
    monkeypatch.setenv("PA_TOOLCHAIN_DIR", str(tc_root))
    monkeypatch.delenv("PA_CC", raising=False)
    monkeypatch.delenv("PA_DISABLE_BUNDLED_TOOLCHAIN", raising=False)

    tc = find_bundled_toolchain()
    assert tc is not None
    assert tc.has_lld is True
    assert tc.resource_dir == tc_root / "lib" / "clang" / "19"
    assert tc.sysroot_dir == tc_root / "sysroot"

    kind, cc = find_c_compiler()
    assert kind == "bundled-clang" and Path(cc).parent == tc_root / "bin"

    # Precompiled runtime_core_prod.o is reused directly without invoking C compile
    core_obj = build_core(str(tmp_path), "prod", kind, cc)
    assert Path(core_obj) == tc.precompiled_core("prod")

    # Link flags include -B <bin> and -fuse-ld=lld and -resource-dir
    lflags = tc.link_flags()
    assert "-fuse-ld=lld" in lflags
    assert any(f.startswith("-resource-dir=") for f in lflags)
    assert "-B" in lflags

    # Forced bundled sysroot wires --sysroot and -isystem
    monkeypatch.setenv("PA_USE_BUNDLED_SYSROOT", "1")
    sflags = tc.link_flags()
    assert any(f.startswith("--sysroot=") for f in sflags)
    assert "-isystem" in sflags

    # Doctor reports bundled LLVM/Clang cleanly
    rep = check_environment()
    assert any("bundled LLVM/Clang 19.1.7" in line for line in rep.lines), rep.text()


def test_clean_ir_header_for_clang():
    sample = (
        '; ModuleID = "m"\n'
        'target triple = "unknown-unknown-unknown"\n'
        'target datalayout = ""\n'
        'define i64 @"main"() {\n  ret i64 0\n}\n'
    )
    cleaned = clean_ir_header_for_clang(sample)
    assert "unknown-unknown-unknown" not in cleaned
    assert 'target datalayout = ""' not in cleaned
    assert 'define i64 @"main"()' in cleaned


def test_platform_wheel_bundles_toolchain_and_size_gate(tmp_path):
    """setup.py builds a py3-none-<platform> wheel containing pa_lang/_toolchain/ and check_wheel_size validates it."""
    # Create a >5MB dummy multicall binary (zeros compress tiny) so check_wheel_size validates single-binary rule
    tc_root = _make_mock_toolchain(tmp_path / "tc_for_wheel", llvm_size=6 * 1024 * 1024)
    out_dir = tmp_path / "dist"
    env = dict(
        os.environ,
        PA_BUNDLE_TOOLCHAIN_DIR=str(tc_root),
        PA_WHEEL_PLAT_NAME="manylinux_2_28_x86_64",
    )
    import importlib.util

    out_dir.mkdir(parents=True, exist_ok=True)
    has_setuptools = importlib.util.find_spec("setuptools") is not None
    if importlib.util.find_spec("build") is not None:
        cmd = [sys.executable, "-m", "build", "--wheel", *(["--no-isolation"] if has_setuptools else []),
               "--outdir", str(out_dir), str(REPO_ROOT)]
    else:
        cmd = [sys.executable, "-m", "pip", "wheel", *(["--no-build-isolation"] if has_setuptools else []),
               "--no-deps", "--wheel-dir", str(out_dir), str(REPO_ROOT)]
    r = subprocess.run(cmd, capture_output=True, text=True, env=env)
    assert r.returncode == 0, (r.stdout, r.stderr)
    wheels = list(out_dir.glob("*.whl"))
    assert len(wheels) == 1
    whl = wheels[0]
    assert whl.name.endswith("-py3-none-manylinux_2_28_x86_64.whl"), whl.name

    with zipfile.ZipFile(whl, "r") as zf:
        names = set(zf.namelist())
        assert "pa_lang/_toolchain/manifest.json" in names
        assert "pa_lang/_ir/builder.py" in names
        assert "pa_lang/_ir/LICENSE" in names

    # Size & integrity gate passes under 95 MB
    chk = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "check_wheel_size.py"), str(whl), "--max-mb", "95", "--require-toolchain"],
        capture_output=True,
        text=True,
    )
    assert chk.returncode == 0, (chk.stdout, chk.stderr)

    # Size gate rejects when limit is violated
    chk_fail = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "check_wheel_size.py"), str(whl), "--max-mb", "0.01", "--require-toolchain"],
        capture_output=True,
        text=True,
    )
    assert chk_fail.returncode != 0


def test_doctor_treats_python_dev_headers_as_optional_with_bundled_toolchain(tmp_path, monkeypatch):
    from pa_lang import build, doctor

    tc_root = tmp_path / "tc"
    (tc_root / "bin").mkdir(parents=True)
    ext = ".exe" if sys.platform == "win32" else ""
    (tc_root / "bin" / f"llvm{ext}").write_bytes(b"fake")
    (tc_root / "bin" / f"clang{ext}").write_bytes(b"fake")
    (tc_root / "manifest.json").write_text('{"llvm_version":"19.1.7","target":"X86","multicall":true}', encoding="utf-8")

    monkeypatch.setenv("PA_TOOLCHAIN_DIR", str(tc_root))
    monkeypatch.delenv("PA_DISABLE_BUNDLED_TOOLCHAIN", raising=False)
    monkeypatch.setattr(
        build,
        "python_link_info",
        lambda: {"include": str(tmp_path / "missing_inc"), "libdir": str(tmp_path / "missing_lib"),
                 "lib_file": "", "lib_name": "python312", "dll_dir": str(tmp_path / "missing_dll")},
    )

    rep = doctor.check_environment()
    text = rep.text()
    assert rep.ok is True, text
    assert "bundled LLVM/Clang 19.1.7" in text
    assert "note   : Python.h" in text
    assert "optional (only needed for --shared / .paw)" in text
    assert "OK for pure .pa" in text


@pytest.mark.skipif(sys.platform != "linux", reason="Linux glibc runtime stub bridge")
def test_linux_bundled_sysroot_link_flags_bridge_runtime_libs(tmp_path, monkeypatch):
    from pa_lang.toolchain import find_bundled_toolchain

    tc_root = tmp_path / "tc"
    (tc_root / "bin").mkdir(parents=True)
    (tc_root / "sysroot" / "include").mkdir(parents=True)
    (tc_root / "sysroot" / "lib").mkdir(parents=True)
    (tc_root / "bin" / "llvm").write_bytes(b"fake")
    (tc_root / "bin" / "clang").write_bytes(b"fake")
    (tc_root / "sysroot" / "lib" / "libc_nonshared.a").write_bytes(b"fake")
    (tc_root / "manifest.json").write_text('{"llvm_version":"19.1.7","target":"X86","multicall":true}', encoding="utf-8")

    monkeypatch.setenv("PA_TOOLCHAIN_DIR", str(tc_root))
    monkeypatch.setenv("PA_USE_BUNDLED_SYSROOT", "1")
    monkeypatch.delenv("PA_DISABLE_BUNDLED_TOOLCHAIN", raising=False)

    tc = find_bundled_toolchain()
    assert tc is not None and tc.use_bundled_sysroot() is True
    flags = tc.link_flags()
    assert "-static-libgcc" in flags
    assert f"-L{tc_root / 'sysroot' / 'lib'}" in flags
    stub_flags = [f[2:] for f in flags if f.startswith("-L") and "pa_linux_rt_" in f]
    assert len(stub_flags) == 1, flags
    stub_dir = Path(stub_flags[0])
    assert "libc.so.6" in (stub_dir / "libc.so").read_text(encoding="utf-8")
    assert "libc_nonshared.a" in (stub_dir / "libc.so").read_text(encoding="utf-8")
    assert "libm.so" in [p.name for p in stub_dir.iterdir()]


def test_split_distributions_core_meta_toolchain_and_discovery(tmp_path, monkeypatch):
    """Verify pa-compiler-core (zero binaries), pa-toolchain (LLVM + pac_mini), and pa-compiler meta wheel."""
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import build_distributions as bd
    import check_wheel_size as cws

    out_dir = tmp_path / "dist_split"
    ver = bd._read_version()

    # 1. Pure-Python zero-binary `pa-compiler-core` + `pa-compiler` meta package
    core_files = bd.build_core(out_dir, ver)
    meta_files = bd.build_meta(out_dir, ver)
    core_whl = [p for p in core_files if p.suffix == ".whl"][0]
    meta_whl = [p for p in meta_files if p.suffix == ".whl"][0]
    assert "py3-none-any" in core_whl.name
    assert "py3-none-any" in meta_whl.name
    cws.check_wheel(core_whl, max_mb=5.0, require_toolchain=False, forbid_binaries=True)

    with zipfile.ZipFile(meta_whl) as zf:
        meta_txt = next(zf.read(n).decode("utf-8") for n in zf.namelist() if n.endswith("/METADATA"))
    assert f"Requires-Dist: pa-compiler-core=={ver}" in meta_txt
    assert f"Requires-Dist: pa-toolchain=={ver};" in meta_txt

    # 2. Platform-tagged `pa-toolchain` wheel with mock LLVM (>5 MB multicall) + mock `pac_mini`
    tc_src = _make_mock_toolchain(tmp_path / "mock_tc", llvm_size=6 * 1024 * 1024)
    mock_pm = tmp_path / "mock_pac_mini"
    mock_pm.write_bytes(b"\x7fELFmock")
    mock_pm.chmod(0o755)
    tc_files = bd.build_toolchain(
        out_dir,
        ver,
        toolchain_dir=tc_src,
        plat_tag="manylinux_2_28_x86_64",
        pac_mini_bin=mock_pm,
    )
    tc_whl = tc_files[0]
    assert tc_whl.name == f"pa_toolchain-{ver}-py3-none-manylinux_2_28_x86_64.whl"
    cws.check_wheel(tc_whl, max_mb=95.0, require_toolchain=True)

    # 3. Verify `pa_lang.toolchain.toolchain_root()` and `native_backend.find_or_build_pac_mini()` discover extracted `pa_toolchain`
    extract_dir = tmp_path / "site_pkgs"
    with zipfile.ZipFile(tc_whl) as zf:
        pm_info = zf.getinfo("pa_toolchain/bin/pac_mini")
        if sys.platform != "win32":
            assert (pm_info.external_attr >> 16) & 0o111, "pac_mini inside wheel must carry executable bit"
        zf.extractall(extract_dir)
    if sys.platform != "win32":
        (extract_dir / "pa_toolchain" / "bin" / "pac_mini").chmod(0o755)
    monkeypatch.syspath_prepend(str(extract_dir))
    monkeypatch.delenv("PA_TOOLCHAIN_DIR", raising=False)
    monkeypatch.delenv("PA_DISABLE_BUNDLED_TOOLCHAIN", raising=False)
    monkeypatch.delenv("PA_NATIVE_BIN", raising=False)
    sys.modules.pop("pa_toolchain", None)
    try:
        from pa_lang.toolchain import toolchain_root

        found_root = toolchain_root()
        assert found_root == (extract_dir / "pa_toolchain" / "_toolchain").resolve()
        if sys.platform != "win32":
            from pa_lang.native_backend import find_or_build_pac_mini

            pm_bin = find_or_build_pac_mini()
            assert pm_bin == (extract_dir / "pa_toolchain" / "bin" / "pac_mini").resolve()
    finally:
        sys.modules.pop("pa_toolchain", None)

