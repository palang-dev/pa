# cython: language_level=3, boundscheck=False, wraparound=False, cdivision=True
from libc.math cimport sqrt, tan, fabs
from libc.stdint cimport int64_t, uint64_t, uint8_t

cdef int MAX_DEPTH = 6


cdef struct Vec3:
    double x
    double y
    double z


cdef struct Sphere:
    Vec3 center
    double radius
    int mat
    Vec3 albedo
    double param


cdef inline Vec3 v3(double x, double y, double z) noexcept nogil:
    cdef Vec3 r
    r.x = x
    r.y = y
    r.z = z
    return r


cdef inline Vec3 vadd(Vec3 a, Vec3 b) noexcept nogil:
    return v3(a.x + b.x, a.y + b.y, a.z + b.z)


cdef inline Vec3 vsub(Vec3 a, Vec3 b) noexcept nogil:
    return v3(a.x - b.x, a.y - b.y, a.z - b.z)


cdef inline Vec3 vscale(Vec3 a, double s) noexcept nogil:
    return v3(a.x * s, a.y * s, a.z * s)


cdef inline Vec3 vmul(Vec3 a, Vec3 b) noexcept nogil:
    return v3(a.x * b.x, a.y * b.y, a.z * b.z)


cdef inline double vdot(Vec3 a, Vec3 b) noexcept nogil:
    return a.x * b.x + a.y * b.y + a.z * b.z


cdef inline Vec3 vunit(Vec3 a) noexcept nogil:
    return vscale(a, 1.0 / sqrt(vdot(a, a)))


cdef inline Vec3 vcross(Vec3 a, Vec3 b) noexcept nogil:
    return v3(a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x)


cdef inline Vec3 vreflect(Vec3 v, Vec3 n) noexcept nogil:
    return vsub(v, vscale(n, 2.0 * vdot(v, n)))


cdef inline Vec3 vrefract(Vec3 uv, Vec3 n, double ratio) noexcept nogil:
    cdef double cos_t = vdot(vscale(uv, -1.0), n)
    if cos_t > 1.0:
        cos_t = 1.0
    cdef Vec3 r_perp = vscale(vadd(uv, vscale(n, cos_t)), ratio)
    cdef double k = fabs(1.0 - vdot(r_perp, r_perp))
    return vadd(r_perp, vscale(n, -sqrt(k)))


cdef inline double schlick(double cosine, double ref_idx) noexcept nogil:
    cdef double r0 = (1.0 - ref_idx) / (1.0 + ref_idx)
    r0 = r0 * r0
    cdef double m = 1.0 - cosine
    return r0 + (1.0 - r0) * m * m * m * m * m


cdef inline double rng_next01(uint64_t* s) noexcept nogil:
    cdef uint64_t x = s[0]
    x ^= x >> 12
    x ^= x << 25
    x ^= x >> 27
    s[0] = x
    cdef uint64_t v = x * <uint64_t>2685821657736338717ULL
    return <double>(v >> 11) * (1.0 / 9007199254740992.0)


cdef inline Vec3 rand_unit_sphere(uint64_t* s) noexcept nogil:
    cdef double px, py, pz
    cdef Vec3 p
    while True:
        px = rng_next01(s) * 2.0 - 1.0
        py = rng_next01(s) * 2.0 - 1.0
        pz = rng_next01(s) * 2.0 - 1.0
        p = v3(px, py, pz)
        if vdot(p, p) < 1.0:
            return p


cdef inline double sphere_hit_t(Vec3 ro, Vec3 rd, Sphere sp, double closest) noexcept nogil:
    cdef Vec3 oc = vsub(ro, sp.center)
    cdef double a = vdot(rd, rd)
    cdef double hb = vdot(oc, rd)
    cdef double c = vdot(oc, oc) - sp.radius * sp.radius
    cdef double disc = hb * hb - a * c
    if disc <= 0.0:
        return -1.0
    cdef double sq = sqrt(disc)
    cdef double root = (-hb - sq) / a
    if root < 0.001 or root >= closest:
        root = (-hb + sq) / a
    if root >= 0.001 and root < closest:
        return root
    return -1.0


cdef inline Vec3 trace_ray(Vec3 ro, Vec3 rd, Sphere* world, int nworld, uint64_t* s) noexcept nogil:
    cdef Vec3 atten = v3(1.0, 1.0, 1.0)
    cdef Vec3 ud, sky, p, out_n, n, target, refl
    cdef double closest, t, sky_t, ratio, cos_t, sin_t
    cdef int depth, i, hit_idx
    cdef bint front
    cdef Sphere sp
    for depth in range(MAX_DEPTH):
        closest = 1e30
        hit_idx = -1
        for i in range(nworld):
            t = sphere_hit_t(ro, rd, world[i], closest)
            if t > 0.0:
                closest = t
                hit_idx = i
        if hit_idx < 0:
            ud = vunit(rd)
            sky_t = 0.5 * (ud.y + 1.0)
            sky = vadd(vscale(v3(1.0, 1.0, 1.0), 1.0 - sky_t), vscale(v3(0.45, 0.70, 1.0), sky_t))
            return vmul(atten, sky)
        sp = world[hit_idx]
        p = vadd(ro, vscale(rd, closest))
        out_n = vscale(vsub(p, sp.center), 1.0 / sp.radius)
        front = vdot(rd, out_n) < 0.0
        n = out_n if front else vscale(out_n, -1.0)
        if sp.mat == 0:
            target = vadd(n, vunit(rand_unit_sphere(s)))
            if vdot(target, target) < 1e-12:
                target = n
            ro = p
            rd = target
            atten = vmul(atten, sp.albedo)
        elif sp.mat == 1:
            refl = vadd(vreflect(vunit(rd), n), vscale(rand_unit_sphere(s), sp.param))
            if vdot(refl, n) <= 0.0:
                return v3(0.0, 0.0, 0.0)
            ro = p
            rd = refl
            atten = vmul(atten, sp.albedo)
        else:
            ratio = (1.0 / sp.param) if front else sp.param
            ud = vunit(rd)
            cos_t = vdot(vscale(ud, -1.0), n)
            if cos_t > 1.0:
                cos_t = 1.0
            sin_t = sqrt(1.0 - cos_t * cos_t) if cos_t < 1.0 else 0.0
            if ratio * sin_t > 1.0 or schlick(cos_t, ratio) > rng_next01(s):
                rd = vreflect(ud, n)
            else:
                rd = vrefract(ud, n, ratio)
            ro = p
    return v3(0.0, 0.0, 0.0)


cdef inline uint8_t to_u8(double x) noexcept nogil:
    if x < 0.0:
        x = 0.0
    elif x > 0.9999:
        x = 0.9999
    return <uint8_t>(255.999 * x)


def render_scene(int64_t width, int64_t height, int64_t spp, uint8_t[::1] out_rgb):
    if width < 2 or height < 2 or spp < 1 or out_rgb.shape[0] != width * height * 3:
        return -1
    cdef Sphere world[5]
    world[0] = Sphere(v3(0.0, -1000.0, 0.0), 1000.0, 0, v3(0.42, 0.48, 0.44), 0.0)
    world[1] = Sphere(v3(0.0, 1.0, 0.0), 1.0, 2, v3(1.0, 1.0, 1.0), 1.5)
    world[2] = Sphere(v3(-2.2, 1.0, -0.3), 1.0, 0, v3(0.82, 0.28, 0.24), 0.0)
    world[3] = Sphere(v3(2.2, 1.0, -0.2), 1.0, 1, v3(0.85, 0.72, 0.42), 0.06)
    world[4] = Sphere(v3(0.8, 0.35, 1.6), 0.35, 0, v3(0.22, 0.56, 0.82), 0.0)
    cdef Vec3 lookfrom = v3(0.0, 1.85, 6.2)
    cdef Vec3 lookat = v3(0.0, 0.85, 0.0)
    cdef double vh = 2.0 * tan(34.0 * 3.141592653589793 / 360.0)
    cdef double vw = vh * (<double>width / <double>height)
    cdef Vec3 cw = vunit(vsub(lookfrom, lookat))
    cdef Vec3 cu = vunit(vcross(v3(0.0, 1.0, 0.0), cw))
    cdef Vec3 cv = vcross(cw, cu)
    cdef Vec3 horiz = vscale(cu, vw)
    cdef Vec3 vert = vscale(cv, vh)
    cdef Vec3 lower_left = vsub(vsub(vsub(lookfrom, vscale(horiz, 0.5)), vscale(vert, 0.5)), cw)
    cdef uint64_t rng = <uint64_t>12345678901234567ULL
    cdef double inv_spp = 1.0 / <double>spp
    cdef int64_t i, j, s_idx, off
    cdef double u, v
    cdef Vec3 col, rd
    with nogil:
        for j in range(height):
            for i in range(width):
                col = v3(0.0, 0.0, 0.0)
                for s_idx in range(spp):
                    u = (<double>i + rng_next01(&rng)) / <double>(width - 1)
                    v = (<double>(height - 1 - j) + rng_next01(&rng)) / <double>(height - 1)
                    rd = vsub(vadd(vadd(lower_left, vscale(horiz, u)), vscale(vert, v)), lookfrom)
                    col = vadd(col, trace_ray(lookfrom, rd, world, 5, &rng))
                off = (j * width + i) * 3
                out_rgb[off] = to_u8(sqrt(col.x * inv_spp))
                out_rgb[off + 1] = to_u8(sqrt(col.y * inv_spp))
                out_rgb[off + 2] = to_u8(sqrt(col.z * inv_spp))
    return width * height
