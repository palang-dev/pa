# Task 3: Pure IEEE CRC-32 & FIPS 180-4 SHA-256 (`t3_crc32_sha256`)

Implement a Python-callable function:

```python
hash_payload(
    data: bytes,
    out_sha256: np.ndarray, # writable int64, length 8 (big-endian 32-bit words)
) -> int
```

## Requirements
1. Validate `len(out_sha256) == 8`; return `-1` if invalid.
2. Compute IEEE 802.3 CRC-32 (polynomial `0xEDB88320`, 256-entry lookup table) of `data`.
3. Compute FIPS 180-4 SHA-256 of `data` (pure implementation, no `hashlib`/`zlib`/crypto crates), writing the 8 unsigned 32-bit digest words into `out_sha256[0..8]`.
4. Return the unsigned 32-bit CRC-32 value as an `int`.
