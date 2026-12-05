use pyo3::buffer::PyBuffer;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

const TWO32: f64 = 4294967296.0;
const CRC32_POLY: u32 = 0xEDB88320;

fn is_prime(n: u32) -> bool {
    if n < 2 {
        return false;
    }
    let mut d = 2;
    while d * d <= n {
        if n % d == 0 {
            return false;
        }
        d += 1;
    }
    true
}

fn build_consts() -> ([u32; 64], [u32; 8]) {
    let mut k = [0u32; 64];
    let mut iv = [0u32; 8];
    let mut found = 0usize;
    let mut cand = 2u32;
    while found < 64 {
        if is_prime(cand) {
            let fn_ = cand as f64;
            let mut r = (fn_.ln() / 3.0).exp();
            r = (2.0 * r + fn_ / (r * r)) / 3.0;
            r = (2.0 * r + fn_ / (r * r)) / 3.0;
            k[found] = ((r - r.floor()) * TWO32) as u32;
            if found < 8 {
                let s = fn_.sqrt();
                iv[found] = ((s - s.floor()) * TWO32) as u32;
            }
            found += 1;
        }
        cand += 1;
    }
    (k, iv)
}

fn crc32_u8(data: &[u8]) -> u32 {
    let mut table = [0u32; 256];
    for i in 0..256 {
        let mut c = i as u32;
        for _ in 0..8 {
            c = if (c & 1) != 0 { CRC32_POLY ^ (c >> 1) } else { c >> 1 };
        }
        table[i] = c;
    }
    let mut crc = 0xFFFF_FFFFu32;
    for &b in data {
        crc = table[((crc ^ b as u32) & 0xFF) as usize] ^ (crc >> 8);
    }
    crc ^ 0xFFFF_FFFF
}

fn sha256_compress(state: &mut [u32; 8], block: &[u8], k: &[u32; 64]) {
    let mut w = [0u32; 64];
    for i in 0..16 {
        let j = i * 4;
        w[i] = u32::from_be_bytes([block[j], block[j + 1], block[j + 2], block[j + 3]]);
    }
    for i in 16..64 {
        let x = w[i - 15];
        let s0 = x.rotate_right(7) ^ x.rotate_right(18) ^ (x >> 3);
        let y = w[i - 2];
        let s1 = y.rotate_right(17) ^ y.rotate_right(19) ^ (y >> 10);
        w[i] = w[i - 16].wrapping_add(s0).wrapping_add(w[i - 7]).wrapping_add(s1);
    }
    let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut h] = *state;
    for i in 0..64 {
        let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
        let ch = (e & f) ^ ((!e) & g);
        let t1 = h
            .wrapping_add(s1)
            .wrapping_add(ch)
            .wrapping_add(k[i])
            .wrapping_add(w[i]);
        let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
        let maj = (a & b) ^ (a & c) ^ (b & c);
        let t2 = s0.wrapping_add(maj);
        h = g;
        g = f;
        f = e;
        e = d.wrapping_add(t1);
        d = c;
        c = b;
        b = a;
        a = t1.wrapping_add(t2);
    }
    let vals = [a, b, c, d, e, f, g, h];
    for i in 0..8 {
        state[i] = state[i].wrapping_add(vals[i]);
    }
}

fn hash_core(data: &[u8], out_sha256: &mut [i64]) -> i64 {
    if out_sha256.len() != 8 {
        return -1;
    }
    let crc = crc32_u8(data);
    let (k, mut state) = build_consts();
    let n = data.len();
    let rem = (n + 9) % 64;
    let pad_zeros = if rem == 0 { 0 } else { 64 - rem };
    let mut padded = Vec::with_capacity(n + 1 + pad_zeros + 8);
    padded.extend_from_slice(data);
    padded.push(0x80);
    padded.resize(n + 1 + pad_zeros, 0);
    padded.extend_from_slice(&((n as u64) * 8).to_be_bytes());
    for chunk in padded.chunks_exact(64) {
        sha256_compress(&mut state, chunk, &k);
    }
    for i in 0..8 {
        out_sha256[i] = state[i] as i64;
    }
    crc as i64
}

// --- PYO3 BINDING ---
#[pyfunction]
fn hash_payload(py: Python<'_>, data: &[u8], out_sha256: PyBuffer<i64>) -> PyResult<i64> {
    if !out_sha256.is_c_contiguous() || out_sha256.readonly() {
        return Err(PyValueError::new_err("out_sha256 must be C-contiguous and writable"));
    }
    let out_s = out_sha256
        .as_mut_slice(py)
        .ok_or_else(|| PyValueError::new_err("out_sha256"))?;
    let out_r = unsafe { std::slice::from_raw_parts_mut(out_s.as_ptr() as *mut i64, out_s.len()) };
    Ok(hash_core(data, out_r))
}

#[pymodule]
fn kernel_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(hash_payload, m)?)?;
    Ok(())
}
