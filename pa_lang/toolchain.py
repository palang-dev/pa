"""Bundled trimmed LLVM/Clang/LLD toolchain discovery and invocation.

When pa-compiler is installed from a platform wheel, `pa_lang/_toolchain/` ships a single
host-target stripped LLVM multicall driver (`clang` + `lld`), minimal builtin headers,
precompiled `runtime_core_{dev,prod}.o`, and (where supported) a minimal CRT sysroot so
users need neither `llvmlite` nor an external C compiler (`gcc` / `clang` / MSVC `cl`).

When developing from source without a bundled toolchain, callers transparently fall back
to system `clang`/`gcc`/`cl` and optional `llvmlite`.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional

EXE_EXT = ".exe" if sys.platform == "win32" else ""
OBJ_EXT = ".obj" if sys.platform == "win32" else ".o"


@lru_cache(maxsize=1)
def _macos_sdk_path() -> Optional[str]:
    if sys.platform != "darwin":
        return None
    env_sdk = os.environ.get("SDKROOT")
    if env_sdk and os.path.isdir(env_sdk):
        return env_sdk
    xcrun = shutil.which("xcrun")
    if xcrun:
        try:
            r = subprocess.run([xcrun, "--show-sdk-path"], capture_output=True, text=True, timeout=5)
            sdk = r.stdout.strip()
            if r.returncode == 0 and sdk and os.path.isdir(sdk):
                return sdk
        except Exception:
            pass
    for fallback in (
        "/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk",
        "/Applications/Xcode.app/Contents/Developer/Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk",
    ):
        if os.path.isdir(fallback):
            return fallback
    return None


def _find_linux_runtime_lib(names: tuple[str, ...]) -> Optional[Path]:
    arch = platform.machine()
    search_dirs = (
        Path(f"/lib/{arch}-linux-gnu"),
        Path(f"/usr/lib/{arch}-linux-gnu"),
        Path("/lib64"),
        Path("/usr/lib64"),
        Path("/lib"),
        Path("/usr/lib"),
    )
    for d in search_dirs:
        if not d.is_dir():
            continue
        for name in names:
            cand = d / name
            if cand.is_file():
                return cand
    return None


@lru_cache(maxsize=4)
def _linux_runtime_stub_dir(sysroot_lib_str: str) -> Optional[Path]:
    """Create tiny linker scripts bridging -lc/-lm/-lpthread/-ldl/-lrt to host runtime .so.N on bare Linux."""
    if sys.platform != "linux":
        return None
    libc = _find_linux_runtime_lib(("libc.so.6",))
    if libc is None:
        return None
    libm = _find_linux_runtime_lib(("libm.so.6",)) or libc
    libpthread = _find_linux_runtime_lib(("libpthread.so.0",)) or libc
    libdl = _find_linux_runtime_lib(("libdl.so.2",)) or libc
    librt = _find_linux_runtime_lib(("librt.so.1",)) or libc
    ld_linux = _find_linux_runtime_lib(("ld-linux-x86-64.so.2", "ld-linux-aarch64.so.1"))

    uid = os.getuid() if hasattr(os, "getuid") else 0
    key = hashlib.sha256(f"{sysroot_lib_str}:{libc}:{libm}".encode()).hexdigest()[:12]
    stub_dir = Path(tempfile.gettempdir()) / f"pa_linux_rt_{uid}_{key}"
    try:
        stub_dir.mkdir(parents=True, exist_ok=True)
        nonshared = Path(sysroot_lib_str) / "libc_nonshared.a"
        libc_parts = [str(libc)]
        if nonshared.is_file():
            libc_parts.append(str(nonshared))
        if ld_linux is not None:
            libc_parts.append(f"AS_NEEDED ( {ld_linux} )")
        scripts = {
            "libc.so": f"GROUP ( {' '.join(libc_parts)} )\n",
            "libm.so": f"GROUP ( {libm} )\n",
            "libpthread.so": f"GROUP ( {libpthread} )\n",
            "libdl.so": f"GROUP ( {libdl} )\n",
            "librt.so": f"GROUP ( {librt} )\n",
        }
        for fname, content in scripts.items():
            p = stub_dir / fname
            if not p.is_file() or p.read_text(encoding="utf-8") != content:
                p.write_text(content, encoding="utf-8")
        return stub_dir
    except OSError:
        return None


@dataclass(frozen=True)
class BundledToolchain:
    root: Path
    clang_argv: tuple[str, ...]
    bin_dir: Path
    resource_dir: Optional[Path]
    sysroot_dir: Optional[Path]
    has_lld: bool
    manifest: dict

    @property
    def target_triple(self) -> str:
        t = str(self.manifest.get("triple") or "")
        if t:
            return t
        if sys.platform == "win32" and self.sysroot_dir is not None:
            return "x86_64-w64-windows-gnu"
        return ""

    def precompiled_core(self, mode: str) -> Optional[Path]:
        if mode not in ("dev", "prod"):
            return None
        for ext in (".o", ".obj"):
            cand = self.root / "lib" / f"runtime_core_{mode}{ext}"
            if cand.is_file():
                return cand
        return None

    def use_bundled_sysroot(self) -> bool:
        if self.sysroot_dir is None:
            return False
        forced = os.environ.get("PA_USE_BUNDLED_SYSROOT")
        if forced == "1":
            return True
        if forced == "0":
            return False
        if sys.platform == "win32":
            return True
        if sys.platform == "linux":
            # Use bundled minimal CRT/headers when the host lacks libc dev headers.
            return not os.path.isfile("/usr/include/stdio.h")
        return False

    def compile_flags(self) -> list[str]:
        flags: list[str] = []
        if self.target_triple:
            flags += [f"--target={self.target_triple}"]
        if self.resource_dir is not None:
            flags += [f"-resource-dir={self.resource_dir}"]
        if sys.platform == "darwin":
            sdk = _macos_sdk_path()
            if sdk:
                flags += ["-isysroot", sdk]
        if self.use_bundled_sysroot() and self.sysroot_dir is not None:
            flags += [f"--sysroot={self.sysroot_dir}"]
            inc = self.sysroot_dir / "include"
            if inc.is_dir():
                flags += ["-isystem", str(inc)]
        return flags

    def link_flags(self) -> list[str]:
        flags = self.compile_flags()
        flags += ["-B", str(self.bin_dir)]
        if self.has_lld:
            flags += ["-fuse-ld=lld"]
        if self.use_bundled_sysroot() and self.sysroot_dir is not None:
            lib_dir = self.sysroot_dir / "lib"
            if lib_dir.is_dir():
                flags += ["-B", str(lib_dir), f"-L{lib_dir}"]
                if sys.platform == "linux":
                    flags += ["-static-libgcc"]
                    stub_dir = _linux_runtime_stub_dir(str(lib_dir))
                    if stub_dir is not None:
                        flags += [f"-L{stub_dir}"]
        return flags

    def ir_flags(self) -> list[str]:
        flags: list[str] = []
        if self.target_triple:
            flags += [f"--target={self.target_triple}"]
        return flags

    def total_size_bytes(self) -> int:
        total = 0
        for p in self.root.rglob("*"):
            if p.is_file() and not p.is_symlink():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
        return total


def toolchain_root() -> Path:
    env = os.environ.get("PA_TOOLCHAIN_DIR")
    if env:
        return Path(env)
    local = Path(__file__).resolve().parent / "_toolchain"
    if (local / "bin").is_dir():
        return local
    try:
        import pa_toolchain  # type: ignore[import-not-found]

        ext_root = pa_toolchain.toolchain_dir()
        if ext_root is not None:
            p = Path(ext_root)
            if (p / "bin").is_dir():
                return p
    except Exception:
        pass
    return local


def _find_resource_dir(root: Path) -> Optional[Path]:
    clang_lib = root / "lib" / "clang"
    if not clang_lib.is_dir():
        return None
    for child in sorted(clang_lib.iterdir(), reverse=True):
        if child.is_dir() and (child / "include").is_dir():
            return child
    return None


def _has_lld(bin_dir: Path, multicall: bool) -> bool:
    if multicall:
        return True
    names = ("lld-link.exe", "ld.lld.exe", "lld.exe") if sys.platform == "win32" else ("ld.lld", "ld64.lld", "lld")
    return any((bin_dir / n).exists() for n in names)


def find_bundled_toolchain() -> Optional[BundledToolchain]:
    """Locate and validate the bundled trimmed LLVM/Clang/LLD toolchain, if present."""
    if os.environ.get("PA_DISABLE_BUNDLED_TOOLCHAIN") == "1":
        return None
    root = toolchain_root()
    bin_dir = root / "bin"
    if not bin_dir.is_dir():
        return None

    manifest: dict = {}
    mpath = root / "manifest.json"
    if mpath.is_file():
        try:
            manifest = json.loads(mpath.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}

    llvm_driver = bin_dir / f"llvm{EXE_EXT}"
    clang_bin = bin_dir / f"clang{EXE_EXT}"
    multicall = bool(manifest.get("multicall")) or llvm_driver.is_file()

    if clang_bin.is_file():
        clang_argv: tuple[str, ...] = (str(clang_bin),)
    elif llvm_driver.is_file():
        clang_argv = (str(llvm_driver), "clang")
    else:
        return None

    sysroot = root / "sysroot"
    sysroot_dir = sysroot if sysroot.is_dir() and any(sysroot.iterdir()) else None
    return BundledToolchain(
        root=root,
        clang_argv=clang_argv,
        bin_dir=bin_dir,
        resource_dir=_find_resource_dir(root),
        sysroot_dir=sysroot_dir,
        has_lld=_has_lld(bin_dir, multicall),
        manifest=manifest,
    )


def clean_ir_header_for_clang(ir_text: str) -> str:
    """Strip llvmlite's placeholder target triple/datalayout so clang applies the host target cleanly."""
    out = []
    for line in ir_text.splitlines():
        s = line.strip()
        if s == 'target triple = "unknown-unknown-unknown"' or s == 'target datalayout = ""':
            continue
        out.append(line)
    return "\n".join(out) + "\n"


def compile_ir_with_clang(
    ir_text: str,
    clang_argv: list[str] | tuple[str, ...],
    *,
    compiler_kind: str = "",
    extra_flags: list[str] | None = None,
) -> bytes:
    """Compile LLVM IR text (.ll) directly to a native object file (.o/.obj) using clang -O2."""
    cleaned = clean_ir_header_for_clang(ir_text)
    pic = [] if sys.platform == "win32" else ["-fPIC"]
    target: list[str] = []
    if sys.platform == "win32" and compiler_kind == "mingw" and not any(
        f.startswith("--target=") for f in (extra_flags or [])
    ):
        target = ["--target=x86_64-w64-windows-gnu"]

    with tempfile.TemporaryDirectory(prefix="pa_ir_") as tmp:
        ll_path = os.path.join(tmp, "pa_prog.ll")
        obj_path = os.path.join(tmp, f"pa_prog{OBJ_EXT}")
        with open(ll_path, "w", encoding="utf-8") as f:
            f.write(cleaned)
        cmd = [
            *clang_argv,
            "-x",
            "ir",
            "-O2",
            *pic,
            *target,
            *(extra_flags or []),
            "-Wno-override-module",
            "-c",
            ll_path,
            "-o",
            obj_path,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"clang LLVM IR compilation failed:\n{res.stderr or res.stdout}")
        with open(obj_path, "rb") as f:
            return f.read()


def find_system_clang() -> Optional[str]:
    return shutil.which("clang")
