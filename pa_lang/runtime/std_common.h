/* Shared types, helpers, and cross-platform definitions for libpa native standard library runtime. */
#ifndef PA_STD_COMMON_H
#define PA_STD_COMMON_H

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#define _CRT_SECURE_NO_WARNINGS

#include <ctype.h>
#include <errno.h>
#include <inttypes.h>
#include <limits.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <bcrypt.h>
#include <direct.h>
#include <io.h>
#include <sys/stat.h>
#if !defined(S_ISDIR) && defined(_S_IFDIR)
#define S_ISDIR(m) (((m) & _S_IFMT) == _S_IFDIR)
#endif
#if !defined(S_ISREG) && defined(_S_IFREG)
#define S_ISREG(m) (((m) & _S_IFMT) == _S_IFREG)
#endif
#define PA_TLS __declspec(thread)
#else
#include <dirent.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <netdb.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>
#define PA_TLS __thread
#endif

typedef struct {
    const void *p;
    int64_t n;
} PaView;

typedef struct {
    void *p;
    int64_t n;
    int64_t cap;
} PaVec;

/* Core runtime hooks from runtime_core.c */
extern void pa_rt_fault(const char *kind, const char *detail, int64_t line, const char *func);
extern void pa_rt_index_fault(int64_t idx, int64_t len, int64_t line, const char *func);
extern void *pa_alloc_checked(int64_t count, int64_t elem_size, int64_t line, const char *func);
extern void *pa_realloc_checked(void *ptr, int64_t count, int64_t elem_size, int64_t line, const char *func);
extern void pa_format_f64(double v, char *out, size_t cap);
extern int pa_cli_raw_argc(void);
extern char **pa_cli_raw_argv(void);

/* Shared error reporting for non-fatal I/O and policy checks */
static PA_TLS int64_t g_pa_io_errno = 0;
static PA_TLS char g_pa_io_errmsg[512];

static inline void pa_io_clear_err(void) {
    g_pa_io_errno = 0;
    g_pa_io_errmsg[0] = 0;
}

static inline void pa_io_set_err(int64_t code, const char *msg) {
    g_pa_io_errno = code;
    if (msg) {
        snprintf(g_pa_io_errmsg, sizeof(g_pa_io_errmsg), "%s", msg);
    } else {
        g_pa_io_errmsg[0] = 0;
    }
}

/* Helper to populate a PaVec with a heap copy of `n` bytes (+ trailing NUL). */
static inline void pa_vec_init_copy(PaVec *out, const void *src, int64_t n) {
    if (n < 0) n = 0;
    char *buf = (char *)pa_alloc_checked(n + 1, 1, 0, "libpa");
    if (n > 0 && src) memcpy(buf, src, (size_t)n);
    buf[n] = 0;
    out->p = buf;
    out->n = n;
    out->cap = n;
}

static inline void pa_vec_init_empty(PaVec *out) {
    out->p = NULL;
    out->n = 0;
    out->cap = 0;
}

/* Portable CSPRNG seed helper (used by Map HashDoS defense and CSPRNG API). */
static int pa_os_random_bytes(uint8_t *dst, size_t len) {
    if (len == 0) return 0;
#ifdef _WIN32
    if (BCryptGenRandom(NULL, dst, (ULONG)len, BCRYPT_USE_SYSTEM_PREFERRED_RNG) == 0) {
        return 0;
    }
    return -1;
#elif defined(__APPLE__)
    arc4random_buf(dst, len);
    return 0;
#else
    int fd = open("/dev/urandom", O_RDONLY);
    if (fd < 0) return -1;
    size_t got = 0;
    while (got < len) {
        ssize_t r = read(fd, dst + got, len - got);
        if (r <= 0) {
            if (r < 0 && errno == EINTR) continue;
            close(fd);
            return -1;
        }
        got += (size_t)r;
    }
    close(fd);
    return 0;
#endif
}

/* Forward declarations for sandbox policy checks (implemented in std_io.c). */
static int pa_policy_check_net(const char *host, int port);
static int pa_policy_check_exec(const char *program);

#endif /* PA_STD_COMMON_H */
