# Task 4: RFC-4180 Quoted CSV Byte State-Machine Scanner (`t4_csv_scanner`)

Implement a Python-callable function:

```python
scan_csv(
    data: bytes,
    out_stats: np.ndarray, # writable int64, length 5
) -> int
```

## Requirements
1. Validate `len(out_stats) == 5`; return `-1` if invalid.
2. Empty input (`len(data) == 0`): write `[0, 0, 0, 0, 0]` to `out_stats` and return `0`.
3. Scan `data` byte-by-byte as RFC-4180 CSV supporting:
   - unquoted fields delimited by `,` (44), `\n` (10), or `\r\n` (13, 10); bare `\r` outside quotes also ends a row
   - quoted fields starting with `"` (34), allowing embedded `,`, `\r`, `\n`, and escaped `""` (counts as 1 payload byte)
   - empty fields (e.g. `1,,\r\n` has 1 row and 3 fields; trailing empty line at EOF adds 0 rows)
   - optional final newline at EOF (if the last line has data without trailing newline, it still counts as a row)
4. Return `-1` on an unclosed quoted field at EOF or an unexpected byte immediately following a closing quote (anything other than `,`, `\r`, `\n`).
5. On success, write `[rows, fields, quoted_fields, max_field_len, payload_bytes]` into `out_stats` and return `0`.
6. Pure implementation (no `csv` stdlib / external CSV crates).
