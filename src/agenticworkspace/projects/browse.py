"""Browsing folders for the in-app picker (fallback, `folder_browser`): places (home folder, drives, WSL
distributions) and subfolders; `start_dir` also gives the system dialog its start folder (`dialogs.pick_folder`).

Only reads disk. The system folder picker does not show WSL distributions everywhere (there is no "Linux" node when a
policy or an older dialog style hides it), so the in-app picker reaches a distribution's root (UNC `wsl.localhost`)
by itself.
"""
from __future__ import annotations

import os
import re
import string
from dataclasses import dataclass, field
from pathlib import Path

from agenticworkspace.core.env import list_wsl_distros
from agenticworkspace.core.proc import Runner
from agenticworkspace.i18n import t

LIMIT = 500                       # at most this many subfolders shown; the user reaches the others by typing a path
_WSL_HOSTS = ("wsl.localhost", "wsl$")          # Windows 11 / older Windows 10
_WSL_ROOT = re.compile(r"^\\\\(wsl\.localhost|wsl\$)\\([^\\]+)\\?$", re.IGNORECASE)
_WSL_PATH = re.compile(r"^\\\\(wsl\.localhost|wsl\$)\\(.+)$", re.IGNORECASE)


@dataclass(frozen=True)
class Place:
    label: str
    path: str
    kind: str                     # "home" | "drive" | "wsl"


@dataclass(frozen=True)
class Listing:
    """Folder contents in the picker: subfolders (up to `LIMIT`), the parent, and an error instead of contents."""
    path: str
    parent: str | None
    dirs: list[str] = field(default_factory=list)       # subfolder names, sorted
    more: int = 0                 # how many subfolders are not shown (over LIMIT)
    error: str | None = None


def _unc_root(host: str, distro: str) -> str:
    return "\\\\" + host + "\\" + distro + "\\"


def wsl_root(distro: str) -> str:
    return _unc_root(_WSL_HOSTS[0], distro)


def drives() -> list[str]:
    """Drive roots. `os.listdrives` exists only since Python 3.12 (the project allows 3.11), hence the system bit
    mask."""
    try:
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
    except (AttributeError, OSError):
        return []
    return [letter + ":\\" for i, letter in enumerate(string.ascii_uppercase) if mask >> i & 1]


def places(runner: Runner) -> list[Place]:
    """Places on the left side of the picker: home folder, drives and WSL distributions."""
    found = [Place(t("folder_browser.home"), str(Path.home()), "home")]
    found += [Place(drive.rstrip("\\"), drive, "drive") for drive in drives()]
    found += [Place(f"WSL: {distro}", wsl_root(distro), "wsl") for distro in list_wsl_distros(runner)]
    return found


def _reachable(path: str) -> str | None:
    """The path as it can be reached: a path in a WSL distribution is also tried under the other host (`wsl$`,
    Windows 10)."""
    if os.path.isdir(path):
        return path
    match = _WSL_PATH.match(path)
    if match:
        for host in _WSL_HOSTS:
            candidate = "\\\\" + host + "\\" + match.group(2)
            if host.lower() != match.group(1).lower() and os.path.isdir(candidate):
                return candidate
    return None


def start_dir(start: str | None) -> str:
    """The picker's start folder: the given path or its nearest existing parent, otherwise the home folder."""
    path = os.path.normpath(start.strip().strip('"')) if start and start.strip().strip('"') else ""
    while path and os.path.isabs(path):
        reachable = _reachable(path)
        if reachable is not None:
            return reachable
        up = os.path.dirname(path)
        if not up or os.path.normcase(up) == os.path.normcase(path):
            break
        path = up
    return str(Path.home())


def wsl_start(root: str) -> str:
    """A distribution's start folder: the home folder of its only user (`/home/<name>`), otherwise the root.

    `lost+found` and hidden folders are not users.
    """
    reachable = _reachable(root)
    if reachable is None:
        return root
    try:
        with os.scandir(os.path.join(reachable, "home")) as entries:
            users = [e.path for e in entries
                     if e.is_dir() and e.name != "lost+found" and not e.name.startswith(".")]
    except OSError:
        return reachable
    return users[0] if len(users) == 1 else reachable


def parent_of(path: str) -> str | None:
    """The parent folder; a drive root or a WSL distribution root has none."""
    norm = os.path.normpath(path)
    up = os.path.dirname(norm)
    if not up or os.path.normcase(up) == os.path.normcase(norm) or _WSL_ROOT.match(norm):
        return None
    return up


def listing(path: str) -> Listing:
    """Subfolders of a typed path (expands `~` and environment variables); a relative or unreachable path → error."""
    typed = os.path.expandvars(os.path.expanduser(path.strip().strip('"')))
    if not typed:
        return Listing("", None, error=t("folder_browser.enter_path"))
    if len(typed) == 2 and typed[1] == ":":        # "C:" would mean the drive's current folder, not its root
        typed += "\\"
    if not os.path.isabs(typed):                   # a relative path would resolve against the process's folder
        return Listing(typed, None, error=t("folder_browser.full_path", path=typed))
    wanted = os.path.normpath(typed)
    reachable = _reachable(wanted)
    if reachable is None:
        if _WSL_ROOT.match(wanted):
            return Listing(wanted, None, error=t("folder_browser.wsl_unreachable"))
        return Listing(wanted, parent_of(wanted), error=t("folder_browser.not_found", path=wanted))
    names: list[str] = []
    try:
        with os.scandir(reachable) as entries:
            for entry in entries:
                try:
                    if entry.is_dir():
                        names.append(entry.name)
                except OSError:
                    continue
    except OSError as exc:
        error = t("folder_browser.read_failed", error=exc.strerror or exc)
        return Listing(reachable, parent_of(reachable), error=error)
    names.sort(key=str.lower)
    return Listing(reachable, parent_of(reachable), names[:LIMIT], max(0, len(names) - LIMIT))
