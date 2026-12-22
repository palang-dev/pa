"""Tests for `pac sig --pai`, `-o`, `--include-private`, and additive `--json` fields."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from pa_lang import native_backend
from pa_lang.cli import main as pac_main


def test_pac_sig_pai_directory_summary(tmp_path: Path, capsys) -> None:
    sub = tmp_path / "sub"
    sub.mkdir()
    skip = tmp_path / "__pycache__"
    skip.mkdir()
    (skip / "ignored.pa").write_text("def nope() -> int:\n    return 0\n", encoding="utf-8")
    (tmp_path / ".hidden.pa").write_text("def hidden_file() -> int:\n    return 0\n", encoding="utf-8")
    (tmp_path / "foo.__pac_test.pa").write_text("def test_x() -> int:\n    return 0\n", encoding="utf-8")

    # 14 constants to test >12 truncation + multi-line string + struct + methods + decorators
    const_lines = "\n".join(f"C_{i:02d} = {i}" for i in range(14))
    (tmp_path / "alpha.pa").write_text(
        f"import libpa.io, libpa.bytes as b\n"
        f"from libpa.string import sb_new, sb_push\n"
        f"from .sub import helper\n\n"
        f"{const_lines}\n\n"
        f"@struct\n"
        f"class Empty:\n"
        f"    pass\n\n"
        f"@struct\n"
        f"class Box:\n"
        f"    w: float\n"
        f"    h: float\n\n"
        f"    def area(self) -> float:\n"
        f"        return self.w * self.h\n\n"
        f"    def _secret_method(self) -> int:\n"
        f"        return 1\n\n"
        f"@export\n"
        f"def entry(x: int) -> int:\n"
        f"    return x\n\n"
        f"@inline\n"
        f"def _priv(v) -> int:\n"
        f"    \"\"\"multi\n"
        f"    line\n"
        f"    doc\"\"\"\n"
        f"    return v + 1\n",
        encoding="utf-8",
    )
    (sub / "beta.pa").write_text(
        "def helper(a, b) -> int:\n"
        "    return a + b\n",
        encoding="utf-8",
    )

    assert pac_main(["sig", "--python-backend", "--pai", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert str(tmp_path) not in out
    assert out.startswith("# pa-index v1 | files=2 | symbols=5\n")
    assert "@mod alpha.pa (L1-L44)" in out
    assert "  deps: libpa.io, libpa.bytes, libpa.string, .sub" in out
    assert "  consts: C_00, C_01, C_02, C_03, C_04, C_05, C_06, C_07, C_08, C_09, C_10, C_11 (+2 more)  # L5-L18" in out
    assert "  @struct Empty {}  # L20-L22" in out
    assert "  @struct Box { w: float, h: float }  # L24-L33" in out
    assert "    def area(self) -> float  # L29-L30" in out
    assert "_secret_method" not in out
    assert "  @export def entry(x: int) -> int  # L35-L37" in out
    assert "_priv" not in out
    assert "@mod sub/beta.pa (L1-L2)" in out
    assert "  def helper(a, b) -> int  # L1-L2" in out

    # --include-private and -o output
    out_file = tmp_path / "INDEX.pai"
    assert pac_main(["sig", "--python-backend", "--pai", "--include-private", "-o", str(out_file), str(tmp_path)]) == 0
    assert capsys.readouterr().out == ""
    saved = out_file.read_text(encoding="utf-8")
    assert saved.startswith("# pa-index v1 | files=2 | symbols=7\n")
    assert "    def _secret_method(self) -> int  # L32-L33" in saved
    assert "  @inline def _priv(v) -> int  # L39-L44" in saved
    assert saved.endswith("\n") and not saved.endswith("\n\n")


def test_pac_sig_pai_single_file_and_json_fields(tmp_path: Path, capsys) -> None:
    f = tmp_path / "mod.pa"
    f.write_text(
        "from libpa.math import abs_i64\n"
        "MAX_N = 8\n"
        "MIN_N = 1\n\n"
        "@parallel\n"
        "def kernel(xs: list[int, 8]) -> void:\n"
        "    pass\n",
        encoding="utf-8",
    )
    assert pac_main(["sig", "--python-backend", "--pai", str(f)]) == 0
    out = capsys.readouterr().out
    assert "@mod mod.pa (L1-L7)" in out
    assert "  deps: libpa.math" in out
    assert "  consts: MAX_N, MIN_N  # L2-L3" in out
    assert "  @parallel def kernel(xs: list[int, 8]) -> void  # L5-L7" in out

    assert pac_main(["sig", "--python-backend", "--json", str(f)]) == 0
    j = json.loads(capsys.readouterr().out)
    assert j[0]["deps"] == ["libpa.math"]
    assert j[0]["symbols"][0]["line"] == 6
    assert j[0]["symbols"][0]["end_line"] == 7


class _FakePacMini:
    """Canned-stdout stand-in for the `pac_mini` binary (no POSIX shell stub, works on all OSes)."""

    def __init__(self, monkeypatch, tmp_path: Path, stdout: str) -> None:
        self.stdout = stdout
        self.calls: list[list[str]] = []
        self.exe = tmp_path / "fake_pac_mini"
        self.exe.write_text("", encoding="utf-8")
        monkeypatch.setattr(native_backend, "subprocess", _SubprocessShim(self))

    def respond(self, stdout: str) -> Path:
        """Change the canned stdout and return the fake binary path."""
        self.stdout = stdout
        return self.exe

    def run(self, cmd, *args, **kwargs) -> subprocess.CompletedProcess:
        self.calls.append([str(c) for c in cmd])
        return subprocess.CompletedProcess(cmd, 0, self.stdout, "")


class _SubprocessShim:
    """Duck-typed `subprocess` module whose `run` is served by a `_FakePacMini`."""

    def __init__(self, fake: _FakePacMini) -> None:
        self._fake = fake

    def run(self, cmd, *args, **kwargs):
        return self._fake.run(cmd, *args, **kwargs)

    def __getattr__(self, name: str):
        return getattr(subprocess, name)


def _fake_pac_mini(monkeypatch, tmp_path: Path, stdout: str) -> _FakePacMini:
    return _FakePacMini(monkeypatch, tmp_path, stdout)


def test_native_sig_json_dir_uses_native_and_writes_output(monkeypatch, tmp_path: Path, capsys) -> None:
    from pa_lang.native_backend import native_sig

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "m.pa").write_text("def f(x: int) -> int:\n    return x\n", encoding="utf-8")
    payload = '[{"file":"proj/m.pa","module":"m","kind":"pa","deps":[],"symbols":[]}]\n'
    fake = _fake_pac_mini(monkeypatch, tmp_path, payload)
    exe = fake.exe
    assert native_sig(str(proj), as_json=True, pac_mini_bin=exe) == 0
    assert fake.calls[-1][:2] == [str(exe), "sig"]
    assert capsys.readouterr().out == payload
    out_file = tmp_path / "o.json"
    assert native_sig(str(proj), as_json=True, output=str(out_file), pac_mini_bin=exe) == 0
    assert out_file.read_text(encoding="utf-8") == payload


def test_native_sig_json_legacy_binary_falls_back(monkeypatch, tmp_path: Path) -> None:
    from pa_lang.native_backend import native_sig

    f = tmp_path / "m.pa"
    f.write_text("def f(x: int) -> int:\n    return x\n", encoding="utf-8")
    fake = _fake_pac_mini(monkeypatch, tmp_path, '[{"kind":"func","name":"f","signature":"def f(x: int) -> int"}]\n')
    assert native_sig(str(f), as_json=True, pac_mini_bin=fake.exe) is None
    plain = fake.respond("def f(x: int) -> int\n")
    assert native_sig(str(tmp_path), as_json=True, pac_mini_bin=plain) is None
    (tmp_path / "w.paw").write_text("def g() -> int:\n    return 0\n", encoding="utf-8")
    assert native_sig(str(tmp_path), as_json=True, pac_mini_bin=plain) is None
