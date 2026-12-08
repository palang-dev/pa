"""Dual-backend differential tests for `libpa.net` raw TCP primitives and `libpa.{csv,string}` helpers.

Verifies bit-for-bit parity across:
  1. Pure-Pa zero-libc `--backend fast` (x86-64 ELF64, `bootstrap/pa_dev_net.pa`)
  2. Pure-Pa `--backend llvm` (`pa_lang/runtime/std_net.c`)
  3. Reference Python frontend `pa_lang` (`compile_pa`)

Covers:
  - `net_listen`, `net_accept`, `net_connect_v4`, `net_read`, `net_write`, `net_close`
    (error handling, real IPv4 loopback server & client echo)
  - `csv_col_str`, `csv_col_i64` (CRLF trimming, leading spaces, negatives, multi-column)
  - `str_replace`, `str_empty`, `str_from_view` (pure-Pa fast backend without LLVM fallback)
"""
from __future__ import annotations

import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from pa_lang.build import compile_pa

REPO_ROOT = Path(__file__).resolve().parent.parent
BOOTSTRAP_DIR = REPO_ROOT / "bootstrap"
RUNTIME_CORE_C = REPO_ROOT / "pa_lang" / "runtime_core.c"
RUNTIME_STDLIB_C = REPO_ROOT / "pa_lang" / "runtime_stdlib.c"
STDLIB_DIR = REPO_ROOT / "pa_lang" / "stdlib"

pytestmark = pytest.mark.skipif(
    sys.platform != "linux",
    reason="x86-64 Linux ELF64 fast backend differential suite",
)


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def pac_mini_env(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    from pa_lang.native_backend import find_or_build_pac_mini

    work = tmp_path_factory.mktemp("net_diff")
    ir2obj = work / "ir2obj.py"
    ir2obj.write_text(
        f"#!{sys.executable}\n"
        "import sys, llvmlite.binding as llvm\n"
        "llvm.initialize_native_target()\n"
        "llvm.initialize_native_asmprinter()\n"
        "tm = llvm.Target.from_default_triple().create_target_machine(opt=2, reloc='pic')\n"
        "mod = llvm.parse_assembly(open(sys.argv[1], encoding='utf-8').read())\n"
        "mod.triple = tm.triple\n"
        "mod.data_layout = str(tm.target_data)\n"
        "mod.verify()\n"
        "try:\n"
        "    pb = llvm.create_pass_builder(tm, llvm.create_pipeline_tuning_options(speed_level=2))\n"
        "    pb.getModulePassManager().run(mod, pb)\n"
        "except Exception:\n"
        "    pass\n"
        "open(sys.argv[2], 'wb').write(tm.emit_object(mod))\n",
        encoding="utf-8",
    )
    ir2obj.chmod(ir2obj.stat().st_mode | stat.S_IXUSR)
    out = find_or_build_pac_mini()
    assert out is not None and out.is_file(), "failed to locate or build pac_mini"
    return out, ir2obj


def _build_with_backend(
    pac_mini_env: tuple[Path, Path],
    src_path: Path,
    work_dir: Path,
    backend: str,
    tag: str,
) -> Path:
    bin_path = work_dir / f"bin_{tag}_{backend}"
    if backend == "py":
        compile_pa(str(src_path), out=str(bin_path), mode="prod")
        return bin_path
    pac_mini, ir2obj = pac_mini_env
    cmd = [
        str(pac_mini),
        "build",
        "--backend",
        backend,
        "--stdlib",
        str(STDLIB_DIR),
        "-o",
        str(bin_path),
        str(src_path),
    ]
    if backend != "fast":
        cmd.extend([
            "--ir2obj",
            str(ir2obj),
            "--runtime",
            str(RUNTIME_CORE_C),
            "--stdlib-rt",
            str(RUNTIME_STDLIB_C),
        ])
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, f"{backend} build failed:\nstdout={res.stdout}\nstderr={res.stderr}"
    return bin_path


def test_net_error_handling_parity(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Invalid host/port/fd handling matches across fast, llvm, and py backends."""
    src = tmp_path / "net_errs.pa"
    src.write_text(
        """\
from libpa.net import net_accept, net_close, net_connect_v4, net_listen, net_read, net_write

def main() -> int:
    print(net_listen("127.0.0.1", 0, 8))
    print(net_listen("127.0.0.1", 70000, 8))
    print(net_listen("999.0.0.1", 18080, 8))
    print(net_listen("bad.host", 18080, 8))
    print(net_connect_v4("127.0.0.1", 0))
    print(net_connect_v4("not.an.ip", 80))
    print(net_accept(-1))
    b = net_read(-1, 64)
    print(len(b))
    print(net_write(-1, b"abc"))
    net_close(-1)
    return 0
""",
        encoding="utf-8",
    )
    outputs = {}
    for backend in ("fast", "llvm", "py"):
        exe = _build_with_backend(pac_mini_env, src, tmp_path, backend, "errs")
        run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
        assert run.returncode == 0, f"{backend} stderr={run.stderr}"
        outputs[backend] = run.stdout
    expected = "-1\n-1\n-1\n-1\n-1\n-1\n-1\n0\n-1\n"
    assert outputs["fast"] == expected
    assert outputs["llvm"] == expected
    assert outputs["py"] == expected


def test_net_tcp_server_echo_parity(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Pa TCP server accepts a real IPv4 client, reads, echoes with prefix, and closes."""
    src = tmp_path / "net_server.pa"
    src.write_text(
        """\
from libpa.bytes import as_bytes, from_utf8
from libpa.cli import cli_arg
from libpa.net import net_accept, net_close, net_listen, net_read, net_write
from libpa.string import sb_new, sb_push, sb_to_str, str_parse_i64

def main() -> int:
    port = str_parse_i64(cli_arg(1))
    lfd = net_listen("127.0.0.1", port, 16)
    if lfd < 0:
        print("LISTEN_FAIL")
        return 1
    cfd = net_accept(lfd)
    if cfd < 0:
        net_close(lfd)
        print("ACCEPT_FAIL")
        return 2
    req = net_read(cfd, 4096)
    sb = sb_new(len(req) + 16)
    sb_push(mut(sb), "ECHO:")
    sb_push(mut(sb), from_utf8(req))
    reply = sb_to_str(sb)
    sent = net_write(cfd, as_bytes(reply))
    net_close(cfd)
    net_close(lfd)
    print(sent)
    return 0
""",
        encoding="utf-8",
    )
    outputs = {}
    replies = {}
    for backend in ("fast", "llvm", "py"):
        exe = _build_with_backend(pac_mini_env, src, tmp_path, backend, "srv")
        port = _free_tcp_port()
        proc = subprocess.Popen(
            [str(exe), str(port)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        got = b""
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1.0) as cli:
                    cli.sendall(b"ping-palang-42")
                    chunks = []
                    while True:
                        chunk = cli.recv(4096)
                        if not chunk:
                            break
                        chunks.append(chunk)
                    got = b"".join(chunks)
                break
            except OSError:
                time.sleep(0.02)
        out, err = proc.communicate(timeout=10)
        assert proc.returncode == 0, f"{backend} failed: stdout={out} stderr={err}"
        outputs[backend] = out.strip()
        replies[backend] = got
    assert replies["fast"] == b"ECHO:ping-palang-42"
    assert replies["llvm"] == b"ECHO:ping-palang-42"
    assert replies["py"] == b"ECHO:ping-palang-42"
    assert outputs["fast"] == "19"
    assert outputs["llvm"] == "19"
    assert outputs["py"] == "19"


def test_net_tcp_client_parity(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """Pa TCP client connects via net_connect_v4, sends payload, reads reply, and closes."""
    src = tmp_path / "net_client.pa"
    src.write_text(
        """\
from libpa.bytes import from_utf8
from libpa.cli import cli_arg
from libpa.net import net_close, net_connect_v4, net_read, net_write
from libpa.string import str_parse_i64

def main() -> int:
    port = str_parse_i64(cli_arg(1))
    fd = net_connect_v4("127.0.0.1", port)
    if fd < 0:
        print("CONNECT_FAIL")
        return 1
    sent = net_write(fd, b"HELLO_PA_NET")
    resp = net_read(fd, 4096)
    net_close(fd)
    print(sent)
    print(from_utf8(resp))
    return 0
""",
        encoding="utf-8",
    )
    outputs = {}
    for backend in ("fast", "llvm", "py"):
        exe = _build_with_backend(pac_mini_env, src, tmp_path, backend, "cli")
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        port = int(srv.getsockname()[1])
        srv.listen(4)
        received: list[bytes] = []

        def _serve() -> None:
            try:
                conn, _ = srv.accept()
                with conn:
                    data = conn.recv(4096)
                    received.append(data)
                    conn.sendall(b"OK:" + data)
            finally:
                srv.close()

        th = threading.Thread(target=_serve, daemon=True)
        th.start()
        run = subprocess.run([str(exe), str(port)], capture_output=True, text=True, timeout=15)
        th.join(timeout=5.0)
        assert run.returncode == 0, f"{backend} stderr={run.stderr}"
        assert received == [b"HELLO_PA_NET"]
        outputs[backend] = run.stdout
    expected = "12\nOK:HELLO_PA_NET\n"
    assert outputs["fast"] == expected
    assert outputs["llvm"] == expected
    assert outputs["py"] == expected


def test_csv_col_and_string_helpers_parity(pac_mini_env: tuple[Path, Path], tmp_path: Path) -> None:
    """`csv_col_str`, `csv_col_i64`, `str_replace`, `str_empty`, `str_from_view` match 3-way."""
    src = tmp_path / "csv_str_helpers.pa"
    src.write_text(
        """\
from libpa.csv import csv_col_i64, csv_col_str, csv_next_row_cols
from libpa.string import str_empty, str_from_view, str_replace

def main() -> int:
    data = "alice,  42,-17\\r\\nbob,0,999\\n"
    n = len(data)
    cols = [0] * 3
    pos = 0
    while pos < n:
        rstart = pos
        lend = csv_next_row_cols(data, pos, n, 44, mut(cols))
        name = csv_col_str(data, rstart, cols, 0)
        v1 = csv_col_i64(data, rstart, cols, 1)
        v2 = csv_col_i64(data, rstart, cols, 2)
        print(name)
        print(v1)
        print(v2)
        pos = lend + 1
    e = str_empty()
    print(len(e))
    v = str_from_view(data[0:5])
    print(v)
    r1 = str_replace("foo-bar-foo-foo", "foo", "BAZ")
    r2 = str_replace("aaa", "a", "xy")
    r3 = str_replace("unchanged", "zzz", "!")
    r4 = str_replace("keep", "", "X")
    print(r1)
    print(r2)
    print(r3)
    print(r4)
    return 0
""",
        encoding="utf-8",
    )
    outputs = {}
    for backend in ("fast", "llvm", "py"):
        exe = _build_with_backend(pac_mini_env, src, tmp_path, backend, "helpers")
        run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
        assert run.returncode == 0, f"{backend} stderr={run.stderr}"
        outputs[backend] = run.stdout
    expected = (
        "alice\n42\n-17\n"
        "bob\n0\n999\n"
        "0\n"
        "alice\n"
        "BAZ-bar-BAZ-BAZ\n"
        "xyxyxy\n"
        "unchanged\n"
        "keep\n"
    )
    assert outputs["fast"] == expected
    assert outputs["llvm"] == expected
    assert outputs["py"] == expected
