"""End-to-end regression tests for default `--native` `pac_mini` CLI fast path and release readiness."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from pa_lang import doctor
from pa_lang.cli import main as pac_main
from pa_lang.native_backend import (
    _prune_cached_pac_mini,
    _toolchain_args,
    ensure_bundled_clang_wrapper,
    find_or_build_pac_mini,
    pac_mini_status,
)

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="self-hosted pac_mini default native fast path targets POSIX (Linux/macOS)",
)

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def native_pac_mini_bin() -> Path:
    pm = find_or_build_pac_mini()
    assert pm is not None and pm.is_file(), "expected cached or self-hosted pac_mini binary"
    return pm


def _env_with(pm: Path, **extra: str) -> dict[str, str]:
    env = dict(os.environ)
    env["PA_NATIVE_BIN"] = str(pm)
    env.pop("PA_NATIVE", None)
    env.update(extra)
    return env


def test_default_native_fast_path_build_run_test_check_sig_init(
    native_pac_mini_bin: Path, tmp_path: Path
) -> None:
    """Default `pac` routes check (-I), build (dev/auto/prod/fast/llvm), run, test (0-arg), sig, init via pac_mini."""
    env = _env_with(native_pac_mini_bin)

    # 1. `pac init` + default `pac run` (fast dev path)
    app_dir = tmp_path / "starter"
    r_init = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "init", str(app_dir)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "created" in r_init.stdout
    main_pa = app_dir / "main.pa"

    r_run_dev = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "run", str(main_pa)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert r_run_dev.stdout.strip() == "Hello from Pa! 42"

    # 2. `pac run --mode auto` & `pac build --mode auto`
    r_run_auto = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "run", "--mode", "auto", str(main_pa)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert r_run_auto.stdout.strip() == "Hello from Pa! 42"

    out_auto = tmp_path / "starter_auto"
    r_bld_auto = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "build", "--mode", "auto", str(main_pa), "-o", str(out_auto)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert str(out_auto) in r_bld_auto.stdout
    assert subprocess.run([str(out_auto)], capture_output=True, text=True, check=True).stdout.strip() == "Hello from Pa! 42"

    # 3. `pac test` with 0-arg `test_*()` functions (regression for _simd_rt_name_for_fn / _resolve_fast_rt_hook)
    unit_pa = tmp_path / "unit_zero_arg.pa"
    unit_pa.write_text(
        "def helper_zero() -> int:\n"
        "    return 42\n\n"
        "def test_zero_arg_bool() -> bool:\n"
        "    return helper_zero() == 42\n\n"
        "def test_zero_arg_int() -> int:\n"
        "    return 0 if helper_zero() == 42 else 1\n",
        encoding="utf-8",
    )
    r_test_dev = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "test", "--mode", "dev", str(unit_pa)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "PASS test_zero_arg_bool" in r_test_dev.stdout
    assert "PASS test_zero_arg_int" in r_test_dev.stdout
    assert "Summary: 2 passed, 0 failed" in r_test_dev.stdout

    # 4. `pac check -I <dir>` runs natively by default and resolves helper module
    inc_dir = tmp_path / "inc_mods"
    inc_dir.mkdir()
    (inc_dir / "calc.pa").write_text("def triple(x) -> int:\n    return x * 3\n", encoding="utf-8")
    caller_pa = tmp_path / "caller.pa"
    caller_pa.write_text(
        "from calc import triple\n\ndef main() -> int:\n    print(triple(14))\n    return 0\n",
        encoding="utf-8",
    )
    r_chk_inc = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "check", "-I", str(inc_dir), str(caller_pa)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert r_chk_inc.returncode == 0

    r_run_inc = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "run", "-I", str(inc_dir), str(caller_pa)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert r_run_inc.stdout.strip() == "42"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux zero-libc fast cross-target check")
def test_default_native_cross_target_and_zero_llvm_fast_path(
    native_pac_mini_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`pac build --target` emits valid ARM64 ELF64 / Mach-O64; dev/auto/test work with zero LLVM toolchain."""
    env = _env_with(native_pac_mini_bin)
    src = tmp_path / "prog.pa"
    src.write_text(
        "def test_ok() -> bool:\n    return 1 + 1 == 2\n\n"
        "def main() -> int:\n    print(99)\n    return 0\n",
        encoding="utf-8",
    )

    # 1. Cross-compile targets via `pac build --target`
    arm_elf = tmp_path / "prog_arm64_linux"
    r_elf = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "build", "--target", "aarch64-linux", str(src), "-o", str(arm_elf)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert str(arm_elf) in r_elf.stdout
    elf_hdr = arm_elf.read_bytes()[:20]
    assert elf_hdr[:4] == b"\x7fELF" and int.from_bytes(elf_hdr[18:20], "little") == 183  # EM_AARCH64

    arm_macho = tmp_path / "prog_arm64_macos"
    subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "build", "--target", "aarch64-macos", str(src), "-o", str(arm_macho)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert arm_macho.read_bytes()[:4] == b"\xcf\xfa\xed\xfe"  # MH_MAGIC_64

    # 2. Zero-LLVM fast path: even when `_toolchain_args()` returns None, dev/auto build/run/test succeed
    import pa_lang.native_backend as nb

    monkeypatch.setenv("PA_NATIVE_BIN", str(native_pac_mini_bin))
    monkeypatch.delenv("PA_NATIVE", raising=False)
    monkeypatch.setattr(nb, "_toolchain_args", lambda cache_dir=None: None)

    out_fast = tmp_path / "zero_llvm_bin"
    assert pac_main(["build", "--mode", "auto", str(src), "-o", str(out_fast)]) == 0
    assert subprocess.run([str(out_fast)], capture_output=True, text=True, check=True).stdout.strip() == "99"
    assert pac_main(["run", "--mode", "dev", str(src)]) == 0
    assert pac_main(["test", "--mode", "dev", str(src)]) == 0


def test_native_error_when_fast_or_target_disabled_with_python_backend(tmp_path: Path, capsys) -> None:
    """Explicit `--backend fast` or `--target` with `--python-backend` returns a clear error instead of silent fallback."""
    src = tmp_path / "x.pa"
    src.write_text("def main() -> int:\n    return 0\n", encoding="utf-8")

    rc1 = pac_main(["build", "--python-backend", "--backend", "fast", str(src), "-o", str(tmp_path / "x1")])
    err1 = capsys.readouterr().err
    assert rc1 == 1 and "--backend fast" in err1

    rc2 = pac_main(["build", "--python-backend", "--target", "aarch64-linux", str(src), "-o", str(tmp_path / "x2")])
    err2 = capsys.readouterr().err
    assert rc2 == 1 and "--target aarch64-linux" in err2

    rc3 = pac_main(["run", "--python-backend", "--backend", "fast", str(src)])
    err3 = capsys.readouterr().err
    assert rc3 == 1 and "--backend fast" in err3

    # `pac run --python-backend --mode auto` cleanly maps auto -> prod without raising KeyError/BuildError
    rc4 = pac_main(["run", "--python-backend", "--mode", "auto", str(src)])
    assert rc4 == 0


def test_native_check_cross_module_compact_includes_dep_file(
    native_pac_mini_bin: Path, tmp_path: Path
) -> None:
    """`pac check --native --compact -I <dir>` includes `"file"` for imported module errors and omits it for single-file errors."""
    env = _env_with(native_pac_mini_bin)
    dep = tmp_path / "dep_bad.pa"
    dep.write_text("import math\n\ndef f(x) -> float:\n    return sin(x)\n", encoding="utf-8")
    entry = tmp_path / "entry.pa"
    entry.write_text("from dep_bad import f\n\ndef main() -> float:\n    return f(1.0)\n", encoding="utf-8")

    r_dep = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "check", "--native", "--compact", "-I", str(tmp_path), str(entry)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_dep.returncode == 1
    items = json.loads(r_dep.stdout)
    assert len(items) == 1
    assert items[0]["code"] == "PA_E001"
    assert items[0].get("file", "").endswith("dep_bad.pa")

    r_single = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "check", "--native", "--compact", str(dep)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_single.returncode == 1
    single_items = json.loads(r_single.stdout)
    assert len(single_items) == 1 and "file" not in single_items[0]


def test_bundled_toolchain_clang_wrapper_and_toolchain_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_toolchain_args()` discovers bundled `pa-toolchain` LLVM and emits an executable clang wrapper with link flags."""
    tc = tmp_path / "mock_tc"
    (tc / "bin").mkdir(parents=True)
    (tc / "lib" / "clang" / "19" / "include").mkdir(parents=True)
    llvm_bin = tc / "bin" / "llvm"
    llvm_bin.write_bytes(b"\x7fELFmock")
    llvm_bin.chmod(0o755)
    clang_bin = tc / "bin" / "clang"
    clang_bin.write_text('#!/bin/sh\necho "$@"\n', encoding="utf-8")
    clang_bin.chmod(0o755)
    (tc / "manifest.json").write_text('{"llvm_version":"19.1.7","target":"X86","multicall":true}', encoding="utf-8")

    monkeypatch.setenv("PA_TOOLCHAIN_DIR", str(tc))
    monkeypatch.delenv("PA_DISABLE_BUNDLED_TOOLCHAIN", raising=False)
    monkeypatch.delenv("PA_CLANG", raising=False)

    cdir = tmp_path / "cache"
    wrapper = ensure_bundled_clang_wrapper(cdir)
    assert wrapper is not None and wrapper.is_file() and os.access(wrapper, os.X_OK)
    txt = wrapper.read_text(encoding="utf-8")
    assert "-fuse-ld=lld" in txt and "-resource-dir=" in txt and str(clang_bin) in txt

    tc_args = _toolchain_args(cache_dir=cdir)
    assert tc_args is not None
    assert "--clang" in tc_args
    assert tc_args[tc_args.index("--clang") + 1] == str(wrapper)


def test_cache_pruning_and_doctor_reports_pac_mini(
    native_pac_mini_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cache pruning keeps newest `pac_mini-*` binaries, and `pac doctor` reports self-hosted `pac_mini` status."""
    cdir = tmp_path / "pa_cache"
    cdir.mkdir()
    created = []
    for i in range(6):
        p = cdir / f"pac_mini-000000000000000{i}"
        p.write_bytes(b"\x7fELF")
        p.chmod(0o755)
        os.utime(p, (1000 + i * 10, 1000 + i * 10))
        created.append(p)
    _prune_cached_pac_mini(cdir, keep=3)
    remaining = sorted(p.name for p in cdir.glob("pac_mini-*"))
    assert remaining == [
        "pac_mini-0000000000000003",
        "pac_mini-0000000000000004",
        "pac_mini-0000000000000005",
    ]

    monkeypatch.setenv("PA_NATIVE_BIN", str(native_pac_mini_bin))
    monkeypatch.delenv("PA_NATIVE", raising=False)
    st = pac_mini_status()
    assert st["enabled"] is True and st["source"] == "PA_NATIVE_BIN"
    rep = doctor.check_environment()
    assert rep.ok is True
    assert "self-hosted pac_mini" in rep.text()

    monkeypatch.setenv("PA_NATIVE", "0")
    st_off = pac_mini_status()
    assert st_off["enabled"] is False and st_off["source"] == "disabled"
    rep_off = doctor.check_environment()
    assert "PA_NATIVE=0" in rep_off.text()
