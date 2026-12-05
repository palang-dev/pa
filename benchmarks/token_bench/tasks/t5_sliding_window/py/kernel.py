def rolling_stats(data, window, out_min, out_max, out_mean):
    n = len(data)
    if window < 1 or n < window:
        return -1
    out_len = n - window + 1
    if len(out_min) != out_len or len(out_max) != out_len or len(out_mean) != out_len:
        return -1
    min_dq = [0] * n
    max_dq = [0] * n
    min_h = 0
    min_t = 0
    max_h = 0
    max_t = 0
    wsum = 0.0
    inv_w = 1.0 / float(window)
    for i in range(n):
        v = float(data[i])
        wsum += v
        if i >= window:
            wsum -= float(data[i - window])
            drop = i - window
            if min_h < min_t and min_dq[min_h] <= drop:
                min_h += 1
            if max_h < max_t and max_dq[max_h] <= drop:
                max_h += 1
        while min_h < min_t and float(data[min_dq[min_t - 1]]) >= v:
            min_t -= 1
        min_dq[min_t] = i
        min_t += 1
        while max_h < max_t and float(data[max_dq[max_t - 1]]) <= v:
            max_t -= 1
        max_dq[max_t] = i
        max_t += 1
        if i >= window - 1:
            k = i - window + 1
            out_min[k] = data[min_dq[min_h]]
            out_max[k] = data[max_dq[max_h]]
            out_mean[k] = wsum * inv_w
    return out_len
