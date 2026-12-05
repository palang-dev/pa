import hashlib
import struct
import time
import zlib
import numpy as np


def make_payload(n=131072, seed=42):
    buf = bytearray(n)
    s = seed
    for i in range(n):
        s = (s * 1103515245 + 12345) & 0x7FFFFFFF
        buf[i] = (s >> 16) & 0xFF
    return bytes(buf)


def verify(mod, ref_mod):
    for payload in (b"", b"abc", b"The quick brown fox jumps over the lazy dog", make_payload(4099, 9)):
        out = np.zeros(8, dtype=np.int64)
        crc = mod.hash_payload(payload, out)
        expected_crc = zlib.crc32(payload) & 0xFFFFFFFF
        expected_sha = list(struct.unpack(">8I", hashlib.sha256(payload).digest()))
        assert crc == expected_crc, f"crc mismatch: {crc:#x} vs {expected_crc:#x}"
        assert list(out) == expected_sha, f"sha mismatch: {list(out)} vs {expected_sha}"
    assert mod.hash_payload(b"abc", np.zeros(4, dtype=np.int64)) == -1


def benchmark(mod, runs=3):
    payload = make_payload(n=131072, seed=42)
    out = np.zeros(8, dtype=np.int64)
    mod.hash_payload(payload, out)
    times = []
    for _ in range(runs):
        t0 = time.perf_counter()
        mod.hash_payload(payload, out)
        t1 = time.perf_counter()
        times.append((t1 - t0) * 1000.0)
    times.sort()
    return times[len(times) // 2]
