use pyo3::buffer::PyBuffer;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

fn rolling_core(
    data: &[f64],
    window: i64,
    out_min: &mut [f64],
    out_max: &mut [f64],
    out_mean: &mut [f64],
) -> i64 {
    let n = data.len();
    if window < 1 || (n as i64) < window {
        return -1;
    }
    let w = window as usize;
    let out_len = n - w + 1;
    if out_min.len() != out_len || out_max.len() != out_len || out_mean.len() != out_len {
        return -1;
    }
    let mut min_dq = vec![0usize; n];
    let mut max_dq = vec![0usize; n];
    let (mut min_h, mut min_t, mut max_h, mut max_t) = (0usize, 0usize, 0usize, 0usize);
    let mut wsum = 0.0f64;
    let inv_w = 1.0 / (w as f64);
    for i in 0..n {
        let v = data[i];
        wsum += v;
        if i >= w {
            let drop = i - w;
            wsum -= data[drop];
            if min_h < min_t && min_dq[min_h] <= drop {
                min_h += 1;
            }
            if max_h < max_t && max_dq[max_h] <= drop {
                max_h += 1;
            }
        }
        while min_h < min_t && data[min_dq[min_t - 1]] >= v {
            min_t -= 1;
        }
        min_dq[min_t] = i;
        min_t += 1;
        while max_h < max_t && data[max_dq[max_t - 1]] <= v {
            max_t -= 1;
        }
        max_dq[max_t] = i;
        max_t += 1;
        if i >= w - 1 {
            let k = i - w + 1;
            out_min[k] = data[min_dq[min_h]];
            out_max[k] = data[max_dq[max_h]];
            out_mean[k] = wsum * inv_w;
        }
    }
    out_len as i64
}

// --- PYO3 BINDING ---
#[pyfunction]
fn rolling_stats(
    py: Python<'_>,
    data: PyBuffer<f64>,
    window: i64,
    out_min: PyBuffer<f64>,
    out_max: PyBuffer<f64>,
    out_mean: PyBuffer<f64>,
) -> PyResult<i64> {
    if !data.is_c_contiguous()
        || !out_min.is_c_contiguous()
        || !out_max.is_c_contiguous()
        || !out_mean.is_c_contiguous()
        || out_min.readonly()
        || out_max.readonly()
        || out_mean.readonly()
    {
        return Err(PyValueError::new_err("buffers must be C-contiguous and writable"));
    }
    let d_s = data.as_slice(py).ok_or_else(|| PyValueError::new_err("data"))?;
    let omin_s = out_min.as_mut_slice(py).ok_or_else(|| PyValueError::new_err("out_min"))?;
    let omax_s = out_max.as_mut_slice(py).ok_or_else(|| PyValueError::new_err("out_max"))?;
    let omea_s = out_mean.as_mut_slice(py).ok_or_else(|| PyValueError::new_err("out_mean"))?;
    let d_r = unsafe { std::slice::from_raw_parts(d_s.as_ptr() as *const f64, d_s.len()) };
    let omin_r = unsafe { std::slice::from_raw_parts_mut(omin_s.as_ptr() as *mut f64, omin_s.len()) };
    let omax_r = unsafe { std::slice::from_raw_parts_mut(omax_s.as_ptr() as *mut f64, omax_s.len()) };
    let omea_r = unsafe { std::slice::from_raw_parts_mut(omea_s.as_ptr() as *mut f64, omea_s.len()) };
    Ok(rolling_core(d_r, window, omin_r, omax_r, omea_r))
}

#[pymodule]
fn kernel_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(rolling_stats, m)?)?;
    Ok(())
}
