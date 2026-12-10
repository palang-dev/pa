"""Tests for zero-copy row-level CSV helpers (`csv_find_col`, `csv_row_str`, `csv_row_i64`)."""
from __future__ import annotations

import subprocess
from pathlib import Path

from pa_lang.build import compile_pa


def test_csv_find_col_and_row_helpers(tmp_path: Path) -> None:
    src = tmp_path / "csv_helpers.pa"
    src.write_text(
        '''from libpa.csv import csv_find_col, csv_row_i64, csv_row_str

def main() -> int:
    hdr = 'id, "cust_id", amount, margin_pct\\r'
    print(csv_find_col(hdr, "id", 44))
    print(csv_find_col(hdr, "cust_id", 44))
    print(csv_find_col(hdr, "amount", 44))
    print(csv_find_col(hdr, "margin_pct", 44))
    print(csv_find_col(hdr, "nonexistent", 44))
    row = "101,C-42, -5500, 12\\r"
    print(csv_row_str(row, 1, 44))
    print(csv_row_i64(row, 2, 44))
    print(csv_row_i64(row, 3, 44))
    trow = "2026-12-10\\tclient\\tdelay alert"
    print(csv_row_str(trow, 1, 9))
    print(csv_row_str(trow, 2, 9))
    return 0
''',
        encoding="utf-8",
    )
    exe = tmp_path / "csv_helpers"
    compile_pa(str(src), out=str(exe), mode="prod")
    out = subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout.strip().splitlines()
    assert out == ["0", "1", "2", "3", "-1", "C-42", "-5500", "12", "client", "delay alert"]
