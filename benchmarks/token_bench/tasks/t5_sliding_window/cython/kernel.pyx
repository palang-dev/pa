# cython: language_level=3, boundscheck=False, wraparound=False, cdivision=True
from libc.stdint cimport int64_t
from libc.stdlib cimport malloc, free


def rolling_stats(
    const double[::1] data,
    int64_t window,
    double[::1] out_min,
    double[::1] out_max,
    double[::1] out_mean,
):
    cdef Py_ssize_t n = data.shape[0]
    if window < 1 or n < window:
        return -1
    cdef Py_ssize_t out_len = n - window + 1
    if out_min.shape[0] != out_len or out_max.shape[0] != out_len or out_mean.shape[0] != out_len:
        return -1
    cdef Py_ssize_t* min_dq = <Py_ssize_t*>malloc(n * sizeof(Py_ssize_t))
    cdef Py_ssize_t* max_dq = <Py_ssize_t*>malloc(n * sizeof(Py_ssize_t))
    if min_dq == NULL or max_dq == NULL:
        free(min_dq)
        free(max_dq)
        raise MemoryError()
    cdef Py_ssize_t i, k, drop, min_h = 0, min_t = 0, max_h = 0, max_t = 0
    cdef double v, wsum = 0.0, inv_w = 1.0 / <double>window
    try:
        with nogil:
            for i in range(n):
                v = data[i]
                wsum += v
                if i >= window:
                    drop = i - window
                    wsum -= data[drop]
                    if min_h < min_t and min_dq[min_h] <= drop:
                        min_h += 1
                    if max_h < max_t and max_dq[max_h] <= drop:
                        max_h += 1
                while min_h < min_t and data[min_dq[min_t - 1]] >= v:
                    min_t -= 1
                min_dq[min_t] = i
                min_t += 1
                while max_h < max_t and data[max_dq[max_t - 1]] <= v:
                    max_t -= 1
                max_dq[max_t] = i
                max_t += 1
                if i >= window - 1:
                    k = i - window + 1
                    out_min[k] = data[min_dq[min_h]]
                    out_max[k] = data[max_dq[max_h]]
                    out_mean[k] = wsum * inv_w
    finally:
        free(min_dq)
        free(max_dq)
    return out_len
