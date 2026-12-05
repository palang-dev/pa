import math

MAX_DEPTH = 6
MASK64 = 0xFFFFFFFFFFFFFFFF


class Vec3:
    __slots__ = ("x", "y", "z")

    def __init__(self, x, y, z):
        self.x = x
        self.y = y
        self.z = z


class Sphere:
    __slots__ = ("center", "radius", "mat", "albedo", "param")

    def __init__(self, center, radius, mat, albedo, param):
        self.center = center
        self.radius = radius
        self.mat = mat
        self.albedo = albedo
        self.param = param


def vadd(a, b):
    return Vec3(a.x + b.x, a.y + b.y, a.z + b.z)


def vsub(a, b):
    return Vec3(a.x - b.x, a.y - b.y, a.z - b.z)


def vscale(a, s):
    return Vec3(a.x * s, a.y * s, a.z * s)


def vmul(a, b):
    return Vec3(a.x * b.x, a.y * b.y, a.z * b.z)


def vdot(a, b):
    return a.x * b.x + a.y * b.y + a.z * b.z


def vunit(a):
    return vscale(a, 1.0 / math.sqrt(vdot(a, a)))


def vcross(a, b):
    return Vec3(a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x)


def vreflect(v, n):
    return vsub(v, vscale(n, 2.0 * vdot(v, n)))


def vrefract(uv, n, ratio):
    cos_t = min(vdot(vscale(uv, -1.0), n), 1.0)
    r_perp = vscale(vadd(uv, vscale(n, cos_t)), ratio)
    k = abs(1.0 - vdot(r_perp, r_perp))
    return vadd(r_perp, vscale(n, -math.sqrt(k)))


def schlick(cosine, ref_idx):
    r0 = (1.0 - ref_idx) / (1.0 + ref_idx)
    r0 = r0 * r0
    m = 1.0 - cosine
    return r0 + (1.0 - r0) * (m ** 5)


def rng_next01(rng):
    x = rng[0]
    x = (x ^ (x >> 12)) & MASK64
    x = (x ^ ((x << 25) & MASK64)) & MASK64
    x = (x ^ (x >> 27)) & MASK64
    rng[0] = x
    v = (x * 2685821657736338717) & MASK64
    return (v >> 11) * (1.0 / 9007199254740992.0)


def rand_unit_sphere(rng):
    while True:
        p = Vec3(rng_next01(rng) * 2.0 - 1.0, rng_next01(rng) * 2.0 - 1.0, rng_next01(rng) * 2.0 - 1.0)
        if vdot(p, p) < 1.0:
            return p


def sphere_hit_t(ro, rd, sp, closest):
    oc = vsub(ro, sp.center)
    a = vdot(rd, rd)
    hb = vdot(oc, rd)
    c = vdot(oc, oc) - sp.radius * sp.radius
    disc = hb * hb - a * c
    if disc <= 0.0:
        return -1.0
    sq = math.sqrt(disc)
    root = (-hb - sq) / a
    if root < 0.001 or root >= closest:
        root = (-hb + sq) / a
    if 0.001 <= root < closest:
        return root
    return -1.0


def trace_ray(ro, rd, world, rng):
    atten = Vec3(1.0, 1.0, 1.0)
    for _ in range(MAX_DEPTH):
        closest = 1e30
        hit = None
        for sp in world:
            t = sphere_hit_t(ro, rd, sp, closest)
            if t > 0.0:
                closest = t
                hit = sp
        if hit is None:
            ud = vunit(rd)
            sky_t = 0.5 * (ud.y + 1.0)
            sky = vadd(vscale(Vec3(1.0, 1.0, 1.0), 1.0 - sky_t), vscale(Vec3(0.45, 0.70, 1.0), sky_t))
            return vmul(atten, sky)
        p = vadd(ro, vscale(rd, closest))
        out_n = vscale(vsub(p, hit.center), 1.0 / hit.radius)
        front = vdot(rd, out_n) < 0.0
        n = out_n if front else vscale(out_n, -1.0)
        if hit.mat == 0:
            target = vadd(n, vunit(rand_unit_sphere(rng)))
            if vdot(target, target) < 1e-12:
                target = n
            ro, rd, atten = p, target, vmul(atten, hit.albedo)
        elif hit.mat == 1:
            refl = vadd(vreflect(vunit(rd), n), vscale(rand_unit_sphere(rng), hit.param))
            if vdot(refl, n) <= 0.0:
                return Vec3(0.0, 0.0, 0.0)
            ro, rd, atten = p, refl, vmul(atten, hit.albedo)
        else:
            ratio = (1.0 / hit.param) if front else hit.param
            ud = vunit(rd)
            cos_t = min(vdot(vscale(ud, -1.0), n), 1.0)
            sin_t = math.sqrt(max(0.0, 1.0 - cos_t * cos_t))
            if ratio * sin_t > 1.0 or schlick(cos_t, ratio) > rng_next01(rng):
                rd = vreflect(ud, n)
            else:
                rd = vrefract(ud, n, ratio)
            ro = p
    return Vec3(0.0, 0.0, 0.0)


def render_scene(width, height, spp, out_rgb):
    if width < 2 or height < 2 or spp < 1 or len(out_rgb) != width * height * 3:
        return -1
    world = [
        Sphere(Vec3(0.0, -1000.0, 0.0), 1000.0, 0, Vec3(0.42, 0.48, 0.44), 0.0),
        Sphere(Vec3(0.0, 1.0, 0.0), 1.0, 2, Vec3(1.0, 1.0, 1.0), 1.5),
        Sphere(Vec3(-2.2, 1.0, -0.3), 1.0, 0, Vec3(0.82, 0.28, 0.24), 0.0),
        Sphere(Vec3(2.2, 1.0, -0.2), 1.0, 1, Vec3(0.85, 0.72, 0.42), 0.06),
        Sphere(Vec3(0.8, 0.35, 1.6), 0.35, 0, Vec3(0.22, 0.56, 0.82), 0.0),
    ]
    lookfrom = Vec3(0.0, 1.85, 6.2)
    lookat = Vec3(0.0, 0.85, 0.0)
    vh = 2.0 * math.tan(34.0 * 3.141592653589793 / 360.0)
    vw = vh * (float(width) / float(height))
    cw = vunit(vsub(lookfrom, lookat))
    cu = vunit(vcross(Vec3(0.0, 1.0, 0.0), cw))
    cv = vcross(cw, cu)
    horiz = vscale(cu, vw)
    vert = vscale(cv, vh)
    lower_left = vsub(vsub(vsub(lookfrom, vscale(horiz, 0.5)), vscale(vert, 0.5)), cw)
    rng = [12345678901234567]
    inv_spp = 1.0 / float(spp)
    for j in range(height):
        for i in range(width):
            col = Vec3(0.0, 0.0, 0.0)
            for _ in range(spp):
                u = (i + rng_next01(rng)) / float(width - 1)
                v = (height - 1 - j + rng_next01(rng)) / float(height - 1)
                rd = vsub(vadd(vadd(lower_left, vscale(horiz, u)), vscale(vert, v)), lookfrom)
                col = vadd(col, trace_ray(lookfrom, rd, world, rng))
            off = (j * width + i) * 3
            out_rgb[off] = int(255.999 * max(0.0, min(0.9999, math.sqrt(col.x * inv_spp))))
            out_rgb[off + 1] = int(255.999 * max(0.0, min(0.9999, math.sqrt(col.y * inv_spp))))
            out_rgb[off + 2] = int(255.999 * max(0.0, min(0.9999, math.sqrt(col.z * inv_spp))))
    return width * height
