"""Content-addressed .so/.pyd cache for synthesized pa fast-lane kernels."""
from __future__ import annotations

import hashlib
import importlib.util
import os
import platform
import shutil
import sys
import sysconfig
import tempfile
import types
from pathlib import Path

from pa_lang import __version__ as PA_VERSION
from pa_lang.build import compile_pa
from pa_lang.types import Scalar

_SCHEMA_VERSION = "fl1"
_MEM_CACHE: dict[tuple[str, str], types.ModuleType] = {}
_STATS: dict[str, int] = {"mem_hits": 0, "disk_hits": 0, "misses": 0}


def get_cache_dir(override: str | os.PathLike | None = None) -> Path:
    if override is not None:
        return Path(override)
    env = os.environ.get("PA_CACHE_DIR")
    if env:
        return Path(env)
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            return Path(local) / "pa" / "cache"
    return Path.home() / ".cache" / "pa"


def cache_stats() -> dict[str, int]:
    return dict(_STATS)


def clear_cache(cache_dir: str | os.PathLike | None = None, mem_only: bool = False) -> None:
    _MEM_CACHE.clear()
    _STATS.update({"mem_hits": 0, "disk_hits": 0, "misses": 0})
    if not mem_only:
        d = get_cache_dir(cache_dir)
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)


def _load_ext(mod_name: str, so_path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(mod_name, str(so_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to load compiled Pa extension {so_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def get_or_compile(
    *,
    op: str,
    mode: str,
    in_t: Scalar,
    out_t: Scalar,
    canonical_expr: str,
    pa_source: str,
    cache_dir: str | os.PathLike | None = None,
) -> types.ModuleType:
    """Return compiled module from memory/disk cache, or compile & cache on miss."""
    root = get_cache_dir(cache_dir)
    py_abi = sysconfig.get_config_var("SOABI") or f"cp{sys.version_info.major}{sys.version_info.minor}"
    key_material = "\0".join(
        (
            _SCHEMA_VERSION,
            PA_VERSION,
            sys.platform,
            platform.machine(),
            py_abi,
            op,
            mode,
            in_t.name,
            out_t.name,
            canonical_expr,
        )
    )
    digest = hashlib.sha256(key_material.encode("utf-8")).hexdigest()[:20]
    mod_name = f"pa_fl_{digest}"
    mem_key = (str(root), mod_name)

    cached = _MEM_CACHE.get(mem_key)
    if cached is not None:
        _STATS["mem_hits"] += 1
        return cached

    ext = ".pyd" if sys.platform == "win32" else ".so"
    so_path = root / f"{mod_name}{ext}"

    if so_path.is_file():
        mod = _load_ext(mod_name, so_path)
        _MEM_CACHE[mem_key] = mod
        _STATS["disk_hits"] += 1
        return mod

    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix="build_") as tmp:
        src_path = Path(tmp) / "kernel.pa"
        tmp_so = Path(tmp) / f"{mod_name}{ext}"
        src_path.write_text(pa_source, encoding="utf-8")
        compile_pa(str(src_path), out=str(tmp_so), shared=True, mode=mode)
        os.replace(tmp_so, so_path)

    mod = _load_ext(mod_name, so_path)
    _MEM_CACHE[mem_key] = mod
    _STATS["misses"] += 1
    return mod
