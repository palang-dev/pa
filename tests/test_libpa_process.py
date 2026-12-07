"""Tests for libpa.process cross-platform subprocess execution, RAII handles, and sandbox."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from pa_lang.build import compile_pa
from pa_lang.validator import check_source


def _run_pa(tmp_path: Path, src: str, name: str = "proc_test") -> str:
    p = tmp_path / f"{name}.pa"
    p.write_text(src, encoding="utf-8")
    exe = compile_pa(str(p), out=str(tmp_path / name), mode="dev")
    res = subprocess.run([str(exe)], capture_output=True, text=True, encoding="utf-8", check=True)
    return res.stdout.strip()


def test_process_args_stdin_cwd_env_and_large_dual_pipes(tmp_path: Path) -> None:
    py_exe = sys.executable.replace("\\", "\\\\")
    sub_dir = tmp_path / "work_sub"
    sub_dir.mkdir()
    sub_dir_s = str(sub_dir).replace("\\", "\\\\")
    which_bin = "cmd" if sys.platform == "win32" else "sh"

    out = _run_pa(
        tmp_path,
        f'''
from libpa.process import (
    proc_arg,
    proc_cmd,
    proc_cwd,
    proc_env,
    proc_exit_code,
    proc_ok,
    proc_run,
    proc_stderr,
    proc_stdin,
    proc_stdout,
    proc_which,
)
from libpa.string import str_trim

def main() -> int:
    # 1. Args + stdin + env + cwd + stdout & stderr simultaneously (>128KB each, zero pipe deadlock)
    c = proc_cmd("{py_exe}")
    proc_arg(mut(c), "-c")
    proc_arg(
        mut(c),
        "import os, sys; data = sys.stdin.read(); "
        "sys.stdout.write(os.environ['PA_TEST_K'] + ':' + os.path.basename(os.getcwd()) + ':' + data + 'A' * 140000); "
        "sys.stderr.write('E' * 140000)",
    )
    proc_cwd(mut(c), "{sub_dir_s}")
    proc_env(mut(c), "PA_TEST_K", "hello")
    proc_stdin(mut(c), "ping:")
    r = proc_run(c)
    print(1 if proc_ok(r) else 0)
    print(proc_exit_code(r))
    so = proc_stdout(r)
    se = proc_stderr(r)
    print(len(so))
    print(len(se))
    print(so[0:20])

    # 2. Non-zero exit code
    c2 = proc_cmd("{py_exe}")
    proc_arg(mut(c2), "-c")
    proc_arg(mut(c2), "import sys; sys.exit(42)")
    r2 = proc_run(c2)
    print(1 if proc_ok(r2) else 0)
    print(proc_exit_code(r2))

    # 3. proc_which
    w = proc_which("{which_bin}")
    print(1 if len(w) > 0 else 0)
    return 0
''',
    )
    lines = out.splitlines()
    assert lines[0] == "1"
    assert lines[1] == "0"
    assert int(lines[2]) == len("hello:work_sub:ping:") + 140000
    assert int(lines[3]) == 140000
    assert lines[4] == "hello:work_sub:ping:"
    assert lines[5] == "0"
    assert lines[6] == "42"
    assert lines[7] == "1"


def test_process_timeout_max_output_and_sandbox(tmp_path: Path) -> None:
    py_exe = sys.executable.replace("\\", "\\\\")
    out = _run_pa(
        tmp_path,
        f'''
from libpa.io import io_allow_exec, io_enable_sandbox
from libpa.process import (
    proc_arg,
    proc_cmd,
    proc_error,
    proc_exit_code,
    proc_max_output,
    proc_ok,
    proc_run,
    proc_stdout,
    proc_timed_out,
    proc_timeout_ms,
)
from libpa.string import str_contains

def main() -> int:
    # 1. Timeout enforcement
    ct = proc_cmd("{py_exe}")
    proc_arg(mut(ct), "-c")
    proc_arg(mut(ct), "import time; time.sleep(5)")
    proc_timeout_ms(mut(ct), 120)
    rt = proc_run(ct)
    print(1 if proc_timed_out(rt) else 0)
    print(proc_exit_code(rt))

    # 2. Max output truncation cap
    cm = proc_cmd("{py_exe}")
    proc_arg(mut(cm), "-c")
    proc_arg(mut(cm), "print('X' * 5000)")
    proc_max_output(mut(cm), 100)
    rm = proc_run(cm)
    print(len(proc_stdout(rm)))

    # 3. Sandbox blocks exec until explicitly allowed via io_allow_exec
    io_enable_sandbox()
    cs = proc_cmd("{py_exe}")
    proc_arg(mut(cs), "-c")
    proc_arg(mut(cs), "print('allowed')")
    r_denied = proc_run(cs)
    print(1 if proc_ok(r_denied) else 0)
    print(1 if str_contains(proc_error(r_denied), "PermissionError") else 0)

    io_allow_exec("{py_exe}")
    r_ok = proc_run(cs)
    print(1 if proc_ok(r_ok) else 0)
    print(len(proc_stdout(r_ok)) > 0)
    return 0
''',
    )
    assert out.splitlines() == ["1", "-2", "100", "0", "1", "1", "True"]


def test_process_static_lifetime_and_alias_safety() -> None:
    # Returning borrowed proc_stdout(res) over local ProcResult -> PA_E040
    s_esc = (
        "from libpa.process import proc_run_0, proc_stdout\n\n"
        "def bad() -> str_view:\n"
        "    r = proc_run_0(\"echo\")\n"
        "    return proc_stdout(r)\n"
    )
    assert any(d.code == "PA_E040" for d in check_source(s_esc, "proc_esc.pa"))

    # Aliasing ProcCmd / ProcResult -> PA_E070
    s_alias = (
        "from libpa.process import proc_cmd, proc_run\n\n"
        "def bad() -> int:\n"
        "    c1 = proc_cmd(\"echo\")\n"
        "    c2 = c1\n"
        "    r1 = proc_run(c2)\n"
        "    r2 = r1\n"
        "    return 0\n"
    )
    e070 = [d for d in check_source(s_alias, "proc_alias.pa") if d.code == "PA_E070"]
    assert len(e070) == 2
