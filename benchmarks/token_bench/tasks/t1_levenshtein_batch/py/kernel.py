def levenshtein_bytes(a, b, prev, curr):
    la = len(a)
    lb = len(b)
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
        prev, curr = curr, prev
    return prev[lb]


def levenshtein_batch(query, corpus, offsets, max_dist, out_dists):
    n = len(out_dists)
    if len(offsets) != n + 1:
        return -1
    clen = len(corpus)
    max_b = 0
    for i in range(n):
        start = int(offsets[i])
        end = int(offsets[i + 1])
        if start < 0 or end < start or end > clen:
            return -1
        ln = end - start
        if ln > max_b:
            max_b = ln
    prev = [0] * (max_b + 1)
    curr = [0] * (max_b + 1)
    matches = 0
    mv = memoryview(corpus)
    for i in range(n):
        cand = mv[int(offsets[i]) : int(offsets[i + 1])]
        d = levenshtein_bytes(query, cand, prev, curr)
        out_dists[i] = d
        if d <= max_dist:
            matches += 1
    return matches
