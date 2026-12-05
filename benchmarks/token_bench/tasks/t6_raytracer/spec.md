# Task 6: Multi-Material Raytracer (`t6_raytracer`)

Implement a Python-callable function:

```python
render_scene(
    width: int,
    height: int,
    spp: int,
    out_rgb: np.ndarray, # writable uint8, length width * height * 3
) -> int
```

## Requirements
1. Validate `width >= 2`, `height >= 2`, `spp >= 1`, and `len(out_rgb) == width * height * 3`; return `-1` if invalid.
2. Use deterministic `xorshift64*` PRNG initialized with `state = 12345678901234567` (`u64`):
   - `x ^= x >> 12; x ^= x << 25; x ^= x >> 27; state = x; v = (x * 2685821657736338717) mod 2^64`
   - returns `float(v >> 11) * (1.0 / 9007199254740992.0)`
   - `rand_unit_sphere`: rejection-sample `(rx, ry, rz)` sequentially (`rng_next01() * 2.0 - 1.0`) until `dot(p, p) < 1.0`.
3. Scene has 5 spheres (`mat`: `0`=Lambertian, `1`=Metal with fuzz=`param`, `2`=Dielectric with IOR=`param`):
   - `center=(0.0, -1000.0, 0.0), r=1000.0, mat=0, albedo=(0.42, 0.48, 0.44), param=0.0`
   - `center=(0.0, 1.0, 0.0), r=1.0, mat=2, albedo=(1.0, 1.0, 1.0), param=1.5`
   - `center=(-2.2, 1.0, -0.3), r=1.0, mat=0, albedo=(0.82, 0.28, 0.24), param=0.0`
   - `center=(2.2, 1.0, -0.2), r=1.0, mat=1, albedo=(0.85, 0.72, 0.42), param=0.06`
   - `center=(0.8, 0.35, 1.6), r=0.35, mat=0, albedo=(0.22, 0.56, 0.82), param=0.0`
4. Camera: `lookfrom=(0.0, 1.85, 6.2)`, `lookat=(0.0, 0.85, 0.0)`, `vup=(0.0, 1.0, 0.0)`, vertical FOV `34.0` deg (`vh = 2 * tan(34 * pi / 360)`, `vw = vh * width / height`), `MAX_DEPTH = 6`, hit range `0.001 <= t < closest`.
   - Sky gradient when no hit: `t = 0.5 * (unit(rd).y + 1.0)`, `lerp((1,1,1), (0.45, 0.70, 1.0), t)`.
   - Lambertian: `target = n + unit(rand_unit_sphere())` (if `dot(target, target) < 1e-12`, use `n`).
   - Metal: `refl = reflect(unit(rd), n) + param * rand_unit_sphere()`, terminate dark if `dot(refl, n) <= 0`.
   - Dielectric: `ratio = 1/ior` if front face else `ior`, Schlick reflectance vs `rng_next01()`, reflect or refract.
5. Loop `j in 0..height-1` (top-to-bottom), `i in 0..width-1`, `s in 0..spp-1`:
   - `u = (i + rng_next01()) / (width - 1)`, `v = (height - 1 - j + rng_next01()) / (height - 1)`
   - Average `spp` samples, apply gamma-2 (`sqrt`), map channel via `u8(int(255.999 * clamp(x, 0.0, 0.9999)))` into `out_rgb[(j * width + i) * 3 + c]`.
6. Return `width * height`. Pure implementation (no third-party libraries).
