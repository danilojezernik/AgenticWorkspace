"""The packaged application (PyInstaller) must have the pywinpty helper programs: `conpty.dll` starts
`OpenConsole.exe`; without it every terminal dies at once with code 0xC000013A (3221225786). The analysis does not
find them, so our hook adds them."""
import runpy
import sys
import types
from importlib.metadata import entry_points
from pathlib import Path

import pytest

from agenticworkspace import _pyinstaller
from agenticworkspace.terminal import pty


def test_hook_winpty_is_in_hooks_folder():
    assert any((Path(d) / "hook-winpty.py").is_file() for d in _pyinstaller.get_hook_dirs())


def test_entry_point_pyinstaller40():
    eps = entry_points(group="pyinstaller40")
    assert any(ep.name == "hook-dirs" and ep.value == "agenticworkspace._pyinstaller:get_hook_dirs" for ep in eps)


@pytest.mark.skipif(sys.platform != "win32", reason="pywinpty je le v Windows")
def test_hook_collects_winpty_helper_programs():
    found = {Path(src).name: dest for src, dest in _pyinstaller.winpty_helpers()}
    assert found.get("OpenConsole.exe") == "winpty"      # next to conpty.dll in _internal/winpty
    hook = Path(_pyinstaller.get_hook_dirs()[0]) / "hook-winpty.py"
    assert runpy.run_path(str(hook))["binaries"] == _pyinstaller.winpty_helpers()


def test_pty_checks_host_before_start(tmp_path, monkeypatch):
    (tmp_path / "conpty.dll").write_bytes(b"")
    fake = types.ModuleType("winpty")
    fake.__file__ = str(tmp_path / "__init__.py")
    spawned = []
    fake.PtyProcess = types.SimpleNamespace(spawn=lambda *a, **k: spawned.append(a))
    monkeypatch.setitem(sys.modules, "winpty", fake)
    monkeypatch.setattr(pty.sys, "platform", "win32")
    with pytest.raises(pty.PtyUnavailable, match="OpenConsole.exe"):
        pty.PtyProcess([sys.executable], cwd=None, env=None)
    assert spawned == []                                  # the process does not start


def test_missing_openconsole_is_a_clear_error(tmp_path):
    (tmp_path / "conpty.dll").write_bytes(b"")
    with pytest.raises(pty.PtyUnavailable, match="OpenConsole.exe"):
        pty.check_conpty_host(tmp_path)


def test_conpty_host_ok(tmp_path):
    pty.check_conpty_host(tmp_path)                       # without its own conpty.dll: the system ConPTY
    (tmp_path / "conpty.dll").write_bytes(b"")
    (tmp_path / "OpenConsole.exe").write_bytes(b"")
    pty.check_conpty_host(tmp_path)
