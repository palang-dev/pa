/* Priority 2 runtime: Permission-controlled I/O, canonical path sandbox, FsDir, Env, CLI args. */
#include "std_common.h"
#ifndef _WIN32
#include <fcntl.h>
#include <sys/mman.h>
#endif

#define PA_MAX_RULES 64

typedef struct {
    int inited;
    int sandbox;
    int strict_fault;
    int locked;
    int allow_read_all;
    int allow_write_all;
    int allow_env_all;
    int allow_net_all;
    int allow_exec_all;
    char *read_roots[PA_MAX_RULES];
    int n_read;
    char *write_roots[PA_MAX_RULES];
    int n_write;
    char *env_keys[PA_MAX_RULES];
    int n_env;
    char *net_hosts[PA_MAX_RULES];
    int n_net;
    char *exec_progs[PA_MAX_RULES];
    int n_exec;
} PaIoPolicy;

static PaIoPolicy g_pol = {0};

static int pa_has_nul(const char *p, int64_t n) {
    return n > 0 && memchr(p, '\0', (size_t)n) != NULL;
}

static char *pa_cstr_dup(const char *p, int64_t n) {
    if (n < 0) n = 0;
    char *s = (char *)pa_alloc_checked(n + 1, 1, 0, "io");
    if (n > 0 && p) memcpy(s, p, (size_t)n);
    s[n] = 0;
    return s;
}

/* Resolve path canonically. For non-existent write targets, resolves parent directory + checks leaf name. */
static int pa_canonicalize_path(const char *path, char *out, size_t cap, int allow_missing_leaf) {
    if (!path || !*path) return -1;
#ifdef _WIN32
    if (!_fullpath(out, path, cap)) return -1;
    for (char *q = out; *q; q++) if (*q == '\\') *q = '/';
    return 0;
#else
    char resolved[PATH_MAX];
    if (realpath(path, resolved) != NULL) {
        if (strlen(resolved) >= cap) return -1;
        strcpy(out, resolved);
        return 0;
    }
    if (!allow_missing_leaf) return -1;
    /* Split into parent dir + leaf */
    const char *slash = strrchr(path, '/');
    char parent_in[PATH_MAX];
    const char *leaf = path;
    if (slash) {
        size_t plen = (size_t)(slash - path);
        if (plen == 0) {
            strcpy(parent_in, "/");
        } else {
            if (plen >= sizeof(parent_in)) return -1;
            memcpy(parent_in, path, plen);
            parent_in[plen] = 0;
        }
        leaf = slash + 1;
    } else {
        strcpy(parent_in, ".");
    }
    if (!*leaf || strcmp(leaf, ".") == 0 || strcmp(leaf, "..") == 0 || strchr(leaf, '/') != NULL) {
        return -1;
    }
    char parent_real[PATH_MAX];
    if (realpath(parent_in, parent_real) == NULL) return -1;
    size_t prlen = strlen(parent_real);
    int need_sep = (prlen > 0 && parent_real[prlen - 1] != '/');
    int wn = snprintf(out, cap, "%s%s%s", parent_real, need_sep ? "/" : "", leaf);
    return (wn > 0 && (size_t)wn < cap) ? 0 : -1;
#endif
}

static int pa_path_within(const char *canon_path, const char *canon_root) {
    size_t rlen = strlen(canon_root);
    if (rlen == 0) return 0;
    if (rlen == 1 && canon_root[0] == '/') return canon_path[0] == '/';
    if (strncmp(canon_path, canon_root, rlen) != 0) return 0;
    return canon_path[rlen] == '\0' || canon_path[rlen] == '/';
}

static void pa_policy_add_list(const char *env_val, char **dst, int *count, int *allow_all, int is_path) {
    if (!env_val || !*env_val) return;
    const char *p = env_val;
    while (*p) {
        const char *sep = p;
        while (*sep && *sep != ',' && *sep != ';' && (*sep != ':' || (!is_path && 0))) {
            /* For PATH lists use ':' on POSIX and ';' on Windows; for host:port lists use ',' or ';' */
#ifdef _WIN32
            if (is_path && *sep == ';') break;
#else
            if (is_path && *sep == ':') break;
#endif
            sep++;
        }
        size_t len = (size_t)(sep - p);
        if (len == 1 && p[0] == '*') {
            *allow_all = 1;
        } else if (len > 0 && *count < PA_MAX_RULES) {
            char *item = pa_cstr_dup(p, (int64_t)len);
            if (is_path) {
                char canon[4096];
                if (pa_canonicalize_path(item, canon, sizeof(canon), 1) == 0) {
                    free(item);
                    item = pa_cstr_dup(canon, (int64_t)strlen(canon));
                }
            }
            dst[(*count)++] = item;
        }
        p = *sep ? sep + 1 : sep;
    }
}

static void pa_policy_init(void) {
    if (g_pol.inited) return;
    g_pol.inited = 1;
    const char *sb = getenv("PA_SANDBOX");
    if (sb && *sb && strcmp(sb, "0") != 0) {
        g_pol.sandbox = 1;
        if (strcmp(sb, "strict") == 0) g_pol.strict_fault = 1;
    }
    const char *ar = getenv("PA_ALLOW_READ");
    const char *aw = getenv("PA_ALLOW_WRITE");
    const char *ae = getenv("PA_ALLOW_ENV");
    const char *an = getenv("PA_ALLOW_NET");
    const char *ax = getenv("PA_ALLOW_EXEC");
    if (ar || aw || ae || an || ax) g_pol.sandbox = 1;
    pa_policy_add_list(ar, g_pol.read_roots, &g_pol.n_read, &g_pol.allow_read_all, 1);
    pa_policy_add_list(aw, g_pol.write_roots, &g_pol.n_write, &g_pol.allow_write_all, 1);
    pa_policy_add_list(ae, g_pol.env_keys, &g_pol.n_env, &g_pol.allow_env_all, 0);
    pa_policy_add_list(an, g_pol.net_hosts, &g_pol.n_net, &g_pol.allow_net_all, 0);
    pa_policy_add_list(ax, g_pol.exec_progs, &g_pol.n_exec, &g_pol.allow_exec_all, 0);
}

static int pa_policy_deny(const char *kind, const char *target) {
    char msg[400];
    snprintf(msg, sizeof(msg), "PermissionError: %s denied for '%s'", kind, target ? target : "");
    pa_io_set_err(-EACCES, msg);
    if (g_pol.strict_fault) {
        pa_rt_fault("PermissionError", msg, 0, "io_policy");
    }
    return -EACCES;
}

static int pa_policy_check_fs(const char *path, int writable) {
    pa_policy_init();
    if (!g_pol.sandbox) return 0;
    if (writable ? g_pol.allow_write_all : g_pol.allow_read_all) return 0;
    char canon[4096];
    if (pa_canonicalize_path(path, canon, sizeof(canon), writable ? 1 : 0) != 0) {
        /* If read target doesn't exist, still check its parent so error isn't leaked across sandbox boundary */
        if (pa_canonicalize_path(path, canon, sizeof(canon), 1) != 0) {
            return pa_policy_deny(writable ? "write" : "read", path);
        }
    }
    char **roots = writable ? g_pol.write_roots : g_pol.read_roots;
    int n = writable ? g_pol.n_write : g_pol.n_read;
    for (int i = 0; i < n; i++) {
        if (pa_path_within(canon, roots[i])) return 0;
    }
    return pa_policy_deny(writable ? "write" : "read", path);
}

static int pa_policy_check_env(const char *name) {
    pa_policy_init();
    if (!g_pol.sandbox || g_pol.allow_env_all) return 0;
    for (int i = 0; i < g_pol.n_env; i++) {
        if (strcmp(g_pol.env_keys[i], name) == 0) return 0;
    }
    return pa_policy_deny("env", name);
}

static int pa_policy_check_net(const char *host, int port) {
    pa_policy_init();
    if (!g_pol.sandbox || g_pol.allow_net_all) return 0;
    char hostport[300];
    snprintf(hostport, sizeof(hostport), "%s:%d", host ? host : "", port);
    for (int i = 0; i < g_pol.n_net; i++) {
        if (strcmp(g_pol.net_hosts[i], host) == 0 || strcmp(g_pol.net_hosts[i], hostport) == 0) {
            return 0;
        }
    }
    return pa_policy_deny("net", hostport);
}

static int pa_policy_check_exec(const char *program) {
    pa_policy_init();
    if (!g_pol.sandbox || g_pol.allow_exec_all) return 0;
    if (!program || !*program) return pa_policy_deny("exec", "");
    const char *base = program;
    for (const char *q = program; *q; q++) {
        if (*q == '/' || *q == '\\') base = q + 1;
    }
    for (int i = 0; i < g_pol.n_exec; i++) {
        if (strcmp(g_pol.exec_progs[i], program) == 0 || strcmp(g_pol.exec_progs[i], base) == 0) {
            return 0;
        }
    }
    return pa_policy_deny("exec", program);
}

int64_t pa_io_allow_exec(const char *p, int64_t n) {
    pa_policy_init();
    if (g_pol.locked) { pa_io_set_err(-EPERM, "PermissionError: I/O policy is locked"); return -EPERM; }
    if (pa_has_nul(p, n)) return -EINVAL;
    char *s = pa_cstr_dup(p, n);
    if (strcmp(s, "*") == 0) { g_pol.allow_exec_all = 1; free(s); return 0; }
    if (g_pol.n_exec >= PA_MAX_RULES) { free(s); return -ENOSPC; }
    g_pol.exec_progs[g_pol.n_exec++] = s;
    return 0;
}

void pa_io_enable_sandbox(void) {
    pa_policy_init();
    g_pol.sandbox = 1;
}

void pa_io_lock_policy(void) {
    pa_policy_init();
    g_pol.locked = 1;
}

int64_t pa_io_allow_read(const char *p, int64_t n) {
    pa_policy_init();
    if (g_pol.locked) { pa_io_set_err(-EPERM, "PermissionError: I/O policy is locked"); return -EPERM; }
    if (pa_has_nul(p, n)) return -EINVAL;
    char *s = pa_cstr_dup(p, n);
    if (strcmp(s, "*") == 0) { g_pol.allow_read_all = 1; free(s); return 0; }
    if (g_pol.n_read >= PA_MAX_RULES) { free(s); return -ENOSPC; }
    char canon[4096];
    if (pa_canonicalize_path(s, canon, sizeof(canon), 1) == 0) {
        free(s);
        s = pa_cstr_dup(canon, (int64_t)strlen(canon));
    }
    g_pol.read_roots[g_pol.n_read++] = s;
    g_pol.sandbox = 1;
    return 0;
}

int64_t pa_io_allow_write(const char *p, int64_t n) {
    pa_policy_init();
    if (g_pol.locked) { pa_io_set_err(-EPERM, "PermissionError: I/O policy is locked"); return -EPERM; }
    if (pa_has_nul(p, n)) return -EINVAL;
    char *s = pa_cstr_dup(p, n);
    if (strcmp(s, "*") == 0) { g_pol.allow_write_all = 1; free(s); return 0; }
    if (g_pol.n_write >= PA_MAX_RULES) { free(s); return -ENOSPC; }
    char canon[4096];
    if (pa_canonicalize_path(s, canon, sizeof(canon), 1) == 0) {
        free(s);
        s = pa_cstr_dup(canon, (int64_t)strlen(canon));
    }
    g_pol.write_roots[g_pol.n_write++] = s;
    g_pol.sandbox = 1;
    return 0;
}

int64_t pa_io_allow_env(const char *p, int64_t n) {
    pa_policy_init();
    if (g_pol.locked) { pa_io_set_err(-EPERM, "PermissionError: I/O policy is locked"); return -EPERM; }
    if (pa_has_nul(p, n)) return -EINVAL;
    char *s = pa_cstr_dup(p, n);
    if (strcmp(s, "*") == 0) { g_pol.allow_env_all = 1; free(s); return 0; }
    if (g_pol.n_env >= PA_MAX_RULES) { free(s); return -ENOSPC; }
    g_pol.env_keys[g_pol.n_env++] = s;
    g_pol.sandbox = 1;
    return 0;
}

int64_t pa_io_allow_net(const char *p, int64_t n) {
    pa_policy_init();
    if (g_pol.locked) { pa_io_set_err(-EPERM, "PermissionError: I/O policy is locked"); return -EPERM; }
    if (pa_has_nul(p, n)) return -EINVAL;
    char *s = pa_cstr_dup(p, n);
    if (strcmp(s, "*") == 0) { g_pol.allow_net_all = 1; free(s); return 0; }
    if (g_pol.n_net >= PA_MAX_RULES) { free(s); return -ENOSPC; }
    g_pol.net_hosts[g_pol.n_net++] = s;
    g_pol.sandbox = 1;
    return 0;
}

int64_t pa_io_last_error(void) { return g_pa_io_errno; }

void pa_io_last_error_msg(PaView *out) {
    out->p = g_pa_io_errmsg;
    out->n = (int64_t)strlen(g_pa_io_errmsg);
}

/* ============================================================================
 * File I/O
 * ============================================================================ */

static void pa_read_file_impl(PaVec *out, const char *path) {
    pa_io_clear_err();
    FILE *f = fopen(path, "rb");
    if (!f) {
        int e = errno ? errno : EIO;
        pa_io_set_err(-e, strerror(e));
        pa_vec_init_copy(out, "", 0);
        return;
    }
    if (fseek(f, 0, SEEK_END) == 0) {
        long sz = ftell(f);
        if (sz >= 0 && fseek(f, 0, SEEK_SET) == 0) {
            char *buf = (char *)pa_alloc_checked((int64_t)sz + 1, 1, 0, "fs_read");
            size_t got = sz > 0 ? fread(buf, 1, (size_t)sz, f) : 0;
            fclose(f);
            buf[got] = 0;
            out->p = buf;
            out->n = (int64_t)got;
            out->cap = (int64_t)sz;
            return;
        }
        rewind(f);
    }
    pa_bytes_new(out, 4096);
    uint8_t chunk[4096];
    for (;;) {
        size_t r = fread(chunk, 1, sizeof(chunk), f);
        if (r > 0) pa_bytes_append_view(out, chunk, (int64_t)r);
        if (r < sizeof(chunk)) break;
    }
    fclose(f);
}

static int64_t pa_write_file_impl(const char *path, const uint8_t *dp, int64_t dn, const char *mode) {
    pa_io_clear_err();
    FILE *f = fopen(path, mode);
    if (!f) {
        int e = errno ? errno : EIO;
        pa_io_set_err(-e, strerror(e));
        return -e;
    }
    if (dn > 0) {
        size_t w = fwrite(dp, 1, (size_t)dn, f);
        if ((int64_t)w != dn) {
            int e = errno ? errno : EIO;
            fclose(f);
            pa_io_set_err(-e, strerror(e));
            return -e;
        }
    }
    if (fclose(f) != 0) {
        int e = errno ? errno : EIO;
        pa_io_set_err(-e, strerror(e));
        return -e;
    }
    return 0;
}

void pa_fs_read_bytes(PaVec *out, const char *p, int64_t n) {
    if (pa_has_nul(p, n)) { pa_io_set_err(-EINVAL, "invalid NUL byte in path"); pa_vec_init_copy(out, "", 0); return; }
    char *path = pa_cstr_dup(p, n);
    if (pa_policy_check_fs(path, 0) != 0) { free(path); pa_vec_init_copy(out, "", 0); return; }
    pa_read_file_impl(out, path);
    free(path);
}

void pa_fs_read_text(PaVec *out, const char *p, int64_t n) {
    pa_fs_read_bytes(out, p, n);
    if (g_pa_io_errno == 0 && out->n > 0 && !pa_utf8_valid((const uint8_t *)out->p, out->n)) {
        free(out->p);
        pa_vec_init_copy(out, "", 0);
        pa_io_set_err(-EILSEQ, "ValueError: file is not valid UTF-8");
    }
}

void pa_fs_mmap_ro(PaView *out, const char *p, int64_t n) {
    out->p = (const uint8_t *)"";
    out->n = 0;
    if (pa_has_nul(p, n)) { pa_io_set_err(-EINVAL, "invalid NUL byte in path"); return; }
    char *path = pa_cstr_dup(p, n);
    if (pa_policy_check_fs(path, 0) != 0) { free(path); return; }
#ifndef _WIN32
    int fd = open(path, O_RDONLY);
    free(path);
    if (fd < 0) { int e = errno ? errno : EIO; pa_io_set_err(-e, strerror(e)); return; }
    struct stat st;
    if (fstat(fd, &st) != 0 || st.st_size <= 0) {
        int e = (st.st_size == 0) ? 0 : (errno ? errno : EIO);
        close(fd);
        if (e != 0) pa_io_set_err(-e, strerror(e));
        else pa_io_set_err(0, "");
        return;
    }
    size_t sz = (size_t)st.st_size;
    void *addr = mmap(NULL, sz, PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);
    if (addr == MAP_FAILED) { int e = errno ? errno : EIO; pa_io_set_err(-e, strerror(e)); return; }
    out->p = (const uint8_t *)addr;
    out->n = (int64_t)sz;
    pa_io_set_err(0, "");
#else
    free(path);
    pa_io_set_err(-ENOSYS, "fs_mmap_ro unsupported on Windows");
#endif
}

void pa_fs_munmap_ro(const uint8_t *p, int64_t n) {
#ifndef _WIN32
    if (p && n > 0) munmap((void *)p, (size_t)n);
#else
    (void)p; (void)n;
#endif
}

int64_t pa_fs_write_bytes(const char *p, int64_t n, const uint8_t *dp, int64_t dn) {
    if (pa_has_nul(p, n)) { pa_io_set_err(-EINVAL, "invalid NUL byte in path"); return -EINVAL; }
    char *path = pa_cstr_dup(p, n);
    int rc = pa_policy_check_fs(path, 1);
    if (rc == 0) rc = pa_write_file_impl(path, dp, dn, "wb");
    free(path);
    return rc;
}

int64_t pa_fs_append_bytes(const char *p, int64_t n, const uint8_t *dp, int64_t dn) {
    if (pa_has_nul(p, n)) { pa_io_set_err(-EINVAL, "invalid NUL byte in path"); return -EINVAL; }
    char *path = pa_cstr_dup(p, n);
    int rc = pa_policy_check_fs(path, 1);
    if (rc == 0) rc = pa_write_file_impl(path, dp, dn, "ab");
    free(path);
    return rc;
}

int32_t pa_fs_exists(const char *p, int64_t n) {
    if (pa_has_nul(p, n)) return 0;
    char *path = pa_cstr_dup(p, n);
    if (pa_policy_check_fs(path, 0) != 0) { free(path); return 0; }
    struct stat st;
    int ok = (stat(path, &st) == 0) ? 1 : 0;
    free(path);
    return ok;
}

int32_t pa_fs_is_dir(const char *p, int64_t n) {
    if (pa_has_nul(p, n)) return 0;
    char *path = pa_cstr_dup(p, n);
    if (pa_policy_check_fs(path, 0) != 0) { free(path); return 0; }
    struct stat st;
    int ok = (stat(path, &st) == 0 && S_ISDIR(st.st_mode)) ? 1 : 0;
    free(path);
    return ok;
}

int32_t pa_fs_is_file(const char *p, int64_t n) {
    if (pa_has_nul(p, n)) return 0;
    char *path = pa_cstr_dup(p, n);
    if (pa_policy_check_fs(path, 0) != 0) { free(path); return 0; }
    struct stat st;
    int ok = (stat(path, &st) == 0 && S_ISREG(st.st_mode)) ? 1 : 0;
    free(path);
    return ok;
}

int64_t pa_fs_file_size(const char *p, int64_t n) {
    if (pa_has_nul(p, n)) { pa_io_set_err(-EINVAL, "invalid NUL byte in path"); return -EINVAL; }
    char *path = pa_cstr_dup(p, n);
    if (pa_policy_check_fs(path, 0) != 0) { free(path); return -EACCES; }
    struct stat st;
    if (stat(path, &st) != 0) {
        int e = errno ? errno : ENOENT;
        free(path);
        pa_io_set_err(-e, strerror(e));
        return -e;
    }
    free(path);
    pa_io_clear_err();
    return (int64_t)st.st_size;
}

int64_t pa_fs_remove(const char *p, int64_t n) {
    if (pa_has_nul(p, n)) { pa_io_set_err(-EINVAL, "invalid NUL byte in path"); return -EINVAL; }
    char *path = pa_cstr_dup(p, n);
    if (pa_policy_check_fs(path, 1) != 0) { free(path); return -EACCES; }
    int rc = remove(path);
    if (rc != 0) {
        int e = errno ? errno : EIO;
        free(path);
        pa_io_set_err(-e, strerror(e));
        return -e;
    }
    free(path);
    pa_io_clear_err();
    return 0;
}

int64_t pa_fs_mkdir(const char *p, int64_t n) {
    if (pa_has_nul(p, n)) { pa_io_set_err(-EINVAL, "invalid NUL byte in path"); return -EINVAL; }
    char *path = pa_cstr_dup(p, n);
    if (pa_policy_check_fs(path, 1) != 0) { free(path); return -EACCES; }
#ifdef _WIN32
    int rc = _mkdir(path);
#else
    int rc = mkdir(path, 0755);
#endif
    if (rc != 0 && errno != EEXIST) {
        int e = errno ? errno : EIO;
        free(path);
        pa_io_set_err(-e, strerror(e));
        return -e;
    }
    free(path);
    pa_io_clear_err();
    return 0;
}

static int64_t pa_rename_impl(const char *src, const char *dst) {
    pa_io_clear_err();
#ifdef _WIN32
    if (!MoveFileExA(src, dst, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
        pa_io_set_err(-EIO, "rename failed");
        return -EIO;
    }
    return 0;
#else
    if (rename(src, dst) != 0) {
        int e = errno ? errno : EIO;
        pa_io_set_err(-e, strerror(e));
        return -e;
    }
    return 0;
#endif
}

int64_t pa_fs_rename(const char *sp, int64_t sn, const char *dp, int64_t dn) {
    if (pa_has_nul(sp, sn) || pa_has_nul(dp, dn)) {
        pa_io_set_err(-EINVAL, "invalid NUL byte in path");
        return -EINVAL;
    }
    char *src = pa_cstr_dup(sp, sn);
    char *dst = pa_cstr_dup(dp, dn);
    int64_t rc = pa_policy_check_fs(src, 1);
    if (rc == 0) rc = pa_policy_check_fs(dst, 1);
    if (rc == 0) rc = pa_rename_impl(src, dst);
    free(src);
    free(dst);
    return rc;
}

/* ============================================================================
 * Directory Listing (RAII DirList, sorted deterministically)
 * ============================================================================ */

typedef struct {
    char *name;
    int64_t len;
    int32_t is_dir;
} PaDirEntry;

typedef struct {
    PaDirEntry *items;
    int64_t len;
    int64_t cap;
    int32_t ok;
} PaDirList;

static int pa_dir_entry_cmp(const void *a, const void *b) {
    const PaDirEntry *ea = (const PaDirEntry *)a;
    const PaDirEntry *eb = (const PaDirEntry *)b;
    return strcmp(ea->name, eb->name);
}

static void pa_dir_list_push(PaDirList *dl, const char *name, int32_t is_dir) {
    if (dl->len >= dl->cap) {
        int64_t nc = dl->cap == 0 ? 16 : dl->cap * 2;
        dl->items = (PaDirEntry *)pa_realloc_checked(dl->items, nc, (int64_t)sizeof(PaDirEntry), 0, "fs_list_dir");
        dl->cap = nc;
    }
    int64_t n = (int64_t)strlen(name);
    dl->items[dl->len].name = pa_cstr_dup(name, n);
    dl->items[dl->len].len = n;
    dl->items[dl->len].is_dir = is_dir;
    dl->len++;
}

static void *pa_list_dir_impl(const char *path) {
    pa_io_clear_err();
    PaDirList *dl = (PaDirList *)pa_alloc_checked(1, (int64_t)sizeof(PaDirList), 0, "fs_list_dir");
    memset(dl, 0, sizeof(*dl));
#ifdef _WIN32
    size_t plen = strlen(path);
    char *pat = (char *)pa_alloc_checked((int64_t)plen + 4, 1, 0, "fs_list_dir");
    memcpy(pat, path, plen);
    pat[plen] = '\\';
    pat[plen + 1] = '*';
    pat[plen + 2] = 0;
    WIN32_FIND_DATAA fd;
    HANDLE h = FindFirstFileA(pat, &fd);
    free(pat);
    if (h == INVALID_HANDLE_VALUE) {
        pa_io_set_err(-ENOENT, "unable to list directory");
        return dl;
    }
    do {
        if (strcmp(fd.cFileName, ".") == 0 || strcmp(fd.cFileName, "..") == 0) continue;
        int32_t is_d = (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) ? 1 : 0;
        pa_dir_list_push(dl, fd.cFileName, is_d);
    } while (FindNextFileA(h, &fd));
    FindClose(h);
#else
    DIR *dir = opendir(path);
    if (!dir) {
        int e = errno ? errno : ENOENT;
        pa_io_set_err(-e, strerror(e));
        return dl;
    }
    size_t plen = strlen(path);
    struct dirent *ent;
    while ((ent = readdir(dir)) != NULL) {
        const char *name = ent->d_name;
        if (strcmp(name, ".") == 0 || strcmp(name, "..") == 0) continue;
        int32_t is_d = 0;
#ifdef DT_DIR
        if (ent->d_type == DT_DIR) {
            is_d = 1;
        } else if (ent->d_type == DT_UNKNOWN || ent->d_type == DT_LNK)
#endif
        {
            size_t nlen = strlen(name);
            char *full = (char *)pa_alloc_checked((int64_t)(plen + nlen + 2), 1, 0, "fs_list_dir");
            memcpy(full, path, plen);
            full[plen] = '/';
            memcpy(full + plen + 1, name, nlen + 1);
            struct stat st;
            if (stat(full, &st) == 0 && S_ISDIR(st.st_mode)) is_d = 1;
            free(full);
        }
        pa_dir_list_push(dl, name, is_d);
    }
    closedir(dir);
#endif
    if (dl->len > 1) {
        qsort(dl->items, (size_t)dl->len, sizeof(PaDirEntry), pa_dir_entry_cmp);
    }
    dl->ok = 1;
    return dl;
}

void *pa_fs_list_dir(const char *p, int64_t n) {
    if (pa_has_nul(p, n)) {
        pa_io_set_err(-EINVAL, "invalid NUL byte in path");
        PaDirList *dl = (PaDirList *)pa_alloc_checked(1, (int64_t)sizeof(PaDirList), 0, "fs_list_dir");
        memset(dl, 0, sizeof(*dl));
        return dl;
    }
    char *path = pa_cstr_dup(p, n);
    if (pa_policy_check_fs(path, 0) != 0) {
        free(path);
        PaDirList *dl = (PaDirList *)pa_alloc_checked(1, (int64_t)sizeof(PaDirList), 0, "fs_list_dir");
        memset(dl, 0, sizeof(*dl));
        return dl;
    }
    void *res = pa_list_dir_impl(path);
    free(path);
    return res;
}

void pa_dir_list_free(void *dlp) {
    if (!dlp) return;
    PaDirList *dl = (PaDirList *)dlp;
    for (int64_t i = 0; i < dl->len; i++) free(dl->items[i].name);
    free(dl->items);
    free(dl);
}

int32_t pa_dir_list_ok(void *dlp) { return dlp ? ((PaDirList *)dlp)->ok : 0; }

int64_t pa_dir_list_len(void *dlp) { return dlp ? ((PaDirList *)dlp)->len : 0; }

void pa_dir_list_name(PaView *out, void *dlp, int64_t idx) {
    PaDirList *dl = (PaDirList *)dlp;
    if (!dl || idx < 0 || idx >= dl->len) {
        pa_rt_index_fault(idx, dl ? dl->len : 0, 0, "dir_list_name");
    }
    out->p = dl->items[idx].name;
    out->n = dl->items[idx].len;
}

int32_t pa_dir_list_is_dir(void *dlp, int64_t idx) {
    PaDirList *dl = (PaDirList *)dlp;
    if (!dl || idx < 0 || idx >= dl->len) {
        pa_rt_index_fault(idx, dl ? dl->len : 0, 0, "dir_list_is_dir");
    }
    return dl->items[idx].is_dir;
}

/* ============================================================================
 * Streaming RAII File Handle (PaFile)
 * ============================================================================ */

typedef struct {
    FILE *fp;
    int32_t ok;
    int32_t eof;
    int32_t writable;
} PaFile;

static void *pa_file_open_impl(const char *path, int64_t mode_code) {
    pa_io_clear_err();
    PaFile *f = (PaFile *)pa_alloc_checked(1, (int64_t)sizeof(PaFile), 0, "file_open");
    memset(f, 0, sizeof(*f));
    const char *mode = "rb";
    int writable = 0;
    if (mode_code == 1) { mode = "wb"; writable = 1; }
    else if (mode_code == 2) { mode = "ab"; writable = 1; }
    FILE *fp = fopen(path, mode);
    if (!fp) {
        int e = errno ? errno : EIO;
        pa_io_set_err(-e, strerror(e));
        return f;
    }
    f->fp = fp;
    f->ok = 1;
    f->eof = 0;
    f->writable = writable;
    return f;
}

void *pa_file_open(const char *p, int64_t n, int64_t mode_code) {
    if (pa_has_nul(p, n)) {
        pa_io_set_err(-EINVAL, "invalid NUL byte in path");
        PaFile *f = (PaFile *)pa_alloc_checked(1, (int64_t)sizeof(PaFile), 0, "file_open");
        memset(f, 0, sizeof(*f));
        return f;
    }
    int writable = (mode_code == 1 || mode_code == 2) ? 1 : 0;
    char *path = pa_cstr_dup(p, n);
    if (pa_policy_check_fs(path, writable) != 0) {
        free(path);
        PaFile *f = (PaFile *)pa_alloc_checked(1, (int64_t)sizeof(PaFile), 0, "file_open");
        memset(f, 0, sizeof(*f));
        return f;
    }
    void *res = pa_file_open_impl(path, mode_code);
    free(path);
    return res;
}

void pa_file_free(void *fp_in) {
    if (!fp_in) return;
    PaFile *f = (PaFile *)fp_in;
    if (f->fp) {
        fclose(f->fp);
        f->fp = NULL;
    }
    free(f);
}

int32_t pa_file_ok(void *fp_in) {
    PaFile *f = (PaFile *)fp_in;
    return (f && f->ok && f->fp != NULL) ? 1 : 0;
}

int32_t pa_file_eof(void *fp_in) {
    PaFile *f = (PaFile *)fp_in;
    if (!f || !f->fp) return 1;
    return f->eof ? 1 : 0;
}

void pa_file_read_line(PaVec *out, void *fp_in) {
    pa_io_clear_err();
    PaFile *f = (PaFile *)fp_in;
    if (!f || !f->fp || f->writable) {
        pa_io_set_err(-EBADF, "File is not open for reading");
        if (f) f->eof = 1;
        pa_vec_init_copy(out, "", 0);
        return;
    }
    pa_bytes_new(out, 128);
    int ch;
    int got_any = 0;
    while ((ch = fgetc(f->fp)) != EOF) {
        got_any = 1;
        if (ch == '\n') break;
        if (ch == '\r') {
            int nxt = fgetc(f->fp);
            if (nxt != '\n' && nxt != EOF) ungetc(nxt, f->fp);
            break;
        }
        uint8_t b = (uint8_t)ch;
        pa_bytes_append_view(out, &b, 1);
    }
    if (ch == EOF && !got_any) {
        f->eof = 1;
    } else if (out->n > 0 && !pa_utf8_valid((const uint8_t *)out->p, out->n)) {
        free(out->p);
        pa_vec_init_copy(out, "", 0);
        pa_io_set_err(-EILSEQ, "ValueError: file line is not valid UTF-8");
    }
}

void pa_file_read_bytes(PaVec *out, void *fp_in, int64_t max_n) {
    pa_io_clear_err();
    PaFile *f = (PaFile *)fp_in;
    if (!f || !f->fp || f->writable || max_n <= 0) {
        if (!f || !f->fp || f->writable) pa_io_set_err(-EBADF, "File is not open for reading");
        pa_vec_init_copy(out, "", 0);
        return;
    }
    uint8_t *buf = (uint8_t *)pa_alloc_checked(max_n + 1, 1, 0, "file_read_bytes");
    size_t got = fread(buf, 1, (size_t)max_n, f->fp);
    buf[got] = 0;
    if (got == 0 && feof(f->fp)) f->eof = 1;
    out->p = buf;
    out->n = (int64_t)got;
    out->cap = max_n;
}

int64_t pa_file_write(void *fp_in, const uint8_t *dp, int64_t dn) {
    pa_io_clear_err();
    PaFile *f = (PaFile *)fp_in;
    if (!f || !f->fp || !f->writable) {
        pa_io_set_err(-EBADF, "File is not open for writing");
        return -EBADF;
    }
    if (dn <= 0) return 0;
    size_t w = fwrite(dp, 1, (size_t)dn, f->fp);
    if ((int64_t)w != dn) {
        int e = errno ? errno : EIO;
        pa_io_set_err(-e, strerror(e));
        return -e;
    }
    return (int64_t)w;
}

int64_t pa_file_flush(void *fp_in) {
    pa_io_clear_err();
    PaFile *f = (PaFile *)fp_in;
    if (!f || !f->fp) { pa_io_set_err(-EBADF, "File is closed"); return -EBADF; }
    if (fflush(f->fp) != 0) {
        int e = errno ? errno : EIO;
        pa_io_set_err(-e, strerror(e));
        return -e;
    }
    return 0;
}

int64_t pa_file_close(void *fp_in) {
    pa_io_clear_err();
    PaFile *f = (PaFile *)fp_in;
    if (!f || !f->fp) return 0;
    FILE *fp = f->fp;
    f->fp = NULL;
    f->ok = 0;
    f->eof = 1;
    if (fclose(fp) != 0) {
        int e = errno ? errno : EIO;
        pa_io_set_err(-e, strerror(e));
        return -e;
    }
    return 0;
}

/* ============================================================================
 * Scoped Directory Capability Handle (FsDir)
 * ============================================================================ */

typedef struct {
    char *root;
    int32_t writable;
    int32_t ok;
} PaFsDir;

void *pa_fs_open_dir(const char *p, int64_t n, int32_t writable) {
    PaFsDir *d = (PaFsDir *)pa_alloc_checked(1, (int64_t)sizeof(PaFsDir), 0, "fs_open_dir");
    memset(d, 0, sizeof(*d));
    if (pa_has_nul(p, n)) { pa_io_set_err(-EINVAL, "invalid NUL byte in dir path"); return d; }
    char *raw = pa_cstr_dup(p, n);
    if (pa_policy_check_fs(raw, 0) != 0 || (writable && pa_policy_check_fs(raw, 1) != 0)) {
        free(raw);
        return d;
    }
    char canon[4096];
    if (pa_canonicalize_path(raw, canon, sizeof(canon), 0) != 0) {
        free(raw);
        pa_io_set_err(-ENOENT, "directory does not exist");
        return d;
    }
    free(raw);
    struct stat st;
    if (stat(canon, &st) != 0 || !S_ISDIR(st.st_mode)) {
        pa_io_set_err(-ENOTDIR, "path is not a directory");
        return d;
    }
    d->root = pa_cstr_dup(canon, (int64_t)strlen(canon));
    d->writable = writable ? 1 : 0;
    d->ok = 1;
    pa_io_clear_err();
    return d;
}

void pa_fs_dir_free(void *dp) {
    if (!dp) return;
    PaFsDir *d = (PaFsDir *)dp;
    free(d->root);
    free(d);
}

int32_t pa_fs_dir_ok(void *dp) { return dp ? ((PaFsDir *)dp)->ok : 0; }

static int pa_fs_dir_resolve(PaFsDir *d, const char *rp, int64_t rn, int writable, char *out, size_t cap) {
    if (!d || !d->ok) { pa_io_set_err(-EBADF, "invalid FsDir handle"); return -EBADF; }
    if (writable && !d->writable) {
        pa_io_set_err(-EACCES, "PermissionError: FsDir handle is read-only");
        return -EACCES;
    }
    if (rn <= 0 || pa_has_nul(rp, rn) || rp[0] == '/' || rp[0] == '\\') {
        pa_io_set_err(-EACCES, "PermissionError: relative path required inside FsDir");
        return -EACCES;
    }
    if (rn >= 2 && rp[1] == ':') {
        pa_io_set_err(-EACCES, "PermissionError: drive-qualified path forbidden inside FsDir");
        return -EACCES;
    }
    char *rel = pa_cstr_dup(rp, rn);
    char joined[4096];
    int wn = snprintf(joined, sizeof(joined), "%s/%s", d->root, rel);
    free(rel);
    if (wn <= 0 || (size_t)wn >= sizeof(joined)) {
        pa_io_set_err(-ENAMETOOLONG, "path too long");
        return -ENAMETOOLONG;
    }
    if (pa_canonicalize_path(joined, out, cap, writable ? 1 : 0) != 0) {
        if (!writable) {
            /* Verify whether failure was traversal vs ENOENT */
            if (pa_canonicalize_path(joined, out, cap, 1) == 0 && !pa_path_within(out, d->root)) {
                pa_io_set_err(-EACCES, "PermissionError: path traversal outside FsDir root");
                return -EACCES;
            }
            pa_io_set_err(-ENOENT, "file not found in FsDir");
            return -ENOENT;
        }
        pa_io_set_err(-EACCES, "PermissionError: cannot resolve target inside FsDir");
        return -EACCES;
    }
    if (!pa_path_within(out, d->root)) {
        pa_io_set_err(-EACCES, "PermissionError: path escapes FsDir root");
        return -EACCES;
    }
    return 0;
}

void pa_fs_dir_read_bytes(PaVec *out, void *dp, const char *rp, int64_t rn) {
    char target[4096];
    if (pa_fs_dir_resolve((PaFsDir *)dp, rp, rn, 0, target, sizeof(target)) != 0) {
        pa_vec_init_copy(out, "", 0);
        return;
    }
    pa_read_file_impl(out, target);
}

void pa_fs_dir_read_text(PaVec *out, void *dp, const char *rp, int64_t rn) {
    pa_fs_dir_read_bytes(out, dp, rp, rn);
    if (g_pa_io_errno == 0 && out->n > 0 && !pa_utf8_valid((const uint8_t *)out->p, out->n)) {
        free(out->p);
        pa_vec_init_copy(out, "", 0);
        pa_io_set_err(-EILSEQ, "ValueError: file is not valid UTF-8");
    }
}

int64_t pa_fs_dir_write_bytes(void *dp, const char *rp, int64_t rn, const uint8_t *data, int64_t dn) {
    char target[4096];
    int rc = pa_fs_dir_resolve((PaFsDir *)dp, rp, rn, 1, target, sizeof(target));
    if (rc != 0) return rc;
    return pa_write_file_impl(target, data, dn, "wb");
}

void *pa_fs_dir_list(void *dp, const char *rp, int64_t rn) {
    PaFsDir *d = (PaFsDir *)dp;
    if (!d || !d->ok) {
        pa_io_set_err(-EBADF, "invalid FsDir handle");
        PaDirList *dl = (PaDirList *)pa_alloc_checked(1, (int64_t)sizeof(PaDirList), 0, "fs_dir_list");
        memset(dl, 0, sizeof(*dl));
        return dl;
    }
    if (rn == 0 || (rn == 1 && rp[0] == '.')) {
        return pa_list_dir_impl(d->root);
    }
    char target[4096];
    if (pa_fs_dir_resolve(d, rp, rn, 0, target, sizeof(target)) != 0) {
        PaDirList *dl = (PaDirList *)pa_alloc_checked(1, (int64_t)sizeof(PaDirList), 0, "fs_dir_list");
        memset(dl, 0, sizeof(*dl));
        return dl;
    }
    return pa_list_dir_impl(target);
}

int64_t pa_fs_dir_rename(void *dp, const char *op, int64_t on, const char *np, int64_t nn) {
    char src[4096];
    char dst[4096];
    int rc = pa_fs_dir_resolve((PaFsDir *)dp, op, on, 1, src, sizeof(src));
    if (rc != 0) return rc;
    rc = pa_fs_dir_resolve((PaFsDir *)dp, np, nn, 1, dst, sizeof(dst));
    if (rc != 0) return rc;
    return pa_rename_impl(src, dst);
}

void *pa_fs_dir_open_file(void *dp, const char *rp, int64_t rn, int64_t mode_code) {
    int writable = (mode_code == 1 || mode_code == 2) ? 1 : 0;
    char target[4096];
    if (pa_fs_dir_resolve((PaFsDir *)dp, rp, rn, writable, target, sizeof(target)) != 0) {
        PaFile *f = (PaFile *)pa_alloc_checked(1, (int64_t)sizeof(PaFile), 0, "fs_dir_open_file");
        memset(f, 0, sizeof(*f));
        return f;
    }
    return pa_file_open_impl(target, mode_code);
}

/* ============================================================================
 * Stdin / Stderr, Env, CLI Arguments
 * ============================================================================ */

void pa_stdin_read_line(PaVec *out) {
    pa_bytes_new(out, 128);
    int ch;
    while ((ch = fgetc(stdin)) != EOF) {
        if (ch == '\n') break;
        if (ch == '\r') {
            int nxt = fgetc(stdin);
            if (nxt != '\n' && nxt != EOF) ungetc(nxt, stdin);
            break;
        }
        uint8_t b = (uint8_t)ch;
        pa_bytes_append_view(out, &b, 1);
    }
}

void pa_stdin_read_all(PaVec *out) {
    pa_bytes_new(out, 4096);
    uint8_t chunk[4096];
    for (;;) {
        size_t r = fread(chunk, 1, sizeof(chunk), stdin);
        if (r > 0) pa_bytes_append_view(out, chunk, (int64_t)r);
        if (r < sizeof(chunk)) break;
    }
}

int64_t pa_io_write_stderr(const char *p, int64_t n) {
    if (n <= 0) return 0;
    size_t w = fwrite(p, 1, (size_t)n, stderr);
    fflush(stderr);
    return (int64_t)w;
}

void pa_env_get(PaVec *out, const char *p, int64_t n) {
    pa_io_clear_err();
    if (pa_has_nul(p, n)) { pa_vec_init_copy(out, "", 0); return; }
    char *name = pa_cstr_dup(p, n);
    if (pa_policy_check_env(name) != 0) { free(name); pa_vec_init_copy(out, "", 0); return; }
    const char *v = getenv(name);
    free(name);
    if (!v) { pa_vec_init_copy(out, "", 0); return; }
    pa_vec_init_copy(out, v, (int64_t)strlen(v));
}

int32_t pa_env_has(const char *p, int64_t n) {
    pa_io_clear_err();
    if (pa_has_nul(p, n)) return 0;
    char *name = pa_cstr_dup(p, n);
    if (pa_policy_check_env(name) != 0) { free(name); return 0; }
    const char *v = getenv(name);
    free(name);
    return v != NULL ? 1 : 0;
}

int64_t pa_env_set(const char *np, int64_t nn, const char *vp, int64_t vn) {
    pa_io_clear_err();
    if (pa_has_nul(np, nn) || pa_has_nul(vp, vn) || nn <= 0) return -EINVAL;
    char *name = pa_cstr_dup(np, nn);
    if (pa_policy_check_env(name) != 0) { free(name); return -EACCES; }
    char *val = pa_cstr_dup(vp, vn);
#ifdef _WIN32
    int rc = _putenv_s(name, val);
#else
    int rc = setenv(name, val, 1);
#endif
    free(name);
    free(val);
    return rc == 0 ? 0 : -errno;
}

int64_t pa_cli_argc(void) { return (int64_t)pa_cli_raw_argc(); }

void pa_cli_arg(PaView *out, int64_t idx) {
    int argc = pa_cli_raw_argc();
    char **argv = pa_cli_raw_argv();
    if (!argv || idx < 0 || idx >= argc) {
        pa_rt_index_fault(idx, (int64_t)argc, 0, "cli_arg");
    }
    const char *s = argv[idx] ? argv[idx] : "";
    out->p = s;
    out->n = (int64_t)strlen(s);
}
