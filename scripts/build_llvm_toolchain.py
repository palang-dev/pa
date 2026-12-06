#!/usr/bin/env python3
"""Build a trimmed, host-target-only LLVM/Clang/LLD multicall toolchain for pa-compiler wheels.

Produces a self-contained directory ready to be bundled into `pa_lang/_toolchain/` inside a
platform-tagged wheel (`py3-none-<platform>.whl`) well under PyPI's 100 MB limit:
  - Single stripped LLVM multicall binary (`bin/llvm[.exe]`) hosting both `clang` and `lld`
  - Zero-duplication shims (`bin/clang`, `bin/ld.lld` / `ld64.lld` / `lld-link`)
  - Pruned clang builtin headers (`lib/clang/<major>/include/`)
  - Precompiled `lib/runtime_core_{dev,prod}.o`
  - Optional minimal OS CRT/sysroot (`--bundle-sysroot`) for bare machines without gcc/MSVC
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

DEFAULT_LLVM_VERSION = "19.1.7"
REPO_ROOT = Path(__file__).resolve().parent.parent

# Prune non-host / GPU / exotic-arch intrinsic headers from lib/clang/<ver>/include.
# Keep host-arch intrinsics intact (e.g. Windows <windows.h> -> <winnt.h> -> <immintrin.h> -> <x86gprintrin.h>).
_PRUNE_CLANG_COMMON_PREFIXES = (
    "altivec", "hexagon", "hlsl", "larch", "lasx", "lsx", "msa", "opencl",
    "ppc", "riscv", "s390", "sifive", "vecintrin", "velintrin", "wasm",
)
_PRUNE_CLANG_X86_ONLY_PREFIXES = (
    "amx", "avx", "bmi", "cet", "cldemote", "clflush", "clwb", "clzero", "cmpccxadd",
    "enqcmd", "f16c", "fma", "gfni", "hreset", "htm", "immintrin", "invpcid", "keylocker",
    "lwp", "lzcnt", "mm3dnow", "movdir", "mwaitx", "pconfig", "pku", "pmmintrin", "popcnt",
    "prfch", "ptwrite", "raoint", "rdpru", "rdseed", "rtm", "serialize", "sgx", "sha",
    "shstk", "sm3", "sm4", "sse", "tbm", "tsxldtrk", "uintr", "usermsr", "vaes", "vpclmul",
    "waitpkg", "wbnoinvd", "x86", "xmmintrin", "xop", "xsave", "xtest",
)
_PRUNE_CLANG_SUBDIRS = ("cuda_wrappers", "openmp_wrappers", "ppc_wrappers", "zos_wrappers", "llvm_libc_wrappers", "hlsl")

# Windows C trampoline source (~12 KB static binary) that dispatches to `<dir>\llvm.exe <subcmd> ...`
_WIN_TRAMPOLINE_C = r'''
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>

static void append_quoted(wchar_t **p, wchar_t *end, const wchar_t *arg) {
    int need_q = (*arg == 0);
    for (const wchar_t *s = arg; *s; s++) {
        if (*s == L' ' || *s == L'\t' || *s == L'"') { need_q = 1; break; }
    }
    if (need_q && *p < end) *(*p)++ = L'"';
    int bs = 0;
    for (const wchar_t *s = arg; *s; s++) {
        if (*s == L'\\') { bs++; continue; }
        if (*s == L'"') {
            for (int k = 0; k < bs * 2 + 1 && *p < end; k++) *(*p)++ = L'\\';
            bs = 0;
            if (*p < end) *(*p)++ = L'"';
        } else {
            for (int k = 0; k < bs && *p < end; k++) *(*p)++ = L'\\';
            bs = 0;
            if (*p < end) *(*p)++ = *s;
        }
    }
    for (int k = 0; k < (need_q ? bs * 2 : bs) && *p < end; k++) *(*p)++ = L'\\';
    if (need_q && *p < end) *(*p)++ = L'"';
}

int wmain(int argc, wchar_t **argv) {
    wchar_t self[MAX_PATH];
    DWORD n = GetModuleFileNameW(NULL, self, MAX_PATH);
    if (n == 0 || n >= MAX_PATH) return 127;
    wchar_t *slash = wcsrchr(self, L'\\');
    if (!slash) return 127;
    wcscpy(slash + 1, L"llvm.exe");

    static wchar_t cmd[32768];
    wchar_t *p = cmd, *end = cmd + 32760;
    append_quoted(&p, end, self);
    if (p < end) *p++ = L' ';
    append_quoted(&p, end, L"" PA_SUBCMD);
    for (int i = 1; i < argc; i++) {
        if (p < end) *p++ = L' ';
        append_quoted(&p, end, argv[i]);
    }
    *p = 0;

    STARTUPINFOW si = { sizeof(si) };
    PROCESS_INFORMATION pi = { 0 };
    if (!CreateProcessW(self, cmd, NULL, NULL, TRUE, 0, NULL, NULL, &si, &pi)) return 127;
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD code = 1;
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hProcess);
    CloseHandle(pi.hThread);
    return (int)code;
}
'''


def host_llvm_target() -> tuple[str, str]:
    arch = platform.machine().lower()
    if arch in ("x86_64", "amd64", "x64"):
        target = "X86"
        triple = {
            "linux": "x86_64-unknown-linux-gnu",
            "darwin": "x86_64-apple-darwin",
            "win32": "x86_64-w64-windows-gnu",
        }.get(sys.platform, "x86_64-unknown-linux-gnu")
        return target, triple
    if arch in ("arm64", "aarch64"):
        target = "AArch64"
        triple = {
            "linux": "aarch64-unknown-linux-gnu",
            "darwin": "arm64-apple-darwin",
            "win32": "aarch64-w64-windows-gnu",
        }.get(sys.platform, "aarch64-unknown-linux-gnu")
        return target, triple
    raise SystemExit(f"Unsupported host architecture for trimmed LLVM build: {arch}")


def run(cmd: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run(cmd, cwd=cwd, env=env, check=True)


def download_llvm_source(version: str, cache_dir: Path) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    src_dir = cache_dir / f"llvm-project-{version}.src"
    if (src_dir / "llvm" / "CMakeLists.txt").is_file() and (src_dir / "libunwind" / "include").is_dir():
        return src_dir
    tarball = cache_dir / f"llvm-project-{version}.src.tar.xz"
    url = f"https://github.com/llvm/llvm-project/releases/download/llvmorg-{version}/llvm-project-{version}.src.tar.xz"
    if not tarball.is_file():
        print(f"Downloading {url} ...", flush=True)
        urllib.request.urlretrieve(url, tarball)
    print(f"Extracting {tarball.name} (llvm, clang, lld, libunwind, cmake, third-party only) ...", flush=True)
    wanted = (
        f"llvm-project-{version}.src/llvm/",
        f"llvm-project-{version}.src/clang/",
        f"llvm-project-{version}.src/lld/",
        f"llvm-project-{version}.src/libunwind/",
        f"llvm-project-{version}.src/cmake/",
        f"llvm-project-{version}.src/third-party/",
    )
    with tarfile.open(tarball, "r:xz") as tf:
        members = [m for m in tf.getmembers() if m.name.startswith(wanted)]
        tf.extractall(cache_dir, members=members)
    return src_dir


def _find_tool(name: str) -> Optional[str]:
    """Locate a build tool (cmake/ninja), preferring the active Python's Scripts/bin dir."""
    ext = ".exe" if sys.platform == "win32" else ""
    cand = Path(sys.executable).resolve().parent / f"{name}{ext}"
    if cand.is_file():
        return str(cand)
    return shutil.which(name)


def configure_and_build(src_dir: Path, build_dir: Path, target: str, jobs: int) -> Path:
    build_dir.mkdir(parents=True, exist_ok=True)
    cmake = _find_tool("cmake")
    if not cmake:
        raise SystemExit("cmake not found on PATH")
    ninja = _find_tool("ninja")

    cfg = [
        cmake,
        "-S", str(src_dir / "llvm"),
        "-B", str(build_dir),
        *(["-G", "Ninja", f"-DCMAKE_MAKE_PROGRAM={ninja}"] if ninja else []),
        "-DCMAKE_BUILD_TYPE=MinSizeRel",
        f"-DLLVM_TARGETS_TO_BUILD={target}",
        "-DLLVM_ENABLE_PROJECTS=clang;lld",
        "-DLLVM_TOOL_LLVM_DRIVER_BUILD=ON",
        "-DBUILD_SHARED_LIBS=OFF",
        "-DLLVM_LINK_LLVM_DYLIB=OFF",
        "-DLLVM_BUILD_LLVM_DYLIB=OFF",
        "-DLLVM_BUILD_LLVM_C_DYLIB=OFF",
        "-DLLVM_TOOL_LLVM_SHLIB_BUILD=OFF",
        "-DLLVM_ENABLE_ASSERTIONS=OFF",
        "-DLLVM_ENABLE_ZLIB=OFF",
        "-DLLVM_ENABLE_ZSTD=OFF",
        "-DLLVM_ENABLE_LIBXML2=OFF",
        "-DLLVM_ENABLE_LIBEDIT=OFF",
        "-DLLVM_ENABLE_LIBPFM=OFF",
        "-DLLVM_ENABLE_PLUGINS=OFF",
        "-DLLVM_ENABLE_BINDINGS=OFF",
        "-DLLVM_ENABLE_OCAMLDOC=OFF",
        "-DLLVM_ENABLE_BACKTRACES=OFF",
        "-DLLVM_INCLUDE_TESTS=OFF",
        "-DLLVM_INCLUDE_EXAMPLES=OFF",
        "-DLLVM_INCLUDE_BENCHMARKS=OFF",
        "-DLLVM_INCLUDE_DOCS=OFF",
        "-DLLVM_INCLUDE_UTILS=OFF",
        "-DLLVM_BUILD_TOOLS=ON",
        "-DLLVM_BUILD_UTILS=OFF",
        "-DLLD_BUILD_TOOLS=ON",
        # Trim heavy standalone LLVM/Clang tools not needed by `pa-compiler` (keeps llvm-driver tiny)
        "-DLLVM_TOOL_BUGPOINT_BUILD=OFF",
        "-DLLVM_TOOL_DSYMUTIL_BUILD=OFF",
        "-DLLVM_TOOL_LLC_BUILD=OFF",
        "-DLLVM_TOOL_LLI_BUILD=OFF",
        "-DLLVM_TOOL_LLVM_COV_BUILD=OFF",
        "-DLLVM_TOOL_LLVM_DEBUGINFO_ANALYZER_BUILD=OFF",
        "-DLLVM_TOOL_LLVM_DWARFDUMP_BUILD=OFF",
        "-DLLVM_TOOL_LLVM_GSYMUTIL_BUILD=OFF",
        "-DLLVM_TOOL_LLVM_JITLINK_BUILD=OFF",
        "-DLLVM_TOOL_LLVM_LTO_BUILD=OFF",
        "-DLLVM_TOOL_LLVM_LTO2_BUILD=OFF",
        "-DLLVM_TOOL_LLVM_MCA_BUILD=OFF",
        "-DLLVM_TOOL_LLVM_OBJDUMP_BUILD=OFF",
        "-DLLVM_TOOL_LLVM_PDBUTIL_BUILD=OFF",
        "-DLLVM_TOOL_LLVM_PROFDATA_BUILD=OFF",
        "-DLLVM_TOOL_LLVM_REDUCE_BUILD=OFF",
        "-DLLVM_TOOL_OPT_BUILD=OFF",
        "-DLLVM_TOOL_SANCOV_BUILD=OFF",
        "-DCLANG_ENABLE_ARCMT=OFF",
        "-DCLANG_ENABLE_STATIC_ANALYZER=OFF",
        "-DCLANG_ENABLE_OBJC_REWRITER=OFF",
        "-DCLANG_INCLUDE_TESTS=OFF",
        "-DCLANG_INCLUDE_DOCS=OFF",
        "-DCLANG_TOOL_CLANG_CHECK_BUILD=OFF",
        "-DCLANG_TOOL_CLANG_EXTDEF_MAPPING_BUILD=OFF",
        "-DCLANG_TOOL_CLANG_FORMAT_BUILD=OFF",
        "-DCLANG_TOOL_CLANG_FUZZER_BUILD=OFF",
        "-DCLANG_TOOL_CLANG_IMPORT_TEST_BUILD=OFF",
        "-DCLANG_TOOL_CLANG_LINKER_WRAPPER_BUILD=OFF",
        "-DCLANG_TOOL_CLANG_NVLINK_WRAPPER_BUILD=OFF",
        "-DCLANG_TOOL_CLANG_OFFLOAD_BUNDLER_BUILD=OFF",
        "-DCLANG_TOOL_CLANG_OFFLOAD_PACKAGER_BUILD=OFF",
        "-DCLANG_TOOL_CLANG_REFACTOR_BUILD=OFF",
        "-DCLANG_TOOL_CLANG_RENAME_BUILD=OFF",
        "-DCLANG_TOOL_CLANG_REPL_BUILD=OFF",
        "-DCLANG_TOOL_CLANG_SCAN_DEPS_BUILD=OFF",
        "-DCLANG_TOOL_CLANG_SHLIB_BUILD=OFF",
        "-DCLANG_TOOL_DIAGTOOL_BUILD=OFF",
        "-DCLANG_TOOL_LIBCLANG_BUILD=OFF",
    ]
    if sys.platform == "linux":
        cfg += [
            "-DLLVM_STATIC_LINK_CXX_STDLIB=ON",
            "-DCMAKE_C_FLAGS=-ffunction-sections -fdata-sections",
            "-DCMAKE_CXX_FLAGS=-ffunction-sections -fdata-sections",
            "-DCMAKE_EXE_LINKER_FLAGS=-Wl,--gc-sections -s",
        ]
        if shutil.which("lld"):
            cfg.append("-DLLVM_USE_LINKER=lld")
    elif sys.platform == "darwin":
        cfg += [
            "-DCMAKE_C_FLAGS=-ffunction-sections -fdata-sections",
            "-DCMAKE_CXX_FLAGS=-ffunction-sections -fdata-sections",
            "-DCMAKE_EXE_LINKER_FLAGS=-Wl,-dead_strip",
        ]
    elif sys.platform == "win32":
        cfg += [
            "-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded",
            "-DCMAKE_C_FLAGS=/Gy",
            "-DCMAKE_CXX_FLAGS=/Gy",
            "-DCMAKE_EXE_LINKER_FLAGS=/OPT:REF /OPT:ICF",
        ]

    run(cfg)
    run([cmake, "--build", str(build_dir), "--target", "llvm-driver", "clang-resource-headers", f"-j{jobs}"])
    ext = ".exe" if sys.platform == "win32" else ""
    candidates = [
        build_dir / "bin" / f"llvm{ext}",
        build_dir / "bin" / f"llvm-driver{ext}",
        build_dir / "bin" / "MinSizeRel" / f"llvm{ext}",
        build_dir / "bin" / "MinSizeRel" / f"llvm-driver{ext}",
    ]
    exe = next((p for p in candidates if p.is_file()), None)
    if exe is None:
        raise SystemExit(f"Expected multicall binary not found under {build_dir / 'bin'}")
    return exe


def strip_binary(path: Path) -> None:
    if sys.platform == "linux" and shutil.which("strip"):
        run(["strip", "--strip-all", str(path)])
    elif sys.platform == "darwin" and shutil.which("strip"):
        run(["strip", "-x", str(path)])
    elif sys.platform == "win32" and shutil.which("llvm-strip"):
        run(["llvm-strip", "--strip-all", str(path)])


def install_shims(bin_dir: Path) -> None:
    if sys.platform == "win32":
        cl = shutil.which("cl")
        gcc = shutil.which("gcc")
        clang = shutil.which("clang")
        with tempfile.TemporaryDirectory(prefix="pa_shim_") as tmp:
            src = Path(tmp) / "shim.c"
            src.write_text(_WIN_TRAMPOLINE_C, encoding="utf-8")
            for subcmd, out_name in (("clang", "clang.exe"), ("ld.lld", "ld.lld.exe"), ("lld-link", "lld-link.exe")):
                out_exe = bin_dir / out_name
                if cl:
                    run([cl, "/nologo", "/O2", "/MT", f'/DPA_SUBCMD="{subcmd}"', str(src), f"/Fe:{out_exe}", "/link", "/OPT:REF", "/OPT:ICF"], cwd=Path(tmp))
                elif clang or gcc:
                    cc = clang or gcc
                    run([cc, "-Os", "-municode", f'-DPA_SUBCMD="{subcmd}"', str(src), "-o", str(out_exe), "-s"])
                else:
                    raise SystemExit("Need cl, clang, or gcc to compile 12KB Windows multicall shims")
    else:
        lld_name = "ld64.lld" if sys.platform == "darwin" else "ld.lld"
        for name in ("clang", lld_name, "ld.lld"):
            shim = bin_dir / name
            shim.write_text(f'#!/bin/sh\nexec "${{0%/*}}/llvm" {name} "$@"\n', encoding="utf-8")
            shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def copy_pruned_clang_headers(build_dir: Path, out_root: Path, llvm_version: str, target: str = "") -> None:
    major = llvm_version.split(".")[0]
    candidates = [
        build_dir / "lib" / "clang" / major / "include",
        build_dir / "lib" / "clang" / llvm_version / "include",
    ]
    src_inc = next((c for c in candidates if c.is_dir()), None)
    if src_inc is None:
        return
    prune_prefixes = list(_PRUNE_CLANG_COMMON_PREFIXES)
    if target == "X86":
        prune_prefixes.append("arm")
    elif target == "AArch64":
        prune_prefixes.extend(_PRUNE_CLANG_X86_ONLY_PREFIXES)
    dst_inc = out_root / "lib" / "clang" / major / "include"
    dst_inc.mkdir(parents=True, exist_ok=True)
    for item in src_inc.iterdir():
        lname = item.name.lower()
        if item.is_dir():
            if lname in _PRUNE_CLANG_SUBDIRS:
                continue
            shutil.copytree(item, dst_inc / item.name, dirs_exist_ok=True)
        elif item.is_file():
            if any(lname.startswith(p) for p in prune_prefixes):
                continue
            shutil.copy2(item, dst_inc / item.name)


def bundle_linux_sysroot(out_root: Path) -> bool:
    """Copy minimal glibc headers and CRT objects so bare Linux containers without libc6-dev can link."""
    if not os.path.isfile("/usr/include/stdio.h"):
        return False
    sr_inc = out_root / "sysroot" / "include"
    sr_lib = out_root / "sysroot" / "lib"
    sr_inc.mkdir(parents=True, exist_ok=True)
    sr_lib.mkdir(parents=True, exist_ok=True)

    header_files = (
        "stdio.h", "stdlib.h", "stdint.h", "string.h", "strings.h", "math.h", "setjmp.h", "limits.h",
        "errno.h", "ctype.h", "time.h", "unistd.h", "fcntl.h", "inttypes.h", "signal.h", "pthread.h",
        "sched.h", "features.h", "features-time64.h", "stdc-predef.h", "endian.h", "alloca.h",
        "wchar.h", "wctype.h", "locale.h", "float.h", "assert.h", "dlfcn.h", "dirent.h",
    )
    arch_inc = f"/usr/include/{platform.machine()}-linux-gnu"
    for base in ("/usr/include", arch_inc):
        if not os.path.isdir(base):
            continue
        for hf in header_files:
            p = Path(base) / hf
            if p.is_file():
                shutil.copy2(p, sr_inc / hf)
        for sub in ("bits", "gnu", "sys", "asm", "asm-generic"):
            sp = Path(base) / sub
            if sp.is_dir():
                shutil.copytree(sp, sr_inc / sub, dirs_exist_ok=True)
    linux_headers = (
        "linux/errno.h", "linux/falloc.h", "linux/limits.h", "linux/param.h",
        "linux/posix_types.h", "linux/stddef.h", "linux/types.h", "linux/sockios.h",
        "linux/sched/types.h",
    )
    for rel in linux_headers:
        src_h = Path("/usr/include") / rel
        if src_h.is_file():
            dst_h = sr_inc / rel
            dst_h.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_h, dst_h)

    lib_search = [
        Path(f"/usr/lib/{platform.machine()}-linux-gnu"),
        Path("/usr/lib64"),
        Path("/usr/lib"),
    ]
    # Locate GCC crtbegin/crtend/libgcc
    gcc = shutil.which("gcc")
    if gcc:
        r = subprocess.run([gcc, "-print-file-name=crtbeginS.o"], capture_output=True, text=True)
        if r.returncode == 0 and os.path.isfile(r.stdout.strip()):
            lib_search.append(Path(r.stdout.strip()).parent)

    want_libs = (
        "crt1.o", "Scrt1.o", "crti.o", "crtn.o", "crtbegin.o", "crtend.o", "crtbeginS.o", "crtendS.o",
        "crtbeginT.o", "libc_nonshared.a", "libgcc.a", "libgcc_eh.a",
    )
    for d in lib_search:
        if not d.is_dir():
            continue
        for name in want_libs:
            p = d / name
            if p.is_file() and not (sr_lib / name).exists():
                shutil.copy2(p, sr_lib / name)
    return any(sr_lib.iterdir())


def bundle_windows_mingw_sysroot(out_root: Path, mingw_dir: Path) -> bool:
    """Extract a minimal MinGW-w64 UCRT sysroot (C headers + CRT/import libs; prunes DirectX/COM)."""
    if not mingw_dir.is_dir():
        return False
    sr_inc = out_root / "sysroot" / "include"
    sr_lib = out_root / "sysroot" / "lib"
    sr_inc.mkdir(parents=True, exist_ok=True)
    sr_lib.mkdir(parents=True, exist_ok=True)

    inc_candidates = (mingw_dir / "x86_64-w64-mingw32" / "include", mingw_dir / "include")
    src_inc = next((d for d in inc_candidates if (d / "windows.h").is_file()), None)
    if src_inc is None:
        src_inc = next((d for d in inc_candidates if d.is_dir()), mingw_dir / "include")

    prune_inc_prefixes = (
        "d2d", "d3d", "ddraw", "dinput", "dmusic", "dplay", "dsound", "dx", "gdiplus", "gl", "mf",
        "mshtml", "msxml", "netfw", "odbc", "ole", "sapi", "shlobj", "sql", "uiautomation", "wbem",
        "wia", "winhttp", "wininet", "xaml",
    )
    if src_inc.is_dir():
        for item in src_inc.iterdir():
            lname = item.name.lower()
            if item.is_file() and not any(lname.startswith(p) for p in prune_inc_prefixes):
                shutil.copy2(item, sr_inc / item.name)
            elif item.is_dir() and lname in ("sys", "sec_api", "sdks", "psdk_inc", "crt"):
                shutil.copytree(item, sr_inc / item.name, dirs_exist_ok=True)

    want_libs = (
        "crt2.o", "dllcrt2.o", "crtbegin.o", "crtend.o",
        "libmingw32.a", "libmingwex.a", "libucrt.a", "libucrtbase.a", "libmsvcrt.a", "libmoldname.a",
        "libkernel32.a", "libadvapi32.a", "libshell32.a", "libuser32.a", "libm.a",
        "libbcrypt.a", "libws2_32.a",
        "libwinpthread.a", "libpthread.a", "libgcc.a", "libgcc_eh.a",
    )
    search_libs: list[Path] = []
    for cand in (mingw_dir / "lib", mingw_dir / "x86_64-w64-mingw32" / "lib"):
        if cand.is_dir() and cand not in search_libs:
            search_libs.append(cand)
    for p in mingw_dir.rglob("libclang_rt.builtins*.a"):
        if p.parent not in search_libs:
            search_libs.append(p.parent)
        shutil.copy2(p, sr_lib / p.name)
    for p in mingw_dir.rglob("libgcc.a"):
        if p.parent not in search_libs:
            search_libs.append(p.parent)
    for d in search_libs:
        if not d.is_dir():
            continue
        for name in want_libs:
            p = d / name
            if p.is_file() and not (sr_lib / name).exists():
                shutil.copy2(p, sr_lib / name)
    required = ("crt2.o", "libmingw32.a", "libmingwex.a", "libkernel32.a", "libmsvcrt.a")
    missing = [name for name in required if not (sr_lib / name).is_file()]
    if missing:
        raise SystemExit(
            f"ERROR: Windows MinGW sysroot missing required libs {missing} (searched {[str(d) for d in search_libs]})"
        )
    return True


def _macos_sdk_path() -> Optional[str]:
    if sys.platform != "darwin":
        return None
    env_sdk = os.environ.get("SDKROOT")
    if env_sdk and os.path.isdir(env_sdk):
        return env_sdk
    xcrun = shutil.which("xcrun")
    if xcrun:
        r = subprocess.run([xcrun, "--show-sdk-path"], capture_output=True, text=True)
        sdk = r.stdout.strip()
        if r.returncode == 0 and sdk and os.path.isdir(sdk):
            return sdk
    for fallback in (
        "/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk",
        "/Applications/Xcode.app/Contents/Developer/Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk",
    ):
        if os.path.isdir(fallback):
            return fallback
    return None


def precompile_runtime_core(out_root: Path, triple: str, llvm_version: str) -> bool:
    core_c = REPO_ROOT / "pa_lang" / "runtime_core.c"
    if not core_c.is_file():
        return False
    major = llvm_version.split(".")[0]
    clang = out_root / "bin" / ("clang.exe" if sys.platform == "win32" else "clang")
    res_dir = out_root / "lib" / "clang" / major
    obj_ext = ".obj" if sys.platform == "win32" else ".o"
    pic = [] if sys.platform == "win32" else ["-fPIC"]
    base_flags = [str(clang), "-O2", *pic]
    if triple:
        base_flags.append(f"--target={triple}")
    if res_dir.is_dir():
        base_flags.append(f"-resource-dir={res_dir}")
    if sys.platform == "darwin":
        sdk = _macos_sdk_path()
        if sdk:
            base_flags += ["-isysroot", sdk]
    sr = out_root / "sysroot"
    if sys.platform == "win32" and sr.is_dir():
        base_flags += [f"--sysroot={sr}", "-isystem", str(sr / "include")]

    for mode in ("dev", "prod"):
        out_obj = out_root / "lib" / f"runtime_core_{mode}{obj_ext}"
        cmd = [*base_flags, f"-DPA_MODE_PROD={1 if mode == 'prod' else 0}", "-c", str(core_c), "-o", str(out_obj)]
        try:
            run(cmd)
        except subprocess.CalledProcessError:
            return False
    return True


def measure_compressed_mb(root: Path) -> tuple[float, float]:
    raw_bytes = sum(p.stat().st_size for p in root.rglob("*") if p.is_file() and not p.is_symlink())
    with tempfile.TemporaryDirectory(prefix="pa_tc_zip_") as tmpdir:
        zip_path = Path(tmpdir) / "toolchain.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for p in sorted(root.rglob("*")):
                if p.is_file() and not p.is_symlink():
                    zf.write(p, p.relative_to(root))
        comp_bytes = zip_path.stat().st_size
    return raw_bytes / (1024 * 1024), comp_bytes / (1024 * 1024)


def main() -> int:
    ap = argparse.ArgumentParser(description="Build trimmed native-only LLVM multicall toolchain for pa-compiler")
    ap.add_argument("--llvm-version", default=DEFAULT_LLVM_VERSION)
    ap.add_argument("--work-dir", default=str(REPO_ROOT / "build" / "llvm_work"))
    ap.add_argument("--output-dir", required=True, help="Output directory for pa_lang/_toolchain contents")
    ap.add_argument("--jobs", type=int, default=max(1, os.cpu_count() or 2))
    ap.add_argument("--bundle-sysroot", action="store_true", help="Bundle minimal OS CRT/headers sysroot")
    ap.add_argument("--mingw-sysroot", help="Windows only: path to llvm-mingw / ucrt64 root for minimal sysroot")
    ap.add_argument("--max-compressed-mb", type=float, default=88.0, help="Fail if zip-compressed toolchain exceeds this MB limit")
    args = ap.parse_args()

    target, triple = host_llvm_target()
    work_dir = Path(args.work_dir).resolve()
    out_root = Path(args.output_dir).resolve()
    if out_root.exists():
        shutil.rmtree(out_root)
    (out_root / "bin").mkdir(parents=True, exist_ok=True)
    (out_root / "lib").mkdir(parents=True, exist_ok=True)

    src_dir = download_llvm_source(args.llvm_version, work_dir / "src")
    llvm_bin = configure_and_build(src_dir, work_dir / "build", target, args.jobs)

    dst_llvm = out_root / "bin" / llvm_bin.name
    shutil.copy2(llvm_bin, dst_llvm)
    strip_binary(dst_llvm)
    install_shims(out_root / "bin")
    copy_pruned_clang_headers(work_dir / "build", out_root, args.llvm_version, target)

    has_sysroot = False
    if args.bundle_sysroot:
        if sys.platform == "linux":
            has_sysroot = bundle_linux_sysroot(out_root)
        elif sys.platform == "win32" and args.mingw_sysroot:
            has_sysroot = bundle_windows_mingw_sysroot(out_root, Path(args.mingw_sysroot))

    precompiled = precompile_runtime_core(out_root, triple if (sys.platform == "win32" and has_sysroot) else "", args.llvm_version)

    raw_mb, comp_mb = measure_compressed_mb(out_root)
    manifest = {
        "llvm_version": args.llvm_version,
        "target": target,
        "triple": triple if (sys.platform == "win32" and has_sysroot) else "",
        "platform": sys.platform,
        "arch": platform.machine(),
        "multicall": True,
        "has_sysroot": has_sysroot,
        "precompiled_core": precompiled,
        "uncompressed_mb": round(raw_mb, 2),
        "compressed_mb": round(comp_mb, 2),
    }
    (out_root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Trimmed LLVM toolchain ready at {out_root}: {raw_mb:.1f} MB raw / {comp_mb:.1f} MB zip-compressed")
    if comp_mb > args.max_compressed_mb:
        raise SystemExit(f"ERROR: compressed toolchain {comp_mb:.1f} MB exceeds limit {args.max_compressed_mb:.1f} MB!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
