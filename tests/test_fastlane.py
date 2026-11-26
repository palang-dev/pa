"""End-to-end tests for the Python fast lane (`from pa_lang import pa`), PA_E003 preservation, and pa-py skill."""
from __future__ import annotations

import array
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from pa_lang import pa
from pa_lang.pa import PaBoundaryError, PaLambdaError, cache_stats, clear_cache
from pa_lang.validator import check_source


@pytest.fixture()
def isolated_cache(tmp_path, monkeypatch):
    cache_dir = tmp_path / "pa_cache"
    monkeypatch.setenv("PA_CACHE_DIR", str(cache_dir))
    clear_cache(cache_dir=cache_dir, mem_only=False)
    yield cache_dir
    clear_cache(cache_dir=cache_dir, mem_only=False)


# ---------------------------------------------------------------------------
# Pure .pa isolation invariant (PA_E003) & loop-template preservation
# ---------------------------------------------------------------------------


def test_pure_pa_still_forbids_lambda():
    src = """
def f(x: float) -> float:
    g = lambda v: v + 1.0
    return g(x)
"""
    errors = check_source(src)
    assert any(d.code == "PA_E003" for d in errors)


def test_pa_py_skill_bundled_and_listed():
    cli_res = subprocess.run(
        [sys.executable, "-m", "pa_lang.cli", "skill", "--list"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "pa-py" in cli_res.stdout
    assert "pa-coder" in cli_res.stdout


# ---------------------------------------------------------------------------
# Fast-lane compilation, caching, and numerical parity
# ---------------------------------------------------------------------------


def test_map_cache_miss_mem_hit_and_disk_hit(isolated_cache):
    buf = np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float64)

    # 1. Cold compile (cache miss)
    out1 = pa.map(lambda x: x * 2.5 + 1.0, buf)
    assert isinstance(out1, np.ndarray)
    assert out1.dtype == np.float64
    np.testing.assert_allclose(out1, buf * 2.5 + 1.0)
    stats1 = cache_stats()
    assert stats1["mem_hits"] == 0
    assert stats1["disk_hits"] == 0
    assert stats1["misses"] == 1

    # 2. Alpha-equivalent parameter name hits in-memory cache
    out2 = pa.map(lambda elem: elem * 2.5 + 1.0, buf)
    np.testing.assert_allclose(out2, out1)
    stats2 = cache_stats()
    assert stats2["mem_hits"] == 1
    assert stats2["misses"] == 1

    # 3. Clear in-memory cache only -> loads compiled .so from disk
    clear_cache(mem_only=True)
    out3 = pa.map(lambda v: v * 2.5 + 1.0, buf)
    np.testing.assert_allclose(out3, out1)
    stats3 = cache_stats()
    assert stats3["disk_hits"] == 1
    assert stats3["mem_hits"] == 0
    assert stats3["misses"] == 0


@pytest.mark.parametrize(
    "fn,py_ref",
    [
        (lambda x: (x - 128.0) * 0.5, lambda x: (x - 128.0) * 0.5),
        (lambda x: math.sqrt(abs(x)) + math.sin(x), lambda x: math.sqrt(abs(x)) + math.sin(x)),
        (lambda x: min(max(x, -1.0), 1.0), lambda x: min(max(x, -1.0), 1.0)),
        (lambda x: min(x, 0.5, 2.0), lambda x: min(x, 0.5, 2.0)),
        (lambda x: x * 2.0 if x > 0.0 else -x, lambda x: x * 2.0 if x > 0.0 else -x),
        (lambda x: 1.0 if -1.0 <= x <= 1.0 else 0.0, lambda x: 1.0 if -1.0 <= x <= 1.0 else 0.0),
    ],
)
def test_map_parity_expressions(isolated_cache, fn, py_ref):
    arr = np.linspace(-3.5, 3.5, 33, dtype=np.float64)
    got = pa.map(fn, arr)
    expected = np.array([py_ref(float(v)) for v in arr], dtype=np.float64)
    np.testing.assert_allclose(got, expected, rtol=1e-12, atol=1e-12)


_GLOBAL_SCALE = 3.25
_GLOBAL_BIAS = 1.5


def test_map_inlines_scalar_globals_and_2d_numpy(isolated_cache):
    mat = np.arange(12, dtype=np.float32).reshape(3, 4)
    got = pa.map(lambda x: x * _GLOBAL_SCALE + _GLOBAL_BIAS, mat)
    assert got.shape == (3, 4)
    assert got.dtype == np.float64
    np.testing.assert_allclose(got, mat.astype(np.float64) * _GLOBAL_SCALE + _GLOBAL_BIAS)


def test_map_out_dtype_and_integer_buffers(isolated_cache):
    arr_i64 = array.array("q", [-5, 0, 3, 10])
    out_i64 = pa.map(lambda x: x * x + 1, arr_i64)
    assert isinstance(out_i64, array.array)
    assert list(out_i64) == [26, 1, 10, 101]

    raw = bytes([0, 10, 128, 255])
    out_u8 = pa.map(lambda b: min(b + 5, 255), raw, out_dtype="u8")
    assert isinstance(out_u8, bytearray)
    assert list(out_u8) == [5, 15, 133, 255]

    np_f32 = np.array([1.0, 2.0, 3.0], dtype=np.float32)
    out_f32 = pa.map(lambda x: x + float32(1.5) if False else x * 2.0, np_f32, out_dtype=np.float32)
    assert isinstance(out_f32, np.ndarray)
    assert out_f32.dtype == np.float32
    np.testing.assert_allclose(out_f32, np_f32 * 2.0)


def test_filter_and_reduce(isolated_cache):
    arr = np.array([-3.0, 0.5, 2.0, -1.0, 4.5, 0.0], dtype=np.float64)
    pos = pa.filter(lambda x: x > 0.0, arr)
    assert isinstance(pos, np.ndarray)
    np.testing.assert_allclose(pos, np.array([0.5, 2.0, 4.5], dtype=np.float64))

    empty = pa.filter(lambda x: x > 100.0, arr)
    assert len(empty) == 0

    sq_sum = pa.reduce(lambda acc, x: acc + x * x, arr, 10.0)
    assert sq_sum == pytest.approx(10.0 + float(np.sum(arr * arr)))

    arr_u8 = bytearray([1, 2, 3, 4])
    u8_even = pa.filter(lambda b: (b & 1) == 0, arr_u8)
    assert isinstance(u8_even, bytearray)
    assert list(u8_even) == [2, 4]


# ---------------------------------------------------------------------------
# Controlled lambda guardrails & boundary safety
# ---------------------------------------------------------------------------


def test_closure_and_non_scalar_globals_guide_to_loop_template(isolated_cache):
    buf = np.array([1.0, 2.0, 3.0], dtype=np.float64)
    factor = 2.0

    with pytest.raises(PaLambdaError, match="loop-template/"):
        pa.map(lambda x: x * factor, buf)

    lookup = [10.0, 20.0, 30.0]
    with pytest.raises(PaLambdaError, match="loop-template/"):
        pa.map(lambda x: x + lookup[0], buf)

    with pytest.raises(PaLambdaError, match="loop-template/"):
        pa.map(lambda x: sum([x, 1.0]), buf)

    def named_fn(x):
        return x + 1.0

    with pytest.raises(PaLambdaError, match="loop-template/"):
        pa.map(named_fn, buf)


def test_boundary_errors_and_dev_nan_guard(isolated_cache):
    with pytest.raises(PaBoundaryError):
        pa.map(lambda x: x + 1.0, [1.0, 2.0, 3.0])

    strided = np.arange(10, dtype=np.float64)[::2]
    with pytest.raises(PaBoundaryError, match="contiguous"):
        pa.map(lambda x: x + 1.0, strided)

    bad_in = np.array([1.0, float("nan"), 3.0], dtype=np.float64)
    with pytest.raises(PaBoundaryError, match="NaN or Inf"):
        pa.map(lambda x: x + 1.0, bad_in, mode="dev")

    neg_in = np.array([1.0, -4.0], dtype=np.float64)
    with pytest.raises(PaBoundaryError, match="NaN or Inf"):
        pa.map(lambda x: math.sqrt(x), neg_in, mode="dev")
