"""Selftests for the zero-libc simulation stdlib.

Covers trig, math3d, ode, rigidbody, noise, mesh, particle and geom3d:

* ``--backend fast`` x86-64 selftests and aarch64 cross-compiles (need ``PAC_MINI`` or ``pac_mini`` on PATH,
  otherwise skipped);
* ``--backend llvm`` selftests through ``pa_lang.build.compile_pa`` (need a working LLVM toolchain);
* an independent pure-Python reference for ``libpa.particle`` (brute-force neighbors, Poly6/Spiky/viscosity
  SPH) compared against both backends.
"""
from __future__ import annotations

import os
import random
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STDLIB = ROOT / "pa_lang" / "stdlib"
PAC = os.environ.get("PAC_MINI") or shutil.which("pac_mini")

MODULES = [
    ("libpa.trig", "trig_selftest"),
    ("libpa.math3d", "math3d_selftest"),
    ("libpa.ode", "ode_selftest"),
    ("libpa.rigidbody", "rigidbody_selftest"),
    ("libpa.noise", "noise_selftest"),
    ("libpa.mesh", "mesh_selftest"),
    ("libpa.particle", "particle_selftest"),
    ("libpa.geom3d", "geom3d_selftest"),
]


def _llvm_available() -> bool:
    try:
        from pa_lang.build import compile_pa  # noqa: F401
        import llvmlite  # noqa: F401
    except Exception:
        return False
    return True


def _selftest_src(module: str, fn: str) -> str:
    return f"from {module} import {fn}\n\n\ndef main() -> int:\n    return {fn}()\n"


def _build_fast(tmp_path: Path, src_text: str, target: str | None = None) -> Path:
    src = tmp_path / "t.pa"
    src.write_text(src_text, encoding="utf-8")
    exe = tmp_path / "t"
    cmd = [PAC, "build", "--backend", "fast", "--stdlib", str(STDLIB), "-o", str(exe), str(src)]
    if target:
        cmd[2:2] = ["--target", target]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, f"fast build failed ({target or 'x86_64'}):\n{res.stdout}{res.stderr}"
    return exe


def _build_llvm(tmp_path: Path, src_text: str) -> Path:
    from pa_lang.build import compile_pa

    src = tmp_path / "t_llvm.pa"
    src.write_text(src_text, encoding="utf-8")
    return Path(compile_pa(str(src), out=str(tmp_path / "t_llvm"), mode="prod"))


def _run(exe: Path) -> subprocess.CompletedProcess:
    return subprocess.run([str(exe)], capture_output=True, text=True, timeout=120)


@pytest.mark.skipif(PAC is None, reason="pac_mini not available (set PAC_MINI)")
@pytest.mark.parametrize("module,fn", MODULES)
def test_selftest_x86_64(tmp_path: Path, module: str, fn: str) -> None:
    res = _run(_build_fast(tmp_path, _selftest_src(module, fn)))
    assert res.returncode == 0, f"{fn} failed with code {res.returncode} (fast backend)\n{res.stdout}{res.stderr}"


@pytest.mark.skipif(PAC is None, reason="pac_mini not available (set PAC_MINI)")
@pytest.mark.parametrize("module,fn", MODULES)
def test_cross_compile_aarch64(tmp_path: Path, module: str, fn: str) -> None:
    _build_fast(tmp_path, _selftest_src(module, fn), target="aarch64-linux")


@pytest.mark.skipif(not _llvm_available(), reason="LLVM backend (llvmlite) not available")
@pytest.mark.parametrize("module,fn", MODULES)
def test_selftest_llvm(tmp_path: Path, module: str, fn: str) -> None:
    res = _run(_build_llvm(tmp_path, _selftest_src(module, fn)))
    assert res.returncode == 0, f"{fn} failed with code {res.returncode} (llvm backend)\n{res.stdout}{res.stderr}"


# ---------------------------------------------------------------------------
# libpa.particle against an independent pure-Python reference
# ---------------------------------------------------------------------------

N_PART = 44
H = 0.25  # kernel radius; also the grid cell edge
MASS = 0.01
REST = 1000.0
STIFF = 0.5
VISC = 0.25
GRAV = (0.0, -9.5, 0.0)
GRID_ORIGIN = 0.0
GRID_N = 4  # cells per axis; covers [0, 1)


def _particle_inputs() -> tuple[list[int], list[int]]:
    """Dyadic-exact inputs: positions k/1024, velocities k/256 (identical floats in every language)."""
    rng = random.Random(20260213)
    pk: list[int] = []
    vk: list[int] = []
    for _ in range(N_PART):
        pk += [rng.randint(60, 960) for _ in range(3)]
        vk += [rng.randint(-128, 128) for _ in range(3)]
    for a, b in ((0, 1), (10, 11), (20, 21)):  # tight pairs: guaranteed interacting neighbors
        for ax in range(3):
            pk[3 * b + ax] = pk[3 * a + ax] + (16 if ax == 0 else 4)
    for t in range(3):  # far outside the grid: clamped into border cells, no neighbors by brute force either
        i = N_PART - 1 - t
        pk[3 * i] = -4096 * (t + 1)
        pk[3 * i + 1] = 512
        pk[3 * i + 2] = 512
    return pk, vk


def _particle_driver(pk: list[int], vk: list[int]) -> str:
    return f"""\
from libpa.geom3d import Vec3
from libpa.nn import pack_f32_vec
from libpa.particle import GridSpec, SphParams, grid_cell_count, spatial_hash_build, neighbors_into, sph_density_pressure, sph_density_pressure_par, sph_forces, sph_forces_par, acc_unpack, particles_pack_f32


def f2b(v) -> int:
    if v == 0.0:
        return 0
    sign = 0
    x = v
    if x < 0.0:
        sign = 1
        x = 0.0 - x
    e = 1023
    while x >= 2.0:
        x = x * 0.5
        e = e + 1
    while x < 1.0:
        x = x * 2.0
        e = e - 1
    return (sign << 63) | (e << 52) | int((x - 1.0) * 4503599627370496.0)


def main() -> int:
    n = {N_PART}
    pk = {pk!r}
    vk = {vk!r}
    pos = [0.0] * (3 * n)
    vel = [0.0] * (3 * n)
    for i in range(3 * n):
        pos[i] = float(pk[i]) / 1024.0
        vel[i] = float(vk[i]) / 256.0
    prm = SphParams(mass={MASS!r}, h={H!r}, rest_density={REST!r}, stiffness={STIFF!r}, viscosity={VISC!r}, gravity=Vec3(x={GRAV[0]!r}, y={GRAV[1]!r}, z={GRAV[2]!r}))
    grid = GridSpec(origin=Vec3(x={GRID_ORIGIN!r}, y={GRID_ORIGIN!r}, z={GRID_ORIGIN!r}), cell={H!r}, nx={GRID_N}, ny={GRID_N}, nz={GRID_N})
    cells = [0] * (grid_cell_count(grid) + 1 + n)
    cell_of = [0] * n
    spatial_hash_build(pos=pos, n=n, grid=grid, cells=mut(cells), cell_of=mut(cell_of))
    out = [0] * n
    for i in range(n):
        c = neighbors_into(pos=pos, i=i, radius={H!r}, grid=grid, cells=cells, out=mut(out))
        print(c)
        for k in range(c):
            print(out[k])
    d1 = [0.0] * n
    p1 = [0.0] * n
    a1 = [0.0] * (3 * n)
    sph_density_pressure(pos=pos, density=mut(d1), pressure=mut(p1), grid=grid, cells=cells, prm=prm)
    sph_forces(pos=pos, vel=vel, density=d1, acc=mut(a1), grid=grid, cells=cells, prm=prm)
    d2 = [0.0] * n
    p2 = [0.0] * n
    a2 = [0.0] * (3 * n)
    av: Vec[Vec3] = []
    for i in range(n):
        av.append(Vec3(x=0.0, y=0.0, z=0.0))
    sph_density_pressure_par(pos=pos, density=mut(d2), pressure=mut(p2), grid=grid, cells=cells, prm=prm)
    sph_forces_par(pos=pos, vel=vel, density=d2, acc_v=mut(av), grid=grid, cells=cells, prm=prm)
    acc_unpack(av, mut(a2))
    bad = 0
    for i in range(n):
        if d1[i] != d2[i] or p1[i] != p2[i]:
            bad += 1
    for i in range(3 * n):
        if a1[i] != a2[i]:
            bad += 1
    print(bad)
    for i in range(n):
        print(f2b(d1[i]))
    for i in range(n):
        print(f2b(p1[i]))
    for i in range(3 * n):
        print(f2b(a1[i]))
    dst = [u8(0)] * 0
    particles_pack_f32(pos, mut(dst))
    print(len(dst))
    for i in range(len(dst)):
        print(int(dst[i]))
    return 0
"""


def _particle_reference(pk: list[int], vk: list[int]):
    import math

    n = N_PART
    pos = [(pk[3 * i], pk[3 * i + 1], pk[3 * i + 2]) for i in range(n)]
    pos = [tuple(c / 1024.0 for c in p) for p in pos]
    vel = [tuple(vk[3 * i + a] / 256.0 for a in range(3)) for i in range(n)]

    def poly6(r2: float) -> float:
        if r2 >= H * H:
            return 0.0
        return 315.0 / (64.0 * math.pi * H**9) * (H * H - r2) ** 3

    def spiky_grad(r: float) -> float:
        return 0.0 if r >= H else 45.0 / (math.pi * H**6) * (H - r) ** 2

    def visc_lap(r: float) -> float:
        return 0.0 if r >= H else 45.0 / (math.pi * H**6) * (H - r)

    def dist2(i: int, j: int) -> float:
        return sum((pos[i][a] - pos[j][a]) ** 2 for a in range(3))

    neighbors = [sorted(j for j in range(n) if j != i and dist2(i, j) < H * H) for i in range(n)]
    density = []
    for i in range(n):
        rho = MASS * poly6(0.0)
        rho += sum(MASS * poly6(dist2(i, j)) for j in neighbors[i])
        density.append(rho)
    pressure = [max(0.0, STIFF * (r - REST)) for r in density]
    acc = []
    for i in range(n):
        f = [0.0, 0.0, 0.0]
        for j in neighbors[i]:
            d = [pos[i][a] - pos[j][a] for a in range(3)]
            r = math.sqrt(sum(c * c for c in d))
            if r < 1e-12:
                continue
            fp = -MASS * (pressure[i] + pressure[j]) / (2.0 * density[j]) * spiky_grad(r)
            fv = VISC * MASS * visc_lap(r) / density[j]
            for a in range(3):
                f[a] += d[a] * (-fp / r) + (vel[j][a] - vel[i][a]) * fv
        acc.append([f[a] / density[i] + GRAV[a] for a in range(3)])
    return pos, neighbors, density, pressure, acc


def _parse_particle_output(text: str):
    it = iter(int(t) for t in text.split())
    nbrs = []
    for _ in range(N_PART):
        c = next(it)
        nbrs.append(sorted(next(it) for _ in range(c)))
    bad = next(it)

    def f(bits: int) -> float:
        return struct.unpack("<d", struct.pack("<Q", bits & (2**64 - 1)))[0]

    density = [f(next(it)) for _ in range(N_PART)]
    pressure = [f(next(it)) for _ in range(N_PART)]
    acc = [[f(next(it)) for _ in range(3)] for _ in range(N_PART)]
    nbytes = next(it)
    raw = bytes(next(it) for _ in range(nbytes))
    return nbrs, bad, density, pressure, acc, raw


def _check_particle_output(text: str) -> None:
    pk, vk = _particle_inputs()
    pos, ref_nbrs, ref_density, ref_pressure, ref_acc = _particle_reference(pk, vk)
    nbrs, bad, density, pressure, acc, raw = _parse_particle_output(text)

    assert nbrs == ref_nbrs, "neighbor sets differ from brute force"
    assert sum(len(x) for x in ref_nbrs) > 40, "test data has too few interactions to be meaningful"
    assert bad == 0, f"parallel passes differ from serial in {bad} values"
    for i in range(N_PART):
        assert density[i] == pytest.approx(ref_density[i], rel=1e-11, abs=1e-9), f"density[{i}]"
        assert pressure[i] == pytest.approx(ref_pressure[i], rel=1e-11, abs=1e-6), f"pressure[{i}]"
        for a in range(3):
            assert acc[i][a] == pytest.approx(ref_acc[i][a], rel=1e-9, abs=1e-6), f"acc[{i}][{a}]"
    assert len(raw) == 4 * 3 * N_PART
    want = struct.pack(f"<{3 * N_PART}f", *[c for p in pos for c in p])
    assert raw == want, "particles_pack_f32 bytes differ from float32 positions"


@pytest.mark.skipif(PAC is None, reason="pac_mini not available (set PAC_MINI)")
def test_particle_python_reference_fast(tmp_path: Path) -> None:
    pk, vk = _particle_inputs()
    res = _run(_build_fast(tmp_path, _particle_driver(pk, vk)))
    assert res.returncode == 0, res.stderr
    _check_particle_output(res.stdout)


@pytest.mark.skipif(not _llvm_available(), reason="LLVM backend (llvmlite) not available")
def test_particle_python_reference_llvm(tmp_path: Path) -> None:
    pk, vk = _particle_inputs()
    res = _run(_build_llvm(tmp_path, _particle_driver(pk, vk)))
    assert res.returncode == 0, res.stderr
    _check_particle_output(res.stdout)
