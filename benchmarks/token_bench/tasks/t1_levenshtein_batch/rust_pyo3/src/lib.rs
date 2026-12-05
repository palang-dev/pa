use pyo3::buffer::PyBuffer;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

fn lev_rolling(a: &[u8], b: &[u8], prev: &mut [i64], curr: &mut [i64]) -> i64 {
    let la = a.len();
    let lb = b.len();
    if la == 0 {
        return lb as i64;
    }
    if lb == 0 {
        return la as i64;
    }
    for j in 0..=lb {
        prev[j] = j as i64;
    }
    for i in 1..=la {
        curr[0] = i as i64;
        let ca = a[i - 1];
        for j in 1..=lb {
            let cost = i64::from(ca != b[j - 1]);
            let d = (prev[j] + 1).min(curr[j - 1] + 1).min(prev[j - 1] + cost);
            curr[j] = d;
        }
        prev[..=lb].copy_from_slice(&curr[..=lb]);
    }
    prev[lb]
}

fn batch_core(
    query: &[u8],
    corpus: &[u8],
    offsets: &[i64],
    max_dist: i64,
    out_dists: &mut [i64],
) -> i64 {
    let n = out_dists.len();
    if offsets.len() != n + 1 {
        return -1;
    }
    let clen = corpus.len() as i64;
    let mut max_b: usize = 0;
    for i in 0..n {
        let start = offsets[i];
        let end = offsets[i + 1];
        if start < 0 || end < start || end > clen {
            return -1;
        }
        let ln = (end - start) as usize;
        if ln > max_b {
            max_b = ln;
        }
    }
    let mut prev = vec![0i64; max_b + 1];
    let mut curr = vec![0i64; max_b + 1];
    let mut matches: i64 = 0;
    for i in 0..n {
        let start = offsets[i] as usize;
        let end = offsets[i + 1] as usize;
        let d = lev_rolling(query, &corpus[start..end], &mut prev, &mut curr);
        out_dists[i] = d;
        if d <= max_dist {
            matches += 1;
        }
    }
    matches
}

// --- PYO3 BINDING ---
#[pyfunction]
fn levenshtein_batch(
    py: Python<'_>,
    query: &[u8],
    corpus: &[u8],
    offsets: PyBuffer<i64>,
    max_dist: i64,
    out_dists: PyBuffer<i64>,
) -> PyResult<i64> {
    if !offsets.is_c_contiguous() || !out_dists.is_c_contiguous() || out_dists.readonly() {
        return Err(PyValueError::new_err("buffers must be C-contiguous and writable"));
    }
    let off_slice = offsets
        .as_slice(py)
        .ok_or_else(|| PyValueError::new_err("non-contiguous offsets"))?;
    let out_slice = out_dists
        .as_mut_slice(py)
        .ok_or_else(|| PyValueError::new_err("non-contiguous out_dists"))?;
    let off_raw: &[i64] = unsafe {
        std::slice::from_raw_parts(off_slice.as_ptr() as *const i64, off_slice.len())
    };
    let out_raw: &mut [i64] = unsafe {
        std::slice::from_raw_parts_mut(out_slice.as_ptr() as *mut i64, out_slice.len())
    };
    Ok(batch_core(query, corpus, off_raw, max_dist, out_raw))
}

#[pymodule]
fn kernel_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(levenshtein_batch, m)?)?;
    Ok(())
}
