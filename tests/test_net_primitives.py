"""Tests for `libpa.net` raw IPv4 TCP primitives (`net_listen`, `net_accept`, `net_connect_v4`, `net_read`, `net_write`, `net_close`)."""
from __future__ import annotations

import socket
import subprocess
from pathlib import Path

from pa_lang.build import compile_pa


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_net_raw_tcp_loopback_and_edge_cases(tmp_path: Path) -> None:
    """In-process loopback TCP exchange, binary payload, EOF, and invalid-argument checks."""
    src = tmp_path / "net_loopback.pa"
    src.write_text(
        """\
from libpa.bytes import bytes_new
from libpa.cli import cli_arg
from libpa.net import net_accept, net_close, net_connect_v4, net_listen, net_read, net_write
from libpa.string import str_parse_i64

def main() -> int:
    port = str_parse_i64(cli_arg(1))
    bad_port = str_parse_i64(cli_arg(2))
    print(net_listen("127.0.0.1", 0, 8))
    print(net_listen("999.0.0.1", port, 8))
    print(net_connect_v4("127.0.0.1", bad_port))

    lfd = net_listen("localhost", port, 8)
    if lfd < 0:
        print("LISTEN_FAIL")
        return 1
    cfd = net_connect_v4("127.0.0.1", port)
    if cfd < 0:
        net_close(lfd)
        print("CONN_FAIL")
        return 2
    sfd = net_accept(lfd)
    if sfd < 0:
        net_close(cfd)
        net_close(lfd)
        print("ACCEPT_FAIL")
        return 3

    # Empty write & non-positive read checks
    print(net_write(cfd, b""))
    z = net_read(sfd, 0)
    print(len(z))

    # Binary payload with embedded NUL and high bytes
    payload = bytes_new(8)
    payload.append(u8(0))
    payload.append(u8(65))
    payload.append(u8(255))
    payload.append(u8(0))
    payload.append(u8(42))
    sent = net_write(cfd, payload)
    got = net_read(sfd, 64)
    chk = 0
    for i in range(len(got)):
        chk = chk + int(got[i]) * (i + 1)
    print(sent)
    print(len(got))
    print(chk)

    # Peer close -> EOF returns 0-length bytes
    net_close(cfd)
    eof_b = net_read(sfd, 64)
    print(len(eof_b))
    net_close(sfd)
    net_close(lfd)
    return 0
""",
        encoding="utf-8",
    )
    exe = compile_pa(str(src), out=str(tmp_path / "net_loopback"), mode="dev")
    port = _free_tcp_port()
    closed_port = _free_tcp_port()
    res = subprocess.run([str(exe), str(port), str(closed_port)], capture_output=True, text=True, timeout=15)
    assert res.returncode == 0, f"stderr={res.stderr}\nstdout={res.stdout}"
    # chk = 0*1 + 65*2 + 255*3 + 0*4 + 42*5 = 130 + 765 + 210 = 1105
    assert res.stdout == "-1\n-1\n-1\n0\n0\n5\n5\n1105\n0\n"


def test_net_epoll_nonblock_and_reuseport(tmp_path: Path) -> None:
    """Verify SO_REUSEPORT, fcntl(O_NONBLOCK), epoll_create/ctl/wait, and non-blocking read/write."""
    import sys

    if sys.platform != "linux":
        return
    src = tmp_path / "net_epoll.pa"
    src.write_text(
        """\
from libpa.bytes import as_bytes, bytes_new, from_utf8
from libpa.cli import cli_arg
from libpa.net import (
    EPOLLIN,
    EPOLL_CTL_ADD,
    EPOLL_CTL_DEL,
    NET_EAGAIN,
    net_accept,
    net_close,
    net_connect_v4,
    net_epoll_create,
    net_epoll_ctl,
    net_epoll_wait,
    net_listen_reuseport,
    net_read_nb,
    net_set_nonblock,
    net_write_nb,
)
from libpa.string import str_parse_i64

def main() -> int:
    port = str_parse_i64(cli_arg(1))
    l1 = net_listen_reuseport("127.0.0.1", port, 64)
    l2 = net_listen_reuseport("127.0.0.1", port, 64)
    print(1 if (l1 >= 0 and l2 >= 0) else 0)
    print(net_set_nonblock(l1, 1))
    print(net_set_nonblock(l2, 1))
    # Non-blocking accept with no pending clients returns -1 immediately
    print(net_accept(l1))

    ep = net_epoll_create()
    print(1 if ep >= 0 else 0)
    print(net_epoll_ctl(ep, EPOLL_CTL_ADD, l1, EPOLLIN, 101))
    print(net_epoll_ctl(ep, EPOLL_CTL_ADD, l2, EPOLLIN, 102))

    fds = [0] * 8
    evs = [0] * 8
    # Timeout with 0 ready events
    print(net_epoll_wait(ep, mut(fds), mut(evs), 8, 5))

    cfd = net_connect_v4("127.0.0.1", port)
    n = net_epoll_wait(ep, mut(fds), mut(evs), 8, 500)
    print(n)
    lhit = l1 if fds[0] == 101 else l2
    sfd = net_accept(lhit)
    print(1 if sfd >= 0 else 0)
    print(net_set_nonblock(sfd, 1))
    print(net_epoll_ctl(ep, EPOLL_CTL_ADD, sfd, EPOLLIN, 777))

    # Before client sends anything, non-blocking read must return NET_EAGAIN (-2)
    rx = bytes_new(64)
    print(net_read_nb(sfd, mut(rx), 64))

    w = net_write_nb(cfd, as_bytes("ping-epoll"))
    print(w)
    n2 = net_epoll_wait(ep, mut(fds), mut(evs), 8, 500)
    print(n2)
    print(fds[0])
    print(1 if (evs[0] & EPOLLIN) != 0 else 0)

    r1 = net_read_nb(sfd, mut(rx), 64)
    print(r1)
    print(from_utf8(rx))
    # Second read immediately returns NET_EAGAIN (-2)
    print(net_read_nb(sfd, mut(rx), 64))

    # Peer close -> EOF returns 0
    net_close(cfd)
    _ = net_epoll_wait(ep, mut(fds), mut(evs), 8, 500)
    print(net_read_nb(sfd, mut(rx), 64))

    print(net_epoll_ctl(ep, EPOLL_CTL_DEL, sfd, 0, 0))
    net_close(sfd)
    net_close(l1)
    net_close(l2)
    net_close(ep)
    return 0
""",
        encoding="utf-8",
    )
    exe = compile_pa(str(src), out=str(tmp_path / "net_epoll"), mode="dev")
    port = _free_tcp_port()
    res = subprocess.run([str(exe), str(port)], capture_output=True, text=True, timeout=15)
    assert res.returncode == 0, f"stderr={res.stderr}\nstdout={res.stdout}"
    assert res.stdout == "1\n0\n0\n-1\n1\n0\n0\n0\n1\n1\n0\n0\n-2\n10\n1\n777\n1\n10\nping-epoll\n-2\n0\n0\n"
