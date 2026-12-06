/* Priority 2 runtime: Zero-copy JSON tape parser (RFC 8259) and Zero-copy RFC 4180 CSV parser. */
#include "std_common.h"

/* ============================================================================
 * Zero-Copy JSON Tape Parser (RFC 8259, O(1) array/object child indexing)
 * ============================================================================ */

enum {
    PA_JSON_NULL = 0,
    PA_JSON_BOOL = 1,
    PA_JSON_NUMBER = 2,
    PA_JSON_STRING = 3,
    PA_JSON_ARRAY = 4,
    PA_JSON_OBJECT = 5
};

#define PA_JSON_MAX_DEPTH 256

typedef struct {
    int32_t type;
    int32_t flags;       /* bit 0: string has backslash escapes */
    int64_t start;       /* offset in src */
    int64_t len;         /* byte len in src */
    int64_t child_off;   /* index into doc->children */
    int64_t count;       /* elements (array) or key-value pairs (object; 2*count entries in children) */
} PaJsonTok;

typedef struct {
    const char *src;
    int64_t src_len;
    PaJsonTok *toks;
    int64_t tok_len;
    int64_t tok_cap;
    int64_t *children;
    int64_t ch_len;
    int64_t ch_cap;
    int32_t ok;
    char err[256];
} PaJsonDoc;

typedef struct {
    PaJsonDoc *doc;
    const char *p;
    int64_t n;
    int64_t pos;
    int depth;
} PaJsonParser;

static void pa_json_set_err(PaJsonParser *jp, const char *msg) {
    if (!jp->doc->ok) return;
    jp->doc->ok = 0;
    snprintf(jp->doc->err, sizeof(jp->doc->err), "%s at byte %lld", msg, (long long)jp->pos);
}

static int64_t pa_json_push_tok(PaJsonDoc *d, int32_t type, int64_t start, int64_t len, int32_t flags) {
    if (d->tok_len >= d->tok_cap) {
        int64_t nc = d->tok_cap == 0 ? 32 : d->tok_cap * 2;
        d->toks = (PaJsonTok *)pa_realloc_checked(d->toks, nc, (int64_t)sizeof(PaJsonTok), 0, "json_parse");
        d->tok_cap = nc;
    }
    int64_t id = d->tok_len++;
    d->toks[id].type = type;
    d->toks[id].flags = flags;
    d->toks[id].start = start;
    d->toks[id].len = len;
    d->toks[id].child_off = 0;
    d->toks[id].count = 0;
    return id;
}

static int64_t pa_json_reserve_children(PaJsonDoc *d, const int64_t *items, int64_t count) {
    if (count <= 0) return 0;
    if (d->ch_len + count > d->ch_cap) {
        int64_t nc = d->ch_cap == 0 ? 32 : d->ch_cap * 2;
        while (nc < d->ch_len + count) nc *= 2;
        d->children = (int64_t *)pa_realloc_checked(d->children, nc, (int64_t)sizeof(int64_t), 0, "json_parse");
        d->ch_cap = nc;
    }
    int64_t off = d->ch_len;
    memcpy(d->children + off, items, (size_t)count * sizeof(int64_t));
    d->ch_len += count;
    return off;
}

static void pa_json_skip_ws(PaJsonParser *jp) {
    while (jp->pos < jp->n) {
        char c = jp->p[jp->pos];
        if (c == ' ' || c == '\t' || c == '\r' || c == '\n') jp->pos++;
        else break;
    }
}

static int64_t pa_json_parse_value(PaJsonParser *jp);

static int64_t pa_json_parse_string(PaJsonParser *jp) {
    if (jp->pos >= jp->n || jp->p[jp->pos] != '"') {
        pa_json_set_err(jp, "expected '\"'");
        return -1;
    }
    jp->pos++;
    int64_t start = jp->pos;
    int32_t flags = 0;
    while (jp->pos < jp->n) {
        unsigned char c = (unsigned char)jp->p[jp->pos];
        if (c == '"') {
            int64_t len = jp->pos - start;
            jp->pos++;
            return pa_json_push_tok(jp->doc, PA_JSON_STRING, start, len, flags);
        }
        if (c < 0x20) {
            pa_json_set_err(jp, "unescaped control character in string");
            return -1;
        }
        if (c == '\\') {
            flags |= 1;
            jp->pos++;
            if (jp->pos >= jp->n) {
                pa_json_set_err(jp, "unterminated escape sequence");
                return -1;
            }
            char esc = jp->p[jp->pos++];
            if (esc == '"' || esc == '\\' || esc == '/' || esc == 'b' || esc == 'f' || esc == 'n' || esc == 'r' || esc == 't') {
                continue;
            }
            if (esc == 'u') {
                if (jp->pos + 4 > jp->n) {
                    pa_json_set_err(jp, "incomplete \\uXXXX escape");
                    return -1;
                }
                for (int k = 0; k < 4; k++) {
                    if (pa_hex_nibble((uint8_t)jp->p[jp->pos + k]) < 0) {
                        pa_json_set_err(jp, "invalid hex digit in \\uXXXX escape");
                        return -1;
                    }
                }
                jp->pos += 4;
                continue;
            }
            pa_json_set_err(jp, "invalid escape character");
            return -1;
        }
        jp->pos++;
    }
    pa_json_set_err(jp, "unterminated string");
    return -1;
}

static int64_t pa_json_parse_number(PaJsonParser *jp) {
    int64_t start = jp->pos;
    if (jp->pos < jp->n && jp->p[jp->pos] == '-') jp->pos++;
    if (jp->pos >= jp->n || !isdigit((unsigned char)jp->p[jp->pos])) {
        pa_json_set_err(jp, "invalid number");
        return -1;
    }
    if (jp->p[jp->pos] == '0') {
        jp->pos++;
    } else {
        while (jp->pos < jp->n && isdigit((unsigned char)jp->p[jp->pos])) jp->pos++;
    }
    if (jp->pos < jp->n && jp->p[jp->pos] == '.') {
        jp->pos++;
        if (jp->pos >= jp->n || !isdigit((unsigned char)jp->p[jp->pos])) {
            pa_json_set_err(jp, "expected digit after decimal point");
            return -1;
        }
        while (jp->pos < jp->n && isdigit((unsigned char)jp->p[jp->pos])) jp->pos++;
    }
    if (jp->pos < jp->n && (jp->p[jp->pos] == 'e' || jp->p[jp->pos] == 'E')) {
        jp->pos++;
        if (jp->pos < jp->n && (jp->p[jp->pos] == '+' || jp->p[jp->pos] == '-')) jp->pos++;
        if (jp->pos >= jp->n || !isdigit((unsigned char)jp->p[jp->pos])) {
            pa_json_set_err(jp, "expected digit in exponent");
            return -1;
        }
        while (jp->pos < jp->n && isdigit((unsigned char)jp->p[jp->pos])) jp->pos++;
    }
    return pa_json_push_tok(jp->doc, PA_JSON_NUMBER, start, jp->pos - start, 0);
}

static int64_t pa_json_parse_array(PaJsonParser *jp) {
    if (++jp->depth > PA_JSON_MAX_DEPTH) {
        pa_json_set_err(jp, "maximum JSON nesting depth exceeded");
        return -1;
    }
    int64_t start = jp->pos++;
    int64_t arr_id = pa_json_push_tok(jp->doc, PA_JSON_ARRAY, start, 0, 0);
    pa_json_skip_ws(jp);
    if (jp->pos < jp->n && jp->p[jp->pos] == ']') {
        jp->pos++;
        jp->doc->toks[arr_id].len = jp->pos - start;
        jp->depth--;
        return arr_id;
    }
    int64_t stack_buf[16];
    int64_t *items = stack_buf;
    int64_t cap = 16, cnt = 0;
    for (;;) {
        pa_json_skip_ws(jp);
        int64_t child = pa_json_parse_value(jp);
        if (child < 0) { if (items != stack_buf) free(items); jp->depth--; return -1; }
        if (cnt >= cap) {
            int64_t nc = cap * 2;
            int64_t *nb = (int64_t *)pa_alloc_checked(nc, (int64_t)sizeof(int64_t), 0, "json_parse");
            memcpy(nb, items, (size_t)cnt * sizeof(int64_t));
            if (items != stack_buf) free(items);
            items = nb; cap = nc;
        }
        items[cnt++] = child;
        pa_json_skip_ws(jp);
        if (jp->pos < jp->n && jp->p[jp->pos] == ',') { jp->pos++; continue; }
        if (jp->pos < jp->n && jp->p[jp->pos] == ']') { jp->pos++; break; }
        pa_json_set_err(jp, "expected ',' or ']' in array");
        if (items != stack_buf) free(items);
        jp->depth--;
        return -1;
    }
    int64_t off = pa_json_reserve_children(jp->doc, items, cnt);
    if (items != stack_buf) free(items);
    jp->doc->toks[arr_id].len = jp->pos - start;
    jp->doc->toks[arr_id].child_off = off;
    jp->doc->toks[arr_id].count = cnt;
    jp->depth--;
    return arr_id;
}

static int64_t pa_json_parse_object(PaJsonParser *jp) {
    if (++jp->depth > PA_JSON_MAX_DEPTH) {
        pa_json_set_err(jp, "maximum JSON nesting depth exceeded");
        return -1;
    }
    int64_t start = jp->pos++;
    int64_t obj_id = pa_json_push_tok(jp->doc, PA_JSON_OBJECT, start, 0, 0);
    pa_json_skip_ws(jp);
    if (jp->pos < jp->n && jp->p[jp->pos] == '}') {
        jp->pos++;
        jp->doc->toks[obj_id].len = jp->pos - start;
        jp->depth--;
        return obj_id;
    }
    int64_t stack_buf[32];
    int64_t *items = stack_buf;
    int64_t cap = 32, cnt = 0;
    for (;;) {
        pa_json_skip_ws(jp);
        int64_t k = pa_json_parse_string(jp);
        if (k < 0) { if (items != stack_buf) free(items); jp->depth--; return -1; }
        pa_json_skip_ws(jp);
        if (jp->pos >= jp->n || jp->p[jp->pos] != ':') {
            pa_json_set_err(jp, "expected ':' after object key");
            if (items != stack_buf) free(items);
            jp->depth--;
            return -1;
        }
        jp->pos++;
        pa_json_skip_ws(jp);
        int64_t v = pa_json_parse_value(jp);
        if (v < 0) { if (items != stack_buf) free(items); jp->depth--; return -1; }
        if (cnt + 2 > cap) {
            int64_t nc = cap * 2;
            int64_t *nb = (int64_t *)pa_alloc_checked(nc, (int64_t)sizeof(int64_t), 0, "json_parse");
            memcpy(nb, items, (size_t)cnt * sizeof(int64_t));
            if (items != stack_buf) free(items);
            items = nb; cap = nc;
        }
        items[cnt++] = k;
        items[cnt++] = v;
        pa_json_skip_ws(jp);
        if (jp->pos < jp->n && jp->p[jp->pos] == ',') { jp->pos++; continue; }
        if (jp->pos < jp->n && jp->p[jp->pos] == '}') { jp->pos++; break; }
        pa_json_set_err(jp, "expected ',' or '}' in object");
        if (items != stack_buf) free(items);
        jp->depth--;
        return -1;
    }
    int64_t off = pa_json_reserve_children(jp->doc, items, cnt);
    if (items != stack_buf) free(items);
    jp->doc->toks[obj_id].len = jp->pos - start;
    jp->doc->toks[obj_id].child_off = off;
    jp->doc->toks[obj_id].count = cnt / 2;
    jp->depth--;
    return obj_id;
}

static int64_t pa_json_parse_value(PaJsonParser *jp) {
    pa_json_skip_ws(jp);
    if (jp->pos >= jp->n) {
        pa_json_set_err(jp, "unexpected end of JSON input");
        return -1;
    }
    char c = jp->p[jp->pos];
    if (c == '{') return pa_json_parse_object(jp);
    if (c == '[') return pa_json_parse_array(jp);
    if (c == '"') return pa_json_parse_string(jp);
    if (c == '-' || isdigit((unsigned char)c)) return pa_json_parse_number(jp);
    if (c == 't' && jp->pos + 4 <= jp->n && memcmp(jp->p + jp->pos, "true", 4) == 0) {
        int64_t id = pa_json_push_tok(jp->doc, PA_JSON_BOOL, jp->pos, 4, 1);
        jp->pos += 4;
        return id;
    }
    if (c == 'f' && jp->pos + 5 <= jp->n && memcmp(jp->p + jp->pos, "false", 5) == 0) {
        int64_t id = pa_json_push_tok(jp->doc, PA_JSON_BOOL, jp->pos, 5, 0);
        jp->pos += 5;
        return id;
    }
    if (c == 'n' && jp->pos + 4 <= jp->n && memcmp(jp->p + jp->pos, "null", 4) == 0) {
        int64_t id = pa_json_push_tok(jp->doc, PA_JSON_NULL, jp->pos, 4, 0);
        jp->pos += 4;
        return id;
    }
    pa_json_set_err(jp, "unexpected character in JSON");
    return -1;
}

void *pa_json_parse(const char *p, int64_t n) {
    PaJsonDoc *d = (PaJsonDoc *)pa_alloc_checked(1, (int64_t)sizeof(PaJsonDoc), 0, "json_parse");
    memset(d, 0, sizeof(*d));
    d->src = p;
    d->src_len = n;
    d->ok = 1;
    PaJsonParser jp = { d, p, n, 0, 0 };
    if (pa_json_parse_value(&jp) >= 0) {
        pa_json_skip_ws(&jp);
        if (jp.pos != jp.n) {
            pa_json_set_err(&jp, "trailing characters after JSON value");
        }
    }
    return d;
}

void pa_json_free(void *dp) {
    if (!dp) return;
    PaJsonDoc *d = (PaJsonDoc *)dp;
    free(d->toks);
    free(d->children);
    free(d);
}

int32_t pa_json_ok(void *dp) { return dp ? ((PaJsonDoc *)dp)->ok : 0; }

void pa_json_error(PaView *out, void *dp) {
    PaJsonDoc *d = (PaJsonDoc *)dp;
    if (!d || d->ok) { out->p = ""; out->n = 0; return; }
    out->p = d->err;
    out->n = (int64_t)strlen(d->err);
}

int64_t pa_json_root(void *dp) {
    PaJsonDoc *d = (PaJsonDoc *)dp;
    return (d && d->ok && d->tok_len > 0) ? 0 : -1;
}

int64_t pa_json_type(void *dp, int64_t tok) {
    PaJsonDoc *d = (PaJsonDoc *)dp;
    if (!d || tok < 0 || tok >= d->tok_len) return -1;
    return d->toks[tok].type;
}

int64_t pa_json_len(void *dp, int64_t tok) {
    PaJsonDoc *d = (PaJsonDoc *)dp;
    if (!d || tok < 0 || tok >= d->tok_len) return 0;
    PaJsonTok *t = &d->toks[tok];
    if (t->type == PA_JSON_ARRAY || t->type == PA_JSON_OBJECT) return t->count;
    if (t->type == PA_JSON_STRING) return t->len;
    return 0;
}

int64_t pa_json_at(void *dp, int64_t arr, int64_t idx) {
    PaJsonDoc *d = (PaJsonDoc *)dp;
    if (!d || arr < 0 || arr >= d->tok_len) return -1;
    PaJsonTok *t = &d->toks[arr];
    if (t->type != PA_JSON_ARRAY || idx < 0 || idx >= t->count) return -1;
    return d->children[t->child_off + idx];
}

void pa_json_key_at(PaView *out, void *dp, int64_t obj, int64_t idx) {
    PaJsonDoc *d = (PaJsonDoc *)dp;
    if (!d || obj < 0 || obj >= d->tok_len) { out->p = ""; out->n = 0; return; }
    PaJsonTok *t = &d->toks[obj];
    if (t->type != PA_JSON_OBJECT || idx < 0 || idx >= t->count) { out->p = ""; out->n = 0; return; }
    PaJsonTok *kt = &d->toks[d->children[t->child_off + idx * 2]];
    out->p = d->src + kt->start;
    out->n = kt->len;
}

int64_t pa_json_val_at(void *dp, int64_t obj, int64_t idx) {
    PaJsonDoc *d = (PaJsonDoc *)dp;
    if (!d || obj < 0 || obj >= d->tok_len) return -1;
    PaJsonTok *t = &d->toks[obj];
    if (t->type != PA_JSON_OBJECT || idx < 0 || idx >= t->count) return -1;
    return d->children[t->child_off + idx * 2 + 1];
}

static void pa_utf8_encode_cp(PaVec *out, uint32_t cp) {
    uint8_t buf[4];
    int64_t n = 0;
    if (cp <= 0x7F) {
        buf[0] = (uint8_t)cp; n = 1;
    } else if (cp <= 0x7FF) {
        buf[0] = (uint8_t)(0xC0 | (cp >> 6));
        buf[1] = (uint8_t)(0x80 | (cp & 0x3F));
        n = 2;
    } else if (cp <= 0xFFFF) {
        buf[0] = (uint8_t)(0xE0 | (cp >> 12));
        buf[1] = (uint8_t)(0x80 | ((cp >> 6) & 0x3F));
        buf[2] = (uint8_t)(0x80 | (cp & 0x3F));
        n = 3;
    } else {
        buf[0] = (uint8_t)(0xF0 | (cp >> 18));
        buf[1] = (uint8_t)(0x80 | ((cp >> 12) & 0x3F));
        buf[2] = (uint8_t)(0x80 | ((cp >> 6) & 0x3F));
        buf[3] = (uint8_t)(0x80 | (cp & 0x3F));
        n = 4;
    }
    pa_bytes_append_view(out, buf, n);
}

static uint32_t pa_hex4(const char *p) {
    return ((uint32_t)pa_hex_nibble((uint8_t)p[0]) << 12)
         | ((uint32_t)pa_hex_nibble((uint8_t)p[1]) << 8)
         | ((uint32_t)pa_hex_nibble((uint8_t)p[2]) << 4)
         | ((uint32_t)pa_hex_nibble((uint8_t)p[3]));
}

void pa_json_unescape(PaVec *out, void *dp, int64_t tok) {
    PaJsonDoc *d = (PaJsonDoc *)dp;
    if (!d || tok < 0 || tok >= d->tok_len || d->toks[tok].type != PA_JSON_STRING) {
        pa_vec_init_copy(out, "", 0);
        return;
    }
    PaJsonTok *t = &d->toks[tok];
    const char *s = d->src + t->start;
    if ((t->flags & 1) == 0) {
        pa_vec_init_copy(out, s, t->len);
        return;
    }
    pa_bytes_new(out, t->len);
    for (int64_t i = 0; i < t->len; i++) {
        if (s[i] != '\\') {
            uint8_t ch = (uint8_t)s[i];
            pa_bytes_append_view(out, &ch, 1);
            continue;
        }
        i++;
        if (i >= t->len) break;
        uint8_t ch = 0;
        switch (s[i]) {
            case '"': ch = '"'; pa_bytes_append_view(out, &ch, 1); break;
            case '\\': ch = '\\'; pa_bytes_append_view(out, &ch, 1); break;
            case '/': ch = '/'; pa_bytes_append_view(out, &ch, 1); break;
            case 'b': ch = '\b'; pa_bytes_append_view(out, &ch, 1); break;
            case 'f': ch = '\f'; pa_bytes_append_view(out, &ch, 1); break;
            case 'n': ch = '\n'; pa_bytes_append_view(out, &ch, 1); break;
            case 'r': ch = '\r'; pa_bytes_append_view(out, &ch, 1); break;
            case 't': ch = '\t'; pa_bytes_append_view(out, &ch, 1); break;
            case 'u':
                if (i + 4 < t->len) {
                    uint32_t cp = pa_hex4(s + i + 1);
                    i += 4;
                    if (cp >= 0xD800 && cp <= 0xDBFF && i + 6 < t->len && s[i + 1] == '\\' && s[i + 2] == 'u') {
                        uint32_t lo = pa_hex4(s + i + 3);
                        if (lo >= 0xDC00 && lo <= 0xDFFF) {
                            cp = 0x10000 + (((cp - 0xD800) << 10) | (lo - 0xDC00));
                            i += 6;
                        }
                    }
                    pa_utf8_encode_cp(out, cp);
                }
                break;
            default:
                ch = (uint8_t)s[i];
                pa_bytes_append_view(out, &ch, 1);
                break;
        }
    }
}

int64_t pa_json_get(void *dp, int64_t obj, const char *kp, int64_t kn) {
    PaJsonDoc *d = (PaJsonDoc *)dp;
    if (!d || obj < 0 || obj >= d->tok_len) return -1;
    PaJsonTok *t = &d->toks[obj];
    if (t->type != PA_JSON_OBJECT) return -1;
    for (int64_t i = 0; i < t->count; i++) {
        int64_t kid = d->children[t->child_off + i * 2];
        PaJsonTok *kt = &d->toks[kid];
        if ((kt->flags & 1) == 0) {
            if (kt->len == kn && (kn == 0 || memcmp(d->src + kt->start, kp, (size_t)kn) == 0)) {
                return d->children[t->child_off + i * 2 + 1];
            }
        } else {
            PaVec tmp;
            pa_json_unescape(&tmp, d, kid);
            int match = (tmp.n == kn && (kn == 0 || memcmp(tmp.p, kp, (size_t)kn) == 0));
            free(tmp.p);
            if (match) return d->children[t->child_off + i * 2 + 1];
        }
    }
    return -1;
}

void pa_json_str(PaView *out, void *dp, int64_t tok) {
    PaJsonDoc *d = (PaJsonDoc *)dp;
    if (!d || tok < 0 || tok >= d->tok_len) { out->p = ""; out->n = 0; return; }
    PaJsonTok *t = &d->toks[tok];
    out->p = d->src + t->start;
    out->n = t->len;
}

int64_t pa_json_i64(void *dp, int64_t tok) {
    PaJsonDoc *d = (PaJsonDoc *)dp;
    if (!d || tok < 0 || tok >= d->tok_len || d->toks[tok].type != PA_JSON_NUMBER) return 0;
    PaJsonTok *t = &d->toks[tok];
    return pa_str_parse_i64(d->src + t->start, t->len, 1, 0);
}

double pa_json_f64(void *dp, int64_t tok) {
    PaJsonDoc *d = (PaJsonDoc *)dp;
    if (!d || tok < 0 || tok >= d->tok_len || d->toks[tok].type != PA_JSON_NUMBER) return 0.0;
    PaJsonTok *t = &d->toks[tok];
    return pa_str_parse_f64(d->src + t->start, t->len, 1, 0.0);
}

int32_t pa_json_bool(void *dp, int64_t tok) {
    PaJsonDoc *d = (PaJsonDoc *)dp;
    if (!d || tok < 0 || tok >= d->tok_len || d->toks[tok].type != PA_JSON_BOOL) return 0;
    return d->toks[tok].flags ? 1 : 0;
}

void pa_json_escape(PaVec *out, const char *p, int64_t n) {
    pa_bytes_new(out, n + 4);
    uint8_t q = '"';
    pa_bytes_append_view(out, &q, 1);
    for (int64_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)p[i];
        if (c == '"') pa_bytes_append_view(out, (const uint8_t *)"\\\"", 2);
        else if (c == '\\') pa_bytes_append_view(out, (const uint8_t *)"\\\\", 2);
        else if (c == '\b') pa_bytes_append_view(out, (const uint8_t *)"\\b", 2);
        else if (c == '\f') pa_bytes_append_view(out, (const uint8_t *)"\\f", 2);
        else if (c == '\n') pa_bytes_append_view(out, (const uint8_t *)"\\n", 2);
        else if (c == '\r') pa_bytes_append_view(out, (const uint8_t *)"\\r", 2);
        else if (c == '\t') pa_bytes_append_view(out, (const uint8_t *)"\\t", 2);
        else if (c < 0x20) {
            char u[8];
            int un = snprintf(u, sizeof(u), "\\u%04x", (unsigned)c);
            pa_bytes_append_view(out, (const uint8_t *)u, un);
        } else {
            pa_bytes_append_view(out, &c, 1);
        }
    }
    pa_bytes_append_view(out, &q, 1);
}

/* ============================================================================
 * Zero-Copy RFC 4180 CSV Parser
 * ============================================================================ */

typedef struct {
    int64_t start;
    int64_t len;
    int32_t quoted;
} PaCsvField;

typedef struct {
    const char *src;
    int64_t src_len;
    PaCsvField *fields;
    int64_t field_len;
    int64_t field_cap;
    int64_t *row_offs;
    int64_t row_count;
    int64_t row_cap;
} PaCsvDoc;

static void pa_csv_push_field(PaCsvDoc *d, int64_t start, int64_t len, int32_t quoted) {
    if (d->field_len >= d->field_cap) {
        int64_t nc = d->field_cap == 0 ? 32 : d->field_cap * 2;
        d->fields = (PaCsvField *)pa_realloc_checked(d->fields, nc, (int64_t)sizeof(PaCsvField), 0, "csv_parse");
        d->field_cap = nc;
    }
    d->fields[d->field_len].start = start;
    d->fields[d->field_len].len = len;
    d->fields[d->field_len].quoted = quoted;
    d->field_len++;
}

static void pa_csv_push_row_end(PaCsvDoc *d) {
    if (d->row_count + 2 > d->row_cap) {
        int64_t nc = d->row_cap == 0 ? 16 : d->row_cap * 2;
        d->row_offs = (int64_t *)pa_realloc_checked(d->row_offs, nc, (int64_t)sizeof(int64_t), 0, "csv_parse");
        if (d->row_cap == 0) d->row_offs[0] = 0;
        d->row_cap = nc;
    }
    d->row_count++;
    d->row_offs[d->row_count] = d->field_len;
}

void *pa_csv_parse(const char *p, int64_t n, int64_t delim) {
    PaCsvDoc *d = (PaCsvDoc *)pa_alloc_checked(1, (int64_t)sizeof(PaCsvDoc), 0, "csv_parse");
    memset(d, 0, sizeof(*d));
    d->src = p;
    d->src_len = n;
    char sep = (delim > 0 && delim < 128) ? (char)delim : ',';
    int64_t pos = 0;
    while (pos < n) {
        int64_t row_start_fields = d->field_len;
        for (;;) {
            if (pos < n && p[pos] == '"') {
                pos++;
                int64_t fstart = pos;
                int32_t has_dq = 0;
                while (pos < n) {
                    if (p[pos] == '"') {
                        if (pos + 1 < n && p[pos + 1] == '"') {
                            has_dq = 1;
                            pos += 2;
                            continue;
                        }
                        break;
                    }
                    pos++;
                }
                int64_t flen = pos - fstart;
                if (pos < n && p[pos] == '"') pos++;
                pa_csv_push_field(d, fstart, flen, has_dq ? 2 : 1);
                while (pos < n && p[pos] != sep && p[pos] != '\n' && p[pos] != '\r') pos++;
            } else {
                int64_t fstart = pos;
                while (pos < n && p[pos] != sep && p[pos] != '\n' && p[pos] != '\r') pos++;
                pa_csv_push_field(d, fstart, pos - fstart, 0);
            }
            if (pos < n && p[pos] == sep) {
                pos++;
                continue;
            }
            if (pos < n && p[pos] == '\r') pos++;
            if (pos < n && p[pos] == '\n') pos++;
            break;
        }
        if (d->field_len > row_start_fields) {
            pa_csv_push_row_end(d);
        }
    }
    return d;
}

void pa_csv_free(void *dp) {
    if (!dp) return;
    PaCsvDoc *d = (PaCsvDoc *)dp;
    free(d->fields);
    free(d->row_offs);
    free(d);
}

int64_t pa_csv_rows(void *dp) { return dp ? ((PaCsvDoc *)dp)->row_count : 0; }

int64_t pa_csv_cols(void *dp, int64_t row) {
    PaCsvDoc *d = (PaCsvDoc *)dp;
    if (!d || row < 0 || row >= d->row_count) return 0;
    return d->row_offs[row + 1] - d->row_offs[row];
}

static PaCsvField *pa_csv_get_field(PaCsvDoc *d, int64_t row, int64_t col) {
    if (!d || row < 0 || row >= d->row_count) return NULL;
    int64_t r0 = d->row_offs[row];
    int64_t r1 = d->row_offs[row + 1];
    if (col < 0 || col >= r1 - r0) return NULL;
    return &d->fields[r0 + col];
}

void pa_csv_field(PaView *out, void *dp, int64_t row, int64_t col) {
    PaCsvDoc *d = (PaCsvDoc *)dp;
    PaCsvField *f = pa_csv_get_field(d, row, col);
    if (!f) { out->p = ""; out->n = 0; return; }
    out->p = d->src + f->start;
    out->n = f->len;
}

void pa_csv_field_unescape(PaVec *out, void *dp, int64_t row, int64_t col) {
    PaCsvDoc *d = (PaCsvDoc *)dp;
    PaCsvField *f = pa_csv_get_field(d, row, col);
    if (!f) { pa_vec_init_copy(out, "", 0); return; }
    const char *s = d->src + f->start;
    if (f->quoted < 2) {
        pa_vec_init_copy(out, s, f->len);
        return;
    }
    pa_bytes_new(out, f->len);
    for (int64_t i = 0; i < f->len; i++) {
        uint8_t c = (uint8_t)s[i];
        pa_bytes_append_view(out, &c, 1);
        if (c == '"' && i + 1 < f->len && s[i + 1] == '"') i++;
    }
}

int64_t pa_csv_field_i64(void *dp, int64_t row, int64_t col) {
    PaCsvDoc *d = (PaCsvDoc *)dp;
    PaCsvField *f = pa_csv_get_field(d, row, col);
    if (!f) return 0;
    return pa_str_parse_i64(d->src + f->start, f->len, 1, 0);
}

double pa_csv_field_f64(void *dp, int64_t row, int64_t col) {
    PaCsvDoc *d = (PaCsvDoc *)dp;
    PaCsvField *f = pa_csv_get_field(d, row, col);
    if (!f) return 0.0;
    return pa_str_parse_f64(d->src + f->start, f->len, 1, 0.0);
}

/* ============================================================================
 * RAII RFC 8259 JSON Writer (JsonWriter)
 * ============================================================================ */

#define PA_JW_MAX_DEPTH 128

typedef struct {
    PaStrBuf sb;
    uint8_t kind[PA_JW_MAX_DEPTH];      /* 0 = array, 1 = object */
    uint8_t has_item[PA_JW_MAX_DEPTH];
    int32_t depth;
    int32_t expect_val;                 /* 1 right after jw_key inside object */
} PaJsonWriter;

static void pa_jw_write_escaped(PaStrBuf *sb, const char *p, int64_t n) {
    static const char hex[] = "0123456789abcdef";
    pa_sb_append_ch(sb, '"');
    for (int64_t i = 0; i < n; i++) {
        uint8_t c = (uint8_t)p[i];
        switch (c) {
            case '"':  pa_sb_append_raw(sb, "\\\"", 2); break;
            case '\\': pa_sb_append_raw(sb, "\\\\", 2); break;
            case '\b': pa_sb_append_raw(sb, "\\b", 2); break;
            case '\f': pa_sb_append_raw(sb, "\\f", 2); break;
            case '\n': pa_sb_append_raw(sb, "\\n", 2); break;
            case '\r': pa_sb_append_raw(sb, "\\r", 2); break;
            case '\t': pa_sb_append_raw(sb, "\\t", 2); break;
            default:
                if (c < 0x20) {
                    char esc[6] = {'\\', 'u', '0', '0', hex[(c >> 4) & 0xF], hex[c & 0xF]};
                    pa_sb_append_raw(sb, esc, 6);
                } else {
                    pa_sb_append_ch(sb, (char)c);
                }
                break;
        }
    }
    pa_sb_append_ch(sb, '"');
}

static void pa_jw_before_value(PaJsonWriter *w) {
    if (w->depth > 0) {
        int top = w->depth - 1;
        if (w->kind[top] == 1) {
            if (!w->expect_val) {
                pa_rt_fault("ValueError", "JsonWriter: object value written without preceding key", 0, "JsonWriter");
            }
            w->expect_val = 0;
        } else {
            if (w->has_item[top]) pa_sb_append_ch(&w->sb, ',');
            w->has_item[top] = 1;
        }
    }
}

void *pa_jw_new(int64_t cap) {
    if (cap < 0) cap = 0;
    PaJsonWriter *w = (PaJsonWriter *)pa_alloc_checked(1, (int64_t)sizeof(PaJsonWriter), 0, "jw_new");
    memset(w, 0, sizeof(*w));
    w->sb.cap = cap > 0 ? cap : 128;
    w->sb.p = (char *)pa_alloc_checked(w->sb.cap + 1, 1, 0, "jw_new");
    w->sb.p[0] = 0;
    return w;
}

void pa_jw_free(void *wp) {
    if (!wp) return;
    PaJsonWriter *w = (PaJsonWriter *)wp;
    free(w->sb.p);
    free(w);
}

void pa_jw_reset(void *wp) {
    if (!wp) return;
    PaJsonWriter *w = (PaJsonWriter *)wp;
    w->sb.n = 0;
    if (w->sb.p) w->sb.p[0] = 0;
    w->depth = 0;
    w->expect_val = 0;
}

void pa_jw_begin_obj(void *wp) {
    PaJsonWriter *w = (PaJsonWriter *)wp;
    if (!w) return;
    pa_jw_before_value(w);
    if (w->depth >= PA_JW_MAX_DEPTH) pa_rt_fault("ValueError", "JsonWriter: nesting depth limit exceeded", 0, "jw_begin_obj");
    w->kind[w->depth] = 1;
    w->has_item[w->depth] = 0;
    w->depth++;
    pa_sb_append_ch(&w->sb, '{');
}

void pa_jw_end_obj(void *wp) {
    PaJsonWriter *w = (PaJsonWriter *)wp;
    if (!w) return;
    if (w->depth <= 0 || w->kind[w->depth - 1] != 1 || w->expect_val) {
        pa_rt_fault("ValueError", "JsonWriter: mismatched end_obj", 0, "jw_end_obj");
    }
    w->depth--;
    pa_sb_append_ch(&w->sb, '}');
}

void pa_jw_begin_arr(void *wp) {
    PaJsonWriter *w = (PaJsonWriter *)wp;
    if (!w) return;
    pa_jw_before_value(w);
    if (w->depth >= PA_JW_MAX_DEPTH) pa_rt_fault("ValueError", "JsonWriter: nesting depth limit exceeded", 0, "jw_begin_arr");
    w->kind[w->depth] = 0;
    w->has_item[w->depth] = 0;
    w->depth++;
    pa_sb_append_ch(&w->sb, '[');
}

void pa_jw_end_arr(void *wp) {
    PaJsonWriter *w = (PaJsonWriter *)wp;
    if (!w) return;
    if (w->depth <= 0 || w->kind[w->depth - 1] != 0) {
        pa_rt_fault("ValueError", "JsonWriter: mismatched end_arr", 0, "jw_end_arr");
    }
    w->depth--;
    pa_sb_append_ch(&w->sb, ']');
}

void pa_jw_key(void *wp, const char *kp, int64_t kn) {
    PaJsonWriter *w = (PaJsonWriter *)wp;
    if (!w) return;
    if (w->depth <= 0 || w->kind[w->depth - 1] != 1 || w->expect_val) {
        pa_rt_fault("ValueError", "JsonWriter: jw_key called outside object or awaiting value", 0, "jw_key");
    }
    int top = w->depth - 1;
    if (w->has_item[top]) pa_sb_append_ch(&w->sb, ',');
    w->has_item[top] = 1;
    pa_jw_write_escaped(&w->sb, kp, kn);
    pa_sb_append_ch(&w->sb, ':');
    w->expect_val = 1;
}

void pa_jw_str(void *wp, const char *vp, int64_t vn) {
    PaJsonWriter *w = (PaJsonWriter *)wp;
    if (!w) return;
    pa_jw_before_value(w);
    pa_jw_write_escaped(&w->sb, vp, vn);
}

void pa_jw_i64(void *wp, int64_t v) {
    PaJsonWriter *w = (PaJsonWriter *)wp;
    if (!w) return;
    pa_jw_before_value(w);
    char tmp[32];
    int n = snprintf(tmp, sizeof(tmp), "%" PRId64, v);
    if (n > 0) pa_sb_append_raw(&w->sb, tmp, (int64_t)n);
}

void pa_jw_f64(void *wp, double v) {
    PaJsonWriter *w = (PaJsonWriter *)wp;
    if (!w) return;
    pa_jw_before_value(w);
    if (!isfinite(v)) {
        pa_sb_append_raw(&w->sb, "null", 4);
        return;
    }
    char tmp[64];
    pa_format_f64(v, tmp, sizeof(tmp));
    pa_sb_append_raw(&w->sb, tmp, (int64_t)strlen(tmp));
}

void pa_jw_bool(void *wp, int32_t v) {
    PaJsonWriter *w = (PaJsonWriter *)wp;
    if (!w) return;
    pa_jw_before_value(w);
    if (v) pa_sb_append_raw(&w->sb, "true", 4);
    else pa_sb_append_raw(&w->sb, "false", 5);
}

void pa_jw_null(void *wp) {
    PaJsonWriter *w = (PaJsonWriter *)wp;
    if (!w) return;
    pa_jw_before_value(w);
    pa_sb_append_raw(&w->sb, "null", 4);
}

void pa_jw_view(PaView *out, void *wp) {
    PaJsonWriter *w = (PaJsonWriter *)wp;
    if (!w || !w->sb.p) { out->p = ""; out->n = 0; return; }
    out->p = w->sb.p;
    out->n = w->sb.n;
}

void pa_jw_to_str(PaVec *out, void *wp) {
    PaJsonWriter *w = (PaJsonWriter *)wp;
    if (!w || !w->sb.p || w->sb.n <= 0) { pa_vec_init_copy(out, "", 0); return; }
    pa_vec_init_copy(out, w->sb.p, w->sb.n);
}

/* ============================================================================
 * RAII RFC 4180 CSV Writer (CsvWriter)
 * ============================================================================ */

typedef struct {
    PaStrBuf sb;
    char delim;
    int64_t col;
} PaCsvWriter;

void *pa_cw_new(int64_t delim) {
    PaCsvWriter *w = (PaCsvWriter *)pa_alloc_checked(1, (int64_t)sizeof(PaCsvWriter), 0, "cw_new");
    memset(w, 0, sizeof(*w));
    w->delim = (delim > 0 && delim < 128) ? (char)delim : ',';
    w->sb.cap = 128;
    w->sb.p = (char *)pa_alloc_checked(w->sb.cap + 1, 1, 0, "cw_new");
    w->sb.p[0] = 0;
    return w;
}

void pa_cw_free(void *wp) {
    if (!wp) return;
    PaCsvWriter *w = (PaCsvWriter *)wp;
    free(w->sb.p);
    free(w);
}

void pa_cw_reset(void *wp) {
    if (!wp) return;
    PaCsvWriter *w = (PaCsvWriter *)wp;
    w->sb.n = 0;
    if (w->sb.p) w->sb.p[0] = 0;
    w->col = 0;
}

void pa_cw_field(void *wp, const char *p, int64_t n) {
    PaCsvWriter *w = (PaCsvWriter *)wp;
    if (!w) return;
    if (w->col > 0) pa_sb_append_ch(&w->sb, w->delim);
    w->col++;
    int needs_quote = 0;
    for (int64_t i = 0; i < n; i++) {
        char c = p[i];
        if (c == w->delim || c == '"' || c == '\n' || c == '\r') { needs_quote = 1; break; }
    }
    if (!needs_quote) {
        pa_sb_append_raw(&w->sb, p, n);
        return;
    }
    pa_sb_append_ch(&w->sb, '"');
    for (int64_t i = 0; i < n; i++) {
        if (p[i] == '"') pa_sb_append_raw(&w->sb, "\"\"", 2);
        else pa_sb_append_ch(&w->sb, p[i]);
    }
    pa_sb_append_ch(&w->sb, '"');
}

void pa_cw_i64(void *wp, int64_t v) {
    PaCsvWriter *w = (PaCsvWriter *)wp;
    if (!w) return;
    if (w->col > 0) pa_sb_append_ch(&w->sb, w->delim);
    w->col++;
    char tmp[32];
    int n = snprintf(tmp, sizeof(tmp), "%" PRId64, v);
    if (n > 0) pa_sb_append_raw(&w->sb, tmp, (int64_t)n);
}

void pa_cw_f64(void *wp, double v) {
    PaCsvWriter *w = (PaCsvWriter *)wp;
    if (!w) return;
    if (w->col > 0) pa_sb_append_ch(&w->sb, w->delim);
    w->col++;
    char tmp[64];
    pa_format_f64(v, tmp, sizeof(tmp));
    pa_sb_append_raw(&w->sb, tmp, (int64_t)strlen(tmp));
}

void pa_cw_end_row(void *wp) {
    PaCsvWriter *w = (PaCsvWriter *)wp;
    if (!w) return;
    pa_sb_append_ch(&w->sb, '\n');
    w->col = 0;
}

void pa_cw_view(PaView *out, void *wp) {
    PaCsvWriter *w = (PaCsvWriter *)wp;
    if (!w || !w->sb.p) { out->p = ""; out->n = 0; return; }
    out->p = w->sb.p;
    out->n = w->sb.n;
}

void pa_cw_to_str(PaVec *out, void *wp) {
    PaCsvWriter *w = (PaCsvWriter *)wp;
    if (!w || !w->sb.p || w->sb.n <= 0) { pa_vec_init_copy(out, "", 0); return; }
    pa_vec_init_copy(out, w->sb.p, w->sb.n);
}
