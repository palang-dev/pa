# Task 5: O(N) Monotonic-Deque Sliding Window Min/Max/Mean (`t5_sliding_window`)

Implement a Python-callable function:

```python
rolling_stats(
    data: np.ndarray,     # float64, length n
    window: int,          # window size w (1 <= w <= n)
    out_min: np.ndarray,  # writable float64, length n - w + 1
    out_max: np.ndarray,  # writable float64, length n - w + 1
    out_mean: np.ndarray, # writable float64, length n - w + 1
) -> int
```

## Requirements
1. Validate `window >= 1`, `len(data) >= window`, and `len(out_min) == len(out_max) == len(out_mean) == len(data) - window + 1`; return `-1` if invalid.
2. Compute sliding-window minimum, maximum, and arithmetic mean for every window `data[k : k + window]` in **O(N)** time using monotonic index deques and a running window sum.
3. Write results into `out_min`, `out_max`, `out_mean` and return `len(data) - window + 1`.
4. Pure implementation (no NumPy/SciPy rolling helpers or external crates).
