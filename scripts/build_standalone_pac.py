#!/usr/bin/env python3
"""Build a portable zero-Python standalone `pac_mini` distribution.

Produces a standard POSIX prefix layout that can be copied anywhere or installed
into `/usr/local` / `~/.local` and invoked from any working directory without
`--runtime`, `--stdlib-rt`, or `--stdlib` flags:

    <prefix>/
      bin/pac_mini
      share/pa/
        runtime_core.c
        runtime_stdlib.c
        runtime_interop.h
        runtime/*.c
        stdlib/libpa/*.pa

Usage:
    python3 scripts/build_standalone_pac.py --output dist/pac-standalone
    python3 scripts/build_standalone_pac.py --output ~/.local
"""

from __future__ import annotations

import argparse
import shutil
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "pa_lang"


def stage_standalone_prefix(dest: Path, pac_mini_bin: Path | None = None) -> Path:
    """Populate `<dest>/bin/pac_mini` and `<dest>/share/pa/...`; return path to `bin/pac_mini`."""
    bin_dir = dest / "bin"
    share_dir = dest / "share" / "pa"
    bin_dir.mkdir(parents=True, exist_ok=True)
    share_dir.mkdir(parents=True, exist_ok=True)

    src_bin = pac_mini_bin
    if src_bin is None:
        sys.path.insert(0, str(ROOT))
        from pa_lang.native_backend import find_or_build_pac_mini

        src_bin = find_or_build_pac_mini()
        if src_bin is None:
            raise RuntimeError("failed to locate or build bootstrap/pac_mini.pa")

    out_bin = bin_dir / "pac_mini"
    shutil.copy2(src_bin, out_bin)
    out_bin.chmod(out_bin.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    for fname in ("runtime_core.c", "runtime_stdlib.c", "runtime_interop.h"):
        shutil.copy2(PKG / fname, share_dir / fname)

    for subdir in ("runtime", "stdlib"):
        dst_sub = share_dir / subdir
        if dst_sub.exists():
            shutil.rmtree(dst_sub)
        shutil.copytree(PKG / subdir, dst_sub)

    return out_bin


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build portable zero-Python standalone pac_mini bundle")
    ap.add_argument("-o", "--output", default=str(ROOT / "dist" / "pac-standalone"),
                    help="target installation prefix (default: dist/pac-standalone)")
    ap.add_argument("--bin", dest="pac_mini_bin", default=None,
                    help="use an existing compiled pac_mini binary instead of building")
    args = ap.parse_args(argv)

    dest = Path(args.output).expanduser().resolve()
    src_bin = Path(args.pac_mini_bin).resolve() if args.pac_mini_bin else None
    out_bin = stage_standalone_prefix(dest, pac_mini_bin=src_bin)
    print(f"Standalone pac_mini staged at: {out_bin}")
    print(f"Assets staged at:              {dest / 'share' / 'pa'}")
    print(f"Try from any directory:        {out_bin} --version && {out_bin} sig libpa.arena")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
