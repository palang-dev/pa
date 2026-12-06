"""Zero-boilerplate PEP 517 / PEP 660 build backend for native Pa Python packages.

Eliminates the 95-line `setup.py` boilerplate by reading `[project]` and `[tool.pa]`
from `pyproject.toml`, compiling `@export` bindings with `pa_lang.build.compile_pa`,
and emitting platform- & ABI-tagged wheels (`cp311-abi3` on Python >= 3.11, `cp310`
on Python 3.10) with bundled pure `.pa` sources for `pa_lang.libs`.

Example `pyproject.toml`:

    [build-system]
    requires = ["pa-compiler>=0.1.4"]
    build-backend = "pa_lang.pep517"

    [tool.pa]
    binding = "binding/export.pa"
    pa-dir = "pa"
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import sys
import sysconfig
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Optional

from . import __version__
from .build import compile_pa


def _load_toml(path: Path) -> dict[str, Any]:
    if sys.version_info >= (3, 11):
        import tomllib
    else:
        import tomli as tomllib  # type: ignore[import-not-found]
    with open(path, "rb") as f:
        return tomllib.load(f)


def _normalize_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _wheel_tags(use_abi3: bool) -> tuple[str, str, str]:
    py_ver = f"{sys.version_info.major}{sys.version_info.minor}"
    impl = sys.implementation.name
    py_prefix = "cp" if impl == "cpython" else ("pp" if impl == "pypy" else "py")
    py_tag = f"{py_prefix}{py_ver}"
    abi_tag = py_tag
    plat_tag = re.sub(r"[^A-Za-z0-9]+", "_", sysconfig.get_platform().lower()).strip("_")

    try:
        from packaging.tags import sys_tags

        first = next(sys_tags())
        py_tag, abi_tag, plat_tag = first.interpreter, first.abi, first.platform
    except Exception:
        pass

    if use_abi3 and sys.version_info >= (3, 11) and py_tag.startswith("cp"):
        return ("cp311", "abi3", plat_tag)
    return (py_tag, abi_tag, plat_tag)


def _ext_suffix(use_abi3: bool) -> str:
    if use_abi3 and sys.version_info >= (3, 11):
        return ".pyd" if sys.platform == "win32" else ".abi3.so"
    return sysconfig.get_config_var("EXT_SUFFIX") or (".pyd" if sys.platform == "win32" else ".so")


def _parse_config(root: Path) -> dict[str, Any]:
    data = _load_toml(root / "pyproject.toml")
    proj = data.get("project")
    if not isinstance(proj, dict) or not proj.get("name") or not proj.get("version"):
        raise RuntimeError("pyproject.toml must define [project] name and version")
    pa_cfg = data.get("tool", {}).get("pa", {})
    if not isinstance(pa_cfg, dict):
        raise RuntimeError("[tool.pa] must be a TOML table")

    dist_name = str(proj["name"])
    version = str(proj["version"])
    mod_name = str(pa_cfg.get("module") or dist_name.replace("-", "_"))
    binding = str(pa_cfg.get("binding", "binding/export.pa"))
    pa_dir = pa_cfg.get("pa-dir", "pa")
    python_dir = pa_cfg.get("python-dir")
    if python_dir is None:
        python_dir = "python" if (root / "python" / mod_name).is_dir() else "."
    mode = str(pa_cfg.get("mode", "prod"))
    want_abi3 = bool(pa_cfg.get("abi3", True)) and sys.version_info >= (3, 11)
    native_name = str(pa_cfg.get("native-name", "_native"))
    include_dirs = [str(root / d) for d in pa_cfg.get("include-dirs", [])]
    if pa_dir and (root / pa_dir).is_dir():
        pa_dir_abs = str((root / pa_dir).resolve())
        if pa_dir_abs not in include_dirs:
            include_dirs.insert(0, pa_dir_abs)

    return {
        "project": proj,
        "dist_name": dist_name,
        "norm_name": _normalize_dist_name(dist_name),
        "version": version,
        "mod_name": mod_name,
        "binding": root / binding,
        "pa_dir": (root / pa_dir) if pa_dir else None,
        "python_dir": root / str(python_dir),
        "mode": mode,
        "abi3": want_abi3,
        "native_name": native_name,
        "include_dirs": include_dirs,
    }


def _format_authors(items: list[dict[str, str]], key: str) -> list[str]:
    names = [str(a["name"]) for a in items if a.get("name") and not a.get("email")]
    emails = [
        f'{a["name"]} <{a["email"]}>' if a.get("name") else str(a["email"])
        for a in items
        if a.get("email")
    ]
    out: list[str] = []
    if names:
        out.append(f"{key}: {', '.join(names)}")
    if emails:
        out.append(f"{key}-email: {', '.join(emails)}")
    return out


def _build_metadata(root: Path, cfg: dict[str, Any]) -> str:
    proj = cfg["project"]
    lines = [
        "Metadata-Version: 2.1",
        f"Name: {cfg['dist_name']}",
        f"Version: {cfg['version']}",
    ]
    if proj.get("description"):
        lines.append(f"Summary: {proj['description']}")
    if proj.get("requires-python"):
        lines.append(f"Requires-Python: {proj['requires-python']}")

    lic = proj.get("license")
    if isinstance(lic, str):
        lines.append(f"License: {lic}")
    elif isinstance(lic, dict) and lic.get("text"):
        lines.append(f"License: {lic['text']}")

    if isinstance(proj.get("authors"), list):
        lines.extend(_format_authors(proj["authors"], "Author"))
    if isinstance(proj.get("maintainers"), list):
        lines.extend(_format_authors(proj["maintainers"], "Maintainer"))

    kws = proj.get("keywords")
    if isinstance(kws, list) and kws:
        lines.append(f"Keywords: {','.join(str(k) for k in kws)}")
    for cls in proj.get("classifiers", []):
        lines.append(f"Classifier: {cls}")
    for label, url in proj.get("urls", {}).items():
        lines.append(f"Project-URL: {label}, {url}")
    for dep in proj.get("dependencies", []):
        lines.append(f"Requires-Dist: {dep}")
    for extra, deps in proj.get("optional-dependencies", {}).items():
        lines.append(f"Provides-Extra: {extra}")
        for dep in deps:
            sep = " and " if ";" in dep else "; "
            lines.append(f'Requires-Dist: {dep}{sep}extra == "{extra}"')

    body = ""
    readme = proj.get("readme")
    readme_path: Optional[Path] = None
    content_type = "text/plain"
    if isinstance(readme, str):
        readme_path = root / readme
    elif isinstance(readme, dict):
        if readme.get("file"):
            readme_path = root / readme["file"]
        elif readme.get("text"):
            body = str(readme["text"])
        if readme.get("content-type"):
            content_type = str(readme["content-type"])
    if readme_path is not None and readme_path.is_file():
        body = readme_path.read_text(encoding="utf-8")
        if readme_path.suffix.lower() == ".md":
            content_type = "text/markdown"
        elif readme_path.suffix.lower() == ".rst":
            content_type = "text/x-rst"
    if body:
        lines.append(f"Description-Content-Type: {content_type}")
        return "\n".join(lines) + "\n\n" + body
    return "\n".join(lines) + "\n"


def _build_entry_points(proj: dict[str, Any]) -> str:
    sections: dict[str, dict[str, str]] = {}
    if proj.get("scripts"):
        sections["console_scripts"] = dict(proj["scripts"])
    if proj.get("gui-scripts"):
        sections["gui_scripts"] = dict(proj["gui-scripts"])
    for group, mapping in proj.get("entry-points", {}).items():
        if isinstance(mapping, dict) and mapping:
            sections[str(group)] = {str(k): str(v) for k, v in mapping.items()}
    if not sections:
        return ""
    parts: list[str] = []
    for sec, items in sorted(sections.items()):
        parts.append(f"[{sec}]")
        for k, v in sorted(items.items()):
            parts.append(f"{k} = {v}")
        parts.append("")
    return "\n".join(parts)


def _build_wheel_file(tag_str: str) -> str:
    return (
        "Wheel-Version: 1.0\n"
        f"Generator: pa-compiler ({__version__})\n"
        "Root-Is-Purelib: false\n"
        f"Tag: {tag_str}\n"
    )


def _record_line(arcname: str, data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
    return f"{arcname},sha256={digest},{len(data)}"


def _is_stale_native(filename: str, native_name: str) -> bool:
    return filename.startswith(native_name) and filename.endswith((".so", ".pyd", ".dylib", ".dll"))


def _write_dist_info(root: Path, cfg: dict[str, Any], tag_str: str) -> dict[str, bytes]:
    dist_info = f"{cfg['norm_name']}-{cfg['version']}.dist-info"
    files: dict[str, bytes] = {
        f"{dist_info}/METADATA": _build_metadata(root, cfg).encode("utf-8"),
        f"{dist_info}/WHEEL": _build_wheel_file(tag_str).encode("utf-8"),
        f"{dist_info}/top_level.txt": (cfg["mod_name"] + "\n").encode("utf-8"),
    }
    ep = _build_entry_points(cfg["project"])
    if ep:
        files[f"{dist_info}/entry_points.txt"] = ep.encode("utf-8")
    return files


# ---------------------------------------------------------------------------
# PEP 517 / PEP 660 Hooks
# ---------------------------------------------------------------------------
def get_requires_for_build_wheel(config_settings: Optional[dict] = None) -> list[str]:
    return ["tomli>=2.0"] if sys.version_info < (3, 11) else []


def get_requires_for_build_sdist(config_settings: Optional[dict] = None) -> list[str]:
    return ["tomli>=2.0"] if sys.version_info < (3, 11) else []


def get_requires_for_build_editable(config_settings: Optional[dict] = None) -> list[str]:
    return ["tomli>=2.0"] if sys.version_info < (3, 11) else []


def prepare_metadata_for_build_wheel(
    metadata_directory: str,
    config_settings: Optional[dict] = None,
) -> str:
    root = Path.cwd().resolve()
    cfg = _parse_config(root)
    tag_str = "-".join(_wheel_tags(cfg["abi3"]))
    dist_info_name = f"{cfg['norm_name']}-{cfg['version']}.dist-info"
    dest = Path(metadata_directory)
    for rel, content in _write_dist_info(root, cfg, tag_str).items():
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    return dist_info_name


prepare_metadata_for_build_editable = prepare_metadata_for_build_wheel


def build_wheel(
    wheel_directory: str,
    config_settings: Optional[dict] = None,
    metadata_directory: Optional[str] = None,
) -> str:
    root = Path.cwd().resolve()
    cfg = _parse_config(root)
    use_abi3 = cfg["abi3"]
    py_tag, abi_tag, plat_tag = _wheel_tags(use_abi3)
    tag_str = f"{py_tag}-{abi_tag}-{plat_tag}"
    whl_name = f"{cfg['norm_name']}-{cfg['version']}-{tag_str}.whl"
    whl_path = Path(wheel_directory) / whl_name
    mod_name = cfg["mod_name"]
    native_name = cfg["native_name"]
    ext = _ext_suffix(use_abi3)

    if not cfg["binding"].is_file():
        raise RuntimeError(f"Pa binding file not found: {cfg['binding']}")

    entries: list[tuple[str, bytes]] = []

    # 1. Collect Python package sources (excluding __pycache__ and stale local _native binaries)
    mod_src_dir = cfg["python_dir"] / mod_name
    if mod_src_dir.is_dir():
        for p in sorted(mod_src_dir.rglob("*")):
            if p.is_dir() or "__pycache__" in p.parts or p.suffix in (".pyc", ".pyo"):
                continue
            rel = p.relative_to(cfg["python_dir"]).as_posix()
            if p.parent == mod_src_dir and _is_stale_native(p.name, native_name):
                continue
            entries.append((rel, p.read_bytes()))

    # 2. Compile fresh native CPython extension module into an isolated temp directory
    with tempfile.TemporaryDirectory(prefix="pa_pep517_") as tmp:
        out_native = Path(tmp) / f"{native_name}{ext}"
        compile_pa(
            str(cfg["binding"]),
            out=str(out_native),
            shared=True,
            mode=cfg["mode"],
            include_dirs=cfg["include_dirs"] or None,
            abi3=use_abi3,
        )
        entries.append((f"{mod_name}/{out_native.name}", out_native.read_bytes()))

    # 3. Bundle pure .pa sources into <mod>/_pa/ for `pa_lang.libs` static imports
    pa_dir: Optional[Path] = cfg["pa_dir"]
    if pa_dir is not None and pa_dir.is_dir():
        for p in sorted(pa_dir.rglob("*.pa")):
            rel = p.relative_to(pa_dir).as_posix()
            entries.append((f"{mod_name}/_pa/{rel}", p.read_bytes()))

    # 4. Add .dist-info metadata + RECORD
    dist_info = f"{cfg['norm_name']}-{cfg['version']}.dist-info"
    for rel, content in _write_dist_info(root, cfg, tag_str).items():
        entries.append((rel, content))

    record_arc = f"{dist_info}/RECORD"
    record_lines = [_record_line(arc, data) for arc, data in entries]
    record_lines.append(f"{record_arc},,")
    entries.append((record_arc, ("\n".join(record_lines) + "\n").encode("utf-8")))

    whl_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(whl_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arc, data in entries:
            zi = zipfile.ZipInfo(arc, date_time=(2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = (0o755 if arc.endswith((".so", ".pyd")) else 0o644) << 16
            zf.writestr(zi, data)

    return whl_name


def build_editable(
    wheel_directory: str,
    config_settings: Optional[dict] = None,
    metadata_directory: Optional[str] = None,
) -> str:
    root = Path.cwd().resolve()
    cfg = _parse_config(root)
    use_abi3 = cfg["abi3"]
    py_tag, abi_tag, plat_tag = _wheel_tags(use_abi3)
    tag_str = f"{py_tag}-{abi_tag}-{plat_tag}"
    whl_name = f"{cfg['norm_name']}-{cfg['version']}-{tag_str}.whl"
    whl_path = Path(wheel_directory) / whl_name
    mod_name = cfg["mod_name"]
    native_name = cfg["native_name"]
    ext = _ext_suffix(use_abi3)

    # Compile _native directly into the editable source tree
    mod_src_dir = cfg["python_dir"] / mod_name
    mod_src_dir.mkdir(parents=True, exist_ok=True)
    for stale in mod_src_dir.glob(f"{native_name}*"):
        if _is_stale_native(stale.name, native_name):
            stale.unlink()
    out_native = mod_src_dir / f"{native_name}{ext}"
    compile_pa(
        str(cfg["binding"]),
        out=str(out_native),
        shared=True,
        mode=cfg["mode"],
        include_dirs=cfg["include_dirs"] or None,
        abi3=use_abi3,
    )

    entries: list[tuple[str, bytes]] = [
        (f"{cfg['norm_name']}.pth", (str(cfg["python_dir"].resolve()) + "\n").encode("utf-8")),
    ]
    dist_info = f"{cfg['norm_name']}-{cfg['version']}.dist-info"
    for rel, content in _write_dist_info(root, cfg, tag_str).items():
        entries.append((rel, content))

    record_arc = f"{dist_info}/RECORD"
    record_lines = [_record_line(arc, data) for arc, data in entries]
    record_lines.append(f"{record_arc},,")
    entries.append((record_arc, ("\n".join(record_lines) + "\n").encode("utf-8")))

    whl_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(whl_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arc, data in entries:
            zf.writestr(arc, data)

    return whl_name


def build_sdist(
    sdist_directory: str,
    config_settings: Optional[dict] = None,
) -> str:
    root = Path.cwd().resolve()
    cfg = _parse_config(root)
    base = f"{cfg['norm_name']}-{cfg['version']}"
    sdist_name = f"{base}.tar.gz"
    sdist_path = Path(sdist_directory) / sdist_name
    skip_dirs = {".git", ".pytest_cache", "__pycache__", "build", "dist", ".venv", ".mypy_cache"}
    skip_exts = {".so", ".pyd", ".dylib", ".dll", ".pyc", ".pyo", ".whl"}

    sdist_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(sdist_path, "w:gz") as tf:
        pkg_info = _build_metadata(root, cfg).encode("utf-8")
        ti = tarfile.TarInfo(f"{base}/PKG-INFO")
        ti.size = len(pkg_info)
        tf.addfile(ti, io.BytesIO(pkg_info))

        for p in sorted(root.rglob("*")):
            if p.is_dir():
                continue
            rel_parts = p.relative_to(root).parts
            if any(part in skip_dirs or part.endswith(".egg-info") for part in rel_parts):
                continue
            if p.suffix.lower() in skip_exts:
                continue
            tf.add(p, arcname=f"{base}/{p.relative_to(root).as_posix()}")

    return sdist_name
