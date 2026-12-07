/* Priority 3 runtime: Xoshiro256** PRNG, OS CSPRNG, Nanosecond Timers, ISO-8601 parser.
 * SHA-256, HMAC-SHA256, BLAKE3, and ISO-8601 formatting live in pure Pa (libpa/hash.pa, libpa/time.pa).
 */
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
 * Pure-UTC ISO-8601 / RFC 3339 Parsing (formatting is pure Pa in libpa/time.pa)
 * ============================================================================ */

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
