"""Tests for ``libpa.geom3d``: binary STL parsing, mesh properties, and linear vs BVH raycasting.

Runs on:
* ``--backend fast`` x86-64 (requires ``PAC_MINI``, ``PA_NATIVE_BIN``, or ``pac_mini`` on PATH);
* ``--backend fast --target aarch64-linux`` cross-compilation;
* ``--backend llvm`` via ``pa_lang.build.compile_pa(..., mode="prod")`` (requires ``llvmlite``).
"""
from __future__ import annotations

import os
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STDLIB = ROOT / "pa_lang" / "stdlib"
PAC = os.environ.get("PAC_MINI") or os.environ.get("PA_NATIVE_BIN") or shutil.which("pac_mini")


def _llvm_available() -> bool:
    try:
        from pa_lang.build import compile_pa  # noqa: F401
        import llvmlite  # noqa: F401
    except Exception:
        return False
    return True


def _build_fast(tmp_path: Path, src_text: str, name: str = "t", target: str | None = None) -> Path:
    src = tmp_path / f"{name}.pa"
    src.write_text(src_text, encoding="utf-8")
    exe = tmp_path / name
    cmd = [PAC, "build", "--backend", "fast", "--stdlib", str(STDLIB), "-o", str(exe), str(src)]
    if target:
        cmd[2:2] = ["--target", target]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, f"fast build failed ({target or 'x86_64'}):\n{res.stdout}{res.stderr}"
    return exe


def _build_llvm(tmp_path: Path, src_text: str, name: str = "t_llvm") -> Path:
    from pa_lang.build import compile_pa

    src = tmp_path / f"{name}.pa"
    src.write_text(src_text, encoding="utf-8")
    return Path(compile_pa(str(src), out=str(tmp_path / name), mode="prod"))


def _run(exe: Path) -> subprocess.CompletedProcess:
    return subprocess.run([str(exe)], capture_output=True, text=True, timeout=120)


# ---------------------------------------------------------------------------
# Pure-Python binary STL generation helpers
# ---------------------------------------------------------------------------

Vec3T = tuple[float, float, float]
TriT = tuple[Vec3T, Vec3T, Vec3T, Vec3T]


def _pack_stl(triangles: list[TriT], header: bytes = b"PA_GEOM3D_TEST") -> bytes:
    hdr = header[:80].ljust(80, b"\x00")
    out = bytearray(hdr)
    out += struct.pack("<I", len(triangles))
    for nrm, v0, v1, v2 in triangles:
        out += struct.pack("<12fH", *nrm, *v0, *v1, *v2, 0)
    return bytes(out)


def _box_triangles(x0: float, x1: float, y0: float, y1: float, z0: float, z1: float) -> list[TriT]:
    """Return 12 outward-facing CCW triangles for axis-aligned box [x0,x1] x [y0,y1] x [z0,z1]."""
    p000 = (x0, y0, z0)
    p100 = (x1, y0, z0)
    p010 = (x0, y1, z0)
    p110 = (x1, y1, z0)
    p001 = (x0, y0, z1)
    p101 = (x1, y0, z1)
    p011 = (x0, y1, z1)
    p111 = (x1, y1, z1)
    return [
        # -z face
        ((0.0, 0.0, -1.0), p000, p010, p110),
        ((0.0, 0.0, -1.0), p000, p110, p100),
        # +z face
        ((0.0, 0.0, 1.0), p001, p101, p111),
        ((0.0, 0.0, 1.0), p001, p111, p011),
        # -y face
        ((0.0, -1.0, 0.0), p000, p100, p101),
        ((0.0, -1.0, 0.0), p000, p101, p001),
        # +y face
        ((0.0, 1.0, 0.0), p010, p011, p111),
        ((0.0, 1.0, 0.0), p010, p111, p110),
        # -x face
        ((-1.0, 0.0, 0.0), p000, p001, p011),
        ((-1.0, 0.0, 0.0), p000, p011, p010),
        # +x face
        ((1.0, 0.0, 0.0), p100, p110, p111),
        ((1.0, 0.0, 0.0), p100, p111, p101),
    ]


def _pa_bytes_literal(data: bytes) -> str:
    return 'b"' + "".join(f"\\x{b:02x}" for b in data) + '"'


def _bits_to_float(bits: int) -> float:
    return struct.unpack("<d", struct.pack("<Q", bits & ((1 << 64) - 1)))[0]


_F2B_PA = """\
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
"""


# ---------------------------------------------------------------------------
# 1. stl_parse_into edge cases
# ---------------------------------------------------------------------------


def _stl_parse_driver() -> str:
    trunc_buf = b"SHORT_STL_HEADER" + b"\x00" * 24  # 40 bytes (< 84)
    mismatch_short = b"MISMATCH".ljust(80, b"\x00") + struct.pack("<I", 1) + b"\x00" * 16  # 100 != 134
    mismatch_long = b"EXTRA".ljust(80, b"\x00") + struct.pack("<I", 0) + b"\x00"  # 85 != 84
    empty_stl = _pack_stl([])  # 84 bytes, 0 triangles
    degen_stl = _pack_stl(
        [
            # Valid triangle 1: area = 0.5
            ((0.0, 0.0, 1.0), (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
            # Degenerate: coincident vertices (area = 0)
            ((0.0, 0.0, 1.0), (1.0, 2.0, 3.0), (1.0, 2.0, 3.0), (4.0, 5.0, 6.0)),
            # Degenerate: collinear vertices (area = 0)
            ((0.0, 0.0, 1.0), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0), (2.0, 2.0, 2.0)),
            # Degenerate: tiny area = 5e-11 < 1e-8
            ((0.0, 0.0, 1.0), (0.0, 0.0, 0.0), (1e-5, 0.0, 0.0), (0.0, 1e-5, 0.0)),
            # Valid triangle 2: area = 2.0
            ((0.0, 0.0, 1.0), (0.0, 0.0, 0.0), (2.0, 0.0, 0.0), (0.0, 2.0, 0.0)),
        ]
    )
    return f"""\
from libpa.geom3d import Tri3, stl_parse_into


def main() -> int:
    t1: Vec[Tri3] = []
    r1 = stl_parse_into({_pa_bytes_literal(trunc_buf)}, mut(t1))
    print(r1)
    print(len(t1))

    t2: Vec[Tri3] = []
    r2 = stl_parse_into({_pa_bytes_literal(mismatch_short)}, mut(t2))
    print(r2)
    print(len(t2))

    t3: Vec[Tri3] = []
    r3 = stl_parse_into({_pa_bytes_literal(mismatch_long)}, mut(t3))
    print(r3)
    print(len(t3))

    t4: Vec[Tri3] = []
    r4 = stl_parse_into({_pa_bytes_literal(empty_stl)}, mut(t4))
    print(r4)
    print(len(t4))

    t5: Vec[Tri3] = []
    r5 = stl_parse_into({_pa_bytes_literal(degen_stl)}, mut(t5))
    print(r5)
    print(len(t5))
    return 0
"""


def _check_stl_parse_output(stdout: str) -> None:
    vals = [int(x) for x in stdout.split()]
    assert vals == [
        -1, 0,  # truncated (< 84B)
        -1, 0,  # mismatched short
        -1, 0,  # mismatched extra byte
        0, 0,   # valid 0-triangle STL
        2, 2,   # 5 triangles -> 3 degenerate filtered out, 2 kept
    ]


@pytest.mark.skipif(PAC is None, reason="pac_mini not available (set PAC_MINI)")
def test_stl_parse_fast(tmp_path: Path) -> None:
    res = _run(_build_fast(tmp_path, _stl_parse_driver(), name="stl_parse"))
    assert res.returncode == 0, res.stderr
    _check_stl_parse_output(res.stdout)


@pytest.mark.skipif(PAC is None, reason="pac_mini not available (set PAC_MINI)")
def test_stl_parse_aarch64(tmp_path: Path) -> None:
    _build_fast(tmp_path, _stl_parse_driver(), name="stl_parse_a64", target="aarch64-linux")


@pytest.mark.skipif(not _llvm_available(), reason="LLVM backend (llvmlite) not available")
def test_stl_parse_llvm(tmp_path: Path) -> None:
    res = _run(_build_llvm(tmp_path, _stl_parse_driver(), name="stl_parse_llvm"))
    assert res.returncode == 0, res.stderr
    _check_stl_parse_output(res.stdout)


# ---------------------------------------------------------------------------
# 2. mesh_compute_props on non-unit translated/scaled box [1,3] x [-2,2] x [0,5]
# ---------------------------------------------------------------------------


def _mesh_props_driver() -> str:
    box_stl = _pack_stl(_box_triangles(1.0, 3.0, -2.0, 2.0, 0.0, 5.0))
    return f"""\
from libpa.geom3d import Tri3, stl_parse_into, mesh_compute_props

{_F2B_PA}

def main() -> int:
    tris: Vec[Tri3] = []
    cnt = stl_parse_into({_pa_bytes_literal(box_stl)}, mut(tris))
    print(cnt)
    p = mesh_compute_props(tris)
    print(f2b(p.area))
    print(f2b(p.volume))
    print(f2b(p.centroid.x))
    print(f2b(p.centroid.y))
    print(f2b(p.centroid.z))
    print(f2b(p.bounds.min_pt.x))
    print(f2b(p.bounds.min_pt.y))
    print(f2b(p.bounds.min_pt.z))
    print(f2b(p.bounds.max_pt.x))
    print(f2b(p.bounds.max_pt.y))
    print(f2b(p.bounds.max_pt.z))
    return 0
"""


def _check_mesh_props_output(stdout: str) -> None:
    tokens = [int(x) for x in stdout.split()]
    assert len(tokens) == 12
    cnt = tokens[0]
    assert cnt == 12
    area, vol, cx, cy, cz, mnx, mny, mnz, mxx, mxy, mxz = [_bits_to_float(b) for b in tokens[1:]]
    assert area == pytest.approx(76.0, abs=1e-5)
    assert vol == pytest.approx(40.0, abs=1e-5)
    assert (cx, cy, cz) == pytest.approx((2.0, 0.0, 2.5), abs=1e-5)
    assert (mnx, mny, mnz) == pytest.approx((1.0, -2.0, 0.0), abs=1e-5)
    assert (mxx, mxy, mxz) == pytest.approx((3.0, 2.0, 5.0), abs=1e-5)


@pytest.mark.skipif(PAC is None, reason="pac_mini not available (set PAC_MINI)")
def test_mesh_props_fast(tmp_path: Path) -> None:
    res = _run(_build_fast(tmp_path, _mesh_props_driver(), name="mesh_props"))
    assert res.returncode == 0, res.stderr
    _check_mesh_props_output(res.stdout)


@pytest.mark.skipif(PAC is None, reason="pac_mini not available (set PAC_MINI)")
def test_mesh_props_aarch64(tmp_path: Path) -> None:
    _build_fast(tmp_path, _mesh_props_driver(), name="mesh_props_a64", target="aarch64-linux")


@pytest.mark.skipif(not _llvm_available(), reason="LLVM backend (llvmlite) not available")
def test_mesh_props_llvm(tmp_path: Path) -> None:
    res = _run(_build_llvm(tmp_path, _mesh_props_driver(), name="mesh_props_llvm"))
    assert res.returncode == 0, res.stderr
    _check_mesh_props_output(res.stdout)


# ---------------------------------------------------------------------------
# 3. bvh_build_into + bvh_intersect vs ray_mesh_intersect_linear (36 tris)
# ---------------------------------------------------------------------------

# 3 disjoint boxes (36 triangles total):
#   Box 0 (tris  0..11): [-1, 1] x [-1, 1] x [2, 4]
#   Box 1 (tris 12..23): [-1, 1] x [-1, 1] x [6, 8]
#   Box 2 (tris 24..35): [ 3, 5] x [ 1, 3] x [3, 5]
# Each ray: (ox, oy, oz, dx, dy, dz, cull_back, expected_hit, expected_box_or_none, expected_t_or_none)
RAY_CASES: list[tuple[float, float, float, float, float, float, bool, bool, int | None, float | None]] = [
    # Axis-aligned rays (dx==0, dy==0, or dz==0 -> exercises _bvh_intersect_safe)
    (0.25, -0.25, 0.0, 0.0, 0.0, 1.0, True, True, 0, 2.0),
    (0.25, -0.25, 10.0, 0.0, 0.0, -1.0, True, True, 1, 2.0),
    (-3.0, 2.25, 4.25, 1.0, 0.0, 0.0, True, True, 2, 6.0),
    (3.75, -2.0, 3.25, 0.0, 1.0, 0.0, True, True, 2, 3.0),
    (0.0, 5.0, 0.0, 0.0, 0.0, 1.0, True, False, None, None),
    # Diagonal rays hitting front / back / offset boxes
    (-2.0, -1.5, 0.0, 0.75, 0.4, 1.0, True, True, 0, None),
    (-2.5, -1.5, 4.5, 0.7, 0.4, 0.6, True, True, 1, None),
    (0.0, 0.0, 0.0, 4.2, 2.3, 3.8, True, True, 2, None),
    (2.0, 1.5, 11.0, -0.4, -0.3, -1.0, True, True, 1, None),
    # Miss rays (diagonal)
    (0.0, 0.0, 0.0, -1.0, 2.0, 0.3, True, False, None, None),
    (0.0, 0.0, 0.0, 0.2, 0.3, -1.0, True, False, None, None),
    # Interior rays: cull_back=True vs cull_back=False
    # Inside Box 0 pointing +z: cull_back skips Box 0 backface and hits Box 1 front face at t=3.0
    (0.25, -0.25, 3.0, 0.0, 0.0, 1.0, True, True, 1, 3.0),
    # Inside Box 0 pointing +z: cull_back=False hits Box 0 backface at t=1.0
    (0.25, -0.25, 3.0, 0.0, 0.0, 1.0, False, True, 0, 1.0),
    # Inside Box 2 diagonal: cull_back=True misses everything; cull_back=False hits Box 2 wall
    (4.25, 1.75, 4.25, 0.3, 0.5, 0.7, True, False, None, None),
    (4.25, 1.75, 4.25, 0.3, 0.5, 0.7, False, True, 2, None),
]


def _raycast_driver() -> str:
    tris = (
        _box_triangles(-1.0, 1.0, -1.0, 1.0, 2.0, 4.0)
        + _box_triangles(-1.0, 1.0, -1.0, 1.0, 6.0, 8.0)
        + _box_triangles(3.0, 5.0, 1.0, 3.0, 3.0, 5.0)
    )
    assert len(tris) == 36
    stl_bytes = _pack_stl(tris)

    ox_list = [r[0] for r in RAY_CASES]
    oy_list = [r[1] for r in RAY_CASES]
    oz_list = [r[2] for r in RAY_CASES]
    dx_list = [r[3] for r in RAY_CASES]
    dy_list = [r[4] for r in RAY_CASES]
    dz_list = [r[5] for r in RAY_CASES]
    cull_list = [1 if r[6] else 0 for r in RAY_CASES]

    return f"""\
from libpa.geom3d import Vec3, Tri3, Ray3, BvhNode, stl_parse_into, bvh_build_into, bvh_intersect, ray_mesh_intersect_linear

{_F2B_PA}

def main() -> int:
    tris: Vec[Tri3] = []
    cnt = stl_parse_into({_pa_bytes_literal(stl_bytes)}, mut(tris))
    if cnt != 36:
        return 1
    indices: Vec[int] = []
    nodes: Vec[BvhNode] = []
    root = bvh_build_into(tris=tris, indices=mut(indices), nodes=mut(nodes))
    if root != 0 or len(nodes) == 0:
        return 2

    ox = {ox_list!r}
    oy = {oy_list!r}
    oz = {oz_list!r}
    dx = {dx_list!r}
    dy = {dy_list!r}
    dz = {dz_list!r}
    cull = {cull_list!r}
    nrays = {len(RAY_CASES)}

    for i in range(nrays):
        ray = Ray3(origin=Vec3(x=ox[i], y=oy[i], z=oz[i]), dir=Vec3(x=dx[i], y=dy[i], z=dz[i]))
        cb = cull[i] != 0
        h = ray_mesh_intersect_linear(ray=ray, tris=tris, cull_back=cb, t_min=1e-6, t_max=1e30)
        print(1 if h.hit else 0)
        print(h.tri_idx)
        print(f2b(h.t))

    for i in range(nrays):
        ray = Ray3(origin=Vec3(x=ox[i], y=oy[i], z=oz[i]), dir=Vec3(x=dx[i], y=dy[i], z=dz[i]))
        cb = cull[i] != 0
        h = bvh_intersect(ray=ray, tris=tris, indices=indices, nodes=nodes, cull_back=cb)
        print(1 if h.hit else 0)
        print(h.tri_idx)
        print(f2b(h.t))

    return 0
"""


def _check_raycast_output(stdout: str) -> None:
    lines = stdout.strip().splitlines()
    n = len(RAY_CASES)
    assert len(lines) == 6 * n, f"expected {6 * n} output lines, got {len(lines)}"
    lin_lines = lines[: 3 * n]
    bvh_lines = lines[3 * n :]

    # Exact stdout parity between linear and BVH passes
    assert bvh_lines == lin_lines, "BVH stdout differs from linear raycast stdout"

    for i, case in enumerate(RAY_CASES):
        _, _, _, _, _, _, _, exp_hit, exp_box, exp_t = case
        lin_hit = int(lin_lines[3 * i]) != 0
        lin_tri = int(lin_lines[3 * i + 1])
        lin_t = _bits_to_float(int(lin_lines[3 * i + 2]))

        bvh_hit = int(bvh_lines[3 * i]) != 0
        bvh_tri = int(bvh_lines[3 * i + 1])
        bvh_t = _bits_to_float(int(bvh_lines[3 * i + 2]))

        assert bvh_hit == lin_hit, f"ray {i}: hit mismatch"
        assert bvh_tri == lin_tri, f"ray {i}: tri_idx mismatch ({bvh_tri} vs {lin_tri})"
        assert abs(bvh_t - lin_t) <= 1e-6, f"ray {i}: t mismatch ({bvh_t} vs {lin_t})"

        assert bvh_hit == exp_hit, f"ray {i}: expected hit={exp_hit}, got {bvh_hit}"
        if exp_hit:
            assert exp_box is not None
            assert exp_box * 12 <= bvh_tri < (exp_box + 1) * 12, (
                f"ray {i}: expected box {exp_box} (tris {exp_box * 12}..{exp_box * 12 + 11}), got tri {bvh_tri}"
            )
            if exp_t is not None:
                assert bvh_t == pytest.approx(exp_t, abs=1e-6), f"ray {i}: expected t={exp_t}, got {bvh_t}"
        else:
            assert bvh_tri == -1, f"ray {i}: miss should have tri_idx == -1"


@pytest.mark.skipif(PAC is None, reason="pac_mini not available (set PAC_MINI)")
def test_bvh_vs_linear_fast(tmp_path: Path) -> None:
    res = _run(_build_fast(tmp_path, _raycast_driver(), name="bvh_raycast"))
    assert res.returncode == 0, res.stderr
    _check_raycast_output(res.stdout)


@pytest.mark.skipif(PAC is None, reason="pac_mini not available (set PAC_MINI)")
def test_bvh_vs_linear_aarch64(tmp_path: Path) -> None:
    _build_fast(tmp_path, _raycast_driver(), name="bvh_raycast_a64", target="aarch64-linux")


@pytest.mark.skipif(not _llvm_available(), reason="LLVM backend (llvmlite) not available")
def test_bvh_vs_linear_llvm(tmp_path: Path) -> None:
    res = _run(_build_llvm(tmp_path, _raycast_driver(), name="bvh_raycast_llvm"))
    assert res.returncode == 0, res.stderr
    _check_raycast_output(res.stdout)


@pytest.mark.skipif(
    PAC is None or not _llvm_available(),
    reason="requires both pac_mini (fast backend) and llvmlite (LLVM backend)",
)
def test_bvh_fast_llvm_stdout_parity(tmp_path: Path) -> None:
    src = _raycast_driver()
    res_fast = _run(_build_fast(tmp_path, src, name="parity_fast"))
    res_llvm = _run(_build_llvm(tmp_path, src, name="parity_llvm"))
    assert res_fast.returncode == 0, res_fast.stderr
    assert res_llvm.returncode == 0, res_llvm.stderr
    assert res_fast.stdout == res_llvm.stdout
