/* Cross-platform subprocess execution (libpa.process) with capability sandbox & RAII handles. */
#include "std_common.h"

#define PA_PROC_DEFAULT_MAX_OUT (16 * 1024 * 1024)

typedef struct {
    char *key;
    char *val;
} PaEnvKV;

typedef struct {
    char **argv;
    int64_t argc;
    int64_t arg_cap;
    char *cwd;
    PaEnvKV *envs;
    int64_t n_env;
    int64_t env_cap;
    uint8_t *stdin_data;
    int64_t stdin_len;
    int64_t timeout_ms;
    int64_t max_output;
    int invalid_nul;
} PaProcCmd;

typedef struct {
    int64_t exit_code;
    int timed_out;
    int spawned;
    char *stdout_buf;
    int64_t stdout_len;
    char *stderr_buf;
    int64_t stderr_len;
    char *error_msg;
} PaProcResult;

static int pa_proc_has_nul(const char *p, int64_t n) {
    return n > 0 && memchr(p, '\0', (size_t)n) != NULL;
}

static char *pa_proc_dup(const char *p, int64_t n) {
    if (n < 0) n = 0;
    char *s = (char *)pa_alloc_checked(n + 1, 1, 0, "process");
    if (n > 0 && p) memcpy(s, p, (size_t)n);
    s[n] = '\0';
    return s;
}

static void pa_proc_buf_append(char **buf, int64_t *len, int64_t *cap, const char *src, int64_t n, int64_t limit) {
    if (n <= 0) return;
    if (limit > 0 && *len >= limit) return;
    if (limit > 0 && *len + n > limit) n = limit - *len;
    if (*len + n + 1 > *cap) {
        int64_t nc = *cap > 0 ? *cap * 2 : 4096;
        while (nc < *len + n + 1) nc *= 2;
        if (limit > 0 && nc > limit + 1) nc = limit + 1;
        *buf = (char *)pa_realloc_checked(*buf, nc, 1, 0, "process");
        *cap = nc;
    }
    memcpy(*buf + *len, src, (size_t)n);
    *len += n;
    (*buf)[*len] = '\0';
}

void *pa_proc_cmd_new(const char *prog, int64_t prog_n) {
    PaProcCmd *c = (PaProcCmd *)pa_alloc_checked(1, (int64_t)sizeof(PaProcCmd), 0, "process");
    memset(c, 0, sizeof(PaProcCmd));
    c->max_output = PA_PROC_DEFAULT_MAX_OUT;
    c->arg_cap = 8;
    c->argv = (char **)pa_alloc_checked(c->arg_cap, (int64_t)sizeof(char *), 0, "process");
    if (prog_n <= 0 || pa_proc_has_nul(prog, prog_n)) {
        c->invalid_nul = 1;
        c->argv[0] = pa_proc_dup("", 0);
    } else {
        c->argv[0] = pa_proc_dup(prog, prog_n);
    }
    c->argc = 1;
    return c;
}

void pa_proc_cmd_arg(void *h, const char *arg, int64_t arg_n) {
    PaProcCmd *c = (PaProcCmd *)h;
    if (!c) return;
    if (pa_proc_has_nul(arg, arg_n)) {
        c->invalid_nul = 1;
        return;
    }
    if (c->argc + 2 > c->arg_cap) {
        c->arg_cap *= 2;
        c->argv = (char **)pa_realloc_checked(c->argv, c->arg_cap, (int64_t)sizeof(char *), 0, "process");
    }
    c->argv[c->argc++] = pa_proc_dup(arg, arg_n);
}

void pa_proc_cmd_cwd(void *h, const char *cwd, int64_t cwd_n) {
    PaProcCmd *c = (PaProcCmd *)h;
    if (!c) return;
    if (pa_proc_has_nul(cwd, cwd_n)) {
        c->invalid_nul = 1;
        return;
    }
    free(c->cwd);
    c->cwd = cwd_n > 0 ? pa_proc_dup(cwd, cwd_n) : NULL;
}

void pa_proc_cmd_env(void *h, const char *k, int64_t kn, const char *v, int64_t vn) {
    PaProcCmd *c = (PaProcCmd *)h;
    if (!c) return;
    if (kn <= 0 || pa_proc_has_nul(k, kn) || pa_proc_has_nul(v, vn) || memchr(k, '=', (size_t)kn) != NULL) {
        c->invalid_nul = 1;
        return;
    }
    if (c->n_env >= c->env_cap) {
        c->env_cap = c->env_cap > 0 ? c->env_cap * 2 : 8;
        c->envs = (PaEnvKV *)pa_realloc_checked(c->envs, c->env_cap, (int64_t)sizeof(PaEnvKV), 0, "process");
    }
    c->envs[c->n_env].key = pa_proc_dup(k, kn);
    c->envs[c->n_env].val = pa_proc_dup(v, vn);
    c->n_env++;
}

void pa_proc_cmd_stdin(void *h, const void *data, int64_t n) {
    PaProcCmd *c = (PaProcCmd *)h;
    if (!c) return;
    free(c->stdin_data);
    c->stdin_data = NULL;
    c->stdin_len = 0;
    if (n > 0 && data) {
        c->stdin_data = (uint8_t *)pa_alloc_checked(n, 1, 0, "process");
        memcpy(c->stdin_data, data, (size_t)n);
        c->stdin_len = n;
    }
}

void pa_proc_cmd_timeout_ms(void *h, int64_t ms) {
    PaProcCmd *c = (PaProcCmd *)h;
    if (c) c->timeout_ms = ms > 0 ? ms : 0;
}

void pa_proc_cmd_max_output(void *h, int64_t max_bytes) {
    PaProcCmd *c = (PaProcCmd *)h;
    if (c) c->max_output = max_bytes > 0 ? max_bytes : 0;
}

void pa_proc_cmd_free(void *h) {
    PaProcCmd *c = (PaProcCmd *)h;
    if (!c) return;
    for (int64_t i = 0; i < c->argc; i++) free(c->argv[i]);
    free(c->argv);
    free(c->cwd);
    for (int64_t i = 0; i < c->n_env; i++) {
        free(c->envs[i].key);
        free(c->envs[i].val);
    }
    free(c->envs);
    free(c->stdin_data);
    free(c);
}

void pa_proc_res_free(void *h) {
    PaProcResult *r = (PaProcResult *)h;
    if (!r) return;
    free(r->stdout_buf);
    free(r->stderr_buf);
    free(r->error_msg);
    free(r);
}

static PaProcResult *pa_proc_make_err(const char *msg) {
    PaProcResult *r = (PaProcResult *)pa_alloc_checked(1, (int64_t)sizeof(PaProcResult), 0, "process");
    memset(r, 0, sizeof(PaProcResult));
    r->exit_code = -1;
    r->spawned = 0;
    r->error_msg = pa_proc_dup(msg ? msg : "process error", (int64_t)strlen(msg ? msg : "process error"));
    return r;
}

#ifndef _WIN32

static int64_t pa_proc_mono_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + (int64_t)(ts.tv_nsec / 1000000);
}

static void pa_set_nonblock(int fd) {
    int fl = fcntl(fd, F_GETFL, 0);
    if (fl >= 0) fcntl(fd, F_SETFL, fl | O_NONBLOCK);
}

static void pa_set_cloexec(int fd) {
    int fl = fcntl(fd, F_GETFD, 0);
    if (fl >= 0) fcntl(fd, F_SETFD, fl | FD_CLOEXEC);
}

void *pa_proc_run(void *h) {
    pa_io_clear_err();
    PaProcCmd *c = (PaProcCmd *)h;
    if (!c || c->argc < 1 || !c->argv[0] || !c->argv[0][0]) {
        return pa_proc_make_err("ValueError: empty program name");
    }
    if (c->invalid_nul) {
        return pa_proc_make_err("ValueError: embedded NUL byte or invalid env key in ProcCmd");
    }
    if (pa_policy_check_exec(c->argv[0]) != 0) {
        return pa_proc_make_err(g_pa_io_errmsg[0] ? g_pa_io_errmsg : "PermissionError: exec denied");
    }

    int in_pipe[2] = {-1, -1};
    int out_pipe[2] = {-1, -1};
    int err_pipe[2] = {-1, -1};
    int exec_pipe[2] = {-1, -1};
    if (pipe(in_pipe) != 0 || pipe(out_pipe) != 0 || pipe(err_pipe) != 0 || pipe(exec_pipe) != 0) {
        int e = errno;
        if (in_pipe[0] >= 0) { close(in_pipe[0]); close(in_pipe[1]); }
        if (out_pipe[0] >= 0) { close(out_pipe[0]); close(out_pipe[1]); }
        if (err_pipe[0] >= 0) { close(err_pipe[0]); close(err_pipe[1]); }
        if (exec_pipe[0] >= 0) { close(exec_pipe[0]); close(exec_pipe[1]); }
        return pa_proc_make_err(strerror(e));
    }
    pa_set_cloexec(exec_pipe[1]);

    c->argv[c->argc] = NULL;
    pid_t pid = fork();
    if (pid < 0) {
        int e = errno;
        close(in_pipe[0]); close(in_pipe[1]);
        close(out_pipe[0]); close(out_pipe[1]);
        close(err_pipe[0]); close(err_pipe[1]);
        close(exec_pipe[0]); close(exec_pipe[1]);
        return pa_proc_make_err(strerror(e));
    }

    if (pid == 0) {
        dup2(in_pipe[0], STDIN_FILENO);
        dup2(out_pipe[1], STDOUT_FILENO);
        dup2(err_pipe[1], STDERR_FILENO);
        close(in_pipe[0]); close(in_pipe[1]);
        close(out_pipe[0]); close(out_pipe[1]);
        close(err_pipe[0]); close(err_pipe[1]);
        close(exec_pipe[0]);

        if (c->cwd && chdir(c->cwd) != 0) {
            int e = errno;
            (void)write(exec_pipe[1], &e, sizeof(e));
            _exit(127);
        }
        for (int64_t i = 0; i < c->n_env; i++) {
            setenv(c->envs[i].key, c->envs[i].val, 1);
        }
        execvp(c->argv[0], c->argv);
        int e = errno;
        (void)write(exec_pipe[1], &e, sizeof(e));
        _exit(127);
    }

    close(in_pipe[0]);
    close(out_pipe[1]);
    close(err_pipe[1]);
    close(exec_pipe[1]);

    int child_errno = 0;
    ssize_t er = read(exec_pipe[0], &child_errno, sizeof(child_errno));
    close(exec_pipe[0]);
    if (er == (ssize_t)sizeof(child_errno) && child_errno != 0) {
        close(in_pipe[1]);
        close(out_pipe[0]);
        close(err_pipe[0]);
        int st = 0;
        while (waitpid(pid, &st, 0) < 0 && errno == EINTR) {}
        char msg[320];
        snprintf(msg, sizeof(msg), "OSError: failed to spawn '%s': %s", c->argv[0], strerror(child_errno));
        return pa_proc_make_err(msg);
    }

    int64_t stdin_off = 0;
    if (c->stdin_len <= 0) {
        close(in_pipe[1]);
        in_pipe[1] = -1;
    } else {
        pa_set_nonblock(in_pipe[1]);
    }
    pa_set_nonblock(out_pipe[0]);
    pa_set_nonblock(err_pipe[0]);

    PaProcResult *r = (PaProcResult *)pa_alloc_checked(1, (int64_t)sizeof(PaProcResult), 0, "process");
    memset(r, 0, sizeof(PaProcResult));
    r->spawned = 1;
    int64_t out_cap = 0, err_cap = 0;
    int64_t deadline = c->timeout_ms > 0 ? pa_proc_mono_ms() + c->timeout_ms : 0;
    char tmp[8192];

    while (in_pipe[1] >= 0 || out_pipe[0] >= 0 || err_pipe[0] >= 0) {
        struct pollfd pfds[3];
        int nfds = 0;
        int idx_in = -1, idx_out = -1, idx_err = -1;
        if (in_pipe[1] >= 0) { idx_in = nfds; pfds[nfds].fd = in_pipe[1]; pfds[nfds].events = POLLOUT; nfds++; }
        if (out_pipe[0] >= 0) { idx_out = nfds; pfds[nfds].fd = out_pipe[0]; pfds[nfds].events = POLLIN; nfds++; }
        if (err_pipe[0] >= 0) { idx_err = nfds; pfds[nfds].fd = err_pipe[0]; pfds[nfds].events = POLLIN; nfds++; }

        int poll_to = -1;
        if (deadline > 0) {
            int64_t rem = deadline - pa_proc_mono_ms();
            if (rem <= 0) {
                r->timed_out = 1;
                kill(pid, SIGKILL);
                break;
            }
            poll_to = rem > 50 ? 50 : (int)rem;
        }
        int pr = poll(pfds, (nfds_t)nfds, poll_to);
        if (pr < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (pr == 0) continue;

        if (idx_in >= 0 && (pfds[idx_in].revents & (POLLOUT | POLLERR | POLLHUP))) {
            ssize_t w = write(in_pipe[1], c->stdin_data + stdin_off, (size_t)(c->stdin_len - stdin_off));
            if (w > 0) {
                stdin_off += (int64_t)w;
                if (stdin_off >= c->stdin_len) { close(in_pipe[1]); in_pipe[1] = -1; }
            } else if (w < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) {
                /* retry */
            } else {
                close(in_pipe[1]); in_pipe[1] = -1;
            }
        }
        if (idx_out >= 0 && (pfds[idx_out].revents & (POLLIN | POLLHUP | POLLERR))) {
            for (;;) {
                ssize_t n = read(out_pipe[0], tmp, sizeof(tmp));
                if (n > 0) {
                    pa_proc_buf_append(&r->stdout_buf, &r->stdout_len, &out_cap, tmp, (int64_t)n, c->max_output);
                } else if (n == 0) {
                    close(out_pipe[0]); out_pipe[0] = -1; break;
                } else if (errno == EAGAIN || errno == EWOULDBLOCK) {
                    break;
                } else if (errno == EINTR) {
                    continue;
                } else {
                    close(out_pipe[0]); out_pipe[0] = -1; break;
                }
            }
        }
        if (idx_err >= 0 && (pfds[idx_err].revents & (POLLIN | POLLHUP | POLLERR))) {
            for (;;) {
                ssize_t n = read(err_pipe[0], tmp, sizeof(tmp));
                if (n > 0) {
                    pa_proc_buf_append(&r->stderr_buf, &r->stderr_len, &err_cap, tmp, (int64_t)n, c->max_output);
                } else if (n == 0) {
                    close(err_pipe[0]); err_pipe[0] = -1; break;
                } else if (errno == EAGAIN || errno == EWOULDBLOCK) {
                    break;
                } else if (errno == EINTR) {
                    continue;
                } else {
                    close(err_pipe[0]); err_pipe[0] = -1; break;
                }
            }
        }
    }

    if (in_pipe[1] >= 0) close(in_pipe[1]);
    if (out_pipe[0] >= 0) close(out_pipe[0]);
    if (err_pipe[0] >= 0) close(err_pipe[0]);

    int status = 0;
    if (deadline > 0 && !r->timed_out) {
        for (;;) {
            pid_t wr = waitpid(pid, &status, WNOHANG);
            if (wr == pid) break;
            if (wr < 0) {
                if (errno == EINTR) continue;
                break;
            }
            if (pa_proc_mono_ms() >= deadline) {
                r->timed_out = 1;
                kill(pid, SIGKILL);
                while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
                break;
            }
            struct timespec slp = {0, 5000000};
            nanosleep(&slp, NULL);
        }
    } else {
        while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
    }

    if (r->timed_out) {
        r->exit_code = -2;
        r->error_msg = pa_proc_dup("TimeoutError: process exceeded timeout", 38);
    } else if (WIFEXITED(status)) {
        r->exit_code = (int64_t)WEXITSTATUS(status);
    } else if (WIFSIGNALED(status)) {
        r->exit_code = -(128 + (int64_t)WTERMSIG(status));
    } else {
        r->exit_code = -1;
    }
    return r;
}

void pa_proc_which(PaVec *out, const char *name, int64_t n) {
    pa_vec_init_empty(out);
    if (!name || n <= 0 || pa_proc_has_nul(name, n)) return;
    char *prog = pa_proc_dup(name, n);
    if (strchr(prog, '/') != NULL) {
        struct stat st;
        if (stat(prog, &st) == 0 && S_ISREG(st.st_mode) && access(prog, X_OK) == 0) {
            pa_vec_init_copy(out, prog, (int64_t)strlen(prog));
        }
        free(prog);
        return;
    }
    const char *path_env = getenv("PATH");
    if (!path_env) { free(prog); return; }
    const char *p = path_env;
    char cand[4096];
    while (*p) {
        const char *sep = strchr(p, ':');
        size_t dlen = sep ? (size_t)(sep - p) : strlen(p);
        if (dlen > 0 && dlen + 1 + strlen(prog) + 1 < sizeof(cand)) {
            memcpy(cand, p, dlen);
            cand[dlen] = '/';
            strcpy(cand + dlen + 1, prog);
            struct stat st;
            if (stat(cand, &st) == 0 && S_ISREG(st.st_mode) && access(cand, X_OK) == 0) {
                pa_vec_init_copy(out, cand, (int64_t)strlen(cand));
                free(prog);
                return;
            }
        }
        p = sep ? sep + 1 : p + dlen;
    }
    free(prog);
}

#else /* _WIN32 */

static void pa_win_quote_arg(char **dst, int64_t *len, int64_t *cap, const char *arg) {
    int need_q = (!*arg || strpbrk(arg, " \t\n\v\"") != NULL);
    if (!need_q) {
        pa_proc_buf_append(dst, len, cap, arg, (int64_t)strlen(arg), 0);
        return;
    }
    pa_proc_buf_append(dst, len, cap, "\"", 1, 0);
    for (const char *p = arg; *p; p++) {
        int bs = 0;
        while (*p == '\\') { bs++; p++; }
        if (!*p) {
            for (int i = 0; i < bs * 2; i++) pa_proc_buf_append(dst, len, cap, "\\", 1, 0);
            break;
        } else if (*p == '"') {
            for (int i = 0; i < bs * 2 + 1; i++) pa_proc_buf_append(dst, len, cap, "\\", 1, 0);
            pa_proc_buf_append(dst, len, cap, "\"", 1, 0);
        } else {
            for (int i = 0; i < bs; i++) pa_proc_buf_append(dst, len, cap, "\\", 1, 0);
            pa_proc_buf_append(dst, len, cap, p, 1, 0);
        }
    }
    pa_proc_buf_append(dst, len, cap, "\"", 1, 0);
}

typedef struct {
    HANDLE pipe;
    char *buf;
    int64_t len;
    int64_t cap;
    int64_t limit;
} PaWinDrain;

static DWORD WINAPI pa_win_drain_thread(LPVOID param) {
    PaWinDrain *d = (PaWinDrain *)param;
    char tmp[8192];
    DWORD got = 0;
    while (ReadFile(d->pipe, tmp, (DWORD)sizeof(tmp), &got, NULL) && got > 0) {
        pa_proc_buf_append(&d->buf, &d->len, &d->cap, tmp, (int64_t)got, d->limit);
    }
    return 0;
}

void *pa_proc_run(void *h) {
    pa_io_clear_err();
    PaProcCmd *c = (PaProcCmd *)h;
    if (!c || c->argc < 1 || !c->argv[0] || !c->argv[0][0]) {
        return pa_proc_make_err("ValueError: empty program name");
    }
    if (c->invalid_nul) {
        return pa_proc_make_err("ValueError: embedded NUL byte or invalid env key in ProcCmd");
    }
    if (pa_policy_check_exec(c->argv[0]) != 0) {
        return pa_proc_make_err(g_pa_io_errmsg[0] ? g_pa_io_errmsg : "PermissionError: exec denied");
    }

    char *cmdline = NULL;
    int64_t clen = 0, ccap = 0;
    for (int64_t i = 0; i < c->argc; i++) {
        if (i > 0) pa_proc_buf_append(&cmdline, &clen, &ccap, " ", 1, 0);
        pa_win_quote_arg(&cmdline, &clen, &ccap, c->argv[i]);
    }
    if (!cmdline) cmdline = pa_proc_dup("", 0);

    SECURITY_ATTRIBUTES sa = {sizeof(SECURITY_ATTRIBUTES), NULL, TRUE};
    HANDLE in_r = NULL, in_w = NULL, out_r = NULL, out_w = NULL, err_r = NULL, err_w = NULL;
    if (!CreatePipe(&in_r, &in_w, &sa, 0) || !CreatePipe(&out_r, &out_w, &sa, 0) || !CreatePipe(&err_r, &err_w, &sa, 0)) {
        free(cmdline);
        if (in_r) CloseHandle(in_r); if (in_w) CloseHandle(in_w);
        if (out_r) CloseHandle(out_r); if (out_w) CloseHandle(out_w);
        if (err_r) CloseHandle(err_r); if (err_w) CloseHandle(err_w);
        return pa_proc_make_err("OSError: CreatePipe failed");
    }
    SetHandleInformation(in_w, HANDLE_FLAG_INHERIT, 0);
    SetHandleInformation(out_r, HANDLE_FLAG_INHERIT, 0);
    SetHandleInformation(err_r, HANDLE_FLAG_INHERIT, 0);

    STARTUPINFOA si;
    PROCESS_INFORMATION pi;
    memset(&si, 0, sizeof(si));
    memset(&pi, 0, sizeof(pi));
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = in_r;
    si.hStdOutput = out_w;
    si.hStdError = err_w;

    /* Apply child env overrides temporarily if requested */
    char **prev_vals = NULL;
    if (c->n_env > 0) {
        prev_vals = (char **)pa_alloc_checked(c->n_env, (int64_t)sizeof(char *), 0, "process");
        for (int64_t i = 0; i < c->n_env; i++) {
            const char *old = getenv(c->envs[i].key);
            prev_vals[i] = old ? pa_proc_dup(old, (int64_t)strlen(old)) : NULL;
            SetEnvironmentVariableA(c->envs[i].key, c->envs[i].val);
        }
    }

    BOOL ok = CreateProcessA(NULL, cmdline, NULL, NULL, TRUE, 0, NULL, c->cwd, &si, &pi);

    if (prev_vals) {
        for (int64_t i = 0; i < c->n_env; i++) {
            SetEnvironmentVariableA(c->envs[i].key, prev_vals[i]);
            free(prev_vals[i]);
        }
        free(prev_vals);
    }
    free(cmdline);
    CloseHandle(in_r);
    CloseHandle(out_w);
    CloseHandle(err_w);

    if (!ok) {
        CloseHandle(in_w); CloseHandle(out_r); CloseHandle(err_r);
        return pa_proc_make_err("OSError: CreateProcess failed");
    }

    PaWinDrain dout = {out_r, NULL, 0, 0, c->max_output};
    PaWinDrain derr = {err_r, NULL, 0, 0, c->max_output};
    HANDLE t_out = CreateThread(NULL, 0, pa_win_drain_thread, &dout, 0, NULL);
    HANDLE t_err = CreateThread(NULL, 0, pa_win_drain_thread, &derr, 0, NULL);

    if (c->stdin_len > 0 && c->stdin_data) {
        int64_t off = 0;
        while (off < c->stdin_len) {
            DWORD w = 0;
            DWORD chunk = (c->stdin_len - off > 65536) ? 65536 : (DWORD)(c->stdin_len - off);
            if (!WriteFile(in_w, c->stdin_data + off, chunk, &w, NULL) || w == 0) break;
            off += (int64_t)w;
        }
    }
    CloseHandle(in_w);

    DWORD wait_ms = c->timeout_ms > 0 ? (DWORD)c->timeout_ms : INFINITE;
    DWORD wr = WaitForSingleObject(pi.hProcess, wait_ms);
    int timed_out = 0;
    if (wr == WAIT_TIMEOUT) {
        timed_out = 1;
        TerminateProcess(pi.hProcess, 137);
        WaitForSingleObject(pi.hProcess, 2000);
    }
    if (t_out) { WaitForSingleObject(t_out, INFINITE); CloseHandle(t_out); }
    if (t_err) { WaitForSingleObject(t_err, INFINITE); CloseHandle(t_err); }
    CloseHandle(out_r);
    CloseHandle(err_r);

    DWORD ec = 0;
    GetExitCodeProcess(pi.hProcess, &ec);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);

    PaProcResult *r = (PaProcResult *)pa_alloc_checked(1, (int64_t)sizeof(PaProcResult), 0, "process");
    memset(r, 0, sizeof(PaProcResult));
    r->spawned = 1;
    r->timed_out = timed_out;
    r->exit_code = timed_out ? -2 : (int64_t)ec;
    r->stdout_buf = dout.buf;
    r->stdout_len = dout.len;
    r->stderr_buf = derr.buf;
    r->stderr_len = derr.len;
    if (timed_out) r->error_msg = pa_proc_dup("TimeoutError: process exceeded timeout", 38);
    return r;
}

void pa_proc_which(PaVec *out, const char *name, int64_t n) {
    pa_vec_init_empty(out);
    if (!name || n <= 0 || pa_proc_has_nul(name, n)) return;
    char *prog = pa_proc_dup(name, n);
    char found[MAX_PATH];
    DWORD r = SearchPathA(NULL, prog, ".exe", MAX_PATH, found, NULL);
    if (r > 0 && r < MAX_PATH) {
        pa_vec_init_copy(out, found, (int64_t)r);
    }
    free(prog);
}

#endif

int64_t pa_proc_ok(void *h) {
    PaProcResult *r = (PaProcResult *)h;
    return (r && r->spawned && !r->timed_out && r->exit_code == 0) ? 1 : 0;
}

int64_t pa_proc_exit_code(void *h) {
    PaProcResult *r = (PaProcResult *)h;
    return r ? r->exit_code : -1;
}

int64_t pa_proc_timed_out(void *h) {
    PaProcResult *r = (PaProcResult *)h;
    return (r && r->timed_out) ? 1 : 0;
}

void pa_proc_stdout(PaView *out, void *h) {
    PaProcResult *r = (PaProcResult *)h;
    out->p = (r && r->stdout_buf) ? r->stdout_buf : "";
    out->n = (r && r->stdout_buf) ? r->stdout_len : 0;
}

void pa_proc_stderr(PaView *out, void *h) {
    PaProcResult *r = (PaProcResult *)h;
    out->p = (r && r->stderr_buf) ? r->stderr_buf : "";
    out->n = (r && r->stderr_buf) ? r->stderr_len : 0;
}

void pa_proc_error(PaView *out, void *h) {
    PaProcResult *r = (PaProcResult *)h;
    out->p = (r && r->error_msg) ? r->error_msg : "";
    out->n = (r && r->error_msg) ? (int64_t)strlen(r->error_msg) : 0;
}
