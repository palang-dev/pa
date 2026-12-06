"""End-to-end tests for @export functions returning scalar @struct values (boxed to Python tuple)."""
from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path

import pytest

from pa_lang.build import compile_pa


def _load_so(so_path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(so_path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("use_abi3", [False, True])
def test_export_scalar_struct_return_all_types(tmp_path: Path, use_abi3: bool):
    if use_abi3 and sys.version_info < (3, 11):
        pytest.skip("abi3 requires Python >= 3.11")
    mod_name = f"struct_ret_{'abi3' if use_abi3 else 'std'}"
    src = tmp_path / f"{mod_name}.pa"
    src.write_text(
        "@struct\n"
        "class Packed:\n"
        "    f64_v: float\n"
        "    f32_v: float32\n"
        "    i64_v: int\n"
        "    i32_v: int32\n"
        "    u64_v: uint\n"
        "    u32_v: uint32\n"
        "    u8_v: uint8\n"
        "    flag_t: bool\n"
        "    flag_f: bool\n\n"
        "@export\n"
        "def make_packed(x: float, n: int) -> Packed:\n"
        "    return Packed(\n"
        "        f64_v=x * 2.5,\n"
        "        f32_v=f32(x),\n"
        "        i64_v=-n * 10000000000,\n"
        "        i32_v=i32(-42),\n"
        "        u64_v=uint(0xFFFFFFFFFFFFFFF0),\n"
        "        u32_v=u32(4000000000),\n"
        "        u8_v=u8(255),\n"
        "        flag_t=(n > 0),\n"
        "        flag_f=(n < 0),\n"
        "    )\n\n"
        "@export\n"
        "def oob_struct(xs: span[int], idx: int) -> Packed:\n"
        "    v = xs[idx]\n"
        "    return make_packed(float(v), v)\n",
        encoding="utf-8",
    )
    ext = ".pyd" if sys.platform == "win32" else (".abi3.so" if use_abi3 else ".so")
    out_so = tmp_path / f"{mod_name}{ext}"
    compile_pa(str(src), out=str(out_so), shared=True, mode="dev", abi3=use_abi3)

    mod = _load_so(out_so, mod_name)
    res = mod.make_packed(1.5, 7)
    assert isinstance(res, tuple) and len(res) == 9
    assert math.isclose(res[0], 3.75, abs_tol=1e-12)
    assert math.isclose(res[1], 1.5, abs_tol=1e-6)
    assert res[2] == -70000000000
    assert res[3] == -42
    assert res[4] == 0xFFFFFFFFFFFFFFF0
    assert res[5] == 4000000000
    assert res[6] == 255
    assert res[7] is True
    assert res[8] is False

    # Fault inside struct-returning @export unwinds cleanly to RuntimeError
    import array
    with pytest.raises(RuntimeError):
        mod.oob_struct(array.array("q", [1, 2]), 99)


def test_export_imported_scalar_struct_return(tmp_path: Path):
    core = tmp_path / "geo.pa"
    core.write_text(
        "@struct\n"
        "class PointHit:\n"
        "    index: int\n"
        "    dist: float\n"
        "    valid: bool\n\n"
        "def closest_idx(xs, target) -> PointHit:\n"
        "    if len(xs) == 0:\n"
        "        return PointHit(index=-1, dist=0.0, valid=False)\n"
        "    best_i = 0\n"
        "    best_d = abs(xs[0] - target)\n"
        "    for i in range(1, len(xs)):\n"
        "        d = abs(xs[i] - target)\n"
        "        if d < best_d:\n"
        "            best_d = d\n"
        "            best_i = i\n"
        "    return PointHit(index=best_i, dist=best_d, valid=True)\n",
        encoding="utf-8",
    )
    binding = tmp_path / "geo_ext.pa"
    binding.write_text(
        "from geo import PointHit, closest_idx\n\n"
        "@export\n"
        "def find_closest(xs: span[float], target: float) -> PointHit:\n"
        "    return closest_idx(xs, target)\n",
        encoding="utf-8",
    )
    ext = ".pyd" if sys.platform == "win32" else ".so"
    out_so = tmp_path / f"geo_ext{ext}"
    compile_pa(str(binding), out=str(out_so), shared=True, mode="prod", include_dirs=[str(tmp_path)])

    mod = _load_so(out_so, "geo_ext")
    import array
    idx, dist, valid = mod.find_closest(array.array("d", [10.0, 2.5, 7.0]), 2.75)
    assert idx == 1 and math.isclose(dist, 0.25, abs_tol=1e-12) and valid is True
    idx0, dist0, valid0 = mod.find_closest(array.array("d"), 1.0)
    assert idx0 == -1 and dist0 == 0.0 and valid0 is False
