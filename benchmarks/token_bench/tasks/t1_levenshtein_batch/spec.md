# Task 1: Batch Levenshtein Distance & Threshold Filter (`t1_levenshtein_batch`)

Implement a Python-callable function:

```python
levenshtein_batch(
    query: bytes,
    corpus: bytes,
    offsets: np.ndarray,   # int64, length n + 1 (CSR offsets into corpus)
    max_dist: int,
    out_dists: np.ndarray, # writable int64, length n
) -> int
```

## Requirements
1. Validate `len(offsets) == len(out_dists) + 1`; return `-1` if invalid.
2. For each candidate `i in 0..n-1`, validate `0 <= offsets[i] <= offsets[i + 1] <= len(corpus)`; return `-1` if invalid.
3. Compute the exact byte-level Levenshtein edit distance between `query` and `corpus[offsets[i]:offsets[i+1]]` using O(min/rolling) two-row DP and write it into `out_dists[i]`.
4. Return the count of candidates with `out_dists[i] <= max_dist`.
5. No third-party algorithm libraries (pure implementation).
