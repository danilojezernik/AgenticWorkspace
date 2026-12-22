"""Web browsers on Windows: installed ones (key `Clients\\StartMenuInternet`, as "Default apps" lists them) and the
default one (the user's choice for `https`, otherwise `http`). Opening a file in the chosen browser runs without a
shell — the program and the `file:` URL are separate arguments.

The registry is read through `Registry` (root as a string `HKCU`/`HKLM`/`HKCR`), so tests can replace it with a fake."""
from __future__ import annotations

import ntpath
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

CACHE_S = 30.0          # the browser list rarely changes; the menu does not read it again on every opening
_INSTALLED = (("HKCU", r"Software\Clients\StartMenuInternet"),
              ("HKLM", r"SOFTWARE\Clients\StartMenuInternet"),
              ("HKLM", r"SOFTWARE\WOW6432Node\Clients\StartMenuInternet"))
_CHOICE = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations"
_RETIRED = {"iexplore.exe"}     # Internet Explorer: opens Edge on Windows 11
# Windows 11 (since 2024) writes the choice to `UserChoiceLatest`; the older `UserChoice` may keep a stale value
_CHOICE_KEYS = ("UserChoiceLatest", "UserChoice")


class Registry(Protocol):
    def subkeys(self, root: str, path: str) -> list[str]: ...

    def value(self, root: str, path: str, name: str = "") -> str | None: ...


@dataclass(frozen=True)
class Browser:
    key: str            # id in menus: key name in StartMenuInternet, spaces → "_" (NiceGUI marks do not
    #                     carry them); "" = the default, which is not on the list
    name: str           # display name
    exe: str            # full path of the program


@dataclass(frozen=True)
class Browsers:
    installed: tuple[Browser, ...]
    default: Browser | None

    def find(self, key: str) -> Browser | None:
        """Browser by the key from the menu; "" = the default."""
        if key == "":
            return self.default
        return next((b for b in self.installed if b.key == key), None)


class WinRegistry:
    """Reading the Windows registry (read only, 64-bit view; 32-bit keys are in `WOW6432Node`)."""

    def __init__(self) -> None:
        import winreg
        self._winreg = winreg
        self._roots = {"HKCU": winreg.HKEY_CURRENT_USER, "HKLM": winreg.HKEY_LOCAL_MACHINE,
                       "HKCR": winreg.HKEY_CLASSES_ROOT}

    def subkeys(self, root: str, path: str) -> list[str]:
        wr = self._winreg
        try:
            with wr.OpenKey(self._roots[root], path) as key:
                count = wr.QueryInfoKey(key)[0]
                return [wr.EnumKey(key, i) for i in range(count)]
        except OSError:
            return []

    def value(self, root: str, path: str, name: str = "") -> str | None:
        wr = self._winreg
        try:
            with wr.OpenKey(self._roots[root], path) as key:
                data, _kind = wr.QueryValueEx(key, name)
        except OSError:
            return None
        return data if isinstance(data, str) else None


def program_from_command(command: str | None) -> str | None:
    """Program path from a registry command (`"C:\\…\\chrome.exe" --single-argument %1` → `C:\\…\\chrome.exe`);
    environment variables (`%LOCALAPPDATA%`) are expanded. An unreadable command or a program that is not `.exe`
    (Windows would run `.cmd`/`.bat` through `cmd.exe` and parse the URL as a shell command) → None."""
    text = (command or "").strip()
    if not text:
        return None
    if text.startswith('"'):
        end = text.find('"', 1)
        if end < 0:
            return None
        exe = text[1:end]
    else:
        at = text.casefold().find(".exe")
        exe = text[:at + 4] if at >= 0 else text.split()[0]
    exe = os.path.expandvars(exe.strip())
    return exe if exe.casefold().endswith(".exe") else None


def _same(a: str, b: str) -> bool:
    return ntpath.normcase(ntpath.normpath(a)) == ntpath.normcase(ntpath.normpath(b))


def _installed(reg: Registry) -> list[Browser]:
    found: list[Browser] = []
    for root, base in _INSTALLED:
        for key in reg.subkeys(root, base):
            exe = program_from_command(reg.value(root, rf"{base}\{key}\shell\open\command"))
            ident = re.sub(r"\s+", "_", key.strip())
            # the same program or key (HKCU before HKLM): the key is the item's mark and the lookup key of `find`
            if not exe or not os.path.isfile(exe) or any(_same(exe, b.exe) or b.key == ident for b in found) \
                    or ntpath.basename(exe).casefold() in _RETIRED:
                continue
            name = (reg.value(root, rf"{base}\{key}") or "").strip() or key
            found.append(Browser(ident, name, exe))
    return sorted(found, key=lambda b: b.name.casefold())


def _default(reg: Registry, installed: list[Browser]) -> Browser | None:
    for protocol in ("https", "http"):
        for sub in _CHOICE_KEYS:
            prog_id = reg.value("HKCU", rf"{_CHOICE}\{protocol}\{sub}", "ProgId")
            if not prog_id:
                continue
            exe = program_from_command(reg.value("HKCR", rf"{prog_id}\shell\open\command"))
            if not exe or not os.path.isfile(exe):
                continue
            known = next((b for b in installed if _same(b.exe, exe)), None)
            if known is not None:
                return known
            name = (reg.value("HKCR", rf"{prog_id}\Application", "ApplicationName") or "").strip()
            return Browser("", name or ntpath.splitext(ntpath.basename(exe))[0], exe)
    return None


def detect(reg: Registry | None = None) -> Browsers:
    """Installed browsers (by name, without duplicate programs and without those whose program is gone) and the
    default one. Outside Windows or on a registry error: empty."""
    if reg is None:
        if sys.platform != "win32":
            return Browsers((), None)
        reg = WinRegistry()
    try:
        installed = _installed(reg)
        return Browsers(tuple(installed), _default(reg, installed))
    except OSError:
        return Browsers((), None)


_cache: tuple[float, Browsers] | None = None


def cached(now: float | None = None) -> Browsers:
    """`detect()`, read at most once per `CACHE_S` seconds."""
    global _cache
    t = time.monotonic() if now is None else now
    if _cache is None or t - _cache[0] > CACHE_S:
        _cache = (t, detect())
    return _cache[1]


def forget() -> None:
    global _cache
    _cache = None


def open_file(path: Path, browser: Browser | None) -> None:
    """Opens a file in browser `browser` (`file:` URL); without a browser, with the program Windows uses for this
    file type. A launch error → OSError."""
    if browser is None:
        os.startfile(str(path))     # type: ignore[attr-defined]  # le Windows
        return
    subprocess.Popen([browser.exe, path.absolute().as_uri()], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
