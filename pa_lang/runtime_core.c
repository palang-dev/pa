/* Pa core runtime (no Python): fault raising, guarded entry points for shared libraries, print helpers.
 *
 * Executables : a fault writes a JSON report, prints a summary and exit(70).
 * Shared libs : exported functions are wrapped in a guard (setjmp); a fault records the error in
 *               thread-local storage and longjmps back, so the host process survives. The host
 *               reads pa_error_code() / pa_error_message() / pa_error_json() after each call.
 */
#define _CRT_SECURE_NO_WARNINGS
#include <limits.h>
#include <math.h>
#include <setjmp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#include <pthread.h>
#include <unistd.h>
#endif

#ifndef PA_MODE
#if defined(PA_MODE_PROD) && PA_MODE_PROD
#define PA_MODE "prod"
#else
#define PA_MODE "dev"
#endif
#endif

#ifdef _MSC_VER
#define PA_TLS __declspec(thread)
#define PA_STRDUP _strdup
#else
#define PA_TLS __thread
#define PA_STRDUP strdup
#endif

#ifdef _WIN32
#define PA_EXPORT __declspec(dllexport)
#else
#define PA_EXPORT __attribute__((visibility("default")))
#endif

typedef void (*pa_dtor_fn)(void *);

typedef struct PaRaiiNode {
    void **slot;
    struct PaRaiiNode *prev;
    pa_dtor_fn dtor;
} PaRaiiNode;

typedef struct PaGuard {
    jmp_buf jb;
    struct PaGuard *prev;
    void *raii_mark;
} PaGuard;

static int g_pa_argc = 0;
static char **g_pa_argv = NULL;

void pa_cli_init(int argc, char **argv) {
    g_pa_argc = argc > 0 ? argc : 0;
    g_pa_argv = argv;
}
int pa_cli_raw_argc(void) { return g_pa_argc; }
char **pa_cli_raw_argv(void) { return g_pa_argv; }

static PA_TLS PaGuard *g_guard = NULL;
static PA_TLS PaRaiiNode *g_raii_head = NULL;
static PA_TLS int g_err_code = 0;
static PA_TLS char g_err_msg[512];
static PA_TLS char *g_err_json = NULL;
static void (*g_fault_hook)(void) = NULL;   /* e.g. release the GIL before unwinding */

void pa_set_fault_hook(void (*hook)(void)) { g_fault_hook = hook; }

void *pa_raii_mark(void) { return (void *)g_raii_head; }
void pa_raii_push(void *node_mem, void **data_ptr_slot) {
    PaRaiiNode *n = (PaRaiiNode *)node_mem;
    n->slot = data_ptr_slot;
    n->prev = g_raii_head;
    n->dtor = free;
    g_raii_head = n;
}
void pa_raii_push_dtor(void *node_mem, void **data_ptr_slot, pa_dtor_fn dtor) {
    PaRaiiNode *n = (PaRaiiNode *)node_mem;
    n->slot = data_ptr_slot;
    n->prev = g_raii_head;
    n->dtor = dtor ? dtor : free;
    g_raii_head = n;
}
void pa_raii_restore(void *mark) { g_raii_head = (PaRaiiNode *)mark; }
static void pa_raii_unwind(PaRaiiNode *mark) {
    while (g_raii_head && g_raii_head != mark) {
        PaRaiiNode *n = g_raii_head;
        g_raii_head = n->prev;
        if (n->slot && *n->slot) {
            void *p = *n->slot;
            *n->slot = NULL;
            if (n->dtor) n->dtor(p);
            else free(p);
        }
    }
}

void pa_guard_enter(PaGuard *g) {
    g->prev = g_guard;
    g->raii_mark = (void *)g_raii_head;
    g_guard = g;
    g_err_code = 0;
}
void pa_guard_leave(PaGuard *g) { g_guard = g->prev; }

PA_EXPORT int pa_error_code(void) { return g_err_code; }
PA_EXPORT const char *pa_error_message(void) { return g_err_msg; }
PA_EXPORT const char *pa_error_json(void) { return g_err_json ? g_err_json : ""; }
PA_EXPORT void pa_error_clear(void) { g_err_code = 0; g_err_msg[0] = 0; free(g_err_json); g_err_json = NULL; }

void pa_fault_raise(const char *file_default, const char *summary, const char *json) {
    if (g_fault_hook) g_fault_hook();
    if (g_guard) {
        PaGuard *g = g_guard;
        g_guard = g->prev;
        pa_raii_unwind((PaRaiiNode *)g->raii_mark);
        g_err_code = 70;
        snprintf(g_err_msg, sizeof g_err_msg, "%s", summary);
        free(g_err_json);
        g_err_json = PA_STRDUP(json);
        longjmp(g->jb, 1);
    }
    const char *path = getenv("PA_FAULT_PATH");
    FILE *f = fopen(path ? path : file_default, "w");
    if (f) { fputs(json, f); fclose(f); }
    fprintf(stderr, "[pa fault] %s (see %s)\n", summary, path ? path : file_default);
    fflush(NULL);
    exit(70);
}

static void json_str(char *dst, size_t cap, const char *s) {
    size_t n = 0;
    for (; *s && n + 8 < cap; s++) {
        unsigned char c = (unsigned char)*s;
        if (c == '"' || c == '\\') { dst[n++] = '\\'; dst[n++] = c; }
        else if (c < 0x20) n += snprintf(dst + n, cap - n, "\\u%04x", c);
        else dst[n++] = c;
    }
    dst[n] = 0;
}

/* Runtime faults raised by generated code: ZeroDivisionError, IndexError, ValueError, OverflowError. */
void pa_rt_fault(const char *kind, const char *detail, int64_t line, const char *func) {
    char d[400], f[200], json[900], summary[600];
    json_str(d, sizeof d, detail);
    json_str(f, sizeof f, func);
    snprintf(json, sizeof json,
             "{\n  \"mode\": \"%s\",\n  \"kind\": \"%s\",\n  \"detail\": \"%s\",\n  \"function\": \"%s\",\n  \"line\": %lld\n}\n",
             PA_MODE, kind, d, f, (long long)line);
    snprintf(summary, sizeof summary, "%s: %s (in %s, line %lld)", kind, detail, func, (long long)line);
    pa_fault_raise("pa_runtime_fault.json", summary, json);
}

void pa_rt_index_fault(int64_t idx, int64_t len, int64_t line, const char *func) {
    char d[160];
    snprintf(d, sizeof d, "index %lld out of range for length %lld", (long long)idx, (long long)len);
    pa_rt_fault("IndexError", d, line, func);
}

/* Checked heap allocation: guards against negative counts, count*elem_size overflow, and OOM NULL. */
void *pa_alloc_checked(int64_t count, int64_t elem_size, int64_t line, const char *func) {
    if (count < 0 || elem_size <= 0) {
        pa_rt_fault("ValueError", "negative allocation count or invalid element size", line, func);
    }
    if ((uint64_t)count > (uint64_t)SIZE_MAX / (uint64_t)elem_size) {
        pa_rt_fault("OverflowError", "allocation size overflow", line, func);
    }
    size_t nbytes = (size_t)count * (size_t)elem_size;
    void *p = malloc(nbytes > 0 ? nbytes : 1);
    if (!p) {
        pa_rt_fault("MemoryError", "out of memory during allocation", line, func);
    }
    return p;
}

void *pa_realloc_checked(void *ptr, int64_t count, int64_t elem_size, int64_t line, const char *func) {
    if (count < 0 || elem_size <= 0) {
        pa_rt_fault("ValueError", "negative reallocation count or invalid element size", line, func);
    }
    if ((uint64_t)count > (uint64_t)SIZE_MAX / (uint64_t)elem_size) {
        pa_rt_fault("OverflowError", "reallocation size overflow", line, func);
    }
    size_t nbytes = (size_t)count * (size_t)elem_size;
    void *p = realloc(ptr, nbytes > 0 ? nbytes : 1);
    if (!p) {
        pa_rt_fault("MemoryError", "out of memory during reallocation", line, func);
    }
    return p;
}

/* Wipe sensitive memory so LLVM/C dead-store elimination cannot remove the clearing writes. */
void pa_zeroize(void *ptr, int64_t nbytes) {
    if (!ptr || nbytes <= 0) return;
    volatile unsigned char *vp = (volatile unsigned char *)ptr;
    for (int64_t i = 0; i < nbytes; i++) {
        vp[i] = 0;
    }
#if defined(__GNUC__) || defined(__clang__)
    __asm__ __volatile__("" : : "r"(ptr) : "memory");
#endif
}

/* Constant-time byte comparison to prevent timing side-channels on secrets/MACs/tokens. */
int32_t pa_ct_eq(const void *a, int64_t na, const void *b, int64_t nb) {
    if (na != nb) return 0;
    if (na <= 0) return 1;
    if (!a || !b) return 0;
    const volatile uint8_t *pa_ = (const volatile uint8_t *)a;
    const volatile uint8_t *pb_ = (const volatile uint8_t *)b;
    uint8_t diff = 0;
    for (int64_t i = 0; i < na; i++) {
        diff |= (uint8_t)(pa_[i] ^ pb_[i]);
    }
    return diff == 0 ? 1 : 0;
}

/* ---- lightweight thread pool for @parallel / parallel() data-parallel loops --------------- */
typedef void (*pa_par_fn)(int64_t start, int64_t end, void *ctx);

static int pa_detect_num_threads(void) {
    const char *env = getenv("PA_NUM_THREADS");
    if (env && *env) {
        int n = atoi(env);
        if (n < 1) n = 1;
        if (n > 256) n = 256;
        return n;
    }
#ifdef _WIN32
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    int n = (int)si.dwNumberOfProcessors;
#else
    long cpus = sysconf(_SC_NPROCESSORS_ONLN);
    int n = cpus > 0 ? (int)cpus : 1;
#endif
    if (n < 1) n = 1;
    if (n > 64) n = 64;
    return n;
}

static void pa_chunk_bounds(int64_t start, int64_t end, int chunks, int idx, int64_t *c0, int64_t *c1) {
    int64_t total = end - start;
    int64_t base = total / chunks;
    int64_t rem = total % chunks;
    int64_t off = (int64_t)idx * base + (idx < rem ? idx : rem);
    int64_t len = base + (idx < rem ? 1 : 0);
    *c0 = start + off;
    *c1 = *c0 + len;
}

typedef struct {
    pa_par_fn fn;
    void *ctx;
    int64_t start;
    int64_t end;
    int active_chunks;
    int remaining;
    uint64_t gen;
    int stop;
    int has_fault;
    char fault_msg[512];
    char *fault_json;
} PaParState;

static PaParState g_par = {0};
static int g_pool_threads = 0;

static void pa_exec_chunk_guarded(pa_par_fn fn, int64_t c0, int64_t c1, void *ctx,
                                  int *out_fault, char *msg_buf, size_t msg_cap, char **json_out) {
    PaGuard wg;
    pa_guard_enter(&wg);
    if (setjmp(wg.jb)) {
        pa_guard_leave(&wg);
        *out_fault = 1;
        snprintf(msg_buf, msg_cap, "%s", g_err_msg[0] ? g_err_msg : "Pa runtime fault in parallel worker");
        *json_out = g_err_json ? PA_STRDUP(g_err_json) : PA_STRDUP("{}");
        pa_error_clear();
        return;
    }
    fn(c0, c1, ctx);
    pa_guard_leave(&wg);
}

#ifndef _WIN32
static pthread_once_t g_pool_once = PTHREAD_ONCE_INIT;
static pthread_mutex_t g_submit_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t g_pool_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_work_cv = PTHREAD_COND_INITIALIZER;
static pthread_cond_t g_done_cv = PTHREAD_COND_INITIALIZER;
static pthread_t *g_workers = NULL;

static void *pa_worker_main(void *arg) {
    int wid = (int)(intptr_t)arg;
    uint64_t seen_gen = 0;
    for (;;) {
        pthread_mutex_lock(&g_pool_mu);
        while (!g_par.stop && g_par.gen == seen_gen) {
            pthread_cond_wait(&g_work_cv, &g_pool_mu);
        }
        if (g_par.stop) {
            pthread_mutex_unlock(&g_pool_mu);
            return NULL;
        }
        seen_gen = g_par.gen;
        int active = g_par.active_chunks;
        pa_par_fn fn = g_par.fn;
        void *ctx = g_par.ctx;
        int64_t start = g_par.start;
        int64_t end = g_par.end;
        pthread_mutex_unlock(&g_pool_mu);

        if (wid < active) {
            int64_t c0 = 0, c1 = 0;
            pa_chunk_bounds(start, end, active, wid, &c0, &c1);
            int had_f = 0;
            char fmsg[512] = {0};
            char *fjson = NULL;
            if (c0 < c1) {
                pa_exec_chunk_guarded(fn, c0, c1, ctx, &had_f, fmsg, sizeof fmsg, &fjson);
            }
            pthread_mutex_lock(&g_pool_mu);
            if (had_f && !g_par.has_fault) {
                g_par.has_fault = 1;
                snprintf(g_par.fault_msg, sizeof g_par.fault_msg, "%s", fmsg);
                free(g_par.fault_json);
                g_par.fault_json = fjson;
                fjson = NULL;
            }
            free(fjson);
            g_par.remaining--;
            if (g_par.remaining == 0) {
                pthread_cond_signal(&g_done_cv);
            }
            pthread_mutex_unlock(&g_pool_mu);
        }
    }
}

static void pa_pool_shutdown(void) {
    if (!g_workers || g_pool_threads <= 1) return;
    pthread_mutex_lock(&g_pool_mu);
    g_par.stop = 1;
    pthread_cond_broadcast(&g_work_cv);
    pthread_mutex_unlock(&g_pool_mu);
    for (int i = 0; i < g_pool_threads - 1; i++) {
        pthread_join(g_workers[i], NULL);
    }
    free(g_workers);
    g_workers = NULL;
}

static void pa_pool_init_once(void) {
    g_pool_threads = pa_detect_num_threads();
    if (g_pool_threads <= 1) return;
    g_workers = (pthread_t *)calloc((size_t)(g_pool_threads - 1), sizeof(pthread_t));
    if (!g_workers) { g_pool_threads = 1; return; }
    int spawned = 0;
    for (int i = 0; i < g_pool_threads - 1; i++) {
        if (pthread_create(&g_workers[i], NULL, pa_worker_main, (void *)(intptr_t)(i + 1)) != 0) break;
        spawned++;
    }
    g_pool_threads = spawned + 1;
    if (spawned > 0) atexit(pa_pool_shutdown);
}

PA_EXPORT int32_t pa_num_threads(void) {
    pthread_once(&g_pool_once, pa_pool_init_once);
    return (int32_t)g_pool_threads;
}

void pa_parallel_for(int64_t start, int64_t end, pa_par_fn fn, void *ctx) {
    if (end <= start) return;
    pthread_once(&g_pool_once, pa_pool_init_once);
    int64_t total = end - start;
    if (g_pool_threads <= 1 || total <= 1) {
        fn(start, end, ctx);
        return;
    }
    int active = total < (int64_t)g_pool_threads ? (int)total : g_pool_threads;

    pthread_mutex_lock(&g_submit_mu);
    pthread_mutex_lock(&g_pool_mu);
    g_par.fn = fn;
    g_par.ctx = ctx;
    g_par.start = start;
    g_par.end = end;
    g_par.active_chunks = active;
    g_par.remaining = active - 1;
    g_par.has_fault = 0;
    g_par.fault_msg[0] = 0;
    free(g_par.fault_json);
    g_par.fault_json = NULL;
    g_par.gen++;
    pthread_cond_broadcast(&g_work_cv);
    pthread_mutex_unlock(&g_pool_mu);

    int64_t c0 = 0, c1 = 0;
    pa_chunk_bounds(start, end, active, 0, &c0, &c1);
    int had_f = 0;
    char fmsg[512] = {0};
    char *fjson = NULL;
    if (c0 < c1) {
        pa_exec_chunk_guarded(fn, c0, c1, ctx, &had_f, fmsg, sizeof fmsg, &fjson);
    }

    pthread_mutex_lock(&g_pool_mu);
    while (g_par.remaining > 0) {
        pthread_cond_wait(&g_done_cv, &g_pool_mu);
    }
    if (had_f && !g_par.has_fault) {
        g_par.has_fault = 1;
        snprintf(g_par.fault_msg, sizeof g_par.fault_msg, "%s", fmsg);
        free(g_par.fault_json);
        g_par.fault_json = fjson;
        fjson = NULL;
    }
    free(fjson);
    int raise_f = g_par.has_fault;
    char raise_msg[512] = {0};
    char *raise_json = NULL;
    if (raise_f) {
        snprintf(raise_msg, sizeof raise_msg, "%s", g_par.fault_msg);
        raise_json = g_par.fault_json;
        g_par.fault_json = NULL;
    }
    pthread_mutex_unlock(&g_pool_mu);
    pthread_mutex_unlock(&g_submit_mu);

    if (raise_f) {
        char jbuf[1024];
        snprintf(jbuf, sizeof jbuf, "%s", raise_json ? raise_json : "{}");
        free(raise_json);
        pa_fault_raise("pa_runtime_fault.json", raise_msg, jbuf);
    }
}
#else
static INIT_ONCE g_pool_once = INIT_ONCE_STATIC_INIT;
static SRWLOCK g_submit_mu = SRWLOCK_INIT;
static SRWLOCK g_pool_mu = SRWLOCK_INIT;
static CONDITION_VARIABLE g_work_cv = CONDITION_VARIABLE_INIT;
static CONDITION_VARIABLE g_done_cv = CONDITION_VARIABLE_INIT;
static HANDLE *g_workers = NULL;

static DWORD WINAPI pa_worker_main(LPVOID arg) {
    int wid = (int)(intptr_t)arg;
    uint64_t seen_gen = 0;
    for (;;) {
        AcquireSRWLockExclusive(&g_pool_mu);
        while (!g_par.stop && g_par.gen == seen_gen) {
            SleepConditionVariableSRW(&g_work_cv, &g_pool_mu, INFINITE, 0);
        }
        if (g_par.stop) {
            ReleaseSRWLockExclusive(&g_pool_mu);
            return 0;
        }
        seen_gen = g_par.gen;
        int active = g_par.active_chunks;
        pa_par_fn fn = g_par.fn;
        void *ctx = g_par.ctx;
        int64_t start = g_par.start;
        int64_t end = g_par.end;
        ReleaseSRWLockExclusive(&g_pool_mu);

        if (wid < active) {
            int64_t c0 = 0, c1 = 0;
            pa_chunk_bounds(start, end, active, wid, &c0, &c1);
            int had_f = 0;
            char fmsg[512] = {0};
            char *fjson = NULL;
            if (c0 < c1) {
                pa_exec_chunk_guarded(fn, c0, c1, ctx, &had_f, fmsg, sizeof fmsg, &fjson);
            }
            AcquireSRWLockExclusive(&g_pool_mu);
            if (had_f && !g_par.has_fault) {
                g_par.has_fault = 1;
                snprintf(g_par.fault_msg, sizeof g_par.fault_msg, "%s", fmsg);
                free(g_par.fault_json);
                g_par.fault_json = fjson;
                fjson = NULL;
            }
            free(fjson);
            g_par.remaining--;
            if (g_par.remaining == 0) {
                WakeConditionVariable(&g_done_cv);
            }
            ReleaseSRWLockExclusive(&g_pool_mu);
        }
    }
}

static BOOL CALLBACK pa_pool_init_once(PINIT_ONCE once, PVOID param, PVOID *ctx) {
    (void)once; (void)param; (void)ctx;
    g_pool_threads = pa_detect_num_threads();
    if (g_pool_threads <= 1) return TRUE;
    g_workers = (HANDLE *)calloc((size_t)(g_pool_threads - 1), sizeof(HANDLE));
    if (!g_workers) { g_pool_threads = 1; return TRUE; }
    int spawned = 0;
    for (int i = 0; i < g_pool_threads - 1; i++) {
        HANDLE h = CreateThread(NULL, 0, pa_worker_main, (LPVOID)(intptr_t)(i + 1), 0, NULL);
        if (!h) break;
        g_workers[i] = h;
        spawned++;
    }
    g_pool_threads = spawned + 1;
    return TRUE;
}

PA_EXPORT int32_t pa_num_threads(void) {
    InitOnceExecuteOnce(&g_pool_once, pa_pool_init_once, NULL, NULL);
    return (int32_t)g_pool_threads;
}

void pa_parallel_for(int64_t start, int64_t end, pa_par_fn fn, void *ctx) {
    if (end <= start) return;
    InitOnceExecuteOnce(&g_pool_once, pa_pool_init_once, NULL, NULL);
    int64_t total = end - start;
    if (g_pool_threads <= 1 || total <= 1) {
        fn(start, end, ctx);
        return;
    }
    int active = total < (int64_t)g_pool_threads ? (int)total : g_pool_threads;

    AcquireSRWLockExclusive(&g_submit_mu);
    AcquireSRWLockExclusive(&g_pool_mu);
    g_par.fn = fn;
    g_par.ctx = ctx;
    g_par.start = start;
    g_par.end = end;
    g_par.active_chunks = active;
    g_par.remaining = active - 1;
    g_par.has_fault = 0;
    g_par.fault_msg[0] = 0;
    free(g_par.fault_json);
    g_par.fault_json = NULL;
    g_par.gen++;
    WakeAllConditionVariable(&g_work_cv);
    ReleaseSRWLockExclusive(&g_pool_mu);

    int64_t c0 = 0, c1 = 0;
    pa_chunk_bounds(start, end, active, 0, &c0, &c1);
    int had_f = 0;
    char fmsg[512] = {0};
    char *fjson = NULL;
    if (c0 < c1) {
        pa_exec_chunk_guarded(fn, c0, c1, ctx, &had_f, fmsg, sizeof fmsg, &fjson);
    }

    AcquireSRWLockExclusive(&g_pool_mu);
    while (g_par.remaining > 0) {
        SleepConditionVariableSRW(&g_done_cv, &g_pool_mu, INFINITE, 0);
    }
    if (had_f && !g_par.has_fault) {
        g_par.has_fault = 1;
        snprintf(g_par.fault_msg, sizeof g_par.fault_msg, "%s", fmsg);
        free(g_par.fault_json);
        g_par.fault_json = fjson;
        fjson = NULL;
    }
    free(fjson);
    int raise_f = g_par.has_fault;
    char raise_msg[512] = {0};
    char *raise_json = NULL;
    if (raise_f) {
        snprintf(raise_msg, sizeof raise_msg, "%s", g_par.fault_msg);
        raise_json = g_par.fault_json;
        g_par.fault_json = NULL;
    }
    ReleaseSRWLockExclusive(&g_pool_mu);
    ReleaseSRWLockExclusive(&g_submit_mu);

    if (raise_f) {
        char jbuf[1024];
        snprintf(jbuf, sizeof jbuf, "%s", raise_json ? raise_json : "{}");
        free(raise_json);
        pa_fault_raise("pa_runtime_fault.json", raise_msg, jbuf);
    }
}
#endif

/* ---- print helpers: Python-compatible formatting ------------------------------------------ */
void pa_print_i64(int64_t v) { printf("%lld", (long long)v); }
void pa_print_u64(uint64_t v) { printf("%llu", (unsigned long long)v); }
void pa_print_bool(int v) { fputs(v ? "True" : "False", stdout); }
void pa_print_str(const char *p, int64_t n) { if (n > 0) fwrite(p, 1, (size_t)n, stdout); }
void pa_print_sep(void) { putchar(' '); }
void pa_print_nl(void) { putchar('\n'); }

/* repr(float): shortest round-trip digits, Python's fixed/exponent switch, always a '.0' or exponent. */
void pa_format_f64(double v, char *out, size_t cap) {
    if (isnan(v)) { snprintf(out, cap, "nan"); return; }
    if (isinf(v)) { snprintf(out, cap, v > 0 ? "inf" : "-inf"); return; }
    char buf[48];
    int prec;
    for (prec = 1; prec <= 17; prec++) {
        snprintf(buf, sizeof buf, "%.*e", prec - 1, v);
        if (strtod(buf, NULL) == v) break;
    }
    const char *p = buf;
    int neg = 0;
    if (*p == '-') { neg = 1; p++; }
    char digits[24];
    int nd = 0;
    for (; *p && *p != 'e'; p++) if (*p != '.') digits[nd++] = *p;
    digits[nd] = 0;
    int exp10 = atoi(p + 1);
    while (nd > 1 && digits[nd - 1] == '0') digits[--nd] = 0;
    int decpt = exp10 + 1;
    char tmp[64];
    int n = 0;
    if (neg) tmp[n++] = '-';
    if (decpt <= -4 || decpt > 16) {
        tmp[n++] = digits[0];
        if (nd > 1) { tmp[n++] = '.'; memcpy(tmp + n, digits + 1, nd - 1); n += nd - 1; }
        n += snprintf(tmp + n, sizeof tmp - n, "e%c%02d", exp10 < 0 ? '-' : '+', abs(exp10));
    } else if (decpt <= 0) {
        n += snprintf(tmp + n, sizeof tmp - n, "0.");
        for (int i = 0; i < -decpt; i++) tmp[n++] = '0';
        memcpy(tmp + n, digits, nd); n += nd;
    } else if (decpt >= nd) {
        memcpy(tmp + n, digits, nd); n += nd;
        for (int i = 0; i < decpt - nd; i++) tmp[n++] = '0';
        tmp[n++] = '.'; tmp[n++] = '0';
    } else {
        memcpy(tmp + n, digits, decpt); n += decpt;
        tmp[n++] = '.';
        memcpy(tmp + n, digits + decpt, nd - decpt); n += nd - decpt;
    }
    tmp[n] = 0;
    snprintf(out, cap, "%s", tmp);
}
void pa_print_f64(double v) { char b[64]; pa_format_f64(v, b, sizeof b); fputs(b, stdout); }
