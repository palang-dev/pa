"""Stage 5 Native Self-Hosted Backend bridge (default on POSIX; opt-out via `--python-backend` / `PA_NATIVE=0`).

Discovers or builds-and-caches the zero-Python self-hosted `pac_mini` compiler
(`bootstrap/pac_mini.pa`) and routes pure-Pa `check`, `build`, `run`, `test`,
`sig`, and `init` commands through it by default, with automatic fallback to
the Python backend for `.paw` CPython bridges, unsafe `ptr[T]`/`alloc`/`free`,
Windows toolchains, or wheel installs without `bootstrap/`.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import sysconfig
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent
REPO_ROOT = PKG_DIR.parent
BOOTSTRAP_DIR = REPO_ROOT / "bootstrap"
PAC_MINI_PA = BOOTSTRAP_DIR / "pac_mini.pa"
RUNTIME_CORE_C = PKG_DIR / "runtime_core.c"
RUNTIME_STDLIB_C = PKG_DIR / "runtime_stdlib.c"
STDLIB_DIR = PKG_DIR / "stdlib"


def _resolve_bootstrap_dir() -> Path | None:
    """Return the native compiler source dir from `PA_BOOTSTRAP_DIR` or legacy `bootstrap/`."""
    env_dir = os.environ.get("PA_BOOTSTRAP_DIR", "").strip()
    if env_dir:
        p = Path(env_dir).expanduser().resolve()
        if (p / "pac_mini.pa").is_file():
            return p
    if PAC_MINI_PA.is_file():
        return BOOTSTRAP_DIR
    return None

_IMPORT_RE = re.compile(r"^\s*(?:import|from)\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)


def _default_cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME")
    if base:
        return Path(base) / "pa-lang"
    return Path.home() / ".cache" / "pa-lang"


def _bootstrap_fingerprint(bdir: Path | None = None) -> str:
    root = bdir or _resolve_bootstrap_dir() or BOOTSTRAP_DIR
    h = hashlib.sha256()
    for p in sorted(root.glob("*.pa")):
        h.update(p.name.encode("utf-8"))
        h.update(b"\0")
        h.update(p.read_bytes())
        h.update(b"\0")
    return h.hexdigest()[:16]


def ensure_ir2obj_helper(cache_dir: Path | None = None) -> Path:
    """Ensure a tiny cached llvmlite IR->object helper exists when `clang` is not in PATH."""
    cdir = cache_dir or _default_cache_dir()
    cdir.mkdir(parents=True, exist_ok=True)
    helper = cdir / "ir2obj.py"
    script = (
        f"#!{sys.executable}\n"
        "import sys, llvmlite.binding as llvm\n"
        "llvm.initialize_native_target()\n"
        "llvm.initialize_native_asmprinter()\n"
        "tm = llvm.Target.from_default_triple().create_target_machine(opt=2, reloc='pic')\n"
        "mod = llvm.parse_assembly(open(sys.argv[1], encoding='utf-8').read())\n"
        "mod.triple = tm.triple\n"
        "mod.data_layout = str(tm.target_data)\n"
        "mod.verify()\n"
        "try:\n"
        "    pb = llvm.create_pass_builder(tm, llvm.create_pipeline_tuning_options(speed_level=2))\n"
        "    pb.getModulePassManager().run(mod, pb)\n"
        "except Exception:\n"
        "    pass\n"
        "open(sys.argv[2], 'wb').write(tm.emit_object(mod))\n"
    )
    if not helper.is_file() or helper.read_text(encoding="utf-8") != script:
        helper.write_text(script, encoding="utf-8")
        helper.chmod(helper.stat().st_mode | stat.S_IXUSR)
    return helper


def is_native_enabled(args=None) -> bool:
    """Return True when the self-hosted native backend should be preferred (Stage 5 default)."""
    if getattr(args, "python_backend", False):
        return False
    if getattr(args, "native", False):
        return True
    env = os.environ.get("PA_NATIVE", "").strip().lower()
    if env in ("0", "false", "no", "off"):
        return False
    if env in ("1", "true", "yes", "on"):
        return True
    return True


def is_native_explicit(args=None) -> bool:
    """Return True only when the user explicitly forced native mode via `--native` or `PA_NATIVE=1`."""
    if getattr(args, "python_backend", False):
        return False
    if getattr(args, "native", False):
        return True
    return os.environ.get("PA_NATIVE", "").strip().lower() in ("1", "true", "yes", "on")


def _is_fast_backend_host() -> bool:
    """Return True when this host can execute zero-libc `--backend fast` binaries natively."""
    if sys.platform != "linux":
        return False
    return platform.machine().lower() in ("x86_64", "amd64", "aarch64", "arm64")


def _prune_cached_pac_mini(cdir: Path, keep: int = 3) -> None:
    """Keep only the most recently modified `pac_mini-*` binaries in `cdir`."""
    try:
        bins = [
            p for p in cdir.glob("pac_mini-*")
            if p.is_file() and not p.name.endswith(".tmp")
        ]
        if len(bins) <= keep:
            return
        bins.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in bins[keep:]:
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        pass


def _find_latest_cached_pac_mini(cdir: Path) -> Path | None:
    """Return the newest cached `pac_mini-*` binary in `cdir`, if any."""
    try:
        bins = [
            p for p in cdir.glob("pac_mini-*")
            if p.is_file() and not p.name.endswith(".tmp") and os.access(p, os.X_OK)
        ]
        if not bins:
            return None
        bins.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return bins[0]
    except OSError:
        return None


def ensure_bundled_clang_wrapper(cache_dir: Path | None = None) -> Path | None:
    """Create a tiny cached wrapper invoking bundled LLVM `clang` with required link/sysroot flags."""
    if sys.platform == "win32":
        return None
    from .toolchain import find_bundled_toolchain

    tc = find_bundled_toolchain()
    if tc is None:
        return None
    cdir = cache_dir or _default_cache_dir()
    try:
        cdir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    argv = [*tc.clang_argv, *tc.link_flags()]
    quoted = " ".join(shlex.quote(a) for a in argv)
    script = f"#!/bin/sh\nexec {quoted} \"$@\"\n"
    key = hashlib.sha256(script.encode("utf-8")).hexdigest()[:12]
    wrapper = cdir / f"bundled-clang-{key}.sh"
    try:
        if not wrapper.is_file() or wrapper.read_text(encoding="utf-8") != script:
            wrapper.write_text(script, encoding="utf-8")
            wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return wrapper
    except OSError:
        return None


def pac_mini_status(cache_dir: Path | None = None) -> dict:
    """Inspect self-hosted `pac_mini` availability without triggering a build (for `pac doctor`)."""
    enabled = is_native_enabled(None)
    fast_host = _is_fast_backend_host()
    if not enabled:
        return {"enabled": False, "source": "disabled", "path": None, "fast_backend_host": fast_host}
    env_bin = os.environ.get("PA_NATIVE_BIN")
    if env_bin:
        p = Path(env_bin)
        if p.is_file() and os.access(p, os.X_OK):
            return {"enabled": True, "source": "PA_NATIVE_BIN", "path": str(p), "fast_backend_host": fast_host}
    if sys.platform == "win32":
        return {"enabled": True, "source": "unavailable", "path": None, "fast_backend_host": False}
    try:
        import pa_toolchain  # type: ignore[import-not-found]

        bundled = pa_toolchain.pac_mini_path()
        if bundled is not None:
            bp = Path(bundled)
            if bp.is_file() and os.access(bp, os.X_OK):
                return {"enabled": True, "source": "pa-toolchain", "path": str(bp), "fast_backend_host": fast_host}
    except Exception:
        pass
    bdir = _resolve_bootstrap_dir()
    if bdir is not None:
        pac_mini_pa = bdir / "pac_mini.pa"
        cdir = cache_dir or _default_cache_dir()
        cached = cdir / f"pac_mini-{_bootstrap_fingerprint(bdir)}"
        if cached.is_file() and os.access(cached, os.X_OK):
            return {"enabled": True, "source": "cache", "path": str(cached), "fast_backend_host": fast_host}
        return {"enabled": True, "source": "source-buildable", "path": str(pac_mini_pa), "fast_backend_host": fast_host}
    return {"enabled": True, "source": "unavailable", "path": None, "fast_backend_host": fast_host}


def find_or_build_pac_mini(cache_dir: Path | None = None, *, build_if_missing: bool = True) -> Path | None:
    """Return path to native `pac_mini` binary (from PA_NATIVE_BIN, pa-toolchain, cache, or on-demand build)."""
    env_bin = os.environ.get("PA_NATIVE_BIN")
    if env_bin:
        p = Path(env_bin)
        if p.is_file() and os.access(p, os.X_OK):
            return p
    if sys.platform == "win32":
        return None
    try:
        import pa_toolchain  # type: ignore[import-not-found]

        bundled = pa_toolchain.pac_mini_path()
        if bundled is not None:
            bp = Path(bundled)
            if bp.is_file() and os.access(bp, os.X_OK):
                return bp
    except Exception:
        pass
    bdir = _resolve_bootstrap_dir()
    if bdir is None:
        return None
    pac_mini_pa = bdir / "pac_mini.pa"
    cdir = cache_dir or _default_cache_dir()
    try:
        cdir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    fp = _bootstrap_fingerprint(bdir)
    cached = cdir / f"pac_mini-{fp}"
    if cached.is_file() and os.access(cached, os.X_OK):
        return cached
    if not build_if_missing:
        return None

    tmp_out = cdir / f"pac_mini-{fp}.{os.getpid()}.tmp"
    boot_mode = os.environ.get("PA_NATIVE_BOOTSTRAP", "auto").strip().lower()
    if boot_mode != "llvm" and _is_fast_backend_host():
        seed = _find_latest_cached_pac_mini(cdir)
        if seed is not None:
            try:
                res = subprocess.run(
                    [
                        str(seed),
                        "build",
                        "--backend",
                        "fast",
                        "--stdlib",
                        str(STDLIB_DIR),
                        str(pac_mini_pa),
                        "-o",
                        str(tmp_out),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=30,
                )
                if res.returncode == 0 and tmp_out.is_file() and os.access(tmp_out, os.X_OK):
                    os.replace(tmp_out, cached)
                    _prune_cached_pac_mini(cdir)
                    return cached
            except Exception:
                pass
            try:
                tmp_out.unlink(missing_ok=True)
            except OSError:
                pass

    from .build import compile_pa

    try:
        built = Path(compile_pa(str(pac_mini_pa), out=str(tmp_out), mode="prod"))
        os.replace(built, cached)
        _prune_cached_pac_mini(cdir)
        return cached
    except Exception:
        try:
            tmp_out.unlink(missing_ok=True)
        except OSError:
            pass
        return None


def _resolve_pa_candidate(rel: str, search_dirs: list[Path]) -> tuple[Path | None, bool]:
    """Return (pa_file, is_paw_hit) for a slash-separated module path across search_dirs."""
    for sd in search_dirs:
        if (sd / f"{rel}.paw").is_file():
            return None, True
        c1 = sd / f"{rel}.pa"
        if c1.is_file():
            return c1, False
        c2 = sd / rel / "__init__.pa"
        if c2.is_file():
            return c2, False
    return None, False


def _ast_needs_python_backend(
    tree: ast.AST, cur_dir: Path, search_dirs: list[Path], out_deps: list[Path]
) -> bool:
    all_dirs = [cur_dir, *search_dirs]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for al in node.names:
                rel = al.name.replace(".", "/")
                pa_f, is_paw = _resolve_pa_candidate(rel, all_dirs)
                if is_paw or pa_f is None:
                    return True
                out_deps.append(pa_f)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level == 0 and mod.startswith("libpa."):
                continue
            base_dirs = all_dirs
            if node.level > 0:
                b = cur_dir
                for _ in range(node.level - 1):
                    b = b.parent
                base_dirs = [b]
            rel_mod = mod.replace(".", "/")
            mod_pa: Path | None = None
            if rel_mod:
                mod_pa, is_paw = _resolve_pa_candidate(rel_mod, base_dirs)
                if is_paw:
                    return True
                if mod_pa is not None:
                    out_deps.append(mod_pa)
            for al in node.names:
                sub_rel = f"{rel_mod}/{al.name}" if rel_mod else al.name
                sub_pa, sub_paw = _resolve_pa_candidate(sub_rel, base_dirs)
                if sub_paw:
                    return True
                if sub_pa is not None:
                    out_deps.append(sub_pa)
                elif mod_pa is None:
                    return True
        elif isinstance(node, ast.Subscript):
            if isinstance(node.value, ast.Name) and node.value.id == "ptr":
                return True
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in ("alloc", "free"):
                return True
    return False


def needs_python_backend(pa_path: str, include_dirs: list[str] | None = None) -> bool:
    """Return True if `pa_path` (or any local `.pa` import) uses Python-backend-only features."""
    visited: set[Path] = set()
    pa_env = [Path(p) for p in os.environ.get("PA_PATH", "").split(os.pathsep) if p]
    dirs = [Path(d) for d in (include_dirs or [])] + pa_env

    def _walk(fp: Path) -> bool:
        rp = fp.resolve()
        if rp in visited or not rp.is_file():
            return False
        visited.add(rp)
        try:
            text = rp.read_text(encoding="utf-8")
            tree = ast.parse(text, str(rp))
        except (OSError, SyntaxError):
            return False
        deps: list[Path] = []
        if _ast_needs_python_backend(tree, rp.parent, dirs, deps):
            return True
        for dep in deps:
            if _walk(dep):
                return True
        return False

    return _walk(Path(pa_path))


def has_paw_dependency(pa_path: str, include_dirs: list[str] | None = None) -> bool:
    """Return True if `pa_path` (or any local `.pa` import) imports a `.paw` Python bridge."""
    visited: set[Path] = set()
    dirs = [Path(d) for d in (include_dirs or [])]

    def _walk(fp: Path) -> bool:
        rp = fp.resolve()
        if rp in visited or not rp.is_file():
            return False
        visited.add(rp)
        try:
            text = rp.read_text(encoding="utf-8")
        except OSError:
            return False
        search_dirs = [rp.parent, *dirs]
        for m in _IMPORT_RE.finditer(text):
            mod = m.group(1)
            if mod == "libpa":
                continue
            for sd in search_dirs:
                if (sd / f"{mod}.paw").is_file():
                    return True
                cand_pa = sd / f"{mod}.pa"
                if cand_pa.is_file():
                    if _walk(cand_pa):
                        return True
                    break
        return False

    return _walk(Path(pa_path))


def _toolchain_args(cache_dir: Path | None = None) -> list[str] | None:
    args = [
        "--runtime",
        str(RUNTIME_CORE_C),
        "--stdlib-rt",
        str(RUNTIME_STDLIB_C),
        "--stdlib",
        str(STDLIB_DIR),
    ]
    env_clang = os.environ.get("PA_CLANG", "").strip()
    if env_clang:
        resolved = shutil.which(env_clang) or (env_clang if os.path.isfile(env_clang) else "")
        if resolved:
            args += ["--clang", resolved]
            return args
    bundled_wrapper = ensure_bundled_clang_wrapper(cache_dir)
    if bundled_wrapper is not None:
        args += ["--clang", str(bundled_wrapper)]
        return args
    clang = shutil.which("clang")
    if clang:
        args += ["--clang", clang]
        return args
    if importlib.util.find_spec("llvmlite") is not None:
        args += ["--ir2obj", str(ensure_ir2obj_helper(cache_dir))]
        env_cc = os.environ.get("PA_CC", "").strip()
        if env_cc:
            resolved_cc = shutil.which(env_cc) or (env_cc if os.path.isfile(env_cc) else "")
            if resolved_cc:
                args += ["--cc", resolved_cc]
        return args
    return None


def native_check(
    files: list[str],
    *,
    fix: bool = False,
    strict: bool = False,
    ai_diagnostic: bool = False,
    compact: bool = False,
    max_tickets: int | None = None,
    include_dirs: list[str] | None = None,
    pac_mini_bin: Path | None = None,
) -> int | None:
    """Run native `pac_mini check` on `.pa` files. Returns None if unavailable or Python-only."""
    if include_dirs and len(include_dirs) > 1:
        return None
    if not files or any(f.endswith(".paw") or needs_python_backend(f, include_dirs) for f in files):
        return None
    bin_path = pac_mini_bin or find_or_build_pac_mini()
    if bin_path is None:
        return None

    from .diagnostics import ROOT_CAUSE_PRIORITY

    all_diags: list[dict] = []
    has_err = False
    for f in files:
        cmd = [str(bin_path), "check", "--stdlib", str(STDLIB_DIR)]
        if strict:
            cmd.append("--strict")
        if fix:
            cmd.append("--fix")
        if include_dirs:
            cmd += ["-I", include_dirs[0]]
        cmd.append(f)
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        try:
            rep = json.loads(res.stdout)
        except json.JSONDecodeError:
            if res.stderr:
                sys.stderr.write(res.stderr)
            return res.returncode or 1
        if rep.get("errors", 0) > 0:
            has_err = True
        if fix and rep.get("fixed", 0) > 0:
            print(f"{f}: fixed {rep['fixed']} issue(s)", file=sys.stderr)
        for d in rep.get("diagnostics", []):
            entry = {
                "file": rep.get("file", f),
                "line": d["line"],
                "col": d["col"],
                "severity": d["severity"],
                "code": d["code"],
                "category": d.get("category", ""),
                "summary": d.get("summary", ""),
                "strategy": d.get("strategy", ""),
                "rule_doc": d.get("rule_doc", ""),
            }
            if d.get("file"):
                entry["file"] = d["file"]
            all_diags.append(entry)

    limit = max_tickets
    if limit is None and compact:
        limit = 1
    shown = all_diags
    if limit and limit > 0 and len(all_diags) > limit:
        shown = sorted(
            all_diags,
            key=lambda d: (
                0 if d["severity"] == "error" else 1,
                ROOT_CAUSE_PRIORITY.get(d["code"], 90),
                d["line"],
                d["col"],
            ),
        )[:limit]

    if ai_diagnostic or compact:
        if compact:
            multi = len(files) > 1
            target_file = files[0] if len(files) == 1 else None
            out_items = []
            for d in shown:
                item: dict = {"code": d["code"], "severity": d["severity"]}
                if multi or (target_file and d["file"] != target_file):
                    item["file"] = d["file"]
                item["line"] = d["line"]
                item["summary"] = d["summary"]
                if d["strategy"]:
                    item["causal_chain"] = d["strategy"]
                if d["rule_doc"]:
                    item["rule_doc"] = d["rule_doc"]
                out_items.append(item)
            print(json.dumps(out_items, ensure_ascii=False, separators=(",", ":")))
        else:
            out_items = []
            for d in shown:
                item = {
                    "code": d["code"],
                    "category": d["category"],
                    "severity": d["severity"],
                    "location": {"file": d["file"], "line": d["line"], "col": d["col"]},
                    "summary": d["summary"],
                    "repair_plan": {"strategy": d["strategy"]},
                }
                if d["rule_doc"]:
                    item["rule_doc"] = d["rule_doc"]
                out_items.append(item)
            print(json.dumps(out_items, ensure_ascii=False, indent=2))
    else:
        for d in shown:
            msg = f": {d['summary']}" if d["summary"] else ""
            print(f"{d['file']}:{d['line']}:{d['col']}: {d['severity']} {d['code']}{msg}")
    return 1 if has_err else 0


def native_build(
    pa_path: str,
    *,
    out: str | None = None,
    shared: bool = False,
    abi3: bool = False,
    emit_ir: bool = False,
    mode: str = "dev",
    backend: str = "auto",
    target: str | None = None,
    include_dirs: list[str] | None = None,
    strict: bool = False,
    pac_mini_bin: Path | None = None,
) -> tuple[int, str, str] | None:
    """Compile `pa_path` via self-hosted `pac_mini`. Returns None to trigger Python fallback."""
    if include_dirs and len(include_dirs) > 1:
        return None
    if needs_python_backend(pa_path, include_dirs):
        return None
    bin_path = pac_mini_bin or find_or_build_pac_mini()
    if bin_path is None:
        return None

    out_path = out
    if not out_path and not emit_ir:
        stem = os.path.splitext(pa_path)[0]
        if shared:
            ext = ".dylib" if sys.platform == "darwin" else (".pyd" if sys.platform == "win32" else ".so")
            out_path = stem + ext
        else:
            out_path = stem + (".exe" if sys.platform == "win32" else "")

    cmd = [str(bin_path), "build", "--mode", mode, "--backend", backend]
    if target:
        cmd += ["--target", target]
    if strict:
        cmd.append("--strict")
    if emit_ir:
        cmd.append("--emit-ir")
    if shared:
        cmd.append("--shared")
        if abi3:
            cmd.append("--abi3")
        py_inc = sysconfig.get_path("include")
        if py_inc:
            cmd += ["--py-include", py_inc]
        cmd += ["--interop-inc", str(PKG_DIR)]
    if include_dirs:
        cmd += ["-I", include_dirs[0]]
    if emit_ir or backend == "fast" or target:
        cmd += ["--stdlib", str(STDLIB_DIR)]
    else:
        tc_args = _toolchain_args()
        if tc_args is None:
            if backend == "auto" and mode in ("dev", "auto") and not shared and sys.platform == "linux":
                cmd += ["--stdlib", str(STDLIB_DIR)]
            else:
                return None
        else:
            cmd += tc_args
    if out_path:
        cmd += ["-o", out_path]
    cmd.append(pa_path)
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode == 2 and "no clang found" in res.stderr:
        return None
    return res.returncode, (out_path or res.stdout), res.stderr


def native_run(
    pa_path: str,
    *,
    mode: str = "dev",
    backend: str = "auto",
    include_dirs: list[str] | None = None,
    strict: bool = False,
    prog_args: list[str] | None = None,
    pac_mini_bin: Path | None = None,
) -> int | None:
    """Compile and execute `pa_path` via self-hosted `pac_mini`. Returns None for Python fallback."""
    if include_dirs and len(include_dirs) > 1:
        return None
    if needs_python_backend(pa_path, include_dirs):
        return None
    bin_path = pac_mini_bin or find_or_build_pac_mini()
    if bin_path is None:
        return None
    cmd = [str(bin_path), "run", "--mode", mode, "--backend", backend]
    if strict:
        cmd.append("--strict")
    if include_dirs:
        cmd += ["-I", include_dirs[0]]
    if backend == "fast":
        cmd += ["--stdlib", str(STDLIB_DIR)]
    else:
        tc_args = _toolchain_args()
        if tc_args is None:
            if backend == "auto" and mode in ("dev", "auto") and sys.platform == "linux":
                cmd += ["--stdlib", str(STDLIB_DIR)]
            else:
                return None
        else:
            cmd += tc_args
    cmd.append(pa_path)
    if prog_args:
        cmd += ["--", *prog_args]
    res = subprocess.run(cmd, check=False)
    if res.returncode == 2 and _toolchain_args() is None:
        return None
    return res.returncode


def native_test(
    pa_path: str,
    *,
    mode: str = "dev",
    backend: str = "auto",
    include_dirs: list[str] | None = None,
    pac_mini_bin: Path | None = None,
) -> int | None:
    """Discover and run `test_*()` functions via self-hosted `pac_mini test`."""
    if include_dirs and len(include_dirs) > 1:
        return None
    bin_path = pac_mini_bin or find_or_build_pac_mini()
    if bin_path is None:
        return None
    cmd = [str(bin_path), "test", "--mode", mode, "--backend", backend]
    if include_dirs:
        cmd += ["-I", include_dirs[0]]
    if backend == "fast":
        cmd += ["--stdlib", str(STDLIB_DIR)]
    else:
        tc_args = _toolchain_args()
        if tc_args is None:
            if backend == "auto" and mode in ("dev", "auto") and sys.platform == "linux":
                cmd += ["--stdlib", str(STDLIB_DIR)]
            else:
                return None
        else:
            cmd += tc_args
    cmd.append(pa_path)
    res = subprocess.run(cmd, check=False)
    return res.returncode


def _dir_has_paw(root: str) -> bool:
    for r, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("__pycache__", "node_modules", "dist", "build")]
        for fn in files:
            if fn.endswith(".paw"):
                return True
    return False


def native_sig(
    target: str,
    *,
    as_json: bool = False,
    as_pai: bool = False,
    include_private: bool = False,
    output: str | None = None,
    include_dirs: list[str] | None = None,
    pac_mini_bin: Path | None = None,
) -> int | None:
    """Emit compact symbol signatures via self-hosted `pac_mini sig`.

    Returns None (caller falls back to Python `sig_cmd`) for `.paw` targets, directories containing
    `.paw`, multiple `-I` dirs, or a stale `pac_mini` whose `--json` lacks the Python schema.
    """
    if include_dirs and len(include_dirs) > 1:
        return None
    if target.endswith(".paw"):
        return None
    if os.path.isdir(target) and _dir_has_paw(target):
        return None
    bin_path = pac_mini_bin or find_or_build_pac_mini()
    if bin_path is None:
        return None
    cmd = [str(bin_path), "sig", "--stdlib", str(STDLIB_DIR)]
    if as_json:
        cmd.append("--json")
    if as_pai:
        cmd.append("--pai")
    if include_private:
        cmd.append("--include-private")
    if output and not as_json:
        cmd += ["-o", output]
    if include_dirs:
        cmd += ["-I", include_dirs[0]]
    cmd.append(target)
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if as_json and res.returncode == 0:
        if not _is_sig_json_schema(res.stdout):
            return None
        if output:
            with open(output, "w", encoding="utf-8") as f:
                f.write(res.stdout)
            return 0
    if res.stdout:
        sys.stdout.write(res.stdout)
    if res.stderr:
        sys.stderr.write(res.stderr)
    return res.returncode


def _is_sig_json_schema(text: str) -> bool:
    """True when `pac_mini sig --json` emitted Python `collect_signatures` objects (not a legacy bare list)."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return False
    return isinstance(data, list) and len(data) > 0 and all(isinstance(m, dict) and "file" in m and "symbols" in m for m in data)


def native_init(dir_path: str, *, pac_mini_bin: Path | None = None) -> int | None:
    """Scaffold a starter Pa project via self-hosted `pac_mini init`."""
    bin_path = pac_mini_bin or find_or_build_pac_mini()
    if bin_path is None:
        return None
    res = subprocess.run([str(bin_path), "init", dir_path], capture_output=True, text=True, check=False)
    if res.stdout:
        sys.stdout.write(res.stdout)
    if res.stderr:
        sys.stderr.write(res.stderr)
    return res.returncode
