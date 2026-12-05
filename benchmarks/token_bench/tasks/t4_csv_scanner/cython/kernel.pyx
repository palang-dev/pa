# cython: language_level=3, boundscheck=False, wraparound=False, cdivision=True
from libc.stdint cimport int64_t, uint8_t


def scan_csv(const uint8_t[::1] data, int64_t[::1] out_stats):
    if out_stats.shape[0] != 5:
        return -1
    cdef Py_ssize_t n = data.shape[0]
    cdef int64_t rows = 0, fields = 0, quoted = 0, max_len = 0, payload = 0, cur_len = 0
    cdef int state = 0, row_has_data = 0, err = 0
    cdef Py_ssize_t i = 0
    cdef uint8_t b
    with nogil:
        while i < n:
            b = data[i]
            if b == 13 and state != 2:
                if i + 1 < n and data[i + 1] == 10:
                    i += 1
                b = 10
            if state == 0:
                if b == 34:
                    state = 2
                    quoted += 1
                    row_has_data = 1
                elif b == 44:
                    fields += 1
                    row_has_data = 1
                elif b == 10:
                    if row_has_data:
                        fields += 1
                        rows += 1
                        row_has_data = 0
                else:
                    state = 1
                    cur_len = 1
                    row_has_data = 1
            elif state == 1:
                if b == 44:
                    fields += 1
                    payload += cur_len
                    if cur_len > max_len:
                        max_len = cur_len
                    cur_len = 0
                    state = 0
                elif b == 10:
                    fields += 1
                    payload += cur_len
                    if cur_len > max_len:
                        max_len = cur_len
                    cur_len = 0
                    rows += 1
                    row_has_data = 0
                    state = 0
                else:
                    cur_len += 1
            elif state == 2:
                if b == 34:
                    state = 3
                else:
                    cur_len += 1
            else:
                if b == 34:
                    cur_len += 1
                    state = 2
                elif b == 44:
                    fields += 1
                    payload += cur_len
                    if cur_len > max_len:
                        max_len = cur_len
                    cur_len = 0
                    state = 0
                elif b == 10:
                    fields += 1
                    payload += cur_len
                    if cur_len > max_len:
                        max_len = cur_len
                    cur_len = 0
                    rows += 1
                    row_has_data = 0
                    state = 0
                else:
                    err = 1
                    break
            i += 1
        if err == 0 and state == 2:
            err = 1
        elif err == 0 and row_has_data:
            fields += 1
            payload += cur_len
            if cur_len > max_len:
                max_len = cur_len
            rows += 1
    if err != 0:
        return -1
    out_stats[0] = rows
    out_stats[1] = fields
    out_stats[2] = quoted
    out_stats[3] = max_len
    out_stats[4] = payload
    return 0
