#!/usr/bin/env python3
"""Verify built pa-compiler wheels stay strictly under PyPI's 100 MB limit and bundle required files."""
from __future__ import annotations

import argparse
import os
import sys
import zipfile
from pathlib import Path

PYPI_LIMIT_MB = 100.0


def check_wheel(
    whl: Path,
    *,
    max_mb: float,
    require_toolchain: bool,
    forbid_binaries: bool = False,
) -> None:
    size_mb = whl.stat().st_size / (1024 * 1024)
    print(f"wheel: {whl.name} ({size_mb:.2f} MB / limit {max_mb:.1f} MB)")
    if size_mb > max_mb:
        raise SystemExit(f"ERROR: {whl.name} is {size_mb:.2f} MB (exceeds {max_mb:.1f} MB limit; PyPI max is {PYPI_LIMIT_MB} MB)")

    with zipfile.ZipFile(whl, "r") as zf:
        names = set(zf.namelist())
        is_tc_pkg = whl.name.startswith("pa_toolchain-")
        is_meta_pkg = whl.name.startswith("pa_compiler-") and not any(n.startswith("pa_lang/") for n in names)
        if not is_tc_pkg and not is_meta_pkg:
            if not any(n.startswith("pa_lang/_ir/") and n.endswith(".py") for n in names):
                raise SystemExit(f"ERROR: {whl.name} is missing vendored pure-Python pa_lang/_ir/")
        if forbid_binaries:
            bad = [
                n for n in names
                if n.endswith((".so", ".pyd", ".dll", ".dylib", ".exe", ".o", ".obj", ".a", ".lib"))
                or "/_toolchain/" in n
            ]
            if bad:
                raise SystemExit(f"ERROR: pure-Python wheel {whl.name} contains binary artifacts: {bad[:5]}")
            if "py3-none-any" not in whl.name:
                raise SystemExit(f"ERROR: pure-Python wheel must be py3-none-any, got {whl.name}")
        if require_toolchain:
            tc_prefix = "pa_toolchain/_toolchain/" if is_tc_pkg else "pa_lang/_toolchain/"
            if f"{tc_prefix}manifest.json" not in names:
                raise SystemExit(f"ERROR: {whl.name} is missing {tc_prefix}manifest.json")
            big_bins = [
                (info.filename, info.file_size / (1024 * 1024))
                for info in zf.infolist()
                if info.filename.startswith(f"{tc_prefix}bin/") and info.file_size > 5 * 1024 * 1024
            ]
            if len(big_bins) != 1:
                raise SystemExit(
                    f"ERROR: expected exactly 1 multicall binary (>5 MB) in {tc_prefix}bin/, found: {big_bins}"
                )
            print(f"  multicall binary: {big_bins[0][0]} ({big_bins[0][1]:.1f} MB uncompressed)")
            if "py3-none-any" in whl.name:
                raise SystemExit(f"ERROR: bundled toolchain wheel must be platform-tagged, got {whl.name}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify pa-compiler / pa-compiler-core / pa-toolchain wheel size & contents")
    ap.add_argument("wheels", nargs="+", help="Paths to .whl files")
    ap.add_argument("--max-mb", type=float, default=95.0, help="Hard MB cap (default 95 MB for 5 MB headroom under PyPI 100 MB)")
    ap.add_argument("--require-toolchain", action="store_true", help="Assert bundled trimmed LLVM toolchain is inside wheel")
    ap.add_argument("--forbid-binaries", action="store_true", help="Assert wheel is pure-Python py3-none-any with zero native binaries")
    args = ap.parse_args()

    for w in args.wheels:
        check_wheel(
            Path(w),
            max_mb=args.max_mb,
            require_toolchain=args.require_toolchain,
            forbid_binaries=args.forbid_binaries,
        )
    print("Wheel size & integrity check PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
