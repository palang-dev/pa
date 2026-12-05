import time
import numpy as np


def make_inputs(n=100000, seed=42):
    rng = np.random.default_rng(seed)
    lats = rng.uniform(-79.5, 83.5, size=n).astype(np.float64)
    lons = rng.uniform(-180.0, 179.999, size=n).astype(np.float64)
    # Inject Norway & Svalbard special zones
    lats[0], lons[0] = 60.0, 5.0
    lats[1], lons[1] = 78.2, 15.6
    lats[2], lons[2] = -33.86, 151.2
    return np.ascontiguousarray(lats), np.ascontiguousarray(lons)


def verify(mod, ref_mod):
    lats, lons = make_inputs(n=5000, seed=7)
    re = np.zeros(5000, dtype=np.float64)
    rn = np.zeros(5000, dtype=np.float64)
    rz = np.zeros(5000, dtype=np.int64)
    ge = np.zeros(5000, dtype=np.float64)
    gn = np.zeros(5000, dtype=np.float64)
    gz = np.zeros(5000, dtype=np.int64)
    assert ref_mod.utm_batch(lats, lons, re, rn, rz) == 5000
    assert mod.utm_batch(lats, lons, ge, gn, gz) == 5000
    assert np.allclose(ge, re, rtol=0, atol=1e-6), f"easting max diff {np.max(np.abs(ge - re))}"
    assert np.allclose(gn, rn, rtol=0, atol=1e-6), f"northing max diff {np.max(np.abs(gn - rn))}"
    assert np.array_equal(gz, rz), "zone mismatch"
    assert mod.utm_batch(lats[:3], lons[:2], ge[:3], gn[:3], gz[:3]) == -1


def benchmark(mod, runs=3):
    lats, lons = make_inputs(n=100000, seed=42)
    oe = np.zeros(100000, dtype=np.float64)
    on = np.zeros(100000, dtype=np.float64)
    oz = np.zeros(100000, dtype=np.int64)
    mod.utm_batch(lats, lons, oe, on, oz)
    times = []
    for _ in range(runs):
        t0 = time.perf_counter()
        mod.utm_batch(lats, lons, oe, on, oz)
        t1 = time.perf_counter()
        times.append((t1 - t0) * 1000.0)
    times.sort()
    return times[len(times) // 2]
