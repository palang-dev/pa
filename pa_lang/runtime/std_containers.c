/* Priority 1 runtime: Bytes, String utilities, UTF-8 validation, Bump Arena, and Compact Typed Map. */
#include "std_common.h"

/* ============================================================================
 * Bytes & UTF-8 helpers
 * ============================================================================ */

void pa_bytes_new(PaVec *out, int64_t cap) {
    if (cap < 0) pa_rt_fault("ValueError", "bytes_new capacity must be non-negative", 0, "bytes_new");
    if (cap == 0) {
        pa_vec_init_empty(out);
        return;
    }
    void *buf = pa_alloc_checked(cap + 1, 1, 0, "bytes_new");
    ((char *)buf)[0] = 0;
    out->p = buf;
    out->n = 0;
    out->cap = cap;
}

void pa_bytes_from_view(PaVec *out, const uint8_t *p, int64_t n) {
    pa_vec_init_copy(out, p, n);
}

void pa_as_bytes(PaView *out, const uint8_t *p, int64_t n) {
    out->p = p;
    out->n = n;
}

void pa_bytes_append_view(PaVec *dst, const uint8_t *p, int64_t n) {
    if (!dst || n <= 0) return;
    if (dst->n > (INT64_MAX >> 1) - n) {
        pa_rt_fault("OverflowError", "bytes buffer size overflow", 0, "bytes_append");
    }
    int64_t need = dst->n + n;
    if (need > dst->cap) {
        int64_t newcap = dst->cap == 0 ? 32 : dst->cap * 2;
        if (newcap < need) newcap = need;
        dst->p = pa_realloc_checked(dst->p, newcap + 1, 1, 0, "bytes_append");
        dst->cap = newcap;
    }
    memcpy((uint8_t *)dst->p + dst->n, p, (size_t)n);
    dst->n = need;
    ((uint8_t *)dst->p)[need] = 0;
}

/* RFC 3629 strict UTF-8 validator (rejects overlongs, UTF-16 surrogates, >U+10FFFF). */
int32_t pa_utf8_valid(const uint8_t *p, int64_t n) {
    if (n < 0) return 0;
    int64_t i = 0;
    while (i < n) {
        uint8_t c = p[i];
        if (c < 0x80) {
            i += 1;
        } else if ((c & 0xE0) == 0xC0) {
            if (i + 1 >= n) return 0;
            uint8_t c1 = p[i + 1];
            if ((c1 & 0xC0) != 0x80 || c < 0xC2) return 0;
            i += 2;
        } else if ((c & 0xF0) == 0xE0) {
            if (i + 2 >= n) return 0;
            uint8_t c1 = p[i + 1], c2 = p[i + 2];
            if ((c1 & 0xC0) != 0x80 || (c2 & 0xC0) != 0x80) return 0;
            if (c == 0xE0 && c1 < 0xA0) return 0;
            if (c == 0xED && c1 >= 0xA0) return 0; /* surrogate half */
            i += 3;
        } else if ((c & 0xF8) == 0xF0) {
            if (i + 3 >= n) return 0;
            uint8_t c1 = p[i + 1], c2 = p[i + 2], c3 = p[i + 3];
            if ((c1 & 0xC0) != 0x80 || (c2 & 0xC0) != 0x80 || (c3 & 0xC0) != 0x80) return 0;
            if (c == 0xF0 && c1 < 0x90) return 0;
            if (c > 0xF4 || (c == 0xF4 && c1 > 0x8F)) return 0;
            i += 4;
        } else {
            return 0;
        }
    }
    return 1;
}

void pa_from_utf8(PaView *out, const uint8_t *p, int64_t n) {
    if (!pa_utf8_valid(p, n)) {
        pa_rt_fault("ValueError", "invalid UTF-8 byte sequence", 0, "from_utf8");
    }
    out->p = p;
    out->n = n;
}

int64_t pa_bytes_find(const uint8_t *hp, int64_t hn, const uint8_t *np, int64_t nn, int64_t start) {
    if (start < 0) start = 0;
    if (nn == 0) return start <= hn ? start : -1;
    if (start > hn || nn > hn - start) return -1;
    uint8_t first = np[0];
    int64_t limit = hn - nn;
    for (int64_t i = start; i <= limit; i++) {
        if (hp[i] == first && (nn == 1 || memcmp(hp + i + 1, np + 1, (size_t)(nn - 1)) == 0)) {
            return i;
        }
    }
    return -1;
}

int64_t pa_bytes_rfind(const uint8_t *hp, int64_t hn, const uint8_t *np, int64_t nn) {
    if (nn == 0) return hn;
    if (nn > hn) return -1;
    uint8_t first = np[0];
    for (int64_t i = hn - nn; i >= 0; i--) {
        if (hp[i] == first && (nn == 1 || memcmp(hp + i + 1, np + 1, (size_t)(nn - 1)) == 0)) {
            return i;
        }
    }
    return -1;
}

int64_t pa_bytes_cmp(const uint8_t *ap, int64_t an, const uint8_t *bp, int64_t bn) {
    int64_t m = an < bn ? an : bn;
    if (m > 0) {
        int r = memcmp(ap, bp, (size_t)m);
        if (r != 0) return r < 0 ? -1 : 1;
    }
    return an < bn ? -1 : (an > bn ? 1 : 0);
}

void pa_bytes_to_hex(PaVec *out, const uint8_t *p, int64_t n) {
    static const char hex[] = "0123456789abcdef";
    if (n < 0) n = 0;
    if (n > (INT64_MAX >> 2)) pa_rt_fault("OverflowError", "hex length overflow", 0, "bytes_to_hex");
    int64_t out_n = n * 2;
    char *buf = (char *)pa_alloc_checked(out_n + 1, 1, 0, "bytes_to_hex");
    for (int64_t i = 0; i < n; i++) {
        buf[i * 2] = hex[(p[i] >> 4) & 0xF];
        buf[i * 2 + 1] = hex[p[i] & 0xF];
    }
    buf[out_n] = 0;
    out->p = buf;
    out->n = out_n;
    out->cap = out_n;
}

static int pa_hex_nibble(uint8_t c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

void pa_bytes_from_hex(PaVec *out, const uint8_t *p, int64_t n) {
    if (n < 0 || (n & 1) != 0) {
        pa_rt_fault("ValueError", "hex string length must be even", 0, "bytes_from_hex");
    }
    int64_t out_n = n / 2;
    uint8_t *buf = (uint8_t *)pa_alloc_checked(out_n + 1, 1, 0, "bytes_from_hex");
    for (int64_t i = 0; i < out_n; i++) {
        int hi = pa_hex_nibble(p[i * 2]);
        int lo = pa_hex_nibble(p[i * 2 + 1]);
        if (hi < 0 || lo < 0) {
            free(buf);
            pa_rt_fault("ValueError", "invalid hex character", 0, "bytes_from_hex");
        }
        buf[i] = (uint8_t)((hi << 4) | lo);
    }
    buf[out_n] = 0;
    out->p = buf;
    out->n = out_n;
    out->cap = out_n;
}

/* ============================================================================
 * String utilities
 * ============================================================================ */

static int pa_is_ascii_space(uint8_t c) {
    return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\v' || c == '\f';
}

void pa_str_trim(PaView *out, const char *p, int64_t n, int64_t mode) {
    int64_t lo = 0, hi = n;
    if (mode == 0 || mode == 1) {
        while (lo < hi && pa_is_ascii_space((uint8_t)p[lo])) lo++;
    }
    if (mode == 0 || mode == 2) {
        while (hi > lo && pa_is_ascii_space((uint8_t)p[hi - 1])) hi--;
    }
    out->p = p + lo;
    out->n = hi - lo;
}

void pa_str_to_lower(PaVec *out, const char *p, int64_t n) {
    char *buf = (char *)pa_alloc_checked(n + 1, 1, 0, "str_to_lower");
    for (int64_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)p[i];
        buf[i] = (c >= 'A' && c <= 'Z') ? (char)(c + 32) : (char)c;
    }
    buf[n] = 0;
    out->p = buf; out->n = n; out->cap = n;
}

void pa_str_to_upper(PaVec *out, const char *p, int64_t n) {
    char *buf = (char *)pa_alloc_checked(n + 1, 1, 0, "str_to_upper");
    for (int64_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)p[i];
        buf[i] = (c >= 'a' && c <= 'z') ? (char)(c - 32) : (char)c;
    }
    buf[n] = 0;
    out->p = buf; out->n = n; out->cap = n;
}

void pa_str_replace(PaVec *out, const char *sp, int64_t sn, const char *op, int64_t on, const char *np, int64_t nn) {
    if (on <= 0) {
        pa_vec_init_copy(out, sp, sn);
        return;
    }
    pa_bytes_new(out, sn > 0 ? sn : 16);
    int64_t pos = 0;
    while (pos <= sn) {
        int64_t hit = pa_bytes_find((const uint8_t *)sp, sn, (const uint8_t *)op, on, pos);
        if (hit < 0) {
            if (pos < sn) pa_bytes_append_view(out, (const uint8_t *)(sp + pos), sn - pos);
            break;
        }
        if (hit > pos) pa_bytes_append_view(out, (const uint8_t *)(sp + pos), hit - pos);
        if (nn > 0) pa_bytes_append_view(out, (const uint8_t *)np, nn);
        pos = hit + on;
    }
}

int64_t pa_str_parse_i64(const char *p, int64_t n, int64_t has_default, int64_t def_val) {
    int64_t lo = 0, hi = n;
    while (lo < hi && pa_is_ascii_space((uint8_t)p[lo])) lo++;
    while (hi > lo && pa_is_ascii_space((uint8_t)p[hi - 1])) hi--;
    if (lo == hi || hi - lo > 63) {
        if (has_default) return def_val;
        pa_rt_fault("ValueError", "invalid integer literal", 0, "str_parse_i64");
    }
    char tmp[64];
    memcpy(tmp, p + lo, (size_t)(hi - lo));
    tmp[hi - lo] = 0;
    errno = 0;
    char *end = NULL;
    long long v = strtoll(tmp, &end, 10);
    if (errno == ERANGE || end != tmp + (hi - lo)) {
        if (has_default) return def_val;
        pa_rt_fault("ValueError", "invalid or out-of-range int64", 0, "str_parse_i64");
    }
    return (int64_t)v;
}

double pa_str_parse_f64(const char *p, int64_t n, int64_t has_default, double def_val) {
    int64_t lo = 0, hi = n;
    while (lo < hi && pa_is_ascii_space((uint8_t)p[lo])) lo++;
    while (hi > lo && pa_is_ascii_space((uint8_t)p[hi - 1])) hi--;
    if (lo == hi || hi - lo > 127) {
        if (has_default) return def_val;
        pa_rt_fault("ValueError", "invalid float literal", 0, "str_parse_f64");
    }
    char tmp[128];
    memcpy(tmp, p + lo, (size_t)(hi - lo));
    tmp[hi - lo] = 0;
    errno = 0;
    char *end = NULL;
    double v = strtod(tmp, &end);
    if (end != tmp + (hi - lo)) {
        if (has_default) return def_val;
        pa_rt_fault("ValueError", "invalid float64", 0, "str_parse_f64");
    }
    return v;
}

void pa_str_from_i64(PaVec *out, int64_t v) {
    char buf[32];
    int n = snprintf(buf, sizeof(buf), "%lld", (long long)v);
    pa_vec_init_copy(out, buf, n);
}

void pa_str_from_u64(PaVec *out, uint64_t v) {
    char buf[32];
    int n = snprintf(buf, sizeof(buf), "%llu", (unsigned long long)v);
    pa_vec_init_copy(out, buf, n);
}

void pa_str_from_f64(PaVec *out, double v) {
    char buf[64];
    pa_format_f64(v, buf, sizeof(buf));
    pa_vec_init_copy(out, buf, (int64_t)strlen(buf));
}

/* ============================================================================
 * Chained-Chunk Bump Arena (pointers never relocate on growth; reset invalidates)
 * ============================================================================ */

typedef struct PaArenaChunk {
    struct PaArenaChunk *next;
    int64_t cap;
    int64_t used;
    uint8_t data[];
} PaArenaChunk;

typedef struct PaArena {
    PaArenaChunk *head;
    PaArenaChunk *cur;
    int64_t default_chunk_cap;
    int64_t total_used;
    int64_t total_cap;
} PaArena;

static PaArenaChunk *pa_arena_chunk_new(int64_t cap) {
    if (cap < 256) cap = 256;
    if (cap > (INT64_MAX >> 1) - (int64_t)sizeof(PaArenaChunk)) {
        pa_rt_fault("OverflowError", "arena chunk size overflow", 0, "arena");
    }
    PaArenaChunk *ch = (PaArenaChunk *)pa_alloc_checked((int64_t)sizeof(PaArenaChunk) + cap, 1, 0, "arena");
    ch->next = NULL;
    ch->cap = cap;
    ch->used = 0;
    return ch;
}

void *pa_arena_new(int64_t cap) {
    if (cap < 0) pa_rt_fault("ValueError", "arena capacity must be non-negative", 0, "arena_new");
    if (cap == 0) cap = 4096;
    PaArena *a = (PaArena *)pa_alloc_checked(1, (int64_t)sizeof(PaArena), 0, "arena_new");
    PaArenaChunk *ch = pa_arena_chunk_new(cap);
    a->head = ch;
    a->cur = ch;
    a->default_chunk_cap = ch->cap;
    a->total_used = 0;
    a->total_cap = ch->cap;
    return a;
}

void pa_arena_free(void *ptr) {
    if (!ptr) return;
    PaArena *a = (PaArena *)ptr;
    PaArenaChunk *ch = a->head;
    while (ch) {
        PaArenaChunk *nxt = ch->next;
        free(ch);
        ch = nxt;
    }
    free(a);
}

static uint8_t *pa_arena_alloc_raw(PaArena *a, int64_t n, int64_t align) {
    if (!a) pa_rt_fault("ValueError", "null Arena handle", 0, "arena_alloc");
    if (n < 0) pa_rt_fault("ValueError", "negative Arena allocation size", 0, "arena_alloc");
    if (align < 1) align = 1;
    PaArenaChunk *ch = a->cur;
    int64_t aligned = (ch->used + align - 1) & ~(align - 1);
    if (n > ch->cap - aligned) {
        /* Try reusing an already-allocated next chunk (after reset) if big enough */
        PaArenaChunk *prev = ch;
        PaArenaChunk *cand = ch->next;
        while (cand && cand->cap < n) {
            prev = cand;
            cand = cand->next;
        }
        if (cand) {
            cand->used = 0;
            a->cur = cand;
            ch = cand;
            aligned = 0;
        } else {
            int64_t next_cap = a->default_chunk_cap;
            if (next_cap < n) next_cap = n;
            PaArenaChunk *nc = pa_arena_chunk_new(next_cap);
            prev->next = nc;
            a->cur = nc;
            a->total_cap += nc->cap;
            ch = nc;
            aligned = 0;
        }
    }
    uint8_t *res = ch->data + aligned;
    int64_t delta = (aligned - ch->used) + n;
    ch->used = aligned + n;
    a->total_used += delta;
    return res;
}

void pa_arena_alloc_bytes(PaView *out, void *ap, int64_t n) {
    uint8_t *p = pa_arena_alloc_raw((PaArena *)ap, n, 8);
    if (n > 0) memset(p, 0, (size_t)n);
    out->p = p;
    out->n = n;
}

void pa_arena_copy_bytes(PaView *out, void *ap, const uint8_t *src, int64_t n) {
    uint8_t *p = pa_arena_alloc_raw((PaArena *)ap, n, 1);
    if (n > 0 && src) memcpy(p, src, (size_t)n);
    out->p = p;
    out->n = n;
}

void pa_arena_copy_str(PaView *out, void *ap, const char *src, int64_t n) {
    uint8_t *p = pa_arena_alloc_raw((PaArena *)ap, n + 1, 1);
    if (n > 0 && src) memcpy(p, src, (size_t)n);
    p[n] = 0;
    out->p = p;
    out->n = n;
}

int64_t pa_arena_used(void *ap) { return ap ? ((PaArena *)ap)->total_used : 0; }
int64_t pa_arena_capacity(void *ap) { return ap ? ((PaArena *)ap)->total_cap : 0; }

void pa_arena_reset(void *ap) {
    if (!ap) return;
    PaArena *a = (PaArena *)ap;
    for (PaArenaChunk *ch = a->head; ch; ch = ch->next) {
        ch->used = 0;
    }
    a->cur = a->head;
    a->total_used = 0;
}

/* ============================================================================
 * Compact Indexed HashMap (Keyed HashDoS-resistant, O(1) ops, O(N) dense iter)
 * ============================================================================ */

enum { PA_MKEY_STR = 0, PA_MKEY_I64 = 1 };
enum { PA_MVAL_I64 = 0, PA_MVAL_F64 = 1, PA_MVAL_STR = 2 };

#define PA_SLOT_EMPTY (-1)
#define PA_SLOT_TOMB  (-2)

typedef struct {
    uint64_t hash;
    union {
        int64_t i64;
        struct { char *p; int64_t n; } str;
    } k;
    union {
        int64_t i64;
        double f64;
        struct { char *p; int64_t n; } str;
    } v;
} PaMapEntry;

typedef struct {
    int key_kind;
    int val_kind;
    uint64_t seed;
    int64_t len;
    int64_t ent_cap;
    PaMapEntry *entries;
    int64_t tab_cap;   /* power of 2 */
    int64_t tab_used;  /* live + tombstones */
    int64_t *table;    /* index into entries, or PA_SLOT_EMPTY / PA_SLOT_TOMB */
} PaMap;

static uint64_t pa_splitmix64(uint64_t x) {
    x += 0x9e3779b97f4a7c15ULL;
    x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
    x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
    return x ^ (x >> 31);
}

static uint64_t pa_map_hash_bytes(const char *p, int64_t n, uint64_t seed) {
    uint64_t h = seed ^ 0xa0761d6478bd642fULL ^ ((uint64_t)n * 0xe7037ed1a0b428dbULL);
    int64_t i = 0;
    while (i + 8 <= n) {
        uint64_t w;
        memcpy(&w, p + i, 8);
        h = pa_splitmix64(h ^ w);
        i += 8;
    }
    uint64_t tail = 0;
    for (int64_t j = 0; i + j < n; j++) {
        tail |= ((uint64_t)(uint8_t)p[i + j]) << (j * 8);
    }
    return pa_splitmix64(h ^ tail);
}

static uint64_t pa_map_hash_i64(int64_t k, uint64_t seed) {
    return pa_splitmix64((uint64_t)k ^ seed);
}

static void pa_map_rehash(PaMap *m, int64_t new_tab_cap) {
    int64_t cap = 16;
    while (cap < new_tab_cap) cap <<= 1;
    int64_t *nt = (int64_t *)pa_alloc_checked(cap, (int64_t)sizeof(int64_t), 0, "map");
    for (int64_t i = 0; i < cap; i++) nt[i] = PA_SLOT_EMPTY;
    uint64_t mask = (uint64_t)(cap - 1);
    for (int64_t ei = 0; ei < m->len; ei++) {
        uint64_t pos = m->entries[ei].hash & mask;
        while (nt[pos] != PA_SLOT_EMPTY) pos = (pos + 1) & mask;
        nt[pos] = ei;
    }
    free(m->table);
    m->table = nt;
    m->tab_cap = cap;
    m->tab_used = m->len;
}

static void *pa_map_new_impl(int kk, int vk) {
    PaMap *m = (PaMap *)pa_alloc_checked(1, (int64_t)sizeof(PaMap), 0, "map_new");
    memset(m, 0, sizeof(*m));
    m->key_kind = kk;
    m->val_kind = vk;
    uint64_t s = 0;
    if (pa_os_random_bytes((uint8_t *)&s, sizeof(s)) != 0 || s == 0) {
        s = pa_splitmix64((uint64_t)(uintptr_t)m ^ (uint64_t)clock());
    }
    m->seed = s;
    pa_map_rehash(m, 16);
    return m;
}

void *pa_map_new_str_i64(void) { return pa_map_new_impl(PA_MKEY_STR, PA_MVAL_I64); }
void *pa_map_new_str_f64(void) { return pa_map_new_impl(PA_MKEY_STR, PA_MVAL_F64); }
void *pa_map_new_str_str(void) { return pa_map_new_impl(PA_MKEY_STR, PA_MVAL_STR); }
void *pa_map_new_i64_i64(void) { return pa_map_new_impl(PA_MKEY_I64, PA_MVAL_I64); }
void *pa_map_new_i64_f64(void) { return pa_map_new_impl(PA_MKEY_I64, PA_MVAL_F64); }

void pa_map_clear(void *mp) {
    if (!mp) return;
    PaMap *m = (PaMap *)mp;
    for (int64_t i = 0; i < m->len; i++) {
        if (m->key_kind == PA_MKEY_STR) free(m->entries[i].k.str.p);
        if (m->val_kind == PA_MVAL_STR) free(m->entries[i].v.str.p);
    }
    m->len = 0;
    m->tab_used = 0;
    for (int64_t i = 0; i < m->tab_cap; i++) m->table[i] = PA_SLOT_EMPTY;
}

void pa_map_free(void *mp) {
    if (!mp) return;
    PaMap *m = (PaMap *)mp;
    pa_map_clear(m);
    free(m->entries);
    free(m->table);
    free(m);
}

int64_t pa_map_len(void *mp) { return mp ? ((PaMap *)mp)->len : 0; }

void pa_map_reserve(void *mp, int64_t cap) {
    if (!mp || cap <= 0) return;
    PaMap *m = (PaMap *)mp;
    if (cap > m->ent_cap) {
        m->entries = (PaMapEntry *)pa_realloc_checked(m->entries, cap, (int64_t)sizeof(PaMapEntry), 0, "map_reserve");
        m->ent_cap = cap;
    }
    int64_t want_tab = cap * 2;
    if (want_tab > m->tab_cap) pa_map_rehash(m, want_tab);
}

static int64_t pa_map_find_slot_str(PaMap *m, const char *kp, int64_t kn, uint64_t h, int64_t *first_tomb) {
    uint64_t mask = (uint64_t)(m->tab_cap - 1);
    uint64_t pos = h & mask;
    int64_t tomb = -1;
    for (;;) {
        int64_t ei = m->table[pos];
        if (ei == PA_SLOT_EMPTY) {
            if (first_tomb) *first_tomb = tomb >= 0 ? tomb : (int64_t)pos;
            return -1;
        }
        if (ei == PA_SLOT_TOMB) {
            if (tomb < 0) tomb = (int64_t)pos;
        } else {
            PaMapEntry *e = &m->entries[ei];
            if (e->hash == h && e->k.str.n == kn && (kn == 0 || memcmp(e->k.str.p, kp, (size_t)kn) == 0)) {
                return (int64_t)pos;
            }
        }
        pos = (pos + 1) & mask;
    }
}

static int64_t pa_map_find_slot_i64(PaMap *m, int64_t k, uint64_t h, int64_t *first_tomb) {
    uint64_t mask = (uint64_t)(m->tab_cap - 1);
    uint64_t pos = h & mask;
    int64_t tomb = -1;
    for (;;) {
        int64_t ei = m->table[pos];
        if (ei == PA_SLOT_EMPTY) {
            if (first_tomb) *first_tomb = tomb >= 0 ? tomb : (int64_t)pos;
            return -1;
        }
        if (ei == PA_SLOT_TOMB) {
            if (tomb < 0) tomb = (int64_t)pos;
        } else {
            PaMapEntry *e = &m->entries[ei];
            if (e->hash == h && e->k.i64 == k) return (int64_t)pos;
        }
        pos = (pos + 1) & mask;
    }
}

static PaMapEntry *pa_map_upsert_str(PaMap *m, const char *kp, int64_t kn, int *is_new) {
    if ((m->tab_used + 1) * 10 >= m->tab_cap * 7) {
        pa_map_rehash(m, (m->len + 1) * 2 > m->tab_cap ? m->tab_cap * 2 : m->tab_cap);
    }
    uint64_t h = pa_map_hash_bytes(kp, kn, m->seed);
    int64_t ins = -1;
    int64_t slot = pa_map_find_slot_str(m, kp, kn, h, &ins);
    if (slot >= 0) {
        *is_new = 0;
        return &m->entries[m->table[slot]];
    }
    if (m->len >= m->ent_cap) {
        int64_t nc = m->ent_cap == 0 ? 16 : m->ent_cap * 2;
        m->entries = (PaMapEntry *)pa_realloc_checked(m->entries, nc, (int64_t)sizeof(PaMapEntry), 0, "map_set");
        m->ent_cap = nc;
    }
    int64_t ei = m->len++;
    PaMapEntry *e = &m->entries[ei];
    e->hash = h;
    char *kcopy = (char *)pa_alloc_checked(kn + 1, 1, 0, "map_set");
    if (kn > 0 && kp) memcpy(kcopy, kp, (size_t)kn);
    kcopy[kn] = 0;
    e->k.str.p = kcopy;
    e->k.str.n = kn;
    if (m->table[ins] == PA_SLOT_EMPTY) m->tab_used++;
    m->table[ins] = ei;
    *is_new = 1;
    return e;
}

static PaMapEntry *pa_map_upsert_i64(PaMap *m, int64_t k, int *is_new) {
    if ((m->tab_used + 1) * 10 >= m->tab_cap * 7) {
        pa_map_rehash(m, (m->len + 1) * 2 > m->tab_cap ? m->tab_cap * 2 : m->tab_cap);
    }
    uint64_t h = pa_map_hash_i64(k, m->seed);
    int64_t ins = -1;
    int64_t slot = pa_map_find_slot_i64(m, k, h, &ins);
    if (slot >= 0) {
        *is_new = 0;
        return &m->entries[m->table[slot]];
    }
    if (m->len >= m->ent_cap) {
        int64_t nc = m->ent_cap == 0 ? 16 : m->ent_cap * 2;
        m->entries = (PaMapEntry *)pa_realloc_checked(m->entries, nc, (int64_t)sizeof(PaMapEntry), 0, "map_set");
        m->ent_cap = nc;
    }
    int64_t ei = m->len++;
    PaMapEntry *e = &m->entries[ei];
    e->hash = h;
    e->k.i64 = k;
    if (m->table[ins] == PA_SLOT_EMPTY) m->tab_used++;
    m->table[ins] = ei;
    *is_new = 1;
    return e;
}

void pa_map_set_str_i64(void *mp, const char *kp, int64_t kn, int64_t v) {
    int is_new = 0;
    PaMapEntry *e = pa_map_upsert_str((PaMap *)mp, kp, kn, &is_new);
    e->v.i64 = v;
}

void pa_map_set_str_f64(void *mp, const char *kp, int64_t kn, double v) {
    int is_new = 0;
    PaMapEntry *e = pa_map_upsert_str((PaMap *)mp, kp, kn, &is_new);
    e->v.f64 = v;
}

void pa_map_set_str_str(void *mp, const char *kp, int64_t kn, const char *vp, int64_t vn) {
    int is_new = 0;
    PaMapEntry *e = pa_map_upsert_str((PaMap *)mp, kp, kn, &is_new);
    char *vcopy = (char *)pa_alloc_checked(vn + 1, 1, 0, "map_set");
    if (vn > 0 && vp) memcpy(vcopy, vp, (size_t)vn);
    vcopy[vn] = 0;
    if (!is_new) free(e->v.str.p);
    e->v.str.p = vcopy;
    e->v.str.n = vn;
}

void pa_map_set_i64_i64(void *mp, int64_t k, int64_t v) {
    int is_new = 0;
    PaMapEntry *e = pa_map_upsert_i64((PaMap *)mp, k, &is_new);
    e->v.i64 = v;
}

void pa_map_set_i64_f64(void *mp, int64_t k, double v) {
    int is_new = 0;
    PaMapEntry *e = pa_map_upsert_i64((PaMap *)mp, k, &is_new);
    e->v.f64 = v;
}

int32_t pa_map_has_str(void *mp, const char *kp, int64_t kn) {
    PaMap *m = (PaMap *)mp;
    if (!m || m->len == 0) return 0;
    return pa_map_find_slot_str(m, kp, kn, pa_map_hash_bytes(kp, kn, m->seed), NULL) >= 0 ? 1 : 0;
}

int32_t pa_map_has_i64(void *mp, int64_t k) {
    PaMap *m = (PaMap *)mp;
    if (!m || m->len == 0) return 0;
    return pa_map_find_slot_i64(m, k, pa_map_hash_i64(k, m->seed), NULL) >= 0 ? 1 : 0;
}

static void pa_map_remove_entry(PaMap *m, int64_t slot) {
    int64_t ei = m->table[slot];
    m->table[slot] = PA_SLOT_TOMB;
    if (m->key_kind == PA_MKEY_STR) free(m->entries[ei].k.str.p);
    if (m->val_kind == PA_MVAL_STR) free(m->entries[ei].v.str.p);
    int64_t last = m->len - 1;
    if (ei != last) {
        m->entries[ei] = m->entries[last];
        /* Fix up table pointer for the moved entry */
        int64_t moved_slot = (m->key_kind == PA_MKEY_STR)
            ? pa_map_find_slot_str(m, m->entries[ei].k.str.p, m->entries[ei].k.str.n, m->entries[ei].hash, NULL)
            : pa_map_find_slot_i64(m, m->entries[ei].k.i64, m->entries[ei].hash, NULL);
        if (moved_slot >= 0) m->table[moved_slot] = ei;
    }
    m->len--;
}

int32_t pa_map_del_str(void *mp, const char *kp, int64_t kn) {
    PaMap *m = (PaMap *)mp;
    if (!m || m->len == 0) return 0;
    int64_t slot = pa_map_find_slot_str(m, kp, kn, pa_map_hash_bytes(kp, kn, m->seed), NULL);
    if (slot < 0) return 0;
    pa_map_remove_entry(m, slot);
    return 1;
}

int32_t pa_map_del_i64(void *mp, int64_t k) {
    PaMap *m = (PaMap *)mp;
    if (!m || m->len == 0) return 0;
    int64_t slot = pa_map_find_slot_i64(m, k, pa_map_hash_i64(k, m->seed), NULL);
    if (slot < 0) return 0;
    pa_map_remove_entry(m, slot);
    return 1;
}

int64_t pa_map_get_str_i64_or(void *mp, const char *kp, int64_t kn, int64_t defv) {
    PaMap *m = (PaMap *)mp;
    int64_t slot = m ? pa_map_find_slot_str(m, kp, kn, pa_map_hash_bytes(kp, kn, m->seed), NULL) : -1;
    return slot >= 0 ? m->entries[m->table[slot]].v.i64 : defv;
}

double pa_map_get_str_f64_or(void *mp, const char *kp, int64_t kn, double defv) {
    PaMap *m = (PaMap *)mp;
    int64_t slot = m ? pa_map_find_slot_str(m, kp, kn, pa_map_hash_bytes(kp, kn, m->seed), NULL) : -1;
    return slot >= 0 ? m->entries[m->table[slot]].v.f64 : defv;
}

void pa_map_get_str_str_or(PaView *out, void *mp, const char *kp, int64_t kn, const char *dp, int64_t dn) {
    PaMap *m = (PaMap *)mp;
    int64_t slot = m ? pa_map_find_slot_str(m, kp, kn, pa_map_hash_bytes(kp, kn, m->seed), NULL) : -1;
    if (slot >= 0) {
        PaMapEntry *e = &m->entries[m->table[slot]];
        out->p = e->v.str.p;
        out->n = e->v.str.n;
    } else {
        out->p = dp;
        out->n = dn;
    }
}

int64_t pa_map_get_i64_i64_or(void *mp, int64_t k, int64_t defv) {
    PaMap *m = (PaMap *)mp;
    int64_t slot = m ? pa_map_find_slot_i64(m, k, pa_map_hash_i64(k, m->seed), NULL) : -1;
    return slot >= 0 ? m->entries[m->table[slot]].v.i64 : defv;
}

double pa_map_get_i64_f64_or(void *mp, int64_t k, double defv) {
    PaMap *m = (PaMap *)mp;
    int64_t slot = m ? pa_map_find_slot_i64(m, k, pa_map_hash_i64(k, m->seed), NULL) : -1;
    return slot >= 0 ? m->entries[m->table[slot]].v.f64 : defv;
}

int64_t pa_map_get_str_i64_checked(void *mp, const char *kp, int64_t kn, int64_t line, const char *fn) {
    PaMap *m = (PaMap *)mp;
    int64_t slot = m ? pa_map_find_slot_str(m, kp, kn, pa_map_hash_bytes(kp, kn, m->seed), NULL) : -1;
    if (slot < 0) pa_rt_fault("KeyError", "key not found in Map", line, fn);
    return m->entries[m->table[slot]].v.i64;
}

double pa_map_get_str_f64_checked(void *mp, const char *kp, int64_t kn, int64_t line, const char *fn) {
    PaMap *m = (PaMap *)mp;
    int64_t slot = m ? pa_map_find_slot_str(m, kp, kn, pa_map_hash_bytes(kp, kn, m->seed), NULL) : -1;
    if (slot < 0) pa_rt_fault("KeyError", "key not found in Map", line, fn);
    return m->entries[m->table[slot]].v.f64;
}

void pa_map_get_str_str_checked(PaView *out, void *mp, const char *kp, int64_t kn, int64_t line, const char *fn) {
    PaMap *m = (PaMap *)mp;
    int64_t slot = m ? pa_map_find_slot_str(m, kp, kn, pa_map_hash_bytes(kp, kn, m->seed), NULL) : -1;
    if (slot < 0) pa_rt_fault("KeyError", "key not found in Map", line, fn);
    PaMapEntry *e = &m->entries[m->table[slot]];
    out->p = e->v.str.p;
    out->n = e->v.str.n;
}

int64_t pa_map_get_i64_i64_checked(void *mp, int64_t k, int64_t line, const char *fn) {
    PaMap *m = (PaMap *)mp;
    int64_t slot = m ? pa_map_find_slot_i64(m, k, pa_map_hash_i64(k, m->seed), NULL) : -1;
    if (slot < 0) pa_rt_fault("KeyError", "key not found in Map", line, fn);
    return m->entries[m->table[slot]].v.i64;
}

double pa_map_get_i64_f64_checked(void *mp, int64_t k, int64_t line, const char *fn) {
    PaMap *m = (PaMap *)mp;
    int64_t slot = m ? pa_map_find_slot_i64(m, k, pa_map_hash_i64(k, m->seed), NULL) : -1;
    if (slot < 0) pa_rt_fault("KeyError", "key not found in Map", line, fn);
    return m->entries[m->table[slot]].v.f64;
}

void pa_map_key_at_str(PaView *out, void *mp, int64_t idx, int64_t line, const char *fn) {
    PaMap *m = (PaMap *)mp;
    if (!m || idx < 0 || idx >= m->len) pa_rt_index_fault(idx, m ? m->len : 0, line, fn);
    out->p = m->entries[idx].k.str.p;
    out->n = m->entries[idx].k.str.n;
}

int64_t pa_map_key_at_i64(void *mp, int64_t idx, int64_t line, const char *fn) {
    PaMap *m = (PaMap *)mp;
    if (!m || idx < 0 || idx >= m->len) pa_rt_index_fault(idx, m ? m->len : 0, line, fn);
    return m->entries[idx].k.i64;
}

void pa_map_val_at_str(PaView *out, void *mp, int64_t idx, int64_t line, const char *fn) {
    PaMap *m = (PaMap *)mp;
    if (!m || idx < 0 || idx >= m->len) pa_rt_index_fault(idx, m ? m->len : 0, line, fn);
    out->p = m->entries[idx].v.str.p;
    out->n = m->entries[idx].v.str.n;
}

int64_t pa_map_val_at_i64(void *mp, int64_t idx, int64_t line, const char *fn) {
    PaMap *m = (PaMap *)mp;
    if (!m || idx < 0 || idx >= m->len) pa_rt_index_fault(idx, m ? m->len : 0, line, fn);
    return m->entries[idx].v.i64;
}

double pa_map_val_at_f64(void *mp, int64_t idx, int64_t line, const char *fn) {
    PaMap *m = (PaMap *)mp;
    if (!m || idx < 0 || idx >= m->len) pa_rt_index_fault(idx, m ? m->len : 0, line, fn);
    return m->entries[idx].v.f64;
}

/* ============================================================================
 * Base64 / Base64URL (RFC 4648) & URL Percent-Encoding (RFC 3986)
 * ============================================================================ */

void pa_base64_encode(PaVec *out, const uint8_t *p, int64_t n, int32_t url_safe) {
    static const char std_tbl[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    static const char url_tbl[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    const char *tbl = url_safe ? url_tbl : std_tbl;
    if (n < 0) n = 0;
    if (n > (INT64_MAX >> 2)) pa_rt_fault("OverflowError", "base64 length overflow", 0, "base64_encode");
    int64_t full = (n / 3) * 4;
    int64_t rem = n % 3;
    int64_t tail = rem == 0 ? 0 : (url_safe ? (rem + 1) : 4);
    int64_t out_n = full + tail;
    char *buf = (char *)pa_alloc_checked(out_n + 1, 1, 0, "base64_encode");
    int64_t o = 0;
    int64_t i = 0;
    while (i + 3 <= n) {
        uint32_t v = ((uint32_t)p[i] << 16) | ((uint32_t)p[i + 1] << 8) | (uint32_t)p[i + 2];
        buf[o++] = tbl[(v >> 18) & 63];
        buf[o++] = tbl[(v >> 12) & 63];
        buf[o++] = tbl[(v >> 6) & 63];
        buf[o++] = tbl[v & 63];
        i += 3;
    }
    if (rem == 1) {
        uint32_t v = (uint32_t)p[i] << 16;
        buf[o++] = tbl[(v >> 18) & 63];
        buf[o++] = tbl[(v >> 12) & 63];
        if (!url_safe) { buf[o++] = '='; buf[o++] = '='; }
    } else if (rem == 2) {
        uint32_t v = ((uint32_t)p[i] << 16) | ((uint32_t)p[i + 1] << 8);
        buf[o++] = tbl[(v >> 18) & 63];
        buf[o++] = tbl[(v >> 12) & 63];
        buf[o++] = tbl[(v >> 6) & 63];
        if (!url_safe) { buf[o++] = '='; }
    }
    buf[o] = 0;
    out->p = buf;
    out->n = o;
    out->cap = o;
}

static int pa_b64_val(uint8_t c, int32_t url_safe) {
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= 'a' && c <= 'z') return c - 'a' + 26;
    if (c >= '0' && c <= '9') return c - '0' + 52;
    if (!url_safe) {
        if (c == '+') return 62;
        if (c == '/') return 63;
    } else {
        if (c == '-') return 62;
        if (c == '_') return 63;
    }
    return -1;
}

void pa_base64_decode(PaVec *out, const char *p, int64_t n, int32_t url_safe) {
    pa_io_clear_err();
    if (n <= 0) { pa_vec_init_copy(out, "", 0); return; }
    /* Strip trailing '=' padding (max 2) */
    int64_t pad = 0;
    while (n > 0 && p[n - 1] == '=' && pad < 2) { n--; pad++; }
    if (!url_safe && pad > 0 && ((n + pad) & 3) != 0) {
        pa_io_set_err(-EINVAL, "ValueError: invalid base64 padding length");
        pa_vec_init_copy(out, "", 0);
        return;
    }
    int64_t rem = n & 3;
    if (rem == 1) {
        pa_io_set_err(-EINVAL, "ValueError: invalid base64 length");
        pa_vec_init_copy(out, "", 0);
        return;
    }
    int64_t out_n = (n / 4) * 3 + (rem == 2 ? 1 : (rem == 3 ? 2 : 0));
    uint8_t *buf = (uint8_t *)pa_alloc_checked(out_n + 1, 1, 0, "base64_decode");
    int64_t o = 0;
    int64_t i = 0;
    while (i + 4 <= n) {
        int a = pa_b64_val((uint8_t)p[i], url_safe);
        int b = pa_b64_val((uint8_t)p[i + 1], url_safe);
        int c = pa_b64_val((uint8_t)p[i + 2], url_safe);
        int d = pa_b64_val((uint8_t)p[i + 3], url_safe);
        if ((a | b | c | d) < 0) {
            free(buf);
            pa_io_set_err(-EINVAL, "ValueError: invalid base64 character");
            pa_vec_init_copy(out, "", 0);
            return;
        }
        uint32_t v = ((uint32_t)a << 18) | ((uint32_t)b << 12) | ((uint32_t)c << 6) | (uint32_t)d;
        buf[o++] = (uint8_t)((v >> 16) & 0xFF);
        buf[o++] = (uint8_t)((v >> 8) & 0xFF);
        buf[o++] = (uint8_t)(v & 0xFF);
        i += 4;
    }
    if (rem == 2) {
        int a = pa_b64_val((uint8_t)p[i], url_safe);
        int b = pa_b64_val((uint8_t)p[i + 1], url_safe);
        if ((a | b) < 0) {
            free(buf);
            pa_io_set_err(-EINVAL, "ValueError: invalid base64 character");
            pa_vec_init_copy(out, "", 0);
            return;
        }
        buf[o++] = (uint8_t)(((uint32_t)a << 2) | ((uint32_t)b >> 4));
    } else if (rem == 3) {
        int a = pa_b64_val((uint8_t)p[i], url_safe);
        int b = pa_b64_val((uint8_t)p[i + 1], url_safe);
        int c = pa_b64_val((uint8_t)p[i + 2], url_safe);
        if ((a | b | c) < 0) {
            free(buf);
            pa_io_set_err(-EINVAL, "ValueError: invalid base64 character");
            pa_vec_init_copy(out, "", 0);
            return;
        }
        buf[o++] = (uint8_t)(((uint32_t)a << 2) | ((uint32_t)b >> 4));
        buf[o++] = (uint8_t)((((uint32_t)b & 0xF) << 4) | ((uint32_t)c >> 2));
    }
    buf[o] = 0;
    out->p = buf;
    out->n = o;
    out->cap = o;
}

static int pa_url_unreserved(uint8_t c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9')
        || c == '-' || c == '_' || c == '.' || c == '~';
}

void pa_url_encode(PaVec *out, const char *p, int64_t n) {
    static const char hex[] = "0123456789ABCDEF";
    if (n <= 0) { pa_vec_init_copy(out, "", 0); return; }
    pa_bytes_new(out, n + n / 4 + 8);
    for (int64_t i = 0; i < n; i++) {
        uint8_t c = (uint8_t)p[i];
        if (pa_url_unreserved(c)) {
            pa_bytes_append_view(out, &c, 1);
        } else {
            uint8_t esc[3];
            esc[0] = '%';
            esc[1] = (uint8_t)hex[(c >> 4) & 0xF];
            esc[2] = (uint8_t)hex[c & 0xF];
            pa_bytes_append_view(out, esc, 3);
        }
    }
}

void pa_url_decode(PaVec *out, const char *p, int64_t n) {
    pa_io_clear_err();
    if (n <= 0) { pa_vec_init_copy(out, "", 0); return; }
    pa_bytes_new(out, n);
    for (int64_t i = 0; i < n; i++) {
        uint8_t c = (uint8_t)p[i];
        if (c == '%') {
            if (i + 2 >= n) {
                free(out->p);
                pa_vec_init_copy(out, "", 0);
                pa_io_set_err(-EINVAL, "ValueError: truncated percent escape in URL");
                return;
            }
            int hi = pa_hex_nibble((uint8_t)p[i + 1]);
            int lo = pa_hex_nibble((uint8_t)p[i + 2]);
            if (hi < 0 || lo < 0) {
                free(out->p);
                pa_vec_init_copy(out, "", 0);
                pa_io_set_err(-EINVAL, "ValueError: invalid hex digit in URL percent escape");
                return;
            }
            uint8_t dec = (uint8_t)((hi << 4) | lo);
            pa_bytes_append_view(out, &dec, 1);
            i += 2;
        } else {
            pa_bytes_append_view(out, &c, 1);
        }
    }
    if (out->n > 0 && !pa_utf8_valid((const uint8_t *)out->p, out->n)) {
        free(out->p);
        pa_vec_init_copy(out, "", 0);
        pa_io_set_err(-EILSEQ, "ValueError: URL-decoded bytes are not valid UTF-8");
    }
}

/* ============================================================================
 * RAII Growable String Builder (StrBuf)
 * ============================================================================ */

typedef struct {
    char *p;
    int64_t n;
    int64_t cap;
} PaStrBuf;

static void pa_sb_reserve_raw(PaStrBuf *sb, int64_t extra) {
    if (extra <= 0) return;
    if (sb->n > (INT64_MAX >> 1) - extra) {
        pa_rt_fault("OverflowError", "StrBuf size overflow", 0, "StrBuf");
    }
    int64_t need = sb->n + extra;
    if (need > sb->cap) {
        int64_t nc = sb->cap < 64 ? 64 : sb->cap * 2;
        if (nc < need) nc = need;
        sb->p = (char *)pa_realloc_checked(sb->p, nc + 1, 1, 0, "StrBuf");
        sb->cap = nc;
    }
}

static void pa_sb_append_raw(PaStrBuf *sb, const char *s, int64_t n) {
    if (!sb || n <= 0) return;
    pa_sb_reserve_raw(sb, n);
    memcpy(sb->p + sb->n, s, (size_t)n);
    sb->n += n;
    sb->p[sb->n] = 0;
}

static void pa_sb_append_ch(PaStrBuf *sb, char c) {
    pa_sb_reserve_raw(sb, 1);
    sb->p[sb->n++] = c;
    sb->p[sb->n] = 0;
}

void *pa_sb_new(int64_t cap) {
    if (cap < 0) pa_rt_fault("ValueError", "sb_new capacity must be non-negative", 0, "sb_new");
    PaStrBuf *sb = (PaStrBuf *)pa_alloc_checked(1, (int64_t)sizeof(PaStrBuf), 0, "sb_new");
    sb->n = 0;
    sb->cap = cap > 0 ? cap : 64;
    sb->p = (char *)pa_alloc_checked(sb->cap + 1, 1, 0, "sb_new");
    sb->p[0] = 0;
    return sb;
}

void pa_sb_free(void *sbp) {
    if (!sbp) return;
    PaStrBuf *sb = (PaStrBuf *)sbp;
    free(sb->p);
    free(sb);
}

void pa_sb_push(void *sbp, const char *p, int64_t n) {
    if (!sbp) return;
    pa_sb_append_raw((PaStrBuf *)sbp, p, n);
}

void pa_sb_push_byte(void *sbp, uint8_t b) {
    if (!sbp) return;
    pa_sb_append_ch((PaStrBuf *)sbp, (char)b);
}

void pa_sb_push_i64(void *sbp, int64_t v) {
    if (!sbp) return;
    char tmp[32];
    int n = snprintf(tmp, sizeof(tmp), "%" PRId64, v);
    if (n > 0) pa_sb_append_raw((PaStrBuf *)sbp, tmp, (int64_t)n);
}

void pa_sb_push_f64(void *sbp, double v) {
    if (!sbp) return;
    char tmp[64];
    pa_format_f64(v, tmp, sizeof(tmp));
    pa_sb_append_raw((PaStrBuf *)sbp, tmp, (int64_t)strlen(tmp));
}

void pa_sb_push_bool(void *sbp, int32_t v) {
    if (!sbp) return;
    if (v) pa_sb_append_raw((PaStrBuf *)sbp, "true", 4);
    else pa_sb_append_raw((PaStrBuf *)sbp, "false", 5);
}

int64_t pa_sb_len(void *sbp) {
    return sbp ? ((PaStrBuf *)sbp)->n : 0;
}

void pa_sb_clear(void *sbp) {
    if (!sbp) return;
    PaStrBuf *sb = (PaStrBuf *)sbp;
    sb->n = 0;
    if (sb->p) sb->p[0] = 0;
}

void pa_sb_view(PaView *out, void *sbp) {
    PaStrBuf *sb = (PaStrBuf *)sbp;
    if (!sb || !sb->p) { out->p = ""; out->n = 0; return; }
    out->p = sb->p;
    out->n = sb->n;
}

void pa_sb_to_str(PaVec *out, void *sbp) {
    PaStrBuf *sb = (PaStrBuf *)sbp;
    if (!sb || !sb->p || sb->n <= 0) { pa_vec_init_copy(out, "", 0); return; }
    pa_vec_init_copy(out, sb->p, sb->n);
}
