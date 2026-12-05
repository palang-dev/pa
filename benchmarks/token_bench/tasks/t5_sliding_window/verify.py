import time
import numpy as np


def make_inputs(n=500000, window=128, seed=42):
    rng = np.random.default_rng(seed)
    data = np.ascontiguousarray(rng.normal(0.0, 10.0, size=n).astype(np.float64))
    return data, window


def verify(mod, ref_mod):
    data, w = make_inputs(n=2000, window=32, seed=11)
    ol = len(data) - w + 1
    rmin, rmax, rmean = np.zeros(ol), np.zeros(ol), np.zeros(ol)
    gmin, gmax, gmean = np.zeros(ol), np.zeros(ol), np.zeros(ol)
    assert ref_mod.rolling_stats(data, w, rmin, rmax, rmean) == ol
    assert mod.rolling_stats(data, w, gmin, gmax, gmean) == ol
    assert np.array_equal(gmin, rmin), "min mismatch"
    assert np.array_equal(gmax, rmax), "max mismatch"
    assert np.allclose(gmean, rmean, rtol=0, atol=1e-9), "mean mismatch"
    assert mod.rolling_stats(data, 0, gmin, gmax, gmean) == -1
    assert mod.rolling_stats(data[:5], 10, gmin[:1], gmax[:1], gmean[:1]) == -1


def benchmark(mod, runs=3):
    data, w = make_inputs(n=500000, window=128, seed=42)
    ol = len(data) - w + 1
    omin, omax, omean = np.zeros(ol), np.zeros(ol), np.zeros(ol)
    mod.rolling_stats(data, w, omin, omax, omean)
    times = []
    for _ in range(runs):
        t0 = time.perf_counter()
        mod.rolling_stats(data, w, omin, omax, omean)
        t1 = time.perf_counter()
        times.append((t1 - t0) * 1000.0)
    times.sort()
    return times[len(times) // 2]
