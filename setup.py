"""Custom setuptools build hook for bundling the trimmed host-only LLVM toolchain into platform wheels.

Default (`PA_BUNDLE_TOOLCHAIN_DIR` unset): standard pure-Python editable/sdist build.
When `PA_BUNDLE_TOOLCHAIN_DIR=/path/to/toolchain` is set:
  - Bundles `pa_lang/_toolchain/` (single stripped LLVM multicall binary + minimal headers/sysroot)
  - Emits a single `py3-none-<platform>.whl` covering Python 3.10–3.14+ on that OS/architecture.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from setuptools import Distribution, setup
from setuptools.command.build_py import build_py as _build_py

try:
    from setuptools.command.bdist_wheel import bdist_wheel as _bdist_wheel
except ImportError:
    from wheel.bdist_wheel import bdist_wheel as _bdist_wheel  # type: ignore[no-redef]


def _toolchain_src() -> Path | None:
    env = os.environ.get("PA_BUNDLE_TOOLCHAIN_DIR", "").strip()
    if not env:
        return None
    p = Path(env).resolve()
    if not (p / "bin").is_dir():
        raise RuntimeError(f"PA_BUNDLE_TOOLCHAIN_DIR={p} does not contain a bin/ directory")
    return p


class build_py(_build_py):
    def run(self) -> None:
        super().run()
        tc = _toolchain_src()
        if tc is None:
            return
        dst = Path(self.build_lib) / "pa_lang" / "_toolchain"
        if dst.exists():
            shutil.rmtree(dst)
        # Preserve file modes/executability; copy symlinks as symlinks on POSIX if any exist
        shutil.copytree(tc, dst, symlinks=(os.name != "nt"))


class bdist_wheel(_bdist_wheel):
    def finalize_options(self) -> None:
        if _toolchain_src() is not None:
            override_plat = os.environ.get("PA_WHEEL_PLAT_NAME", "").strip()
            if override_plat:
                self.plat_name = override_plat
                self.plat_name_supplied = True
        super().finalize_options()
        if _toolchain_src() is not None:
            self.root_is_pure = False

    def get_tag(self) -> tuple[str, str, str]:
        py_tag, abi_tag, plat_tag = super().get_tag()
        if _toolchain_src() is not None:
            # Bundled toolchain is an external native executable, not a CPython ABI-specific extension:
            # one `py3-none-<platform>` wheel serves Python 3.10, 3.11, 3.12, 3.13, 3.14+.
            override_plat = os.environ.get("PA_WHEEL_PLAT_NAME", "").strip()
            return ("py3", "none", override_plat or plat_tag)
        return (py_tag, abi_tag, plat_tag)


class _BinaryDistribution(Distribution):
    def has_ext_modules(self) -> bool:
        return _toolchain_src() is not None


setup(
    distclass=_BinaryDistribution,
    cmdclass={"build_py": build_py, "bdist_wheel": bdist_wheel},
)
