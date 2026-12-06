/* Lightweight gzip / zlib compression & decompression via runtime dlopen(libz) — zero build-time -lz dependency. */
#include "std_common.h"

/* Standard zlib 1.x binary-stable z_stream layout (unchanged across zlib 1.0 - 1.3+). */
typedef struct pa_z_stream_s {
    const unsigned char *next_in;
    unsigned int avail_in;
    unsigned long total_in;
    unsigned char *next_out;
    unsigned int avail_out;
    unsigned long total_out;
    const char *msg;
    void *state;
    void *(*zalloc)(void *opaque, unsigned int items, unsigned int size);
    void (*zfree)(void *opaque, void *address);
    void *opaque;
    int data_type;
    unsigned long adler;
    unsigned long reserved;
} PaZStream;

typedef const char *(*pa_zlib_version_fn)(void);
typedef int (*pa_deflate_init2_fn)(PaZStream *, int, int, int, int, int, const char *, int);
typedef int (*pa_deflate_fn)(PaZStream *, int);
typedef int (*pa_deflate_end_fn)(PaZStream *);
typedef int (*pa_inflate_init2_fn)(PaZStream *, int, const char *, int);
typedef int (*pa_inflate_fn)(PaZStream *, int);
typedef int (*pa_inflate_end_fn)(PaZStream *);

typedef struct {
    int loaded;
    int ok;
    pa_zlib_version_fn zlibVersion;
    pa_deflate_init2_fn deflateInit2_;
    pa_deflate_fn deflate;
    pa_deflate_end_fn deflateEnd;
    pa_inflate_init2_fn inflateInit2_;
    pa_inflate_fn inflate;
    pa_inflate_end_fn inflateEnd;
} PaZlibApi;

static PaZlibApi g_zlib = {0};

static int pa_zlib_load(void) {
    if (g_zlib.loaded) return g_zlib.ok;
    g_zlib.loaded = 1;
#ifdef _WIN32
    static const char *const libs[] = {"zlib1.dll", "zlib.dll", NULL};
    HMODULE h = NULL;
    for (int i = 0; libs[i] && !h; i++) h = LoadLibraryA(libs[i]);
    if (!h) return 0;
#define PA_ZSYM(field, type, sym) \
    do { \
        FARPROC _p = GetProcAddress(h, sym); \
        if (!_p) return 0; \
        memcpy(&g_zlib.field, &_p, sizeof(_p)); \
    } while (0)
#else
#ifdef __APPLE__
    static const char *const libs[] = {"libz.1.dylib", "libz.dylib", "/usr/lib/libz.1.dylib", NULL};
#else
    static const char *const libs[] = {"libz.so.1", "libz.so", NULL};
#endif
    void *h = NULL;
    for (int i = 0; libs[i] && !h; i++) h = dlopen(libs[i], RTLD_LAZY);
    if (!h) return 0;
#define PA_ZSYM(field, type, sym) \
    do { \
        void *_p = dlsym(h, sym); \
        if (!_p) return 0; \
        memcpy(&g_zlib.field, &_p, sizeof(_p)); \
    } while (0)
#endif
    PA_ZSYM(zlibVersion, pa_zlib_version_fn, "zlibVersion");
    PA_ZSYM(deflateInit2_, pa_deflate_init2_fn, "deflateInit2_");
    PA_ZSYM(deflate, pa_deflate_fn, "deflate");
    PA_ZSYM(deflateEnd, pa_deflate_end_fn, "deflateEnd");
    PA_ZSYM(inflateInit2_, pa_inflate_init2_fn, "inflateInit2_");
    PA_ZSYM(inflate, pa_inflate_fn, "inflate");
    PA_ZSYM(inflateEnd, pa_inflate_end_fn, "inflateEnd");
#undef PA_ZSYM
    g_zlib.ok = 1;
    return 1;
}

/* fmt: 0 = zlib, 1 = gzip */
void pa_compress(PaVec *out, const uint8_t *p, int64_t n, int64_t fmt, int64_t level) {
    pa_io_clear_err();
    if (!pa_zlib_load()) {
        pa_io_set_err(-ENOSYS, "RuntimeError: system libz not found for libpa.compress");
        pa_vec_init_copy(out, "", 0);
        return;
    }
    if (n < 0) n = 0;
    int lv = (level < 0 || level > 9) ? 6 : (int)level;
    int wbits = (fmt == 1) ? (15 + 16) : 15;
    PaZStream strm;
    memset(&strm, 0, sizeof(strm));
    const char *ver = g_zlib.zlibVersion();
    if (g_zlib.deflateInit2_(&strm, lv, 8 /* Z_DEFLATED */, wbits, 8, 0, ver, (int)sizeof(PaZStream)) != 0) {
        pa_io_set_err(-EIO, "RuntimeError: zlib deflateInit2 failed");
        pa_vec_init_copy(out, "", 0);
        return;
    }
    pa_bytes_new(out, n > 64 ? n / 2 + 64 : 64);
    uint8_t chunk[16384];
    int64_t pos = 0;
    int status = 0;
    for (;;) {
        int64_t rem = n - pos;
        unsigned int take = rem > (int64_t)UINT_MAX ? UINT_MAX : (unsigned int)rem;
        strm.next_in = p + pos;
        strm.avail_in = take;
        int flush = (pos + (int64_t)take >= n) ? 4 /* Z_FINISH */ : 0 /* Z_NO_FLUSH */;
        do {
            strm.next_out = chunk;
            strm.avail_out = (unsigned int)sizeof(chunk);
            status = g_zlib.deflate(&strm, flush);
            if (status != 0 && status != 1 /* Z_STREAM_END */ && status != -5 /* Z_BUF_ERROR */) {
                g_zlib.deflateEnd(&strm);
                free(out->p);
                pa_vec_init_copy(out, "", 0);
                pa_io_set_err(-EIO, "RuntimeError: zlib deflate failed");
                return;
            }
            size_t have = sizeof(chunk) - (size_t)strm.avail_out;
            if (have > 0) pa_bytes_append_view(out, chunk, (int64_t)have);
        } while (strm.avail_out == 0);
        pos += (int64_t)take;
        if (status == 1 /* Z_STREAM_END */) break;
        if (pos >= n && flush == 4) break;
    }
    g_zlib.deflateEnd(&strm);
}

/* fmt: 0 = zlib, 1 = gzip; max_bytes enforces hard zip-bomb protection. */
void pa_decompress(PaVec *out, const uint8_t *p, int64_t n, int64_t fmt, int64_t max_bytes) {
    pa_io_clear_err();
    if (!pa_zlib_load()) {
        pa_io_set_err(-ENOSYS, "RuntimeError: system libz not found for libpa.compress");
        pa_vec_init_copy(out, "", 0);
        return;
    }
    if (n <= 0) {
        pa_io_set_err(-EINVAL, "ValueError: empty compressed stream");
        pa_vec_init_copy(out, "", 0);
        return;
    }
    if (max_bytes <= 0) max_bytes = 64LL * 1024LL * 1024LL;
    int wbits = (fmt == 1) ? (15 + 16) : 15;
    PaZStream strm;
    memset(&strm, 0, sizeof(strm));
    const char *ver = g_zlib.zlibVersion();
    if (g_zlib.inflateInit2_(&strm, wbits, ver, (int)sizeof(PaZStream)) != 0) {
        pa_io_set_err(-EIO, "RuntimeError: zlib inflateInit2 failed");
        pa_vec_init_copy(out, "", 0);
        return;
    }
    pa_bytes_new(out, n * 2 > 128 ? (n * 2 < max_bytes ? n * 2 : max_bytes) : 128);
    uint8_t chunk[16384];
    int64_t pos = 0;
    int status = 0;
    while (status != 1 /* Z_STREAM_END */) {
        int64_t rem = n - pos;
        if (rem <= 0 && strm.avail_in == 0) {
            g_zlib.inflateEnd(&strm);
            free(out->p);
            pa_vec_init_copy(out, "", 0);
            pa_io_set_err(-EINVAL, "ValueError: truncated compressed stream");
            return;
        }
        if (strm.avail_in == 0) {
            unsigned int take = rem > (int64_t)UINT_MAX ? UINT_MAX : (unsigned int)rem;
            strm.next_in = p + pos;
            strm.avail_in = take;
            pos += (int64_t)take;
        }
        do {
            strm.next_out = chunk;
            strm.avail_out = (unsigned int)sizeof(chunk);
            status = g_zlib.inflate(&strm, 0 /* Z_NO_FLUSH */);
            if (status != 0 && status != 1 /* Z_STREAM_END */) {
                g_zlib.inflateEnd(&strm);
                free(out->p);
                pa_vec_init_copy(out, "", 0);
                pa_io_set_err(-EINVAL, "ValueError: corrupt compressed data");
                return;
            }
            size_t have = sizeof(chunk) - (size_t)strm.avail_out;
            if (have > 0) {
                if (out->n + (int64_t)have > max_bytes) {
                    g_zlib.inflateEnd(&strm);
                    free(out->p);
                    pa_vec_init_copy(out, "", 0);
                    pa_io_set_err(-EFBIG, "ValueError: decompressed size exceeds max_bytes limit");
                    return;
                }
                pa_bytes_append_view(out, chunk, (int64_t)have);
            }
        } while (strm.avail_out == 0 && status != 1);
    }
    g_zlib.inflateEnd(&strm);
}
