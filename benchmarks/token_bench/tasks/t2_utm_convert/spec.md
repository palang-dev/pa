# Task 2: Batch WGS84 Lat/Lon to UTM Projection (`t2_utm_convert`)

Implement a Python-callable function:

```python
utm_batch(
    lats: np.ndarray,         # float64, length n, in [-80.0, 84.0]
    lons: np.ndarray,         # float64, length n, in [-180.0, 180.0]
    out_easting: np.ndarray,  # writable float64, length n
    out_northing: np.ndarray, # writable float64, length n
    out_zones: np.ndarray,    # writable int64, length n
) -> int
```

## Requirements
1. Validate all 5 arrays have equal length `n`; return `-1` if mismatched.
2. Use standard WGS84 Transverse Mercator UTM constants: `R = 6378137.0`, `E = 0.00669438`, `K0 = 0.9996`, `E_P2 = E / (1.0 - E)`, central meridian `((zone - 1) * 6 - 177)` degrees, false easting `500000.0`, and southern hemisphere (`lat < 0.0`) false northing `+10000000.0`.
3. Zone number rules (with longitude normalized into `[-180, 180)`):
   - Norway exception: `56.0 <= lat < 64.0` and `3.0 <= lon < 12.0` -> zone `32`
   - Svalbard exception (`72.0 <= lat <= 84.0` and `lon >= 0.0`): `< 9.0 -> 31`, `< 21.0 -> 33`, `< 33.0 -> 35`, `< 42.0 -> 37`
   - Default: `int((lon + 180.0) / 6.0) + 1`
4. Write results into `out_easting[i]`, `out_northing[i]`, `out_zones[i]` and return `n`.
5. Pure implementation (no third-party geo libraries).
