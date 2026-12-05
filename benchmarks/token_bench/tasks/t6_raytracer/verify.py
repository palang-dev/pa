import time
import numpy as np


def verify(mod, ref_mod):
    w, h, spp = 40, 24, 4
    ref_rgb = np.zeros(w * h * 3, dtype=np.uint8)
    got_rgb = np.zeros(w * h * 3, dtype=np.uint8)
    assert ref_mod.render_scene(w, h, spp, ref_rgb) == w * h
    assert mod.render_scene(w, h, spp, got_rgb) == w * h
    diff = np.abs(got_rgb.astype(np.int32) - ref_rgb.astype(np.int32))
    # Allow tiny FP rounding differences (<= 1 LSB) on occasional boundary rays
    bad_px = int(np.sum(diff > 1))
    assert bad_px <= 3, f"too many differing channels (>1 LSB): {bad_px}, max={int(np.max(diff))}"
    assert mod.render_scene(w, h, spp, np.zeros(10, dtype=np.uint8)) == -1


def benchmark(mod, runs=3):
    w, h, spp = 160, 90, 4
    rgb = np.zeros(w * h * 3, dtype=np.uint8)
    mod.render_scene(w, h, spp, rgb)
    times = []
    for _ in range(runs):
        t0 = time.perf_counter()
        mod.render_scene(w, h, spp, rgb)
        t1 = time.perf_counter()
        times.append((t1 - t0) * 1000.0)
    times.sort()
    return times[len(times) // 2]
