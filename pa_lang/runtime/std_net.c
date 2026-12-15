/* Priority 4 runtime: Safe RAII TCP Socket client and Synchronous HTTP/HTTPS client
 * (thin runtime dlopen wrapper over mature libcurl + built-in POSIX/WinSock HTTP/1.1 fallback).
 */
#include "std_common.h"
#ifdef __linux__
#include <sys/epoll.h>
#endif

#ifdef _WIN32
typedef SOCKET pa_sock_t;
#define PA_INVALID_SOCK INVALID_SOCKET
static void pa_net_wsa_init(void) {
    static int done = 0;
    if (!done) {
        WSADATA wsa;
        if (WSAStartup(MAKEWORD(2, 2), &wsa) == 0) done = 1;
    }
}
static void pa_sock_close_fd(pa_sock_t s) { if (s != PA_INVALID_SOCK) closesocket(s); }
#else
typedef int pa_sock_t;
#define PA_INVALID_SOCK (-1)
static void pa_net_wsa_init(void) {}
static void pa_sock_close_fd(pa_sock_t s) { if (s >= 0) close(s); }
#endif

/* ============================================================================
 * TCP Socket Client (RAII TcpStream with connect/read/write timeouts & sandbox)
 * ============================================================================ */

typedef struct {
    pa_sock_t fd;
    int32_t ok;
    char err[256];
} PaTcpStream;

static int pa_set_sock_timeouts(pa_sock_t fd, int64_t timeout_ms) {
    if (timeout_ms <= 0) timeout_ms = 30000;
#ifdef _WIN32
    DWORD tv = (DWORD)timeout_ms;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, (const char *)&tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, (const char *)&tv, sizeof(tv));
#else
    struct timeval tv;
    tv.tv_sec = (time_t)(timeout_ms / 1000);
    tv.tv_usec = (suseconds_t)((timeout_ms % 1000) * 1000);
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
#endif
    return 0;
}

static pa_sock_t pa_tcp_dial(const char *host, int port, int64_t timeout_ms, char *err, size_t err_cap) {
    pa_net_wsa_init();
    if (port <= 0 || port > 65535) {
        snprintf(err, err_cap, "invalid port %d", port);
        return PA_INVALID_SOCK;
    }
    if (pa_policy_check_net(host, port) != 0) {
        snprintf(err, err_cap, "%.240s", g_pa_io_errmsg[0] ? g_pa_io_errmsg : "PermissionError: network access denied");
        return PA_INVALID_SOCK;
    }
    struct addrinfo hints, *res = NULL;
    memset(&hints, 0, sizeof(hints));
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    char port_str[16];
    snprintf(port_str, sizeof(port_str), "%d", port);
    int gai = getaddrinfo(host, port_str, &hints, &res);
    if (gai != 0 || !res) {
        snprintf(err, err_cap, "DNS resolution failed for '%s'", host);
        return PA_INVALID_SOCK;
    }
    pa_sock_t fd = PA_INVALID_SOCK;
    if (timeout_ms <= 0) timeout_ms = 10000;
    for (struct addrinfo *rp = res; rp; rp = rp->ai_next) {
        fd = socket(rp->ai_family, rp->ai_socktype, rp->ai_protocol);
        if (fd == PA_INVALID_SOCK) continue;
#ifndef _WIN32
        int flags = fcntl(fd, F_GETFL, 0);
        if (flags >= 0) fcntl(fd, F_SETFL, flags | O_NONBLOCK);
        int rc = connect(fd, rp->ai_addr, rp->ai_addrlen);
        if (rc < 0 && errno == EINPROGRESS) {
            struct pollfd pfd;
            pfd.fd = fd;
            pfd.events = POLLOUT;
            pfd.revents = 0;
            int pr = poll(&pfd, 1, (int)(timeout_ms > INT_MAX ? INT_MAX : timeout_ms));
            if (pr > 0) {
                int so_err = 0;
                socklen_t slen = sizeof(so_err);
                if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &so_err, &slen) == 0 && so_err == 0) {
                    rc = 0;
                } else {
                    errno = so_err ? so_err : ECONNREFUSED;
                }
            } else if (pr == 0) {
                errno = ETIMEDOUT;
            }
        }
        if (rc == 0) {
            if (flags >= 0) fcntl(fd, F_SETFL, flags);
            pa_set_sock_timeouts(fd, timeout_ms);
            break;
        }
#else
        pa_set_sock_timeouts(fd, timeout_ms);
        if (connect(fd, rp->ai_addr, (int)rp->ai_addrlen) == 0) break;
#endif
        pa_sock_close_fd(fd);
        fd = PA_INVALID_SOCK;
    }
    freeaddrinfo(res);
    if (fd == PA_INVALID_SOCK) {
        snprintf(err, err_cap, "TCP connect failed to %s:%d (%s)", host, port, strerror(errno ? errno : ECONNREFUSED));
    }
    return fd;
}

void *pa_tcp_connect(const char *hp, int64_t hn, int64_t port, int64_t timeout_ms) {
    PaTcpStream *s = (PaTcpStream *)pa_alloc_checked(1, (int64_t)sizeof(PaTcpStream), 0, "tcp_connect");
    memset(s, 0, sizeof(*s));
    s->fd = PA_INVALID_SOCK;
    if (hn <= 0 || hn > 255 || pa_has_nul(hp, hn)) {
        snprintf(s->err, sizeof(s->err), "invalid host name");
        return s;
    }
    char host[256];
    memcpy(host, hp, (size_t)hn);
    host[hn] = 0;
    s->fd = pa_tcp_dial(host, (int)port, timeout_ms, s->err, sizeof(s->err));
    if (s->fd != PA_INVALID_SOCK) s->ok = 1;
    return s;
}

int32_t pa_tcp_ok(void *sp) {
    PaTcpStream *s = (PaTcpStream *)sp;
    return (s && s->ok && s->fd != PA_INVALID_SOCK) ? 1 : 0;
}

void pa_tcp_error(PaView *out, void *sp) {
    PaTcpStream *s = (PaTcpStream *)sp;
    if (!s || !s->err[0]) { out->p = ""; out->n = 0; return; }
    out->p = s->err;
    out->n = (int64_t)strlen(s->err);
}

int64_t pa_tcp_write(void *sp, const uint8_t *p, int64_t n) {
    PaTcpStream *s = (PaTcpStream *)sp;
    if (!s || s->fd == PA_INVALID_SOCK) return -EBADF;
    int64_t sent = 0;
    while (sent < n) {
        int64_t chunk = n - sent;
        if (chunk > (1 << 20)) chunk = (1 << 20);
#ifdef _WIN32
        int r = send(s->fd, (const char *)(p + sent), (int)chunk, 0);
#else
        ssize_t r = send(s->fd, p + sent, (size_t)chunk, MSG_NOSIGNAL);
#endif
        if (r <= 0) {
#ifndef _WIN32
            if (r < 0 && errno == EINTR) continue;
#endif
            snprintf(s->err, sizeof(s->err), "TCP write failed");
            return -1;
        }
        sent += (int64_t)r;
    }
    return sent;
}

void pa_tcp_read(PaVec *out, void *sp, int64_t max_bytes) {
    PaTcpStream *s = (PaTcpStream *)sp;
    if (!s || s->fd == PA_INVALID_SOCK || max_bytes <= 0) {
        pa_vec_init_copy(out, "", 0);
        return;
    }
    if (max_bytes > 64 * 1024 * 1024) max_bytes = 64 * 1024 * 1024;
    uint8_t *buf = (uint8_t *)pa_alloc_checked(max_bytes + 1, 1, 0, "tcp_read");
#ifdef _WIN32
    int r = recv(s->fd, (char *)buf, (int)max_bytes, 0);
#else
    ssize_t r;
    do { r = recv(s->fd, buf, (size_t)max_bytes, 0); } while (r < 0 && errno == EINTR);
#endif
    if (r < 0) {
        free(buf);
        snprintf(s->err, sizeof(s->err), "TCP read failed");
        pa_vec_init_copy(out, "", 0);
        return;
    }
    buf[r] = 0;
    out->p = buf;
    out->n = (int64_t)r;
    out->cap = max_bytes;
}

void pa_tcp_close(void *sp) {
    PaTcpStream *s = (PaTcpStream *)sp;
    if (!s) return;
    if (s->fd != PA_INVALID_SOCK) {
        pa_sock_close_fd(s->fd);
        s->fd = PA_INVALID_SOCK;
    }
    s->ok = 0;
}

void pa_tcp_free(void *sp) {
    if (!sp) return;
    pa_tcp_close(sp);
    free(sp);
}

/* ============================================================================
 * HTTP / HTTPS Client (libcurl dlopen wrapper + built-in HTTP/1.1 fallback)
 * ============================================================================ */

typedef struct {
    int64_t status;
    PaVec body;
    PaVec raw_headers;
    int32_t ok;
    char err[256];
} PaHttpResp;

typedef struct {
    PaHttpResp *resp;
    int64_t max_bytes;
    int overflow;
} PaHttpSink;

static int pa_has_ctl_or_crlf(const char *p, int64_t n) {
    for (int64_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)p[i];
        if (c == '\r' || c == '\n' || c == '\0' || c < 0x20 || c == 0x7F) return 1;
    }
    return 0;
}

static int pa_parse_http_url(const char *u, int64_t un, int *is_https,
                             char *host, size_t hcap, int *port, char *path, size_t pcap,
                             char *err, size_t ecap) {
    if (un <= 0 || pa_has_ctl_or_crlf(u, un)) {
        snprintf(err, ecap, "invalid characters in URL");
        return -1;
    }
    int64_t pos = 0;
    if (un >= 7 && memcmp(u, "http://", 7) == 0) {
        *is_https = 0; *port = 80; pos = 7;
    } else if (un >= 8 && memcmp(u, "https://", 8) == 0) {
        *is_https = 1; *port = 443; pos = 8;
    } else {
        snprintf(err, ecap, "unsupported URL scheme (only http:// and https:// allowed)");
        return -1;
    }
    int64_t auth_end = pos;
    while (auth_end < un && u[auth_end] != '/' && u[auth_end] != '?' && u[auth_end] != '#') auth_end++;
    if (auth_end == pos) { snprintf(err, ecap, "empty host in URL"); return -1; }
    /* Reject userinfo@host credentials smuggling unless cleanly parsed — reject '@' in authority */
    for (int64_t i = pos; i < auth_end; i++) {
        if (u[i] == '@') { snprintf(err, ecap, "embedded URL credentials are not allowed"); return -1; }
    }
    int64_t hstart = pos, hend = auth_end;
    if (u[pos] == '[') {
        hstart = pos + 1;
        int64_t rb = hstart;
        while (rb < auth_end && u[rb] != ']') rb++;
        if (rb >= auth_end) { snprintf(err, ecap, "unclosed IPv6 bracket in URL"); return -1; }
        hend = rb;
        if (rb + 1 < auth_end) {
            if (u[rb + 1] != ':') { snprintf(err, ecap, "malformed port in URL"); return -1; }
            int64_t pv = pa_str_parse_i64(u + rb + 2, auth_end - (rb + 2), 1, -1);
            if (pv <= 0 || pv > 65535) { snprintf(err, ecap, "invalid port in URL"); return -1; }
            *port = (int)pv;
        }
    } else {
        int64_t colon = -1;
        for (int64_t i = pos; i < auth_end; i++) { if (u[i] == ':') { colon = i; break; } }
        if (colon >= 0) {
            hend = colon;
            int64_t pv = pa_str_parse_i64(u + colon + 1, auth_end - (colon + 1), 1, -1);
            if (pv <= 0 || pv > 65535) { snprintf(err, ecap, "invalid port in URL"); return -1; }
            *port = (int)pv;
        }
    }
    size_t hlen = (size_t)(hend - hstart);
    if (hlen == 0 || hlen >= hcap) { snprintf(err, ecap, "invalid host length"); return -1; }
    memcpy(host, u + hstart, hlen);
    host[hlen] = 0;

    int64_t pend = un;
    for (int64_t i = auth_end; i < un; i++) { if (u[i] == '#') { pend = i; break; } }
    if (auth_end == pend) {
        snprintf(path, pcap, "/");
    } else if (u[auth_end] == '?') {
        size_t qlen = (size_t)(pend - auth_end);
        if (qlen + 2 >= pcap) { snprintf(err, ecap, "URL path too long"); return -1; }
        path[0] = '/';
        memcpy(path + 1, u + auth_end, qlen);
        path[qlen + 1] = 0;
    } else {
        size_t plen = (size_t)(pend - auth_end);
        if (plen >= pcap) { snprintf(err, ecap, "URL path too long"); return -1; }
        memcpy(path, u + auth_end, plen);
        path[plen] = 0;
    }
    return 0;
}

/* ---- Runtime dlopen(libcurl) thin wrapper ---- */
typedef void CURL;
typedef struct curl_slist { char *data; struct curl_slist *next; } curl_slist;
typedef CURL *(*fn_curl_easy_init)(void);
typedef int (*fn_curl_easy_setopt)(CURL *, int, ...);
typedef int (*fn_curl_easy_perform)(CURL *);
typedef int (*fn_curl_easy_getinfo)(CURL *, int, ...);
typedef void (*fn_curl_easy_cleanup)(CURL *);
typedef const char *(*fn_curl_easy_strerror)(int);
typedef curl_slist *(*fn_curl_slist_append)(curl_slist *, const char *);
typedef void (*fn_curl_slist_free_all)(curl_slist *);

typedef struct {
    int tried;
    int ok;
    fn_curl_easy_init init;
    fn_curl_easy_setopt setopt;
    fn_curl_easy_perform perform;
    fn_curl_easy_getinfo getinfo;
    fn_curl_easy_cleanup cleanup;
    fn_curl_easy_strerror strerror_fn;
    fn_curl_slist_append slist_append;
    fn_curl_slist_free_all slist_free;
} PaCurlApi;

static PaCurlApi g_curl = {0};

static int pa_load_curl(void) {
    if (g_curl.tried) return g_curl.ok;
    g_curl.tried = 1;
    const char *forced = getenv("PA_HTTP_BACKEND");
    if (forced && strcmp(forced, "socket") == 0) return 0;
#ifdef _WIN32
    HMODULE h = LoadLibraryA("libcurl.dll");
    if (!h) h = LoadLibraryA("libcurl-x64.dll");
    if (!h) return 0;
#define PA_SYM(f, name) g_curl.f = (fn_##name)GetProcAddress(h, #name)
#else
    void *h = NULL;
#ifdef __APPLE__
    const char *cands[] = { "libcurl.4.dylib", "/usr/lib/libcurl.4.dylib", "libcurl.dylib", NULL };
#else
    const char *cands[] = { "libcurl.so.4", "libcurl-gnutls.so.4", "libcurl.so", NULL };
#endif
    for (int i = 0; cands[i] && !h; i++) h = dlopen(cands[i], RTLD_LAZY | RTLD_LOCAL);
    if (!h) return 0;
#define PA_SYM(f, name) g_curl.f = (fn_##name)dlsym(h, #name)
#endif
    PA_SYM(init, curl_easy_init);
    PA_SYM(setopt, curl_easy_setopt);
    PA_SYM(perform, curl_easy_perform);
    PA_SYM(getinfo, curl_easy_getinfo);
    PA_SYM(cleanup, curl_easy_cleanup);
    PA_SYM(strerror_fn, curl_easy_strerror);
    PA_SYM(slist_append, curl_slist_append);
    PA_SYM(slist_free, curl_slist_free_all);
#undef PA_SYM
    g_curl.ok = (g_curl.init && g_curl.setopt && g_curl.perform && g_curl.getinfo && g_curl.cleanup && g_curl.slist_append && g_curl.slist_free) ? 1 : 0;
    return g_curl.ok;
}

static size_t pa_curl_write_cb(char *ptr, size_t size, size_t nmemb, void *userdata) {
    PaHttpSink *sk = (PaHttpSink *)userdata;
    size_t n = size * nmemb;
    if (sk->resp->body.n + (int64_t)n > sk->max_bytes) {
        sk->overflow = 1;
        return 0;
    }
    pa_bytes_append_view(&sk->resp->body, (const uint8_t *)ptr, (int64_t)n);
    return n;
}

static size_t pa_curl_hdr_cb(char *ptr, size_t size, size_t nmemb, void *userdata) {
    PaHttpSink *sk = (PaHttpSink *)userdata;
    size_t n = size * nmemb;
    if (sk->resp->raw_headers.n + (int64_t)n > 65536) return 0;
    pa_bytes_append_view(&sk->resp->raw_headers, (const uint8_t *)ptr, (int64_t)n);
    return n;
}

static int pa_http_via_curl(PaHttpResp *resp, const char *method, const char *url,
                            const char *hdrs, int64_t hdrs_n, const uint8_t *body, int64_t body_n,
                            int64_t timeout_ms, int64_t max_bytes) {
    CURL *c = g_curl.init();
    if (!c) { snprintf(resp->err, sizeof(resp->err), "curl_easy_init failed"); return -1; }
    PaHttpSink sink = { resp, max_bytes, 0 };
    curl_slist *slist = NULL;
    if (hdrs_n > 0) {
        int64_t pos = 0;
        while (pos < hdrs_n) {
            int64_t end = pos;
            while (end < hdrs_n && hdrs[end] != '\n') end++;
            int64_t len = end - pos;
            if (len > 0 && hdrs[pos + len - 1] == '\r') len--;
            if (len > 0) {
                char *line = pa_cstr_dup(hdrs + pos, len);
                slist = g_curl.slist_append(slist, line);
                free(line);
            }
            pos = end < hdrs_n ? end + 1 : end;
        }
    }
    long conn_ms = (long)(timeout_ms < 10000 ? timeout_ms : 10000);
    g_curl.setopt(c, 10002 /* CURLOPT_URL */, url);
    g_curl.setopt(c, 10036 /* CURLOPT_CUSTOMREQUEST */, method);
    g_curl.setopt(c, 20011 /* CURLOPT_WRITEFUNCTION */, pa_curl_write_cb);
    g_curl.setopt(c, 10001 /* CURLOPT_WRITEDATA */, &sink);
    g_curl.setopt(c, 20079 /* CURLOPT_HEADERFUNCTION */, pa_curl_hdr_cb);
    g_curl.setopt(c, 10029 /* CURLOPT_HEADERDATA */, &sink);
    g_curl.setopt(c, 155 /* CURLOPT_TIMEOUT_MS */, (long)timeout_ms);
    g_curl.setopt(c, 156 /* CURLOPT_CONNECTTIMEOUT_MS */, conn_ms);
    g_curl.setopt(c, 99 /* CURLOPT_NOSIGNAL */, 1L);
    g_curl.setopt(c, 64 /* CURLOPT_SSL_VERIFYPEER */, 1L);
    g_curl.setopt(c, 81 /* CURLOPT_SSL_VERIFYHOST */, 2L);
    g_curl.setopt(c, 10018 /* CURLOPT_USERAGENT */, "libpa-http/0.1");
    g_curl.setopt(c, 181 /* CURLOPT_PROTOCOLS */, 3L /* HTTP | HTTPS */);
    g_curl.setopt(c, 182 /* CURLOPT_REDIR_PROTOCOLS */, 3L);
    if (g_pol.sandbox) {
        g_curl.setopt(c, 52 /* CURLOPT_FOLLOWLOCATION */, 0L);
    } else {
        g_curl.setopt(c, 52 /* CURLOPT_FOLLOWLOCATION */, 1L);
        g_curl.setopt(c, 68 /* CURLOPT_MAXREDIRS */, 5L);
    }
    if (slist) g_curl.setopt(c, 10023 /* CURLOPT_HTTPHEADER */, slist);
    if (strcmp(method, "HEAD") == 0) {
        g_curl.setopt(c, 44 /* CURLOPT_NOBODY */, 1L);
    } else if (body_n > 0 || strcmp(method, "POST") == 0 || strcmp(method, "PUT") == 0) {
        g_curl.setopt(c, 10015 /* CURLOPT_POSTFIELDS */, body_n > 0 ? (const char *)body : "");
        g_curl.setopt(c, 30120 /* CURLOPT_POSTFIELDSIZE_LARGE */, (int64_t)body_n);
    }
    int code = g_curl.perform(c);
    if (code == 0) {
        long sc = 0;
        g_curl.getinfo(c, 0x200002 /* CURLINFO_RESPONSE_CODE */, &sc);
        resp->status = (int64_t)sc;
        resp->ok = 1;
    } else if (sink.overflow) {
        snprintf(resp->err, sizeof(resp->err), "response body exceeded max_bytes limit (%lld)", (long long)max_bytes);
    } else {
        const char *em = g_curl.strerror_fn ? g_curl.strerror_fn(code) : "libcurl request failed";
        snprintf(resp->err, sizeof(resp->err), "HTTP error (%d): %s", code, em ? em : "");
    }
    if (slist) g_curl.slist_free(slist);
    g_curl.cleanup(c);
    return code == 0 ? 0 : -1;
}

/* ---- Built-in HTTP/1.1 socket fallback (zero external deps, supports chunked & Content-Length) ---- */
static int pa_ascii_ieq(const char *a, int64_t an, const char *b, int64_t bn) {
    if (an != bn) return 0;
    for (int64_t i = 0; i < an; i++) {
        if (tolower((unsigned char)a[i]) != tolower((unsigned char)b[i])) return 0;
    }
    return 1;
}

static int pa_find_header_value(const char *hdrs, int64_t hn, const char *name, int64_t nn, PaView *out) {
    int64_t pos = 0;
    int found = 0;
    while (pos < hn) {
        int64_t end = pos;
        while (end < hn && hdrs[end] != '\n') end++;
        int64_t line_len = end - pos;
        if (line_len > 0 && hdrs[pos + line_len - 1] == '\r') line_len--;
        int64_t colon = -1;
        for (int64_t i = 0; i < line_len; i++) {
            if (hdrs[pos + i] == ':') { colon = i; break; }
        }
        if (colon > 0 && pa_ascii_ieq(hdrs + pos, colon, name, nn)) {
            int64_t vs = pos + colon + 1;
            int64_t ve = pos + line_len;
            while (vs < ve && (hdrs[vs] == ' ' || hdrs[vs] == '\t')) vs++;
            while (ve > vs && (hdrs[ve - 1] == ' ' || hdrs[ve - 1] == '\t')) ve--;
            out->p = hdrs + vs;
            out->n = ve - vs;
            found = 1;
        }
        pos = end < hn ? end + 1 : end;
    }
    if (!found) { out->p = ""; out->n = 0; }
    return found;
}

static int pa_decode_chunked(const uint8_t *src, int64_t sn, PaVec *out, int64_t max_bytes) {
    int64_t pos = 0;
    while (pos < sn) {
        int64_t crlf = pa_bytes_find(src, sn, (const uint8_t *)"\r\n", 2, pos);
        if (crlf < 0) return -1;
        int64_t chunk_sz = 0;
        int64_t p = pos;
        while (p < crlf && src[p] != ';') {
            int d = pa_hex_nibble(src[p]);
            if (d < 0) { if (src[p] == ' ' || src[p] == '\t') { p++; continue; } return -1; }
            if (chunk_sz > (INT64_MAX >> 4)) return -1;
            chunk_sz = (chunk_sz << 4) | d;
            p++;
        }
        pos = crlf + 2;
        if (chunk_sz == 0) return 0;
        if (pos + chunk_sz + 2 > sn) return -1;
        if (out->n + chunk_sz > max_bytes) return -2;
        pa_bytes_append_view(out, src + pos, chunk_sz);
        pos += chunk_sz + 2;
    }
    return 0;
}

static int pa_http_via_socket(PaHttpResp *resp, const char *method, const char *host, int port,
                              const char *path, const char *hdrs, int64_t hdrs_n,
                              const uint8_t *body, int64_t body_n, int64_t timeout_ms, int64_t max_bytes) {
    pa_sock_t fd = pa_tcp_dial(host, port, timeout_ms, resp->err, sizeof(resp->err));
    if (fd == PA_INVALID_SOCK) return -1;
    PaVec req;
    pa_bytes_new(&req, 512 + hdrs_n + body_n);
    char head[1024];
    int hn = snprintf(head, sizeof(head),
                      "%s %s HTTP/1.1\r\nHost: %s%s%.0d\r\nUser-Agent: libpa-http/0.1\r\nConnection: close\r\n",
                      method, path, host, (port != 80 ? ":" : ""), 0);
    /* Rewrite Host cleanly with port when non-80 */
    if (port != 80) {
        hn = snprintf(head, sizeof(head),
                      "%s %s HTTP/1.1\r\nHost: %s:%d\r\nUser-Agent: libpa-http/0.1\r\nConnection: close\r\n",
                      method, path, host, port);
    } else {
        hn = snprintf(head, sizeof(head),
                      "%s %s HTTP/1.1\r\nHost: %s\r\nUser-Agent: libpa-http/0.1\r\nConnection: close\r\n",
                      method, path, host);
    }
    pa_bytes_append_view(&req, (const uint8_t *)head, hn);
    if (body_n > 0 || strcmp(method, "POST") == 0 || strcmp(method, "PUT") == 0) {
        char cl[64];
        int cln = snprintf(cl, sizeof(cl), "Content-Length: %lld\r\n", (long long)body_n);
        pa_bytes_append_view(&req, (const uint8_t *)cl, cln);
    }
    if (hdrs_n > 0) {
        int64_t pos = 0;
        while (pos < hdrs_n) {
            int64_t end = pos;
            while (end < hdrs_n && hdrs[end] != '\n') end++;
            int64_t len = end - pos;
            if (len > 0 && hdrs[pos + len - 1] == '\r') len--;
            if (len > 0) {
                pa_bytes_append_view(&req, (const uint8_t *)(hdrs + pos), len);
                pa_bytes_append_view(&req, (const uint8_t *)"\r\n", 2);
            }
            pos = end < hdrs_n ? end + 1 : end;
        }
    }
    pa_bytes_append_view(&req, (const uint8_t *)"\r\n", 2);
    if (body_n > 0) pa_bytes_append_view(&req, body, body_n);

    PaTcpStream ts;
    memset(&ts, 0, sizeof(ts));
    ts.fd = fd;
    ts.ok = 1;
    int64_t sent = pa_tcp_write(&ts, (const uint8_t *)req.p, req.n);
    free(req.p);
    if (sent < 0) {
        pa_sock_close_fd(fd);
        snprintf(resp->err, sizeof(resp->err), "HTTP send failed");
        return -1;
    }

    PaVec raw;
    pa_bytes_new(&raw, 4096);
    uint8_t chunk[4096];
    int64_t raw_limit = max_bytes + 65536;
    for (;;) {
#ifdef _WIN32
        int r = recv(fd, (char *)chunk, sizeof(chunk), 0);
#else
        ssize_t r;
        do { r = recv(fd, chunk, sizeof(chunk), 0); } while (r < 0 && errno == EINTR);
#endif
        if (r == 0) break;
        if (r < 0) {
            free(raw.p);
            pa_sock_close_fd(fd);
            snprintf(resp->err, sizeof(resp->err), "HTTP recv failed or timed out");
            return -1;
        }
        if (raw.n + (int64_t)r > raw_limit) {
            free(raw.p);
            pa_sock_close_fd(fd);
            snprintf(resp->err, sizeof(resp->err), "response exceeded max_bytes limit");
            return -1;
        }
        pa_bytes_append_view(&raw, chunk, (int64_t)r);
    }
    pa_sock_close_fd(fd);

    int64_t sep = pa_bytes_find((const uint8_t *)raw.p, raw.n, (const uint8_t *)"\r\n\r\n", 4, 0);
    if (sep < 0) {
        free(raw.p);
        snprintf(resp->err, sizeof(resp->err), "malformed HTTP response (missing header terminator)");
        return -1;
    }
    const char *rp = (const char *)raw.p;
    int64_t line0 = pa_bytes_find((const uint8_t *)rp, sep, (const uint8_t *)"\r\n", 2, 0);
    if (line0 < 0) line0 = sep;
    int64_t sp1 = pa_bytes_find((const uint8_t *)rp, line0, (const uint8_t *)" ", 1, 0);
    if (sp1 < 0 || sp1 + 4 > line0) {
        free(raw.p);
        snprintf(resp->err, sizeof(resp->err), "malformed HTTP status line");
        return -1;
    }
    resp->status = pa_str_parse_i64(rp + sp1 + 1, 3, 1, 0);
    if (line0 + 2 <= sep) {
        pa_bytes_append_view(&resp->raw_headers, (const uint8_t *)(rp + line0 + 2), sep - (line0 + 2));
    }
    const uint8_t *bstart = (const uint8_t *)raw.p + sep + 4;
    int64_t blen = raw.n - (sep + 4);
    PaView te = {0};
    if (pa_find_header_value((const char *)resp->raw_headers.p, resp->raw_headers.n, "transfer-encoding", 17, &te)
            && pa_bytes_find((const uint8_t *)te.p, te.n, (const uint8_t *)"chunked", 7, 0) >= 0) {
        int drc = pa_decode_chunked(bstart, blen, &resp->body, max_bytes);
        free(raw.p);
        if (drc == -2) { snprintf(resp->err, sizeof(resp->err), "response body exceeded max_bytes limit"); return -1; }
        if (drc < 0) { snprintf(resp->err, sizeof(resp->err), "malformed chunked HTTP body"); return -1; }
        resp->ok = 1;
        return 0;
    }
    if (blen > max_bytes) {
        free(raw.p);
        snprintf(resp->err, sizeof(resp->err), "response body exceeded max_bytes limit");
        return -1;
    }
    pa_bytes_append_view(&resp->body, bstart, blen);
    free(raw.p);
    resp->ok = 1;
    return 0;
}

static int pa_validate_headers(const char *hp, int64_t hn, char *err, size_t ecap) {
    if (hn <= 0) return 0;
    int64_t pos = 0;
    while (pos < hn) {
        int64_t end = pos;
        while (end < hn && hp[end] != '\n') end++;
        int64_t len = end - pos;
        if (len > 0 && hp[pos + len - 1] == '\r') {
            snprintf(err, ecap, "CR character forbidden inside HTTP headers (CRLF injection defense)");
            return -1;
        }
        if (len > 0) {
            int has_colon = 0;
            for (int64_t i = 0; i < len; i++) {
                unsigned char c = (unsigned char)hp[pos + i];
                if (c == '\0' || (c < 0x20 && c != '\t') || c == 0x7F) {
                    snprintf(err, ecap, "control character forbidden in HTTP header");
                    return -1;
                }
                if (c == ':') has_colon = 1;
            }
            if (!has_colon) {
                snprintf(err, ecap, "HTTP header line missing ':'");
                return -1;
            }
        }
        pos = end < hn ? end + 1 : end;
    }
    return 0;
}

void *pa_http_request(const char *mp, int64_t mn, const char *up, int64_t un,
                      const char *hp, int64_t hn, const uint8_t *bp, int64_t bn,
                      int64_t timeout_ms, int64_t max_bytes) {
    PaHttpResp *resp = (PaHttpResp *)pa_alloc_checked(1, (int64_t)sizeof(PaHttpResp), 0, "http_request");
    memset(resp, 0, sizeof(*resp));
    pa_bytes_new(&resp->body, 0);
    pa_bytes_new(&resp->raw_headers, 0);
    if (timeout_ms <= 0) timeout_ms = 30000;
    if (max_bytes <= 0) max_bytes = 16 * 1024 * 1024;
    if (mn <= 0 || mn > 15 || pa_has_ctl_or_crlf(mp, mn)) {
        snprintf(resp->err, sizeof(resp->err), "invalid HTTP method");
        return resp;
    }
    for (int64_t i = 0; i < mn; i++) {
        if (!isupper((unsigned char)mp[i])) {
            snprintf(resp->err, sizeof(resp->err), "HTTP method must be uppercase ASCII");
            return resp;
        }
    }
    if (pa_validate_headers(hp, hn, resp->err, sizeof(resp->err)) != 0) return resp;

    int is_https = 0, port = 80;
    char host[256], path[2048];
    if (pa_parse_http_url(up, un, &is_https, host, sizeof(host), &port, path, sizeof(path),
                          resp->err, sizeof(resp->err)) != 0) {
        return resp;
    }
    if (pa_policy_check_net(host, port) != 0) {
        snprintf(resp->err, sizeof(resp->err), "%.240s", g_pa_io_errmsg[0] ? g_pa_io_errmsg : "PermissionError: network access denied");
        return resp;
    }
    char method[16];
    memcpy(method, mp, (size_t)mn);
    method[mn] = 0;
    char *url = pa_cstr_dup(up, un);
    if (pa_load_curl()) {
        pa_http_via_curl(resp, method, url, hp, hn, bp, bn, timeout_ms, max_bytes);
    } else if (!is_https) {
        pa_http_via_socket(resp, method, host, port, path, hp, hn, bp, bn, timeout_ms, max_bytes);
    } else {
        snprintf(resp->err, sizeof(resp->err), "HTTPS requires libcurl (libcurl.so.4 / libcurl.dylib / libcurl.dll)");
    }
    free(url);
    return resp;
}

void pa_http_resp_free(void *rp) {
    if (!rp) return;
    PaHttpResp *r = (PaHttpResp *)rp;
    free(r->body.p);
    free(r->raw_headers.p);
    free(r);
}

int64_t pa_http_status(void *rp) { return rp ? ((PaHttpResp *)rp)->status : 0; }
int32_t pa_http_ok(void *rp) {
    PaHttpResp *r = (PaHttpResp *)rp;
    return (r && r->ok && r->status >= 200 && r->status < 300) ? 1 : 0;
}

void pa_http_body(PaView *out, void *rp) {
    PaHttpResp *r = (PaHttpResp *)rp;
    if (!r || !r->body.p) { out->p = ""; out->n = 0; return; }
    out->p = r->body.p;
    out->n = r->body.n;
}

void pa_http_text(PaView *out, void *rp) {
    pa_http_body(out, rp);
}

void pa_http_header(PaView *out, void *rp, const char *np, int64_t nn) {
    PaHttpResp *r = (PaHttpResp *)rp;
    if (!r || !r->raw_headers.p || nn <= 0) { out->p = ""; out->n = 0; return; }
    pa_find_header_value((const char *)r->raw_headers.p, r->raw_headers.n, np, nn, out);
}

void pa_http_error(PaView *out, void *rp) {
    PaHttpResp *r = (PaHttpResp *)rp;
    if (!r || !r->err[0]) { out->p = ""; out->n = 0; return; }
    out->p = r->err;
    out->n = (int64_t)strlen(r->err);
}

/* ============================================================================
 * Minimal Raw IPv4 TCP Listener / Stream Primitives (dual-backend parity)
 * ============================================================================ */

static int pa_parse_ipv4_be(const char *hp, int64_t hn, uint32_t *out_be) {
    if (hn == 0 || (hn == 7 && memcmp(hp, "0.0.0.0", 7) == 0)) {
        *out_be = 0;
        return 0;
    }
    if (hn == 9 && memcmp(hp, "localhost", 9) == 0) {
        *out_be = htonl(0x7F000001u);
        return 0;
    }
    uint32_t parts[4] = {0, 0, 0, 0};
    int idx = 0;
    int digits = 0;
    for (int64_t i = 0; i < hn; i++) {
        char c = hp[i];
        if (c >= '0' && c <= '9') {
            parts[idx] = parts[idx] * 10u + (uint32_t)(c - '0');
            if (parts[idx] > 255u) return -1;
            digits++;
        } else if (c == '.' && idx < 3 && digits > 0) {
            idx++;
            digits = 0;
        } else {
            return -1;
        }
    }
    if (idx != 3 || digits == 0) return -1;
    uint32_t host_ip = (parts[0] << 24) | (parts[1] << 16) | (parts[2] << 8) | parts[3];
    *out_be = htonl(host_ip);
    return 0;
}

int64_t pa_net_listen(const char *hp, int64_t hn, int64_t port, int64_t backlog) {
    pa_net_wsa_init();
    if (port <= 0 || port > 65535) return -1;
    uint32_t ip_be = 0;
    if (pa_parse_ipv4_be(hp, hn, &ip_be) != 0) return -1;
    pa_sock_t fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd == PA_INVALID_SOCK) return -1;
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, (const char *)&one, sizeof(one));
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)port);
    addr.sin_addr.s_addr = ip_be;
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        pa_sock_close_fd(fd);
        return -1;
    }
    int bl = backlog > 0 ? (int)backlog : 64;
    if (listen(fd, bl) != 0) {
        pa_sock_close_fd(fd);
        return -1;
    }
    return (int64_t)fd;
}

int64_t pa_net_accept(int64_t listen_fd) {
    if (listen_fd < 0) return -1;
    pa_sock_t cfd;
#ifndef _WIN32
    do { cfd = accept((pa_sock_t)listen_fd, NULL, NULL); } while (cfd < 0 && errno == EINTR);
#else
    cfd = accept((pa_sock_t)listen_fd, NULL, NULL);
#endif
    if (cfd != PA_INVALID_SOCK) pa_set_sock_timeouts(cfd, 2000);
    return (cfd == PA_INVALID_SOCK) ? -1 : (int64_t)cfd;
}

int64_t pa_net_connect_v4(const char *hp, int64_t hn, int64_t port) {
    pa_net_wsa_init();
    if (port <= 0 || port > 65535) return -1;
    uint32_t ip_be = 0;
    if (pa_parse_ipv4_be(hp, hn, &ip_be) != 0) return -1;
    pa_sock_t fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd == PA_INVALID_SOCK) return -1;
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)port);
    addr.sin_addr.s_addr = ip_be;
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        pa_sock_close_fd(fd);
        return -1;
    }
    return (int64_t)fd;
}

void pa_net_read(PaVec *out, int64_t fd, int64_t max_bytes) {
    if (fd < 0 || max_bytes <= 0) {
        pa_vec_init_copy(out, "", 0);
        return;
    }
    if (max_bytes > 64 * 1024 * 1024) max_bytes = 64 * 1024 * 1024;
    uint8_t *buf = (uint8_t *)pa_alloc_checked(max_bytes + 1, 1, 0, "net_read");
#ifdef _WIN32
    int r = recv((pa_sock_t)fd, (char *)buf, (int)max_bytes, 0);
#else
    ssize_t r;
    do { r = recv((pa_sock_t)fd, buf, (size_t)max_bytes, 0); } while (r < 0 && errno == EINTR);
#endif
    if (r <= 0) {
        free(buf);
        pa_vec_init_copy(out, "", 0);
        return;
    }
    buf[r] = 0;
    out->p = buf;
    out->n = (int64_t)r;
    out->cap = max_bytes;
}

int64_t pa_net_write(int64_t fd, const uint8_t *p, int64_t n) {
    if (fd < 0) return -1;
    int64_t sent = 0;
    while (sent < n) {
        int64_t chunk = n - sent;
        if (chunk > (1 << 20)) chunk = (1 << 20);
#ifdef _WIN32
        int r = send((pa_sock_t)fd, (const char *)(p + sent), (int)chunk, 0);
#else
        ssize_t r = send((pa_sock_t)fd, p + sent, (size_t)chunk, MSG_NOSIGNAL);
#endif
        if (r <= 0) {
#ifndef _WIN32
            if (r < 0 && errno == EINTR) continue;
#endif
            return -1;
        }
        sent += (int64_t)r;
    }
    return sent;
}

void pa_net_close(int64_t fd) {
    if (fd >= 0) pa_sock_close_fd((pa_sock_t)fd);
}

int64_t pa_net_listen_reuseport(const char *hp, int64_t hn, int64_t port, int64_t backlog) {
    pa_net_wsa_init();
    if (port <= 0 || port > 65535) return -1;
    uint32_t ip_be = 0;
    if (pa_parse_ipv4_be(hp, hn, &ip_be) != 0) return -1;
    pa_sock_t fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd == PA_INVALID_SOCK) return -1;
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, (const char *)&one, sizeof(one));
#ifdef SO_REUSEPORT
    setsockopt(fd, SOL_SOCKET, SO_REUSEPORT, (const char *)&one, sizeof(one));
#endif
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)port);
    addr.sin_addr.s_addr = ip_be;
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        pa_sock_close_fd(fd);
        return -1;
    }
    int bl = backlog > 0 ? (int)backlog : 64;
    if (listen(fd, bl) != 0) {
        pa_sock_close_fd(fd);
        return -1;
    }
    return (int64_t)fd;
}

int64_t pa_net_set_nonblock(int64_t fd, int64_t enabled) {
    if (fd < 0) return -1;
#ifdef _WIN32
    u_long mode = enabled ? 1UL : 0UL;
    return ioctlsocket((pa_sock_t)fd, FIONBIO, &mode) == 0 ? 0 : -1;
#else
    int fl = fcntl((int)fd, F_GETFL, 0);
    if (fl < 0) return -1;
    fl = enabled ? (fl | O_NONBLOCK) : (fl & ~O_NONBLOCK);
    return fcntl((int)fd, F_SETFL, fl) == 0 ? 0 : -1;
#endif
}

int64_t pa_net_epoll_create(void) {
#ifdef __linux__
    int ep = epoll_create1(EPOLL_CLOEXEC);
    return ep >= 0 ? (int64_t)ep : -1;
#else
    return -1;
#endif
}

int64_t pa_net_epoll_ctl(int64_t epfd, int64_t op, int64_t fd, int64_t events, int64_t data) {
#ifdef __linux__
    if (epfd < 0 || fd < 0) return -1;
    struct epoll_event ev;
    memset(&ev, 0, sizeof(ev));
    ev.events = (uint32_t)events;
    ev.data.u64 = (uint64_t)data;
    return epoll_ctl((int)epfd, (int)op, (int)fd, &ev) == 0 ? 0 : -1;
#else
    (void)epfd; (void)op; (void)fd; (void)events; (void)data;
    return -1;
#endif
}

int64_t pa_net_epoll_wait(int64_t epfd, PaVec *out_fds, PaVec *out_events, int64_t max_events, int64_t timeout_ms) {
#ifdef __linux__
    if (epfd < 0 || !out_fds || !out_events) return -1;
    if (max_events <= 0) return 0;
    int64_t n = max_events;
    if (n > out_fds->n) n = out_fds->n;
    if (n > out_events->n) n = out_events->n;
    if (n > 256) n = 256;
    if (n <= 0) return 0;
    struct epoll_event evs[256];
    int r;
    do {
        r = epoll_wait((int)epfd, evs, (int)n, (int)timeout_ms);
    } while (r < 0 && errno == EINTR);
    if (r < 0) return -1;
    int64_t *fd_p = (int64_t *)out_fds->p;
    int64_t *ev_p = (int64_t *)out_events->p;
    for (int i = 0; i < r; i++) {
        fd_p[i] = (int64_t)evs[i].data.u64;
        ev_p[i] = (int64_t)(uint64_t)evs[i].events;
    }
    return (int64_t)r;
#else
    (void)epfd; (void)out_fds; (void)out_events; (void)max_events; (void)timeout_ms;
    return -1;
#endif
}

int64_t pa_net_read_nb(int64_t fd, PaVec *dst, int64_t max_bytes) {
    if (fd < 0 || !dst) return -1;
    if (max_bytes <= 0) return 0;
    if (max_bytes > 3968) max_bytes = 3968;
    uint8_t tmp[3968];
#ifdef _WIN32
    int r = recv((pa_sock_t)fd, (char *)tmp, (int)max_bytes, 0);
    if (r < 0) return WSAGetLastError() == WSAEWOULDBLOCK ? -2 : -1;
#else
    ssize_t r;
    do { r = read((int)fd, tmp, (size_t)max_bytes); } while (r < 0 && errno == EINTR);
    if (r < 0) return (errno == EAGAIN || errno == EWOULDBLOCK) ? -2 : -1;
#endif
    if (r == 0) return 0;
    pa_bytes_append_view(dst, tmp, (int64_t)r);
    return (int64_t)r;
}

int64_t pa_net_write_nb(int64_t fd, const uint8_t *p, int64_t n) {
    if (fd < 0) return -1;
    if (n <= 0) return 0;
#ifdef _WIN32
    int r = send((pa_sock_t)fd, (const char *)p, (int)n, 0);
    if (r < 0) return WSAGetLastError() == WSAEWOULDBLOCK ? -2 : -1;
    return (int64_t)r;
#else
    ssize_t r;
    do { r = send((int)fd, p, (size_t)n, MSG_NOSIGNAL); } while (r < 0 && errno == EINTR);
    if (r < 0) return (errno == EAGAIN || errno == EWOULDBLOCK) ? -2 : -1;
    return (int64_t)r;
#endif
}
