"""End-to-end tests for zero-setup.py PEP 517 build backend (`pa_lang.pep517`)."""
from __future__ import annotations

import base64
import hashlib
import importlib
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

from pa_lang import pep517


def _make_sample_pkg(root: Path) -> Path:
    pkg = root / "mini-pa"
    (pkg / "pa").mkdir(parents=True)
    (pkg / "binding").mkdir(parents=True)
    (pkg / "python" / "mini_pa").mkdir(parents=True)

    (pkg / "README.md").write_text("# mini-pa\n\nTiny zero-setup.py Pa package.\n", encoding="utf-8")
    (pkg / "pyproject.toml").write_text(
        '[build-system]\n'
        'requires = ["pa-compiler"]\n'
        'build-backend = "pa_lang.pep517"\n\n'
        '[project]\n'
        'name = "mini-pa"\n'
        'version = "0.1.0"\n'
        'description = "Tiny native package built without setup.py"\n'
        'readme = "README.md"\n'
        'license = "MIT"\n'
        'requires-python = ">=3.10"\n'
        'authors = [{ name = "Pa Authors" }]\n'
        'keywords = ["pa", "llvm"]\n\n'
        '[project.entry-points."pa_lang.libs"]\n'
        'mini = "mini_pa:_pa_libs_dir"\n\n'
        '[tool.pa]\n'
        'binding = "binding/export.pa"\n'
        'pa-dir = "pa"\n',
        encoding="utf-8",
    )
    (pkg / "pa" / "mini.pa").write_text(
        "@struct\n"
        "class PairSum:\n"
        "    total: int\n"
        "    diff: int\n\n"
        "def pair_sum(a, b) -> PairSum:\n"
        "    x, y = a, b\n"
        "    x, y = y, x\n"
        "    return PairSum(total=x + y, diff=x - y)\n",
        encoding="utf-8",
    )
    (pkg / "binding" / "export.pa").write_text(
        "from mini import PairSum, pair_sum\n\n"
        "@export\n"
        "def pair_sum_export(a: int, b: int) -> PairSum:\n"
        "    return pair_sum(a, b)\n",
        encoding="utf-8",
    )
    (pkg / "python" / "mini_pa" / "__init__.py").write_text(
        "from pathlib import Path\n"
        "from . import _native\n\n"
        "def _pa_libs_dir() -> str:\n"
        "    return str(Path(__file__).resolve().parent / '_pa')\n\n"
        "def pair_sum(a: int, b: int) -> tuple[int, int]:\n"
        "    return _native.pair_sum_export(a, b)\n",
        encoding="utf-8",
    )
    (pkg / "python" / "mini_pa" / "py.typed").write_text("", encoding="utf-8")
    # Plant a stale local .so that MUST be excluded from the built wheel
    (pkg / "python" / "mini_pa" / "_native.cpython-399-stale.so").write_bytes(b"stale")
    return pkg


def test_pep517_pip_wheel_import_and_sdist(tmp_path: Path, monkeypatch):
    pkg = _make_sample_pkg(tmp_path)
    out_dir = tmp_path / "dist"
    out_dir.mkdir()

    # Build wheel via standard `pip wheel --no-build-isolation` (zero setup.py!)
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-build-isolation", "--no-deps", "-w", str(out_dir), str(pkg)],
        check=True,
    )
    wheels = list(out_dir.glob("mini_pa-0.1.0-*.whl"))
    assert len(wheels) == 1
    whl = wheels[0]
    assert "py3-none-any" not in whl.name
    if sys.version_info >= (3, 11):
        assert "-cp311-abi3-" in whl.name

    with zipfile.ZipFile(whl) as zf:
        names = set(zf.namelist())
        assert "mini_pa/__init__.py" in names
        assert "mini_pa/py.typed" in names
        assert "mini_pa/_pa/mini.pa" in names
        assert "mini_pa/_native.cpython-399-stale.so" not in names
        native_files = [n for n in names if n.startswith("mini_pa/_native")]
        assert len(native_files) == 1
        assert "mini_pa-0.1.0.dist-info/METADATA" in names
        assert "mini_pa-0.1.0.dist-info/WHEEL" in names
        assert "mini_pa-0.1.0.dist-info/entry_points.txt" in names
        assert "mini = mini_pa:_pa_libs_dir" in zf.read("mini_pa-0.1.0.dist-info/entry_points.txt").decode()

        # Verify every RECORD sha256 digest & byte size
        rec_text = zf.read("mini_pa-0.1.0.dist-info/RECORD").decode("utf-8")
        for line in rec_text.strip().splitlines():
            arc, digest, size_s = line.split(",")
            if arc.endswith("/RECORD"):
                assert digest == "" and size_s == ""
                continue
            raw = zf.read(arc)
            expected = "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).rstrip(b"=").decode()
            assert digest == expected
            assert int(size_s) == len(raw)

        # Unpack and import directly in Python
        install_dir = tmp_path / "site"
        zf.extractall(install_dir)

    monkeypatch.syspath_prepend(str(install_dir))
    importlib.invalidate_caches()
    mod = importlib.import_module("mini_pa")
    assert mod.pair_sum(3, 10) == (13, 7)
    assert (Path(mod._pa_libs_dir()) / "mini.pa").is_file()

    # Verify build_sdist excludes stale .so files
    monkeypatch.chdir(pkg)
    sdist_name = pep517.build_sdist(str(out_dir))
    with tarfile.open(out_dir / sdist_name, "r:gz") as tf:
        members = tf.getnames()
        assert any(m.endswith("pyproject.toml") for m in members)
        assert any(m.endswith("pa/mini.pa") for m in members)
        assert not any(m.endswith(".so") for m in members)
