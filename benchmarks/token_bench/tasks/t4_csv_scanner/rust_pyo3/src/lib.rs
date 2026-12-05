use pyo3::buffer::PyBuffer;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

fn scan_core(data: &[u8], out_stats: &mut [i64]) -> i64 {
    if out_stats.len() != 5 {
        return -1;
    }
    let n = data.len();
    let (mut rows, mut fields, mut quoted, mut max_len, mut payload, mut cur_len) =
        (0i64, 0i64, 0i64, 0i64, 0i64, 0i64);
    let mut state: u8 = 0;
    let mut row_has_data = false;
    let mut i = 0usize;
    while i < n {
        let mut b = data[i];
        if b == b'\r' && state != 2 {
            if i + 1 < n && data[i + 1] == b'\n' {
                i += 1;
            }
            b = b'\n';
        }
        match state {
            0 => match b {
                b'"' => {
                    state = 2;
                    quoted += 1;
                    row_has_data = true;
                }
                b',' => {
                    fields += 1;
                    row_has_data = true;
                }
                b'\n' => {
                    if row_has_data {
                        fields += 1;
                        rows += 1;
                        row_has_data = false;
                    }
                }
                _ => {
                    state = 1;
                    cur_len = 1;
                    row_has_data = true;
                }
            },
            1 => match b {
                b',' => {
                    fields += 1;
                    payload += cur_len;
                    max_len = max_len.max(cur_len);
                    cur_len = 0;
                    state = 0;
                }
                b'\n' => {
                    fields += 1;
                    payload += cur_len;
                    max_len = max_len.max(cur_len);
                    cur_len = 0;
                    rows += 1;
                    row_has_data = false;
                    state = 0;
                }
                _ => cur_len += 1,
            },
            2 => {
                if b == b'"' {
                    state = 3;
                } else {
                    cur_len += 1;
                }
            }
            _ => match b {
                b'"' => {
                    cur_len += 1;
                    state = 2;
                }
                b',' => {
                    fields += 1;
                    payload += cur_len;
                    max_len = max_len.max(cur_len);
                    cur_len = 0;
                    state = 0;
                }
                b'\n' => {
                    fields += 1;
                    payload += cur_len;
                    max_len = max_len.max(cur_len);
                    cur_len = 0;
                    rows += 1;
                    row_has_data = false;
                    state = 0;
                }
                _ => return -1,
            },
        }
        i += 1;
    }
    if state == 2 {
        return -1;
    }
    if row_has_data {
        fields += 1;
        payload += cur_len;
        max_len = max_len.max(cur_len);
        rows += 1;
    }
    out_stats[0] = rows;
    out_stats[1] = fields;
    out_stats[2] = quoted;
    out_stats[3] = max_len;
    out_stats[4] = payload;
    0
}

// --- PYO3 BINDING ---
#[pyfunction]
fn scan_csv(py: Python<'_>, data: &[u8], out_stats: PyBuffer<i64>) -> PyResult<i64> {
    if !out_stats.is_c_contiguous() || out_stats.readonly() {
        return Err(PyValueError::new_err("out_stats must be C-contiguous and writable"));
    }
    let out_s = out_stats
        .as_mut_slice(py)
        .ok_or_else(|| PyValueError::new_err("out_stats"))?;
    let out_r = unsafe { std::slice::from_raw_parts_mut(out_s.as_ptr() as *mut i64, out_s.len()) };
    Ok(scan_core(data, out_r))
}

#[pymodule]
fn kernel_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_csv, m)?)?;
    Ok(())
}
