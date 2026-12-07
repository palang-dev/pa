#!/usr/bin/env python3
"""Build Pa's split PyPI distributions from a single source of truth (`pa_lang.__version__`).

Three coordinated packages (Reverse-Dependency Architecture):
  1. `pa-compiler-core` (`py3-none-any.whl` + `.tar.gz`, ~350 KB, ZERO binaries):
     Pure-Python compiler, `pac` CLI, LSP server, C runtime sources, 20 `libpa.*` stdlib
     modules, and AI skills. Uses system `clang`/`gcc`/`cl` or optional `[llvmlite]`.
  2. `pa-toolchain` (`py3-none-<plat>.whl`, 23–37 MB):
     Platform-tagged binary wheel shipping the trimmed host-only LLVM 19 multicall driver
     (`pa_toolchain/_toolchain/`) and optional precompiled self-hosted `pac_mini`.
  3. `pa-compiler` (`py3-none-any.whl` + `.tar.gz`, ~10 KB meta-package):
     Default 60-second out-of-the-box entry point depending on `pa-compiler-core==<ver>`
     and platform-marked `pa-toolchain==<ver>` (Linux x86_64, macOS arm64, Windows AMD64).

Usage:
    python3 scripts/build_distributions.py --target core --output dist
    python3 scripts/build_distributions.py --target meta --output dist
    python3 scripts/build_distributions.py --target toolchain \\
        --toolchain-dir build/bundled_toolchain --plat-tag manylinux_2_28_x86_64 \\
        [--pac-mini-bin dist/pac_mini] --output dist
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

TOOLCHAIN_MARKER = (
    "(sys_platform == 'linux' and platform_machine == 'x86_64') "
    "or (sys_platform == 'darwin' and platform_machine == 'arm64') "
    "or (sys_platform == 'win32' and (platform_machine == 'AMD64' or platform_machine == 'x86_64'))"
)


def _read_version() -> str:
    txt = (ROOT / "pa_lang" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'__version__\s*=\s*"([^"]+)"', txt)
    if not m:
        raise RuntimeError("could not find __version__ in pa_lang/__init__.py")
    return m.group(1)


def _common_urls_and_classifiers() -> str:
    return '''
license = "MIT"
license-files = ["LICENSE"]
authors = [{ name = "Pa Authors" }]
requires-python = ">=3.10"
keywords = [
    "compiler", "llvm", "python", "python-compiler", "systems-programming",
    "native-extension", "abi3", "raii", "memory-safe", "ai-native", "language",
]
classifiers = [
    "Development Status :: 3 - Alpha",
    "Intended Audience :: Developers",
    "Operating System :: POSIX :: Linux",
    "Operating System :: MacOS",
    "Operating System :: Microsoft :: Windows",
    "Programming Language :: Python :: 3",
    "Programming Language :: Python :: 3 :: Only",
    "Programming Language :: Python :: 3.10",
    "Programming Language :: Python :: 3.11",
    "Programming Language :: Python :: 3.12",
    "Programming Language :: Python :: 3.13",
    "Programming Language :: Python :: 3.14",
    "Programming Language :: C",
    "Topic :: Software Development :: Compilers",
    "Topic :: Software Development :: Code Generators",
]

[project.urls]
Homepage = "https://palang.dev"
Documentation = "https://palang.dev/quickstart.html"
Architecture = "https://palang.dev/architecture.html"
Packages = "https://palang.dev/libpa.html"
Repository = "https://github.com/palang-dev/pa"
Issues = "https://github.com/palang-dev/pa/issues"
Changelog = "https://github.com/palang-dev/pa/blob/main/CHANGELOG.md"
'''


def _run_build(stage_dir: Path, out_dir: Path, *, wheel_only: bool = False) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pa_dist_out_") as tmp_out:
        cmd = [sys.executable, "-m", "build", "--outdir", tmp_out]
        if importlib.util.find_spec("setuptools") is not None:
            cmd.append("--no-isolation")
        if wheel_only:
            cmd.append("--wheel")
        cmd.append(str(stage_dir))
        subprocess.run(cmd, check=True)
        produced: list[Path] = []
        for f in sorted(Path(tmp_out).iterdir()):
            dst = out_dir / f.name
            shutil.copy2(f, dst)
            produced.append(dst)
        return produced


def build_core(out_dir: Path, version: str) -> list[Path]:
    """Build pure-Python, zero-binary `pa-compiler-core` (wheel + sdist)."""
    with tempfile.TemporaryDirectory(prefix="pa_core_stage_") as td:
        stage = Path(td)
        shutil.copy2(ROOT / "LICENSE", stage / "LICENSE")
        shutil.copy2(ROOT / "README.md", stage / "README.md")

        def _ignore_binaries(_dir: str, names: list[str]) -> set[str]:
            skip = {"__pycache__", "_toolchain"}
            for n in names:
                if n.endswith((".so", ".pyd", ".dll", ".dylib", ".exe", ".o", ".obj", ".pyc")):
                    skip.add(n)
            return skip

        shutil.copytree(ROOT / "pa_lang", stage / "pa_lang", ignore=_ignore_binaries)
        (stage / "pyproject.toml").write_text(
            f'''[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "pa-compiler-core"
version = "{version}"
description = "Pa Language compiler core (pure Python, zero native binaries): `pac` CLI, LSP, C runtime sources, libpa stdlib, and AI skills"
readme = "README.md"
dependencies = ["pygls>=2.1"]
{_common_urls_and_classifiers()}
[project.optional-dependencies]
toolchain = ["pa-toolchain=={version}"]
llvmlite = ["llvmlite>=0.50"]
dev = ["pytest", "llvmlite>=0.50", "build", "setuptools>=68", "wheel"]
web = ["fastapi", "httpx", "uvicorn"]
release = ["build", "twine"]

[project.scripts]
pac = "pa_lang.cli:main"

[tool.setuptools]
packages = ["pa_lang", "pa_lang.pa", "pa_lang._ir"]

[tool.setuptools.package-data]
pa_lang = ["*.c", "*.h", "runtime/*.c", "runtime/*.h", "stdlib/libpa/*.pa", "skills/core_cheatsheet.md", "skills/rules/*.md", "skills/*/SKILL.md"]
"pa_lang._ir" = ["LICENSE"]
''',
            encoding="utf-8",
        )
        return _run_build(stage, out_dir, wheel_only=False)


def build_meta(out_dir: Path, version: str) -> list[Path]:
    """Build thin out-of-the-box `pa-compiler` meta-package (wheel + sdist)."""
    with tempfile.TemporaryDirectory(prefix="pa_meta_stage_") as td:
        stage = Path(td)
        shutil.copy2(ROOT / "LICENSE", stage / "LICENSE")
        shutil.copy2(ROOT / "README.md", stage / "README.md")
        (stage / "pyproject.toml").write_text(
            f'''[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "pa-compiler"
version = "{version}"
description = "Pa Language: AI-native LLVM compiler with Python syntax, native C++ speed, zero-copy Python .so/.pyd extensions, and deterministic RAII memory"
readme = "README.md"
dependencies = [
    "pa-compiler-core=={version}",
    "pa-toolchain=={version}; {TOOLCHAIN_MARKER}",
]
{_common_urls_and_classifiers()}
[project.optional-dependencies]
llvmlite = ["llvmlite>=0.50"]
dev = ["pytest", "llvmlite>=0.50", "build", "setuptools>=68", "wheel"]
web = ["fastapi", "httpx", "uvicorn"]
release = ["build", "twine"]

[tool.setuptools]
packages = []
''',
            encoding="utf-8",
        )
        return _run_build(stage, out_dir, wheel_only=False)


def build_toolchain(
    out_dir: Path,
    version: str,
    *,
    toolchain_dir: Path,
    plat_tag: str,
    pac_mini_bin: Path | None = None,
) -> list[Path]:
    """Build platform-tagged `pa-toolchain` wheel shipping trimmed LLVM 19 + optional `pac_mini`."""
    if not (toolchain_dir / "bin").is_dir():
        raise RuntimeError(f"toolchain_dir={toolchain_dir} does not contain a bin/ directory")
    with tempfile.TemporaryDirectory(prefix="pa_tc_stage_") as td:
        stage = Path(td)
        shutil.copy2(ROOT / "LICENSE", stage / "LICENSE")
        (stage / "README.md").write_text(
            "# pa-toolchain\n\n"
            "Prebuilt trimmed host-only LLVM 19 multicall toolchain (`clang` + `lld` + minimal CRT sysroot)\n"
            "and optional precompiled self-hosted `pac_mini` binary for [`pa-compiler`](https://pypi.org/project/pa-compiler/).\n\n"
            "For a pure-Python, zero-binary installation using your system `clang`/`gcc`/`cl`, install\n"
            "[`pa-compiler-core`](https://pypi.org/project/pa-compiler-core/) directly:\n\n"
            "```bash\npip install pa-compiler-core\n```\n",
            encoding="utf-8",
        )
        pkg = stage / "pa_toolchain"
        pkg.mkdir()
        (pkg / "__init__.py").write_text(
            f'''"""Bundled native LLVM toolchain and optional self-hosted `pac_mini` for Pa."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

__version__ = "{version}"


def toolchain_dir() -> Optional[Path]:
    p = Path(__file__).resolve().parent / "_toolchain"
    return p if (p / "bin").is_dir() else None


def pac_mini_path() -> Optional[Path]:
    p = Path(__file__).resolve().parent / "bin" / "pac_mini"
    return p if p.is_file() else None
''',
            encoding="utf-8",
        )
        (stage / "pyproject.toml").write_text(
            f'''[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "pa-toolchain"
version = "{version}"
description = "Bundled host-only LLVM 19 toolchain and native self-hosted pac_mini binary for Pa Language"
readme = "README.md"
dependencies = []
{_common_urls_and_classifiers()}
[tool.setuptools]
packages = ["pa_toolchain"]
''',
            encoding="utf-8",
        )
        pac_mini_arg = str(pac_mini_bin.resolve()) if pac_mini_bin is not None else ""
        (stage / "setup.py").write_text(
            f'''from __future__ import annotations
import os, shutil, stat
from pathlib import Path
from setuptools import Distribution, setup
from setuptools.command.build_py import build_py as _build_py
from setuptools.command.bdist_wheel import bdist_wheel as _bdist_wheel

TC_SRC = Path({str(toolchain_dir.resolve())!r})
PAC_MINI_SRC = {pac_mini_arg!r}
PLAT_TAG = {plat_tag!r}


class build_py(_build_py):
    def run(self) -> None:
        super().run()
        dst = Path(self.build_lib) / "pa_toolchain" / "_toolchain"
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(TC_SRC, dst, symlinks=(os.name != "nt"))
        if PAC_MINI_SRC:
            src_bin = Path(PAC_MINI_SRC)
            if src_bin.is_file():
                bdir = Path(self.build_lib) / "pa_toolchain" / "bin"
                bdir.mkdir(parents=True, exist_ok=True)
                out_bin = bdir / "pac_mini"
                shutil.copy2(src_bin, out_bin)
                out_bin.chmod(out_bin.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class bdist_wheel(_bdist_wheel):
    def finalize_options(self) -> None:
        self.plat_name = PLAT_TAG
        self.plat_name_supplied = True
        super().finalize_options()
        self.root_is_pure = False

    def get_tag(self) -> tuple[str, str, str]:
        return ("py3", "none", PLAT_TAG)


class _BinaryDist(Distribution):
    def has_ext_modules(self) -> bool:
        return True


setup(distclass=_BinaryDist, cmdclass={{"build_py": build_py, "bdist_wheel": bdist_wheel}})
''',
            encoding="utf-8",
        )
        return _run_build(stage, out_dir, wheel_only=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build split Pa PyPI packages (pa-compiler-core / pa-toolchain / pa-compiler)")
    ap.add_argument("--target", choices=("core", "meta", "toolchain", "all-pure"), required=True)
    ap.add_argument("-o", "--output", default=str(ROOT / "dist"), help="output directory for wheels/sdists")
    ap.add_argument("--toolchain-dir", default="", help="bundled LLVM directory (required for --target toolchain)")
    ap.add_argument("--plat-tag", default="", help="wheel platform tag (required for --target toolchain)")
    ap.add_argument("--pac-mini-bin", default="", help="optional precompiled pac_mini binary to include in pa-toolchain")
    args = ap.parse_args(argv)

    version = _read_version()
    out_dir = Path(args.output).resolve()
    produced: list[Path] = []
    if args.target in ("core", "all-pure"):
        produced += build_core(out_dir, version)
    if args.target in ("meta", "all-pure"):
        produced += build_meta(out_dir, version)
    if args.target == "toolchain":
        if not args.toolchain_dir or not args.plat_tag:
            raise SystemExit("ERROR: --toolchain-dir and --plat-tag are required for --target toolchain")
        pm = Path(args.pac_mini_bin).resolve() if args.pac_mini_bin else None
        produced += build_toolchain(
            out_dir,
            version,
            toolchain_dir=Path(args.toolchain_dir).resolve(),
            plat_tag=args.plat_tag,
            pac_mini_bin=pm,
        )
    for p in produced:
        print(f"built: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
