# Rust + PyO3 Fast Cheatsheet (Static Prefix)

## Workflow (No Overthinking)
Draft flat, idiomatic Rust + PyO3 0.24 directly on pass 1—do NOT over-analyze edge cases before compiling. On repairs, emit ONLY minimal SEARCH/REPLACE patches (no full rewrites).

## Cargo.toml (PyO3 0.24 pre-cached)
```toml
[package]
name = "kernel_pkg"
version = "0.1.0"
edition = "2021"
[lib]
name = "kernel_rs"
crate-type = ["cdylib"]
[dependencies]
pyo3 = { version = "0.24", features = ["extension-module"] }
```

## Zero-Copy PyO3 0.24 Buffer Rules
- Accept Python `bytes` directly as `&[u8]`.
- Accept NumPy/memoryview via `pyo3::buffer::PyBuffer<T>` (no `numpy` crate needed):
  - Validate `buf.is_c_contiguous()` (and `!buf.readonly()` for outputs).
  - Borrow via `let s = buf.as_slice(py)` / `buf.as_mut_slice(py)` (`&[ReadOnlyCell<T>]`), then cast to `&[T]` / `&mut [T]` with `unsafe { std::slice::from_raw_parts(s.as_ptr() as *const T, s.len()) }` (or `from_raw_parts_mut`) so lifetimes stay tied to `py: Python<'_>`.
- Performance: put hot compute in pure `fn core(...)` on `&[T]` / `&mut [T]`; pre-allocate scratch `Vec` once outside inner loops (never allocate per-item); use `#[derive(Copy, Clone)]` structs and `wrapping_add`/`wrapping_mul`/`rem_euclid` where needed.
- Module: `#[pymodule] fn kernel_rs(m: &Bound<'_, PyModule>) -> PyResult<()> { m.add_function(wrap_pyfunction!(f, m)?)?; Ok(()) }`.
