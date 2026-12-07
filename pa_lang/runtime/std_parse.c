/* Priority 2 runtime: Zero-copy JSON tape parser (RFC 8259).
 * CSV parser/writer, JSON writer, json_escape, json_unescape, json_get/i64/f64/bool live in pure Pa.
 */
#include "std_common.h"

static int pa_hex_nibble(uint8_t c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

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

void pa_json_str(PaView *out, void *dp, int64_t tok) {
    PaJsonDoc *d = (PaJsonDoc *)dp;
    if (!d || tok < 0 || tok >= d->tok_len) { out->p = ""; out->n = 0; return; }
    PaJsonTok *t = &d->toks[tok];
    out->p = d->src + t->start;
    out->n = t->len;
}
