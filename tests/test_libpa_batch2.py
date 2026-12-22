"""Dual-backend (LLVM + pac_mini fast) regression tests for Batch 2 stdlib (BUG-206).

Covers:
- `libpa.hash.crc32`
- `libpa.ws` (RFC6455 accept key, handshake response, encode/decode, masked frames)
- `libpa.http_server` (request/header/query/response + zero name clash with `libpa.http` & `libpa.bytes`)
- `libpa.zip` (`zip_write_entries`, `zip_write_files`, verified with Python `zipfile.ZipFile`)
- `libpa.keyvault` (ChaCha20-Poly1305 BYOK vault, path-parameterized, AAD rename rejection)
- `libpa.gguf` (zero-copy mmap GGUF v3 header, KV, tensor lookup)
- `libpa.pab_icon` (`.paic v1` iconpack open/find + fixed-point vector rasterizer)
- `libpa.ui_markdown` (zero-libc Markdown height measurement & DrawBuf rendering)
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from pa_lang.build import compile_pa

ROOT = Path(__file__).resolve().parent.parent
STDLIB = ROOT / "pa_lang" / "stdlib"


def _find_pac_mini() -> Path | None:
    env = os.environ.get("PA_NATIVE_BIN")
    if env:
        cand = Path(env)
        if cand.is_dir():
            cand = cand / "pac_mini"
        if cand.exists():
            return cand
    for base in (ROOT.parent, ROOT.parent.parent):
        cand = base / "pa-core" / "dist" / "pac-standalone" / "bin" / "pac_mini"
        if cand.exists():
            return cand
    which = shutil.which("pac_mini")
    return Path(which) if which else None


PAC = _find_pac_mini()
_REQUIRES_PAC_MINI = pytest.mark.skipif(
    PAC is None or not PAC.exists(),
    reason="pac_mini (fast backend) not found",
)


def _write_minimal_gguf(path: Path) -> None:
    """Write a minimal valid GGUF v3 binary file (1 tensor 32xF32, 2 KV pairs)."""
    out = bytearray()
    out += b"GGUF"
    out += struct.pack("<IQQ", 3, 1, 2)
    # KV0: "test.n" -> U32 42
    out += struct.pack("<Q", 6) + b"test.n"
    out += struct.pack("<II", 4, 42)
    # KV1: "test.f" -> F32 2.5
    out += struct.pack("<Q", 6) + b"test.f"
    out += struct.pack("<If", 6, 2.5)
    # tensor0: "w0", 1D of 32, F32 (ttype=0), rel_off=0
    out += struct.pack("<Q", 2) + b"w0"
    out += struct.pack("<IQIQ", 1, 32, 0, 0)
    # align to 32 bytes then 32 * 4 zero bytes
    pad = (-len(out)) % 32
    out += b"\x00" * pad
    out += b"\x00" * (32 * 4)
    path.write_bytes(bytes(out))


def _write_minimal_paic(path: Path) -> None:
    """Write a minimal valid `.paic v1` icon pack containing one filled square icon 'home'."""
    path_bytes = struct.pack("<BBBB", 2, 0, 0, 0) + struct.pack(
        "<BhhBhhBhhBhhB",
        1, 0, 0,        # MOVE 0,0
        2, 1024, 0,     # LINE 1024,0
        2, 1024, 1024,  # LINE 1024,1024
        2, 0, 1024,     # LINE 0,1024
        5,              # CLOSE
    )
    names = b"home\x00"
    h = 2166136261
    for b in b"home":
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    bucket = h & 1
    hash_tbl = bytearray(8)
    struct.pack_into("<I", hash_tbl, bucket * 4, 1)
    struct.pack_into("<I", hash_tbl, (1 - bucket) * 4, 0)

    entries_off = 64
    hash_off = entries_off + 16
    names_off = hash_off + 8
    paths_off = names_off + len(names)

    hdr = bytearray(64)
    hdr[0:4] = b"PAIC"
    hdr[4] = 1  # version
    hdr[5] = 2  # ICON_STYLE_FILL
    hdr[6] = 16
    struct.pack_into(
        "<IIIIIIII",
        hdr,
        8,
        1,
        2,
        entries_off,
        hash_off,
        names_off,
        len(names),
        paths_off,
        len(path_bytes),
    )
    hdr[40:56] = b"demo" + b"\x00" * 12
    hdr[56:64] = b"MIT" + b"\x00" * 5
    entry = struct.pack("<IHHII", 0, 4, 0, 0, len(path_bytes))
    path.write_bytes(bytes(hdr) + entry + bytes(hash_tbl) + names + path_bytes)


def _render_core_b2_pa(work_dir: str, gguf_path: str) -> str:
    wd = work_dir.replace("\\", "/")
    gp = gguf_path.replace("\\", "/")
    return f'''
from libpa.bytes import as_bytes, bytes_append, bytes_new, url_decode
from libpa.gguf import gguf_kv_f32, gguf_kv_u32, gguf_open, gguf_tensor_find
from libpa.hash import crc32
from libpa.http_server import (
    http_content_length,
    http_header_value,
    http_parse_request,
    http_query_param,
    http_resp_bytes,
    http_resp_err_json,
    http_resp_json,
)
from libpa.io import fs_mmap_ro, fs_munmap_ro, fs_read_bytes, fs_write_bytes, fs_write_text
from libpa.keyvault import vault_delete, vault_get, vault_has, vault_is_safe_name, vault_put
from libpa.string import str_contains, str_empty, str_from_view
from libpa.ws import WS_OP_TEXT, ws_accept_key, ws_decode_frame, ws_encode_frame, ws_handshake_response
from libpa.zip import zip_write_entries, zip_write_files


def _check_crc_and_ws() -> int:
    if crc32("") != 0:
        return 1
    if crc32("123456789") != 3421780262:
        return 2
    acc = ws_accept_key("dGhlIHNhbXBsZSBub25jZQ==")
    if acc != "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=":
        return 3
    hs = ws_handshake_response("dGhlIHNhbXBsZSBub25jZQ==")
    if not str_contains(hs, "101 Switching Protocols") or not str_contains(hs, acc):
        return 4
    frame = ws_encode_frame(WS_OP_TEXT, as_bytes("hello"))
    dec = ws_decode_frame(span(frame, 0, len(frame)))
    if dec.valid != 1 or dec.opcode != WS_OP_TEXT or dec.consumed != 7 or len(dec.payload) != 5:
        return 5
    if int(dec.payload[0]) != 104 or int(dec.payload[4]) != 111:
        return 6
    # Masked client frame for "hi" with mask 0x37, 0xFA, 0x21, 0x3D
    mf = bytes_new(8)
    mf.append(u8(0x81))
    mf.append(u8(0x82))
    mf.append(u8(0x37))
    mf.append(u8(0xFA))
    mf.append(u8(0x21))
    mf.append(u8(0x3D))
    mf.append(u8(0x5F))
    mf.append(u8(0x93))
    mdec = ws_decode_frame(span(mf, 0, 8))
    if mdec.valid != 1 or mdec.opcode != WS_OP_TEXT or mdec.consumed != 8 or len(mdec.payload) != 2:
        return 7
    if int(mdec.payload[0]) != 104 or int(mdec.payload[1]) != 105:
        return 8
    return 0


def _check_http_server() -> int:
    raw = "GET /items?q=hello%20world&n=7 HTTP/1.1\\r\\nHost: localhost\\r\\nContent-Length: 5\\r\\n\\r\\nabcde"
    req = http_parse_request(raw)
    if req.header_end < 0 or req.method != "GET" or req.path != "/items" or req.body != "abcde":
        return 10
    hv = http_header_value(req.headers, "host")
    if hv != "localhost":
        return 11
    if http_content_length(raw) != 5:
        return 12
    qv = http_query_param(req.query, "q")
    if qv != "hello world":
        return 13
    nv = http_query_param(req.query, "n")
    if nv != "7":
        return 14
    rj = http_resp_json(200, "{{\\"ok\\":1}}")
    if not str_contains(rj, "HTTP/1.1 200 OK") or not str_contains(rj, "application/json"):
        return 15
    re = http_resp_err_json(404, "missing")
    if not str_contains(re, "404 Not Found") or not str_contains(re, "missing"):
        return 16
    rb = http_resp_bytes(status=200, content_type="application/octet-stream", extra_headers="", body_bv=as_bytes("XYZ"))
    if len(rb) < 20:
        return 17
    ud = url_decode("a%20b")
    if ud != "a b":
        return 18
    return 0


def _check_zip() -> int:
    s0 = str_empty()
    names = [s0] * 0
    n1 = str_from_view("a.txt")
    n2 = str_from_view("sub/b.txt")
    names.append(n1)
    names.append(n2)

    b0 = bytes_new(0)
    payloads = [b0] * 0
    p1 = bytes_new(8)
    bytes_append(mut(p1), as_bytes("hello"))
    p2 = bytes_new(16)
    bytes_append(mut(p2), as_bytes("world123"))
    payloads.append(p1)
    payloads.append(p2)

    if zip_write_entries("{wd}/e.zip", names, payloads) != 0:
        return 20

    f1 = "{wd}/src_a.txt"
    f2 = "{wd}/src_b.txt"
    if fs_write_text(f1, "hello") != 0 or fs_write_text(f2, "world123") != 0:
        return 21
    srcs = [s0] * 0
    sf1 = str_from_view(f1)
    sf2 = str_from_view(f2)
    srcs.append(sf1)
    srcs.append(sf2)
    if zip_write_files("{wd}/f.zip", srcs, names) != 0:
        return 22
    return 0


def _check_vault() -> int:
    if not vault_is_safe_name("api_key-1") or vault_is_safe_name("../bad") or vault_is_safe_name(""):
        return 30
    vdir = "{wd}/vault"
    if vault_put(vdir, "openai", "sk-secret-42") != 0:
        return 31
    if not vault_has(vdir, "openai"):
        return 32
    got = vault_get(vdir, "openai")
    if got != "sk-secret-42":
        return 33
    # Rename tamper test: copy openai.enc to other.enc -> AAD must reject decryption
    blob = fs_read_bytes("{wd}/vault/openai.enc")
    if fs_write_bytes("{wd}/vault/other.enc", span(blob, 0, len(blob))) != 0:
        return 34
    bad = vault_get(vdir, "other")
    if len(bad) != 0:
        return 35
    if vault_delete(vdir, "openai") != 0 or vault_has(vdir, "openai"):
        return 36
    return 0


def _check_gguf() -> int:
    bv = fs_mmap_ro("{gp}")
    if len(bv) == 0:
        return 40
    g = gguf_open(bv)
    if g.ok != 1 or g.version != 3 or g.n_tensors != 1 or g.n_kv != 2:
        fs_munmap_ro(bv)
        return 41
    if gguf_kv_u32(buf=bv, g=g, key="test.n", default=0) != 42:
        fs_munmap_ro(bv)
        return 42
    fv = gguf_kv_f32(buf=bv, g=g, key="test.f", default=0.0)
    if fv < 2.4 or fv > 2.6:
        fs_munmap_ro(bv)
        return 43
    tf = gguf_tensor_find(bv, g, "w0")
    if tf.found != 1 or tf.ne0 != 32:
        fs_munmap_ro(bv)
        return 44
    fs_munmap_ro(bv)
    return 0


def main() -> int:
    rc = _check_crc_and_ws()
    if rc != 0:
        print(f"FAIL crc_ws {{rc}}")
        return rc
    rc = _check_http_server()
    if rc != 0:
        print(f"FAIL http {{rc}}")
        return rc
    rc = _check_zip()
    if rc != 0:
        print(f"FAIL zip {{rc}}")
        return rc
    rc = _check_vault()
    if rc != 0:
        print(f"FAIL vault {{rc}}")
        return rc
    rc = _check_gguf()
    if rc != 0:
        print(f"FAIL gguf {{rc}}")
        return rc
    print("OK")
    return 0
'''


def _check_zips(work: Path) -> None:
    for name in ("e.zip", "f.zip"):
        zp = work / name
        assert zp.exists(), f"missing {name}"
        with zipfile.ZipFile(zp) as zf:
            assert zf.testzip() is None, f"{name} corrupt"
            assert zf.read("a.txt") == b"hello"
            assert zf.read("sub/b.txt") == b"world123"


def test_libpa_batch2_llvm(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    gguf = tmp_path / "mini.gguf"
    _write_minimal_gguf(gguf)
    src = tmp_path / "core_b2_llvm.pa"
    src.write_text(_render_core_b2_pa(str(work), str(gguf)).lstrip(), encoding="utf-8")
    exe = str(tmp_path / ("core_b2_llvm.exe" if sys.platform == "win32" else "core_b2_llvm"))
    built = compile_pa(str(src), out=exe, mode="dev")
    res = subprocess.run([built], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert res.returncode == 0, f"llvm rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}"
    assert res.stdout.strip() == "OK"
    _check_zips(work)


@_REQUIRES_PAC_MINI
def test_libpa_batch2_fast(tmp_path: Path) -> None:
    assert PAC is not None
    work = tmp_path / "work"
    work.mkdir()
    gguf = tmp_path / "mini.gguf"
    _write_minimal_gguf(gguf)
    src = tmp_path / "core_b2_fast.pa"
    src.write_text(_render_core_b2_pa(str(work), str(gguf)).lstrip(), encoding="utf-8")
    exe = tmp_path / "core_b2_fast"
    b = subprocess.run(
        [str(PAC), "build", "--backend", "fast", "--stdlib", str(STDLIB), "-o", str(exe), str(src)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert b.returncode == 0, f"fast build failed:\nstdout={b.stdout}\nstderr={b.stderr}"
    res = subprocess.run([str(exe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert res.returncode == 0, f"fast rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}"
    assert res.stdout.strip() == "OK"
    _check_zips(work)


@_REQUIRES_PAC_MINI
def test_libpa_batch2_ui_fast(tmp_path: Path) -> None:
    assert PAC is not None
    paic = tmp_path / "mini.paic"
    _write_minimal_paic(paic)
    paic_esc = str(paic).replace("\\", "/")
    ui_pa = f'''
from libpa.io import fs_mmap_ro, fs_munmap_ro
from libpa.pab_icon import (
    ICON_STYLE_FILL,
    VecClip,
    iconpack_find,
    iconpack_open,
    iconpack_path_by_name,
    raster_draw_icon_path,
)
from libpa.pab_raster import surface_new
from libpa.ui_markdown import MdBox, md_measure_height, md_render, md_theme_dark
from libpa.ui_pab import DrawCmd, db_new


def main() -> int:
    bv = fs_mmap_ro("{paic_esc}")
    pack = iconpack_open(bv)
    if pack.valid != 1 or pack.icon_count != 1:
        fs_munmap_ro(bv)
        return 1
    if iconpack_find(pack, "home") != 0:
        fs_munmap_ro(bv)
        return 2
    blob = iconpack_path_by_name(pack, "home")
    if len(blob) == 0:
        fs_munmap_ro(bv)
        return 3
    surf = surface_new(16, 16)
    clip = VecClip(x0=0, y0=0, x1=16, y1=16)
    cmd = DrawCmd(op=8, flags=0, x=0, y=0, w=16, h=16, color_argb=0xFFFF2200, arg0=0, arg1=ICON_STYLE_FILL)
    raster_draw_icon_path(s=mut(surf), clip=clip, dpi=1000, cmd=cmd, blob=blob)
    nonzero = 0
    i = 0
    while i < len(surf.back):
        if int(surf.back[i]) != 0:
            nonzero += 1
        i += 1
    fs_munmap_ro(bv)
    if nonzero < 100:
        return 4

    th = md_theme_dark()
    md = "# Title\\n\\nHello **bold** `code` [link](https://example.com)\\n\\n- item 1\\n- item 2\\n"
    h = md_measure_height(md, 400, th)
    if h <= 0:
        return 5
    b = db_new(128, 1024)
    box = MdBox(x=0, y=0, w=400, clip_y=0, clip_h=600, do_draw=1)
    h2 = md_render(b=mut(b), src=md, box=box, theme=th)
    if h2 <= 0 or b.cmd_count <= 0:
        return 6

    print("OK")
    return 0
'''
    src = tmp_path / "ui_b2_fast.pa"
    src.write_text(ui_pa.lstrip(), encoding="utf-8")
    exe = tmp_path / "ui_b2_fast"
    b = subprocess.run(
        [str(PAC), "build", "--backend", "fast", "--stdlib", str(STDLIB), "-o", str(exe), str(src)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert b.returncode == 0, f"ui fast build failed:\nstdout={b.stdout}\nstderr={b.stderr}"
    res = subprocess.run([str(exe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert res.returncode == 0, f"ui fast rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}"
    assert res.stdout.strip() == "OK"
