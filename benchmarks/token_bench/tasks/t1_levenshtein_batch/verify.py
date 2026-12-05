import random
import time
import numpy as np


def make_inputs(n=10000, seed=42):
    rng = random.Random(seed)
    alphabet = b"abcdefghijklmnopqrstuvwxyz"
    query = b"implementation"
    parts = []
    offsets = [0]
    for i in range(n):
        if i % 50 == 0:
            s = bytearray(query)
            pos = rng.randrange(len(s))
            s[pos] = alphabet[rng.randrange(len(alphabet))]
            word = bytes(s)
        else:
            ln = rng.randint(6, 22)
            word = bytes(alphabet[rng.randrange(len(alphabet))] for _ in range(ln))
        parts.append(word)
        offsets.append(offsets[-1] + len(word))
    corpus = b"".join(parts)
    return query, corpus, np.array(offsets, dtype=np.int64), 3


def verify(mod, ref_mod):
    # Edge cases: empty query, empty candidate, invalid offsets
    out_ref = np.zeros(3, dtype=np.int64)
    out_got = np.zeros(3, dtype=np.int64)
    q = b"kitten"
    c = b"sittingkitten"
    offs = np.array([0, 7, 13, 13], dtype=np.int64)
    r_ref = ref_mod.levenshtein_batch(q, c, offs, 3, out_ref)
    r_got = mod.levenshtein_batch(q, c, offs, 3, out_got)
    assert r_got == r_ref and np.array_equal(out_got, out_ref), f"edge mismatch: {r_got} vs {r_ref}"

    bad_offs = np.array([0, 20], dtype=np.int64)
    bad_out = np.zeros(1, dtype=np.int64)
    assert mod.levenshtein_batch(q, c, bad_offs, 3, bad_out) == -1

    # Main workload
    query, corpus, offsets, max_dist = make_inputs(n=2000, seed=123)
    out_ref = np.zeros(2000, dtype=np.int64)
    out_got = np.zeros(2000, dtype=np.int64)
    r_ref = ref_mod.levenshtein_batch(query, corpus, offsets, max_dist, out_ref)
    r_got = mod.levenshtein_batch(query, corpus, offsets, max_dist, out_got)
    assert r_got == r_ref and np.array_equal(out_got, out_ref), f"main mismatch: {r_got} vs {r_ref}"


def benchmark(mod, runs=3):
    query, corpus, offsets, max_dist = make_inputs(n=5000, seed=42)
    out = np.zeros(5000, dtype=np.int64)
    # Warmup
    mod.levenshtein_batch(query, corpus, offsets, max_dist, out)
    times = []
    for _ in range(runs):
        t0 = time.perf_counter()
        mod.levenshtein_batch(query, corpus, offsets, max_dist, out)
        t1 = time.perf_counter()
        times.append((t1 - t0) * 1000.0)
    times.sort()
    return times[len(times) // 2]
