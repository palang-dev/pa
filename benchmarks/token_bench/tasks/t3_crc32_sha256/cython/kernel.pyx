# cython: language_level=3, boundscheck=False, wraparound=False, cdivision=True
from libc.math cimport exp, log, sqrt, floor
from libc.stdint cimport int64_t, uint32_t, uint64_t, uint8_t
from libc.stdlib cimport malloc, free
from libc.string cimport memcpy, memset

cdef double TWO32 = 4294967296.0
cdef uint32_t CRC32_POLY = 0xEDB88320U
cdef uint32_t MASK32 = 0xFFFFFFFFU


cdef inline uint32_t rotr32(uint32_t x, int n) noexcept nogil:
    return (x >> n) | (x << (32 - n))


cdef inline bint is_prime(int n) noexcept nogil:
    cdef int d = 2
    if n < 2:
        return False
    while d * d <= n:
        if n % d == 0:
            return False
        d += 1
    return True


cdef void build_consts(uint32_t* k, uint32_t* iv) noexcept nogil:
    cdef int found = 0, cand = 2
    cdef double fn, r, s
    while found < 64:
        if is_prime(cand):
            fn = <double>cand
            r = exp(log(fn) / 3.0)
            r = (2.0 * r + fn / (r * r)) / 3.0
            r = (2.0 * r + fn / (r * r)) / 3.0
            k[found] = <uint32_t>((r - floor(r)) * TWO32)
            if found < 8:
                s = sqrt(fn)
                iv[found] = <uint32_t>((s - floor(s)) * TWO32)
            found += 1
        cand += 1


cdef uint32_t crc32_raw(const uint8_t* data, Py_ssize_t n) noexcept nogil:
    cdef uint32_t table[256]
    cdef uint32_t c, crc = MASK32
    cdef int i, bit
    cdef Py_ssize_t idx
    for i in range(256):
        c = <uint32_t>i
        for bit in range(8):
            c = (CRC32_POLY ^ (c >> 1)) if (c & 1) else (c >> 1)
        table[i] = c
    for idx in range(n):
        crc = table[(crc ^ data[idx]) & 0xFF] ^ (crc >> 8)
    return crc ^ MASK32


cdef void sha256_compress(uint32_t* state, const uint8_t* block, const uint32_t* k) noexcept nogil:
    cdef uint32_t w[64]
    cdef int i, j
    cdef uint32_t x, y, s0, s1, ch, maj, t1, t2
    cdef uint32_t a = state[0], b = state[1], c = state[2], d = state[3]
    cdef uint32_t e = state[4], f = state[5], g = state[6], h = state[7]
    for i in range(16):
        j = i * 4
        w[i] = (
            (<uint32_t>block[j] << 24)
            | (<uint32_t>block[j + 1] << 16)
            | (<uint32_t>block[j + 2] << 8)
            | <uint32_t>block[j + 3]
        )
    for i in range(16, 64):
        x = w[i - 15]
        s0 = rotr32(x, 7) ^ rotr32(x, 18) ^ (x >> 3)
        y = w[i - 2]
        s1 = rotr32(y, 17) ^ rotr32(y, 19) ^ (y >> 10)
        w[i] = w[i - 16] + s0 + w[i - 7] + s1
    for i in range(64):
        s1 = rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25)
        ch = (e & f) ^ ((~e) & g)
        t1 = h + s1 + ch + k[i] + w[i]
        s0 = rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22)
        maj = (a & b) ^ (a & c) ^ (b & c)
        t2 = s0 + maj
        h = g
        g = f
        f = e
        e = d + t1
        d = c
        c = b
        b = a
        a = t1 + t2
    state[0] += a
    state[1] += b
    state[2] += c
    state[3] += d
    state[4] += e
    state[5] += f
    state[6] += g
    state[7] += h


def hash_payload(const uint8_t[::1] data, int64_t[::1] out_sha256):
    if out_sha256.shape[0] != 8:
        return -1
    cdef Py_ssize_t n = data.shape[0]
    cdef Py_ssize_t rem = (n + 9) % 64
    cdef Py_ssize_t pad_zeros = 0 if rem == 0 else (64 - rem)
    cdef Py_ssize_t total = n + 1 + pad_zeros + 8
    cdef uint8_t* padded = <uint8_t*>malloc(total)
    if padded == NULL:
        raise MemoryError()
    cdef const uint8_t* dptr = &data[0] if n > 0 else NULL
    cdef uint32_t k[64]
    cdef uint32_t state[8]
    cdef uint32_t crc
    cdef uint64_t bit_len = <uint64_t>n * 8
    cdef Py_ssize_t off
    cdef int i
    try:
        with nogil:
            crc = crc32_raw(dptr, n)
            build_consts(k, state)
            if n > 0:
                memcpy(padded, dptr, n)
            padded[n] = 0x80
            if pad_zeros > 0:
                memset(padded + n + 1, 0, pad_zeros)
            for i in range(8):
                padded[total - 8 + i] = <uint8_t>((bit_len >> ((7 - i) * 8)) & 0xFF)
            off = 0
            while off < total:
                sha256_compress(state, padded + off, k)
                off += 64
        for i in range(8):
            out_sha256[i] = <int64_t>state[i]
    finally:
        free(padded)
    return <int64_t>crc
