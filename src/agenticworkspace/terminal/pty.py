"""The real pseudo-terminal (ConPTY via pywinpty). Behind the `Pty` protocol so sessions can also be tested with a
fake."""
from __future__ import annotations

import contextlib
import os
import shutil
import sys
from pathlib import Path
from typing import Protocol

from agenticworkspace.i18n import t


class Pty(Protocol):
    """The session process's pseudo-terminal (replaceable in tests): `read` blocks until there is output, EOFError when
    the process ends."""
    pid: int | None

    def read(self) -> str: ...            # blocks; EOFError when the process ends
    def write(self, data: str) -> None: ...
    def resize(self, rows: int, cols: int) -> None: ...
    def alive(self) -> bool: ...
    def exit_code(self) -> int | None: ...
    def terminate(self) -> None: ...


class PtyUnavailable(Exception):
    """pywinpty is not available (e.g. not Windows)."""


def check_conpty_host(winpty_dir: Path) -> None:
    """The bundled `conpty.dll` (pywinpty 3.x) starts the host `OpenConsole.exe` from the same folder; without it the
    child dies at once with code 0xC000013A. That happens in an incomplete install (PyInstaller does not pick the
    program up by itself). Both file names are tied to pywinpty 3.x — check `winpty/` on upgrade."""
    if (winpty_dir / "conpty.dll").is_file() and not (winpty_dir / "OpenConsole.exe").is_file():
        raise PtyUnavailable(t("terminal.pty.incomplete"))


def _enable_ctrl_c() -> None:
    """Processes started without a console / with `CREATE_NEW_PROCESS_GROUP` have Ctrl+C disabled and the flag is
    inherited by children (in ConPTY `\\x03` would silently do nothing). We clear it before the start."""
    try:
        import ctypes
        ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)
    except Exception:
        pass


class PtyProcess:
    """A thin wrapper around `winpty.PtyProcess`. `argv` is a list (no shell); the command path is resolved before
    ConPTY."""

    def __init__(self, argv: list[str], *, cwd: str | None, env: dict[str, str] | None,
                 rows: int = 30, cols: int = 100) -> None:
        if sys.platform != "win32":
            raise PtyUnavailable(t("terminal.pty.windows_only"))
        try:
            import winpty
            from winpty import PtyProcess as _Pty
        except ImportError as exc:      # pragma: no cover - the dependency is in pyproject.toml
            raise PtyUnavailable(t("terminal.pty.no_package")) from exc
        winpty_file = getattr(winpty, "__file__", None)
        if winpty_file:
            check_conpty_host(Path(winpty_file).parent)
        full_env = dict(os.environ)
        full_env.update(env or {})
        exe = argv[0]
        resolved = exe if os.path.isabs(exe) else shutil.which(exe, path=full_env.get("PATH") or full_env.get("Path"))
        if resolved is None:
            raise FileNotFoundError(t("terminal.pty.no_command", exe=exe))
        full_env.setdefault("TERM", "xterm-256color")
        _enable_ctrl_c()
        self._p = _Pty.spawn([resolved, *argv[1:]], cwd=cwd, env=full_env, dimensions=(rows, cols))
        self.pid: int | None = getattr(self._p, "pid", None)

    def read(self) -> str:
        return self._p.read(4096)

    def write(self, data: str) -> None:
        self._p.write(data)

    def resize(self, rows: int, cols: int) -> None:
        if rows > 0 and cols > 0:
            self._p.setwinsize(rows, cols)

    def alive(self) -> bool:
        return bool(self._p.isalive())

    def exit_code(self) -> int | None:
        try:
            return None if self._p.isalive() else self._p.exitstatus
        except Exception:
            return None

    def terminate(self) -> None:
        with contextlib.suppress(Exception):
            self._p.terminate(force=True)
        with contextlib.suppress(Exception):
            self._p.close(force=True)
