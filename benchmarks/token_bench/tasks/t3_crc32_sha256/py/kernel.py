import math

MASK32 = 0xFFFFFFFF
TWO32 = 4294967296.0
CRC32_POLY = 0xEDB88320


def rotr32(x, n):
    return ((x >> n) | ((x << (32 - n)) & MASK32)) & MASK32


def build_crc32_table():
    table = [0] * 256
    for i in range(256):
        c = i
        for _ in range(8):
            c = (CRC32_POLY ^ (c >> 1)) if (c & 1) else (c >> 1)
        table[i] = c
    return table


def is_prime(n):
    if n < 2:
        return False
    d = 2
    while d * d <= n:
        if n % d == 0:
            return False
        d += 1
    return True


def build_sha256_consts():
    k = []
    iv = []
    cand = 2
    while len(k) < 64:
        if is_prime(cand):
            fn = float(cand)
            r = math.exp(math.log(fn) / 3.0)
            r = (2.0 * r + fn / (r * r)) / 3.0
            r = (2.0 * r + fn / (r * r)) / 3.0
            k.append(int((r - math.floor(r)) * TWO32) & MASK32)
            if len(iv) < 8:
                s = math.sqrt(fn)
                iv.append(int((s - math.floor(s)) * TWO32) & MASK32)
        cand += 1
    return k, iv


def hash_payload(data, out_sha256):
    if len(out_sha256) != 8:
        return -1
    table = build_crc32_table()
    crc = MASK32
    for b in data:
        crc = table[(crc ^ b) & 0xFF] ^ (crc >> 8)
    crc ^= MASK32

    k, state = build_sha256_consts()
    n = len(data)
    rem = (n + 9) % 64
    pad_zeros = 0 if rem == 0 else (64 - rem)
    padded = bytearray(data)
    padded.append(0x80)
    padded.extend(b"\x00" * pad_zeros)
    padded.extend((n * 8).to_bytes(8, "big"))

    w = [0] * 64
    for off in range(0, len(padded), 64):
        for i in range(16):
            j = off + i * 4
            w[i] = (padded[j] << 24) | (padded[j + 1] << 16) | (padded[j + 2] << 8) | padded[j + 3]
        for i in range(16, 64):
            x = w[i - 15]
            s0 = rotr32(x, 7) ^ rotr32(x, 18) ^ (x >> 3)
            y = w[i - 2]
            s1 = rotr32(y, 17) ^ rotr32(y, 19) ^ (y >> 10)
            w[i] = (w[i - 16] + s0 + w[i - 7] + s1) & MASK32
        a, b, c, d, e, f, g, h = state
        for i in range(64):
            s1 = rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25)
            ch = (e & f) ^ ((~e & MASK32) & g)
            t1 = (h + s1 + ch + k[i] + w[i]) & MASK32
            s0 = rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22)
            maj = (a & b) ^ (a & c) ^ (b & c)
            t2 = (s0 + maj) & MASK32
            h, g, f = g, f, e
            e = (d + t1) & MASK32
            d, c, b = c, b, a
            a = (t1 + t2) & MASK32
        vals = (a, b, c, d, e, f, g, h)
        for i in range(8):
            state[i] = (state[i] + vals[i]) & MASK32
    for i in range(8):
        out_sha256[i] = state[i]
    return crc
