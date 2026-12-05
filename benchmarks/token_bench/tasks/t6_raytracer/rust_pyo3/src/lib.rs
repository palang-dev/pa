use pyo3::buffer::PyBuffer;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

const MAX_DEPTH: usize = 6;

#[derive(Copy, Clone)]
struct Vec3 {
    x: f64,
    y: f64,
    z: f64,
}

#[derive(Copy, Clone)]
struct Sphere {
    center: Vec3,
    radius: f64,
    mat: u8,
    albedo: Vec3,
    param: f64,
}

impl Vec3 {
    fn new(x: f64, y: f64, z: f64) -> Self {
        Self { x, y, z }
    }
    fn add(self, b: Self) -> Self {
        Self::new(self.x + b.x, self.y + b.y, self.z + b.z)
    }
    fn sub(self, b: Self) -> Self {
        Self::new(self.x - b.x, self.y - b.y, self.z - b.z)
    }
    fn scale(self, s: f64) -> Self {
        Self::new(self.x * s, self.y * s, self.z * s)
    }
    fn mul(self, b: Self) -> Self {
        Self::new(self.x * b.x, self.y * b.y, self.z * b.z)
    }
    fn dot(self, b: Self) -> f64 {
        self.x * b.x + self.y * b.y + self.z * b.z
    }
    fn unit(self) -> Self {
        self.scale(1.0 / self.dot(self).sqrt())
    }
    fn cross(self, b: Self) -> Self {
        Self::new(
            self.y * b.z - self.z * b.y,
            self.z * b.x - self.x * b.z,
            self.x * b.y - self.y * b.x,
        )
    }
    fn reflect(self, n: Self) -> Self {
        self.sub(n.scale(2.0 * self.dot(n)))
    }
    fn refract(self, n: Self, ratio: f64) -> Self {
        let cos_t = self.scale(-1.0).dot(n).min(1.0);
        let r_perp = self.add(n.scale(cos_t)).scale(ratio);
        let k = (1.0 - r_perp.dot(r_perp)).abs();
        r_perp.add(n.scale(-k.sqrt()))
    }
}

fn schlick(cosine: f64, ref_idx: f64) -> f64 {
    let mut r0 = (1.0 - ref_idx) / (1.0 + ref_idx);
    r0 *= r0;
    let m = 1.0 - cosine;
    r0 + (1.0 - r0) * m.powi(5)
}

fn rng_next01(state: &mut u64) -> f64 {
    let mut x = *state;
    x ^= x >> 12;
    x ^= x << 25;
    x ^= x >> 27;
    *state = x;
    let v = x.wrapping_mul(2685821657736338717);
    ((v >> 11) as f64) * (1.0 / 9007199254740992.0)
}

fn rand_unit_sphere(rng: &mut u64) -> Vec3 {
    loop {
        let p = Vec3::new(
            rng_next01(rng) * 2.0 - 1.0,
            rng_next01(rng) * 2.0 - 1.0,
            rng_next01(rng) * 2.0 - 1.0,
        );
        if p.dot(p) < 1.0 {
            return p;
        }
    }
}

fn sphere_hit_t(ro: Vec3, rd: Vec3, sp: &Sphere, closest: f64) -> f64 {
    let oc = ro.sub(sp.center);
    let a = rd.dot(rd);
    let hb = oc.dot(rd);
    let c = oc.dot(oc) - sp.radius * sp.radius;
    let disc = hb * hb - a * c;
    if disc <= 0.0 {
        return -1.0;
    }
    let sq = disc.sqrt();
    let mut root = (-hb - sq) / a;
    if root < 0.001 || root >= closest {
        root = (-hb + sq) / a;
    }
    if root >= 0.001 && root < closest {
        root
    } else {
        -1.0
    }
}

fn trace_ray(mut ro: Vec3, mut rd: Vec3, world: &[Sphere], rng: &mut u64) -> Vec3 {
    let mut atten = Vec3::new(1.0, 1.0, 1.0);
    for _ in 0..MAX_DEPTH {
        let mut closest = 1e30;
        let mut hit_idx: Option<usize> = None;
        for (i, sp) in world.iter().enumerate() {
            let t = sphere_hit_t(ro, rd, sp, closest);
            if t > 0.0 {
                closest = t;
                hit_idx = Some(i);
            }
        }
        let Some(idx) = hit_idx else {
            let ud = rd.unit();
            let sky_t = 0.5 * (ud.y + 1.0);
            let sky = Vec3::new(1.0, 1.0, 1.0)
                .scale(1.0 - sky_t)
                .add(Vec3::new(0.45, 0.70, 1.0).scale(sky_t));
            return atten.mul(sky);
        };
        let sp = &world[idx];
        let p = ro.add(rd.scale(closest));
        let out_n = p.sub(sp.center).scale(1.0 / sp.radius);
        let front = rd.dot(out_n) < 0.0;
        let n = if front { out_n } else { out_n.scale(-1.0) };
        match sp.mat {
            0 => {
                let mut target = n.add(rand_unit_sphere(rng).unit());
                if target.dot(target) < 1e-12 {
                    target = n;
                }
                ro = p;
                rd = target;
                atten = atten.mul(sp.albedo);
            }
            1 => {
                let refl = rd.unit().reflect(n).add(rand_unit_sphere(rng).scale(sp.param));
                if refl.dot(n) <= 0.0 {
                    return Vec3::new(0.0, 0.0, 0.0);
                }
                ro = p;
                rd = refl;
                atten = atten.mul(sp.albedo);
            }
            _ => {
                let ratio = if front { 1.0 / sp.param } else { sp.param };
                let ud = rd.unit();
                let cos_t = ud.scale(-1.0).dot(n).min(1.0);
                let sin_t = (1.0 - cos_t * cos_t).max(0.0).sqrt();
                rd = if ratio * sin_t > 1.0 || schlick(cos_t, ratio) > rng_next01(rng) {
                    ud.reflect(n)
                } else {
                    ud.refract(n, ratio)
                };
                ro = p;
            }
        }
    }
    Vec3::new(0.0, 0.0, 0.0)
}

fn to_u8(x: f64) -> u8 {
    (255.999 * x.clamp(0.0, 0.9999)) as u8
}

fn render_core(width: i64, height: i64, spp: i64, out_rgb: &mut [u8]) -> i64 {
    if width < 2 || height < 2 || spp < 1 || out_rgb.len() != (width * height * 3) as usize {
        return -1;
    }
    let world = [
        Sphere { center: Vec3::new(0.0, -1000.0, 0.0), radius: 1000.0, mat: 0, albedo: Vec3::new(0.42, 0.48, 0.44), param: 0.0 },
        Sphere { center: Vec3::new(0.0, 1.0, 0.0), radius: 1.0, mat: 2, albedo: Vec3::new(1.0, 1.0, 1.0), param: 1.5 },
        Sphere { center: Vec3::new(-2.2, 1.0, -0.3), radius: 1.0, mat: 0, albedo: Vec3::new(0.82, 0.28, 0.24), param: 0.0 },
        Sphere { center: Vec3::new(2.2, 1.0, -0.2), radius: 1.0, mat: 1, albedo: Vec3::new(0.85, 0.72, 0.42), param: 0.06 },
        Sphere { center: Vec3::new(0.8, 0.35, 1.6), radius: 0.35, mat: 0, albedo: Vec3::new(0.22, 0.56, 0.82), param: 0.0 },
    ];
    let lookfrom = Vec3::new(0.0, 1.85, 6.2);
    let lookat = Vec3::new(0.0, 0.85, 0.0);
    let vh = 2.0 * (34.0 * 3.141592653589793 / 360.0_f64).tan();
    let vw = vh * (width as f64 / height as f64);
    let cw = lookfrom.sub(lookat).unit();
    let cu = Vec3::new(0.0, 1.0, 0.0).cross(cw).unit();
    let cv = cw.cross(cu);
    let horiz = cu.scale(vw);
    let vert = cv.scale(vh);
    let lower_left = lookfrom
        .sub(horiz.scale(0.5))
        .sub(vert.scale(0.5))
        .sub(cw);
    let mut rng: u64 = 12345678901234567;
    let inv_spp = 1.0 / (spp as f64);
    let (w, h) = (width as usize, height as usize);
    for j in 0..h {
        for i in 0..w {
            let mut col = Vec3::new(0.0, 0.0, 0.0);
            for _ in 0..spp {
                let u = (i as f64 + rng_next01(&mut rng)) / ((width - 1) as f64);
                let v = ((height - 1 - j as i64) as f64 + rng_next01(&mut rng)) / ((height - 1) as f64);
                let rd = lower_left
                    .add(horiz.scale(u))
                    .add(vert.scale(v))
                    .sub(lookfrom);
                col = col.add(trace_ray(lookfrom, rd, &world, &mut rng));
            }
            let off = (j * w + i) * 3;
            out_rgb[off] = to_u8((col.x * inv_spp).sqrt());
            out_rgb[off + 1] = to_u8((col.y * inv_spp).sqrt());
            out_rgb[off + 2] = to_u8((col.z * inv_spp).sqrt());
        }
    }
    width * height
}

// --- PYO3 BINDING ---
#[pyfunction]
fn render_scene(
    py: Python<'_>,
    width: i64,
    height: i64,
    spp: i64,
    out_rgb: PyBuffer<u8>,
) -> PyResult<i64> {
    if !out_rgb.is_c_contiguous() || out_rgb.readonly() {
        return Err(PyValueError::new_err("out_rgb must be C-contiguous and writable"));
    }
    let out_s = out_rgb
        .as_mut_slice(py)
        .ok_or_else(|| PyValueError::new_err("out_rgb"))?;
    let out_r = unsafe { std::slice::from_raw_parts_mut(out_s.as_ptr() as *mut u8, out_s.len()) };
    Ok(render_core(width, height, spp, out_r))
}

#[pymodule]
fn kernel_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(render_scene, m)?)?;
    Ok(())
}
