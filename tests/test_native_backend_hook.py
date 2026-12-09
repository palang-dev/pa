"""Tests for open-source LLVM fallback and external native backend discovery hooks."""

from __future__ import annotations

import sys
from pathlib import Path

from pa_lang.native_backend import (
    _resolve_bootstrap_dir,
    find_or_build_pac_mini,
    pac_mini_status,
)


def test_open_source_fallback_without_external_native_backend(monkeypatch) -> None:
    monkeypatch.delenv("PA_NATIVE_BIN", raising=False)
    monkeypatch.delenv("PA_BOOTSTRAP_DIR", raising=False)
    monkeypatch.delenv("PA_NATIVE", raising=False)

    assert _resolve_bootstrap_dir() is None
    st = pac_mini_status()
    assert st["enabled"] is True
    assert st["source"] in ("unavailable", "pa-toolchain")
    if st["source"] == "unavailable":
        assert find_or_build_pac_mini(build_if_missing=False) is None


def test_external_native_bin_and_bootstrap_dir_hooks(monkeypatch, tmp_path: Path) -> None:
    fake_bin = tmp_path / "pac_mini"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)

    monkeypatch.setenv("PA_NATIVE_BIN", str(fake_bin))
    monkeypatch.delenv("PA_BOOTSTRAP_DIR", raising=False)
    st = pac_mini_status()
    assert st["source"] == "PA_NATIVE_BIN"
    assert Path(st["path"]) == fake_bin
    assert find_or_build_pac_mini(build_if_missing=False) == fake_bin

    monkeypatch.delenv("PA_NATIVE_BIN", raising=False)
    fake_src_dir = tmp_path / "ext_compiler"
    fake_src_dir.mkdir()
    (fake_src_dir / "pac_mini.pa").write_text("def main() -> int:\n    return 0\n", encoding="utf-8")
    monkeypatch.setenv("PA_BOOTSTRAP_DIR", str(fake_src_dir))
    assert _resolve_bootstrap_dir() == fake_src_dir.resolve()
    st2 = pac_mini_status(cache_dir=tmp_path / "cache")
    if sys.platform == "win32":
        assert st2["source"] == "unavailable"
        assert st2["path"] is None
    else:
        assert st2["source"] == "source-buildable"
        assert Path(st2["path"]) == (fake_src_dir / "pac_mini.pa").resolve()
