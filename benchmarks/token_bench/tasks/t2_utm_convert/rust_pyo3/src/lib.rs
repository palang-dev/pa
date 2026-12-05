use pyo3::buffer::PyBuffer;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

const PI: f64 = 3.141592653589793;
const TWO_PI: f64 = 2.0 * PI;
const DEG_TO_RAD: f64 = PI / 180.0;
const K0: f64 = 0.9996;
const R: f64 = 6378137.0;
const E: f64 = 0.00669438;
const E2: f64 = E * E;
const E3: f64 = E2 * E;
const E_P2: f64 = E / (1.0 - E);
const M1: f64 = 1.0 - E / 4.0 - 3.0 * E2 / 64.0 - 5.0 * E3 / 256.0;
const M2: f64 = 3.0 * E / 8.0 + 3.0 * E2 / 32.0 + 45.0 * E3 / 1024.0;
const M3: f64 = 15.0 * E2 / 256.0 + 45.0 * E3 / 1024.0;
const M4: f64 = 35.0 * E3 / 3072.0;

fn mod_angle(value: f64) -> f64 {
    (value + PI).rem_euclid(TWO_PI) - PI
}

fn zone_number(lat: f64, lon: f64) -> i64 {
    let nlon = (lon + 180.0).rem_euclid(360.0) - 180.0;
    if (56.0..64.0).contains(&lat) && (3.0..12.0).contains(&nlon) {
        return 32;
    }
    if (72.0..=84.0).contains(&lat) && nlon >= 0.0 {
        if nlon < 9.0 {
            return 31;
        }
        if nlon < 21.0 {
            return 33;
        }
        if nlon < 33.0 {
            return 35;
        }
        if nlon < 42.0 {
            return 37;
        }
    }
    ((nlon + 180.0) / 6.0) as i64 + 1
}

fn utm_core(
    lats: &[f64],
    lons: &[f64],
    out_easting: &mut [f64],
    out_northing: &mut [f64],
    out_zones: &mut [i64],
) -> i64 {
    let n = lats.len();
    if lons.len() != n
        || out_easting.len() != n
        || out_northing.len() != n
        || out_zones.len() != n
    {
        return -1;
    }
    for i in 0..n {
        let lat = lats[i];
        let lon = lons[i];
        let lat_rad = lat * DEG_TO_RAD;
        let lat_sin = lat_rad.sin();
        let lat_cos = lat_rad.cos();
        let lat_tan = lat_sin / lat_cos;
        let lat_tan2 = lat_tan * lat_tan;
        let lat_tan4 = lat_tan2 * lat_tan2;
        let z = zone_number(lat, lon);
        let c_lon_rad = ((z - 1) * 6 - 177) as f64 * DEG_TO_RAD;
        let nn = R / (1.0 - E * lat_sin * lat_sin).sqrt();
        let c = E_P2 * lat_cos * lat_cos;
        let a = lat_cos * mod_angle(lon * DEG_TO_RAD - c_lon_rad);
        let a2 = a * a;
        let a3 = a2 * a;
        let a4 = a3 * a;
        let a5 = a4 * a;
        let a6 = a5 * a;
        let m = R
            * (M1 * lat_rad - M2 * (2.0 * lat_rad).sin() + M3 * (4.0 * lat_rad).sin()
                - M4 * (6.0 * lat_rad).sin());
        let e_term = a
            + a3 / 6.0 * (1.0 - lat_tan2 + c)
            + a5 / 120.0 * (5.0 - 18.0 * lat_tan2 + lat_tan4 + 72.0 * c - 58.0 * E_P2);
        let n_term = a2 / 2.0
            + a4 / 24.0 * (5.0 - lat_tan2 + 9.0 * c + 4.0 * c * c)
            + a6 / 720.0 * (61.0 - 58.0 * lat_tan2 + lat_tan4 + 600.0 * c - 330.0 * E_P2);
        let mut northing = K0 * (m + nn * lat_tan * n_term);
        if lat < 0.0 {
            northing += 10000000.0;
        }
        out_easting[i] = K0 * nn * e_term + 500000.0;
        out_northing[i] = northing;
        out_zones[i] = z;
    }
    n as i64
}

// --- PYO3 BINDING ---
#[pyfunction]
fn utm_batch(
    py: Python<'_>,
    lats: PyBuffer<f64>,
    lons: PyBuffer<f64>,
    out_easting: PyBuffer<f64>,
    out_northing: PyBuffer<f64>,
    out_zones: PyBuffer<i64>,
) -> PyResult<i64> {
    if !lats.is_c_contiguous()
        || !lons.is_c_contiguous()
        || !out_easting.is_c_contiguous()
        || !out_northing.is_c_contiguous()
        || !out_zones.is_c_contiguous()
        || out_easting.readonly()
        || out_northing.readonly()
        || out_zones.readonly()
    {
        return Err(PyValueError::new_err("buffers must be C-contiguous and writable"));
    }
    let lats_s = lats.as_slice(py).ok_or_else(|| PyValueError::new_err("lats"))?;
    let lons_s = lons.as_slice(py).ok_or_else(|| PyValueError::new_err("lons"))?;
    let oe_s = out_easting.as_mut_slice(py).ok_or_else(|| PyValueError::new_err("out_easting"))?;
    let on_s = out_northing.as_mut_slice(py).ok_or_else(|| PyValueError::new_err("out_northing"))?;
    let oz_s = out_zones.as_mut_slice(py).ok_or_else(|| PyValueError::new_err("out_zones"))?;
    let lats_r = unsafe { std::slice::from_raw_parts(lats_s.as_ptr() as *const f64, lats_s.len()) };
    let lons_r = unsafe { std::slice::from_raw_parts(lons_s.as_ptr() as *const f64, lons_s.len()) };
    let oe_r = unsafe { std::slice::from_raw_parts_mut(oe_s.as_ptr() as *mut f64, oe_s.len()) };
    let on_r = unsafe { std::slice::from_raw_parts_mut(on_s.as_ptr() as *mut f64, on_s.len()) };
    let oz_r = unsafe { std::slice::from_raw_parts_mut(oz_s.as_ptr() as *mut i64, oz_s.len()) };
    Ok(utm_core(lats_r, lons_r, oe_r, on_r, oz_r))
}

#[pymodule]
fn kernel_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(utm_batch, m)?)?;
    Ok(())
}
