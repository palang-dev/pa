# cython: language_level=3, boundscheck=False, wraparound=False, cdivision=True
from libc.stdlib cimport malloc, free
from libc.stdint cimport int64_t, uint8_t


cdef inline int64_t lev_rolling(
    const uint8_t* a, Py_ssize_t la,
    const uint8_t* b, Py_ssize_t lb,
    int64_t* prev, int64_t* curr,
) noexcept nogil:
    cdef Py_ssize_t i, j
    cdef uint8_t ca
    cdef int64_t cost, d, ins, sub
    cdef int64_t* tmp
    if la == 0:
        return lb
    if lb == 0:
        return la
    for j in range(lb + 1):
        prev[j] = j
    for i in range(1, la + 1):
        curr[0] = i
        ca = a[i - 1]
        for j in range(1, lb + 1):
            cost = 0 if ca == b[j - 1] else 1
            d = prev[j] + 1
            ins = curr[j - 1] + 1
            sub = prev[j - 1] + cost
            if ins < d:
                d = ins
            if sub < d:
                d = sub
            curr[j] = d
        tmp = prev
        prev = curr
        curr = tmp
    return prev[lb]


def levenshtein_batch(
    const uint8_t[::1] query,
    const uint8_t[::1] corpus,
    const int64_t[::1] offsets,
    int64_t max_dist,
    int64_t[::1] out_dists,
):
    cdef Py_ssize_t n = out_dists.shape[0]
    cdef Py_ssize_t clen = corpus.shape[0]
    cdef Py_ssize_t qlen = query.shape[0]
    if offsets.shape[0] != n + 1:
        return -1
    cdef Py_ssize_t i, max_b = 0
    cdef int64_t start, end, ln, d, matches = 0
    for i in range(n):
        start = offsets[i]
        end = offsets[i + 1]
        if start < 0 or end < start or end > clen:
            return -1
        ln = end - start
        if ln > max_b:
            max_b = ln
    cdef int64_t* prev = <int64_t*>malloc((max_b + 1) * sizeof(int64_t))
    cdef int64_t* curr = <int64_t*>malloc((max_b + 1) * sizeof(int64_t))
    if prev == NULL or curr == NULL:
        free(prev)
        free(curr)
        raise MemoryError()
    cdef const uint8_t* qptr = &query[0] if qlen > 0 else NULL
    cdef const uint8_t* cptr = &corpus[0] if clen > 0 else NULL
    try:
        with nogil:
            for i in range(n):
                start = offsets[i]
                end = offsets[i + 1]
                d = lev_rolling(qptr, qlen, cptr + start, end - start, prev, curr)
                out_dists[i] = d
                if d <= max_dist:
                    matches += 1
    finally:
        free(prev)
        free(curr)
    return matches
