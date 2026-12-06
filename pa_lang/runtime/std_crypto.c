/* Priority 3 runtime: Xoshiro256** PRNG, OS CSPRNG, SHA-256, HMAC-SHA256, BLAKE3, Nanosecond Timers. */
#include "std_common.h"

/* ============================================================================
 * Xoshiro256** PRNG + OS CSPRNG
 * ============================================================================ */

typedef struct {
    int inited;
    uint64_t s[4];
    int has_spare;
    double spare;
} PaRngState;

static PA_TLS PaRngState g_rng = {0};

static inline uint64_t pa_rotl64(uint64_t x, int k) {
    return (x << k) | (x >> (64 - k));
}

static void pa_rng_seed_state(PaRngState *r, uint64_t seed) {
    uint64_t z = seed;
    for (int i = 0; i < 4; i++) {
        z += 0x9e3779b97f4a7c15ULL;
        uint64_t x = z;
        x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
        x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
        r->s[i] = x ^ (x >> 31);
    }
    r->inited = 1;
    r->has_spare = 0;
}

static void pa_rng_ensure(void) {
    if (g_rng.inited) return;
    uint64_t seed = 0;
    if (pa_os_random_bytes((uint8_t *)&seed, sizeof(seed)) != 0 || seed == 0) {
        seed = (uint64_t)time(NULL) ^ (uint64_t)(uintptr_t)&g_rng ^ 0x243f6a8885a308d3ULL;
    }
    pa_rng_seed_state(&g_rng, seed);
}

void pa_rand_seed(uint64_t seed) {
    pa_rng_seed_state(&g_rng, seed);
}

uint64_t pa_rand_u64(void) {
    pa_rng_ensure();
    uint64_t *s = g_rng.s;
    uint64_t result = pa_rotl64(s[1] * 5ULL, 7) * 9ULL;
    uint64_t t = s[1] << 17;
    s[2] ^= s[0];
    s[3] ^= s[1];
    s[1] ^= s[2];
    s[0] ^= s[3];
    s[2] ^= t;
    s[3] = pa_rotl64(s[3], 45);
    return result;
}

double pa_rand_f64(void) {
    return (double)(pa_rand_u64() >> 11) * (1.0 / 9007199254740992.0);
}

double pa_rand_normal(double mean, double stddev) {
    pa_rng_ensure();
    if (g_rng.has_spare) {
        g_rng.has_spare = 0;
        return mean + stddev * g_rng.spare;
    }
    double u1, u2, mag;
    do {
        u1 = pa_rand_f64();
    } while (u1 <= 1e-300);
    u2 = pa_rand_f64();
    mag = sqrt(-2.0 * log(u1));
    double angle = 6.28318530717958647692 * u2;
    g_rng.spare = mag * sin(angle);
    g_rng.has_spare = 1;
    return mean + stddev * (mag * cos(angle));
}

uint64_t pa_csprng_u64(void) {
    uint64_t v = 0;
    if (pa_os_random_bytes((uint8_t *)&v, sizeof(v)) != 0) {
        pa_rt_fault("RuntimeError", "OS CSPRNG unavailable", 0, "csprng_u64");
    }
    return v;
}

int64_t pa_csprng_bytes(uint8_t *p, int64_t n) {
    if (n < 0) return -EINVAL;
    if (n == 0) return 0;
    if (pa_os_random_bytes(p, (size_t)n) != 0) {
        pa_io_set_err(-EIO, "OS CSPRNG failed");
        return -EIO;
    }
    return n;
}

/* ============================================================================
 * SHA-256 (FIPS 180-4) & HMAC-SHA256
 * ============================================================================ */

static const uint32_t PA_SHA256_K[64] = {
    0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u, 0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
    0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u, 0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
    0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu, 0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
    0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u, 0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
    0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u, 0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
    0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u, 0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
    0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u, 0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
    0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u, 0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u
};

static inline uint32_t pa_rotr32(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }

typedef struct {
    uint32_t state[8];
    uint64_t total;
    uint8_t buf[64];
    size_t buf_len;
} PaSha256Ctx;

static void pa_sha256_compress(uint32_t st[8], const uint8_t blk[64]) {
    uint32_t w[64];
    for (int i = 0; i < 16; i++) {
        w[i] = ((uint32_t)blk[i * 4] << 24) | ((uint32_t)blk[i * 4 + 1] << 16)
             | ((uint32_t)blk[i * 4 + 2] << 8) | (uint32_t)blk[i * 4 + 3];
    }
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = pa_rotr32(w[i - 15], 7) ^ pa_rotr32(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = pa_rotr32(w[i - 2], 17) ^ pa_rotr32(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    uint32_t a = st[0], b = st[1], c = st[2], d = st[3];
    uint32_t e = st[4], f = st[5], g = st[6], h = st[7];
    for (int i = 0; i < 64; i++) {
        uint32_t s1 = pa_rotr32(e, 6) ^ pa_rotr32(e, 11) ^ pa_rotr32(e, 25);
        uint32_t ch = (e & f) ^ ((~e) & g);
        uint32_t t1 = h + s1 + ch + PA_SHA256_K[i] + w[i];
        uint32_t s0 = pa_rotr32(a, 2) ^ pa_rotr32(a, 13) ^ pa_rotr32(a, 22);
        uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
        uint32_t t2 = s0 + maj;
        h = g; g = f; f = e; e = d + t1;
        d = c; c = b; b = a; a = t1 + t2;
    }
    st[0] += a; st[1] += b; st[2] += c; st[3] += d;
    st[4] += e; st[5] += f; st[6] += g; st[7] += h;
}

static void pa_sha256_init(PaSha256Ctx *ctx) {
    ctx->state[0] = 0x6a09e667u; ctx->state[1] = 0xbb67ae85u;
    ctx->state[2] = 0x3c6ef372u; ctx->state[3] = 0xa54ff53au;
    ctx->state[4] = 0x510e527fu; ctx->state[5] = 0x9b05688cu;
    ctx->state[6] = 0x1f83d9abu; ctx->state[7] = 0x5be0cd19u;
    ctx->total = 0;
    ctx->buf_len = 0;
}

static void pa_sha256_update(PaSha256Ctx *ctx, const uint8_t *data, size_t len) {
    ctx->total += len;
    if (ctx->buf_len > 0) {
        size_t take = 64 - ctx->buf_len;
        if (take > len) take = len;
        memcpy(ctx->buf + ctx->buf_len, data, take);
        ctx->buf_len += take;
        data += take;
        len -= take;
        if (ctx->buf_len == 64) {
            pa_sha256_compress(ctx->state, ctx->buf);
            ctx->buf_len = 0;
        }
    }
    while (len >= 64) {
        pa_sha256_compress(ctx->state, data);
        data += 64;
        len -= 64;
    }
    if (len > 0) {
        memcpy(ctx->buf, data, len);
        ctx->buf_len = len;
    }
}

static void pa_sha256_final(PaSha256Ctx *ctx, uint8_t out[32]) {
    uint64_t bits = ctx->total * 8ULL;
    ctx->buf[ctx->buf_len++] = 0x80;
    if (ctx->buf_len > 56) {
        memset(ctx->buf + ctx->buf_len, 0, 64 - ctx->buf_len);
        pa_sha256_compress(ctx->state, ctx->buf);
        ctx->buf_len = 0;
    }
    memset(ctx->buf + ctx->buf_len, 0, 56 - ctx->buf_len);
    for (int i = 0; i < 8; i++) {
        ctx->buf[56 + i] = (uint8_t)(bits >> (56 - i * 8));
    }
    pa_sha256_compress(ctx->state, ctx->buf);
    for (int i = 0; i < 8; i++) {
        out[i * 4]     = (uint8_t)(ctx->state[i] >> 24);
        out[i * 4 + 1] = (uint8_t)(ctx->state[i] >> 16);
        out[i * 4 + 2] = (uint8_t)(ctx->state[i] >> 8);
        out[i * 4 + 3] = (uint8_t)(ctx->state[i]);
    }
}

static void pa_sha256_oneshot(const uint8_t *p, int64_t n, uint8_t digest[32]) {
    PaSha256Ctx ctx;
    pa_sha256_init(&ctx);
    if (n > 0) pa_sha256_update(&ctx, p, (size_t)n);
    pa_sha256_final(&ctx, digest);
}

void pa_sha256(PaVec *out, const uint8_t *p, int64_t n) {
    uint8_t digest[32];
    pa_sha256_oneshot(p, n, digest);
    pa_vec_init_copy(out, digest, 32);
}

void pa_sha256_hex(PaVec *out, const uint8_t *p, int64_t n) {
    uint8_t digest[32];
    pa_sha256_oneshot(p, n, digest);
    pa_bytes_to_hex(out, digest, 32);
}

void pa_hmac_sha256_hex(PaVec *out, const uint8_t *kp, int64_t kn, const uint8_t *dp, int64_t dn) {
    uint8_t kblk[64];
    memset(kblk, 0, sizeof(kblk));
    if (kn > 64) {
        pa_sha256_oneshot(kp, kn, kblk);
    } else if (kn > 0) {
        memcpy(kblk, kp, (size_t)kn);
    }
    uint8_t ipad[64], opad[64];
    for (int i = 0; i < 64; i++) {
        ipad[i] = kblk[i] ^ 0x36;
        opad[i] = kblk[i] ^ 0x5c;
    }
    PaSha256Ctx inner;
    pa_sha256_init(&inner);
    pa_sha256_update(&inner, ipad, 64);
    if (dn > 0) pa_sha256_update(&inner, dp, (size_t)dn);
    uint8_t idig[32];
    pa_sha256_final(&inner, idig);

    PaSha256Ctx outer;
    pa_sha256_init(&outer);
    pa_sha256_update(&outer, opad, 64);
    pa_sha256_update(&outer, idig, 32);
    uint8_t odig[32];
    pa_sha256_final(&outer, odig);
    pa_bytes_to_hex(out, odig, 32);
}

/* ============================================================================
 * BLAKE3 (Official Spec v1 — single & multi-chunk Merkle tree + keyed MAC)
 * ============================================================================ */

enum {
    B3_CHUNK_START = 1,
    B3_CHUNK_END   = 2,
    B3_PARENT      = 4,
    B3_ROOT        = 8,
    B3_KEYED_HASH  = 16
};

static const uint32_t B3_IV[8] = {
    0x6A09E667u, 0xBB67AE85u, 0x3C6EF372u, 0xA54FF53Au,
    0x510E527Fu, 0x9B05688Cu, 0x1F83D9ABu, 0x5BE0CD19u
};

static const uint8_t B3_PERM[16] = {
    2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8
};

static inline uint32_t b3_load32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static inline void b3_store32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

static inline void b3_g(uint32_t st[16], int a, int b, int c, int d, uint32_t mx, uint32_t my) {
    st[a] = st[a] + st[b] + mx;
    st[d] = pa_rotr32(st[d] ^ st[a], 16);
    st[c] = st[c] + st[d];
    st[b] = pa_rotr32(st[b] ^ st[c], 12);
    st[a] = st[a] + st[b] + my;
    st[d] = pa_rotr32(st[d] ^ st[a], 8);
    st[c] = st[c] + st[d];
    st[b] = pa_rotr32(st[b] ^ st[c], 7);
}

static void b3_compress(const uint32_t cv[8], const uint8_t block[64], uint8_t block_len,
                        uint64_t counter, uint8_t flags, uint32_t out[16]) {
    uint32_t m[16];
    for (int i = 0; i < 16; i++) m[i] = b3_load32(block + i * 4);
    uint32_t st[16] = {
        cv[0], cv[1], cv[2], cv[3], cv[4], cv[5], cv[6], cv[7],
        B3_IV[0], B3_IV[1], B3_IV[2], B3_IV[3],
        (uint32_t)counter, (uint32_t)(counter >> 32), (uint32_t)block_len, (uint32_t)flags
    };
    for (int r = 0; r < 7; r++) {
        b3_g(st, 0, 4,  8, 12, m[0],  m[1]);
        b3_g(st, 1, 5,  9, 13, m[2],  m[3]);
        b3_g(st, 2, 6, 10, 14, m[4],  m[5]);
        b3_g(st, 3, 7, 11, 15, m[6],  m[7]);
        b3_g(st, 0, 5, 10, 15, m[8],  m[9]);
        b3_g(st, 1, 6, 11, 12, m[10], m[11]);
        b3_g(st, 2, 7,  8, 13, m[12], m[13]);
        b3_g(st, 3, 4,  9, 14, m[14], m[15]);
        if (r < 6) {
            uint32_t tmp[16];
            for (int i = 0; i < 16; i++) tmp[i] = m[B3_PERM[i]];
            memcpy(m, tmp, sizeof(m));
        }
    }
    for (int i = 0; i < 8; i++) {
        st[i] ^= st[i + 8];
        st[i + 8] ^= cv[i];
    }
    memcpy(out, st, sizeof(st));
}

typedef struct {
    uint32_t input_cv[8];
    uint8_t block[64];
    uint8_t block_len;
    uint64_t counter;
    uint8_t flags;
} B3Output;

static void b3_output_cv(const B3Output *o, uint32_t cv[8]) {
    uint32_t w[16];
    b3_compress(o->input_cv, o->block, o->block_len, o->counter, o->flags, w);
    memcpy(cv, w, 8 * sizeof(uint32_t));
}

static void b3_output_root_bytes(const B3Output *o, uint8_t out[32]) {
    uint32_t w[16];
    b3_compress(o->input_cv, o->block, o->block_len, 0, (uint8_t)(o->flags | B3_ROOT), w);
    for (int i = 0; i < 8; i++) b3_store32(out + i * 4, w[i]);
}

static B3Output b3_parent_output(const uint32_t left[8], const uint32_t right[8],
                                 const uint32_t key[8], uint8_t flags) {
    B3Output o;
    memcpy(o.input_cv, key, 8 * sizeof(uint32_t));
    for (int i = 0; i < 8; i++) b3_store32(o.block + i * 4, left[i]);
    for (int i = 0; i < 8; i++) b3_store32(o.block + 32 + i * 4, right[i]);
    o.block_len = 64;
    o.counter = 0;
    o.flags = (uint8_t)(B3_PARENT | flags);
    return o;
}

static B3Output b3_chunk_output(const uint32_t key[8], uint64_t chunk_counter,
                                const uint8_t *data, size_t len, uint8_t flags) {
    uint32_t cv[8];
    memcpy(cv, key, 8 * sizeof(uint32_t));
    size_t pos = 0;
    uint8_t blocks_compressed = 0;
    while (len - pos > 64) {
        uint8_t bf = flags | (blocks_compressed == 0 ? B3_CHUNK_START : 0);
        uint32_t w[16];
        b3_compress(cv, data + pos, 64, chunk_counter, bf, w);
        memcpy(cv, w, 8 * sizeof(uint32_t));
        pos += 64;
        blocks_compressed++;
    }
    B3Output o;
    memcpy(o.input_cv, cv, 8 * sizeof(uint32_t));
    memset(o.block, 0, 64);
    size_t rem = len - pos;
    if (rem > 0) memcpy(o.block, data + pos, rem);
    o.block_len = (uint8_t)rem;
    o.counter = chunk_counter;
    o.flags = (uint8_t)(flags | (blocks_compressed == 0 ? B3_CHUNK_START : 0) | B3_CHUNK_END);
    return o;
}

static void pa_blake3_impl(const uint32_t key[8], uint8_t flags, const uint8_t *p, int64_t n, uint8_t out[32]) {
    if (n < 0) n = 0;
    uint32_t cv_stack[54][8];
    int stack_len = 0;
    uint64_t chunk_counter = 0;
    size_t pos = 0;
    size_t total = (size_t)n;
    while (total - pos > 1024) {
        B3Output co = b3_chunk_output(key, chunk_counter, p + pos, 1024, flags);
        uint32_t new_cv[8];
        b3_output_cv(&co, new_cv);
        chunk_counter++;
        uint64_t tc = chunk_counter;
        while ((tc & 1ULL) == 0ULL && stack_len > 0) {
            B3Output po = b3_parent_output(cv_stack[stack_len - 1], new_cv, key, flags);
            stack_len--;
            b3_output_cv(&po, new_cv);
            tc >>= 1;
        }
        memcpy(cv_stack[stack_len++], new_cv, 8 * sizeof(uint32_t));
        pos += 1024;
    }
    B3Output out_node = b3_chunk_output(key, chunk_counter, p + pos, total - pos, flags);
    while (stack_len > 0) {
        uint32_t cur_cv[8];
        b3_output_cv(&out_node, cur_cv);
        out_node = b3_parent_output(cv_stack[stack_len - 1], cur_cv, key, flags);
        stack_len--;
    }
    b3_output_root_bytes(&out_node, out);
}

void pa_blake3(PaVec *out, const uint8_t *p, int64_t n) {
    uint8_t digest[32];
    pa_blake3_impl(B3_IV, 0, p, n, digest);
    pa_vec_init_copy(out, digest, 32);
}

void pa_blake3_hex(PaVec *out, const uint8_t *p, int64_t n) {
    uint8_t digest[32];
    pa_blake3_impl(B3_IV, 0, p, n, digest);
    pa_bytes_to_hex(out, digest, 32);
}

void pa_blake3_keyed_hex(PaVec *out, const uint8_t *kp, int64_t kn, const uint8_t *dp, int64_t dn) {
    if (kn != 32) {
        pa_rt_fault("ValueError", "blake3_keyed requires a 32-byte key", 0, "blake3_keyed_hex");
    }
    uint32_t key_words[8];
    for (int i = 0; i < 8; i++) key_words[i] = b3_load32(kp + i * 4);
    uint8_t digest[32];
    pa_blake3_impl(key_words, B3_KEYED_HASH, dp, dn, digest);
    pa_bytes_to_hex(out, digest, 32);
}

/* ============================================================================
 * High-Resolution Nanosecond Timers
 * ============================================================================ */

int64_t pa_time_now_ns(void) {
#ifdef _WIN32
    static LARGE_INTEGER freq = {0};
    if (freq.QuadPart == 0) QueryPerformanceFrequency(&freq);
    LARGE_INTEGER cnt;
    QueryPerformanceCounter(&cnt);
    int64_t whole = cnt.QuadPart / freq.QuadPart;
    int64_t rem = cnt.QuadPart % freq.QuadPart;
    return whole * 1000000000LL + (rem * 1000000000LL) / freq.QuadPart;
#else
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + (int64_t)ts.tv_nsec;
#endif
}

int64_t pa_time_unix_ns(void) {
#ifdef _WIN32
    FILETIME ft;
    GetSystemTimeAsFileTime(&ft);
    ULARGE_INTEGER u;
    u.LowPart = ft.dwLowDateTime;
    u.HighPart = ft.dwHighDateTime;
    /* 100-ns intervals since 1601-01-01 -> Unix epoch 1970-01-01 */
    return (int64_t)((u.QuadPart - 116444736000000000ULL) * 100ULL);
#else
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + (int64_t)ts.tv_nsec;
#endif
}

void pa_time_sleep_ns(int64_t ns) {
    if (ns <= 0) return;
#ifdef _WIN32
    DWORD ms = (DWORD)(ns / 1000000LL);
    if (ms == 0) ms = 1;
    Sleep(ms);
#else
    struct timespec req;
    req.tv_sec = (time_t)(ns / 1000000000LL);
    req.tv_nsec = (long)(ns % 1000000000LL);
    while (nanosleep(&req, &req) == -1 && errno == EINTR) {}
#endif
}

/* ============================================================================
 * Pure-UTC ISO-8601 / RFC 3339 Formatting & Parsing (zero tzdata dependency)
 * Based on Howard Hinnant's civil-from-days / days-from-civil formulas.
 * ============================================================================ */

static void pa_civil_from_days(int64_t z, int64_t *y_out, int *m_out, int *d_out) {
    z += 719468;
    int64_t era = (z >= 0 ? z : z - 146096) / 146097;
    uint64_t doe = (uint64_t)(z - era * 146097);
    uint64_t yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    int64_t y = (int64_t)yoe + era * 400;
    uint64_t doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    uint64_t mp = (5 * doy + 2) / 153;
    int d = (int)(doy - (153 * mp + 2) / 5 + 1);
    int m = (int)(mp < 10 ? mp + 3 : mp - 9);
    y += (m <= 2);
    *y_out = y;
    *m_out = m;
    *d_out = d;
}

static int64_t pa_days_from_civil(int64_t y, int m, int d) {
    y -= (m <= 2);
    int64_t era = (y >= 0 ? y : y - 399) / 400;
    uint64_t yoe = (uint64_t)(y - era * 400);
    uint64_t doy = (153 * (uint64_t)(m > 2 ? m - 3 : m + 9) + 2) / 5 + (uint64_t)d - 1;
    uint64_t doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    return era * 146097 + (int64_t)doe - 719468;
}

static int pa_is_leap_year(int64_t y) {
    return (y % 4 == 0) && ((y % 100 != 0) || (y % 400 == 0));
}

static int pa_days_in_month(int64_t y, int m) {
    static const int mdays[12] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    if (m < 1 || m > 12) return 0;
    if (m == 2 && pa_is_leap_year(y)) return 29;
    return mdays[m - 1];
}

void pa_time_to_iso8601(PaVec *out, int64_t unix_ns, int64_t subsec_digits) {
    int64_t sec = unix_ns / 1000000000LL;
    int64_t nsec = unix_ns % 1000000000LL;
    if (nsec < 0) { nsec += 1000000000LL; sec -= 1; }
    int64_t days = sec / 86400LL;
    int64_t rem = sec % 86400LL;
    if (rem < 0) { rem += 86400LL; days -= 1; }
    int64_t year = 0;
    int month = 0, day = 0;
    pa_civil_from_days(days, &year, &month, &day);
    int hour = (int)(rem / 3600);
    int minute = (int)((rem % 3600) / 60);
    int second = (int)(rem % 60);
    char buf[64];
    int n = 0;
    if (subsec_digits == 3) {
        int ms = (int)(nsec / 1000000LL);
        n = snprintf(buf, sizeof(buf), "%04" PRId64 "-%02d-%02dT%02d:%02d:%02d.%03dZ",
                     year, month, day, hour, minute, second, ms);
    } else if (subsec_digits == 9) {
        n = snprintf(buf, sizeof(buf), "%04" PRId64 "-%02d-%02dT%02d:%02d:%02d.%09" PRId64 "Z",
                     year, month, day, hour, minute, second, nsec);
    } else {
        n = snprintf(buf, sizeof(buf), "%04" PRId64 "-%02d-%02dT%02d:%02d:%02dZ",
                     year, month, day, hour, minute, second);
    }
    if (n < 0) n = 0;
    pa_vec_init_copy(out, buf, (int64_t)n);
}

static int pa_parse_ndigits(const char *p, int64_t n, int64_t pos, int count, int *val_out) {
    if (pos + count > n) return -1;
    int v = 0;
    for (int i = 0; i < count; i++) {
        char c = p[pos + i];
        if (c < '0' || c > '9') return -1;
        v = v * 10 + (c - '0');
    }
    *val_out = v;
    return 0;
}

int64_t pa_time_parse_iso8601(const char *p, int64_t n) {
    pa_io_clear_err();
    if (!p || n < 20) {
        pa_io_set_err(-EINVAL, "ValueError: invalid ISO-8601 timestamp");
        return 0;
    }
    int year = 0, month = 0, day = 0, hour = 0, minute = 0, second = 0;
    if (pa_parse_ndigits(p, n, 0, 4, &year) != 0 || p[4] != '-' ||
        pa_parse_ndigits(p, n, 5, 2, &month) != 0 || p[7] != '-' ||
        pa_parse_ndigits(p, n, 8, 2, &day) != 0 ||
        (p[10] != 'T' && p[10] != 't' && p[10] != ' ') ||
        pa_parse_ndigits(p, n, 11, 2, &hour) != 0 || p[13] != ':' ||
        pa_parse_ndigits(p, n, 14, 2, &minute) != 0 || p[16] != ':' ||
        pa_parse_ndigits(p, n, 17, 2, &second) != 0) {
        pa_io_set_err(-EINVAL, "ValueError: invalid ISO-8601 timestamp format");
        return 0;
    }
    if (month < 1 || month > 12 || day < 1 || day > pa_days_in_month(year, month) ||
        hour < 0 || hour > 23 || minute < 0 || minute > 59 || second < 0 || second > 60) {
        pa_io_set_err(-EINVAL, "ValueError: ISO-8601 date/time component out of range");
        return 0;
    }
    if (second == 60) second = 59; /* RFC 3339 leap second */
    int64_t pos = 19;
    int64_t nsec = 0;
    if (pos < n && p[pos] == '.') {
        pos++;
        int64_t scale = 100000000LL;
        int digits = 0;
        while (pos < n && p[pos] >= '0' && p[pos] <= '9') {
            if (scale > 0) {
                nsec += (int64_t)(p[pos] - '0') * scale;
                scale /= 10;
            }
            digits++;
            pos++;
        }
        if (digits == 0) {
            pa_io_set_err(-EINVAL, "ValueError: empty fractional seconds in ISO-8601");
            return 0;
        }
    }
    int64_t tz_off_sec = 0;
    if (pos == n - 1 && (p[pos] == 'Z' || p[pos] == 'z')) {
        tz_off_sec = 0;
    } else if (pos + 6 == n && (p[pos] == '+' || p[pos] == '-') && p[pos + 3] == ':') {
        int sign = (p[pos] == '+') ? 1 : -1;
        int tzh = 0, tzm = 0;
        if (pa_parse_ndigits(p, n, pos + 1, 2, &tzh) != 0 ||
            pa_parse_ndigits(p, n, pos + 4, 2, &tzm) != 0 ||
            tzh > 23 || tzm > 59) {
            pa_io_set_err(-EINVAL, "ValueError: invalid ISO-8601 timezone offset");
            return 0;
        }
        tz_off_sec = (int64_t)sign * ((int64_t)tzh * 3600LL + (int64_t)tzm * 60LL);
    } else {
        pa_io_set_err(-EINVAL, "ValueError: missing or invalid ISO-8601 timezone designator");
        return 0;
    }
    int64_t days = pa_days_from_civil(year, month, day);
    int64_t total_sec = days * 86400LL + (int64_t)hour * 3600LL + (int64_t)minute * 60LL + (int64_t)second - tz_off_sec;
    return total_sec * 1000000000LL + nsec;
}
