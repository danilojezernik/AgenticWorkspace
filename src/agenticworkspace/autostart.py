"""Autostart at Windows sign-in (`HKCU\\...\\CurrentVersion\\Run`). The registry is injectable — tests run without
the real registry."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Protocol

from agenticworkspace.identity import APP_NAME

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_PACKAGE = __name__.partition(".")[0]


class Registry(Protocol):
    def get(self, name: str) -> str | None: ...
    def set(self, name: str, value: str) -> None: ...
    def delete(self, name: str) -> None: ...


class WindowsRegistry:
    """The current user's real registry (no administrator rights)."""

    def get(self, name: str) -> str | None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                return winreg.QueryValueEx(key, name)[0]
        except OSError:
            return None

    def set(self, name: str, value: str) -> None:
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)

    def delete(self, name: str) -> None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, name)
        except FileNotFoundError:
            pass


_registry: Registry | None = None


def use_registry(registry: Registry | None) -> None:
    """Default registry (tests: a fake; None = the real HKCU)."""
    global _registry
    _registry = registry


def default_registry() -> Registry:
    return _registry if _registry is not None else WindowsRegistry()


def launch_command() -> str:
    """Launch command: packaged application = its .exe; from source = `pythonw -m <package>` (no console)."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    return f'"{pythonw if pythonw.is_file() else exe}" -m {_PACKAGE}'


def enable(command: str | None = None, *, registry: Registry | None = None) -> None:
    (registry or default_registry()).set(APP_NAME, command or launch_command())


def disable(*, registry: Registry | None = None) -> None:
    (registry or default_registry()).delete(APP_NAME)


def is_enabled(*, registry: Registry | None = None) -> bool:
    return (registry or default_registry()).get(APP_NAME) is not None
