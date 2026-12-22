"""Project environment: Windows or WSL. Path translation and command wrapping; arguments never go through the
command-line parsing of `wsl.exe` (see `WslEnv.wrap`)."""
from __future__ import annotations

import base64
import os
import re
import shutil
from pathlib import Path
from typing import Literal, Protocol

from agenticworkspace import settings
from agenticworkspace.core.proc import Runner
from agenticworkspace.i18n import t
from agenticworkspace.models import Project

# A fixed script: reads AW_ARGV (base64 of NUL-terminated arguments), AW_ENV (the same, `K=V` entries) and AW_CWD;
# no user string is part of the script. Extra environment is exported with the built-in `printf`/`export` (values
# are in no process's argv), and the two transfer variables are removed before `exec`, so the command and its
# children do not inherit them.
WSL_SCRIPT = (
    'a=(); while IFS= read -r -d "" x; do a+=("$x"); done < <(printf %s "$AW_ARGV" | base64 -d); '
    'while IFS= read -r -d "" x; do export "$x"; done < <(printf %s "$AW_ENV" | base64 -d); '
    'unset AW_ARGV AW_ENV; '
    '[ -z "$AW_CWD" ] || cd -- "$AW_CWD" || exit 126; exec "${a[@]}"'
)
_UNC = re.compile(r"^\\\\(?:wsl\.localhost|wsl\$)\\([^\\]+)(.*)$", re.IGNORECASE)
_DRIVE = re.compile(r"^([A-Za-z]):(?:[\\/](.*))?$")


class Environment(Protocol):
    """The environment the project's commands run in (Windows or a WSL distribution): path conversion both ways,
    `wrap` (argv, folder and environment for launching) and `which` (path of a program or None)."""
    kind: Literal["windows", "wsl"]
    label: str
    env_key: str

    def to_env_path(self, win_path: str) -> str: ...
    def to_win_path(self, env_path: str) -> str: ...
    def wrap(self, argv: list[str], cwd: str | None = None, extra_env: dict[str, str] | None = None
             ) -> tuple[list[str], str | None, dict[str, str]]: ...
    def which(self, name: str, runner: Runner) -> str | None: ...


def _manual_path(env_key: str, name: str) -> str | None:
    """A tool path chosen by hand (a setting with scope "environment"), if such a setting exists."""
    key = f"env.{name}.path"
    if key not in settings.SETTINGS:
        return None
    value = str(settings.get(key, env_key=env_key) or "").strip()
    return value or None


class WindowsEnv:
    """Commands run directly in Windows; paths stay the same."""
    kind: Literal["windows", "wsl"] = "windows"
    label = "Windows"
    env_key = "windows"

    def to_env_path(self, win_path: str) -> str:
        return win_path

    def to_win_path(self, env_path: str) -> str:
        return env_path

    def wrap(self, argv, cwd=None, extra_env=None):
        return list(argv), cwd, dict(extra_env or {})

    def which(self, name: str, runner: Runner) -> str | None:
        manual = _manual_path(self.env_key, name)
        if manual:
            return manual if Path(manual).is_file() else None
        return shutil.which(name)


class WslEnv:
    """Commands run in a WSL distribution (`wsl.exe --exec bash`). Argv, environment and folder go base64 through
    WSLENV, so special characters do not pass through a shell. Paths: Windows drive ↔ `/mnt/<letter>/…`,
    `wsl.localhost` ↔ path in the distribution."""
    kind: Literal["windows", "wsl"] = "wsl"

    def __init__(self, distro: str) -> None:
        self.distro = distro
        self.label = f"WSL: {distro}"
        self.env_key = f"wsl:{distro}"

    def to_env_path(self, win_path: str) -> str:
        unc = _UNC.match(win_path)
        if unc:
            if unc.group(1).lower() != self.distro.lower():
                raise ValueError(t("wsl_path.other_distro", name=unc.group(1)))
            return unc.group(2).replace("\\", "/") or "/"
        drive = _DRIVE.match(win_path)
        if drive:
            rest = (drive.group(2) or "").replace("\\", "/")
            return f"/mnt/{drive.group(1).lower()}" + (f"/{rest}" if rest else "")
        raise ValueError(t("wsl_path.cannot_map", path=win_path))

    def to_win_path(self, env_path: str) -> str:
        mnt = re.match(r"^/mnt/([a-z])(?:/(.*))?$", env_path)
        if mnt:
            rest = (mnt.group(2) or "").replace("/", "\\")
            return f"{mnt.group(1).upper()}:\\{rest}"
        if not env_path.startswith("/"):
            raise ValueError(t("wsl_path.not_absolute", path=env_path))
        return f"\\\\wsl.localhost\\{self.distro}" + env_path.replace("/", "\\")

    def wrap(self, argv, cwd=None, extra_env=None):
        def pack(items: list[str]) -> str:
            return base64.b64encode(b"".join(a.encode("utf-8") + b"\0" for a in items)).decode("ascii")

        old = os.environ.get("WSLENV", "")
        wrapped_env = {
            "AW_ARGV": pack(list(argv)),
            "AW_ENV": pack([f"{k}={v}" for k, v in (extra_env or {}).items()]),   # always set (even empty)
            "AW_CWD": self.to_env_path(cwd) if cwd else "",
            "WSLENV": ":".join(part for part in (old, "AW_ARGV", "AW_ENV", "AW_CWD") if part),
        }
        return ["wsl.exe", "-d", self.distro, "--exec", "bash", "-lc", WSL_SCRIPT], None, wrapped_env

    def which(self, name: str, runner: Runner) -> str | None:
        manual = _manual_path(self.env_key, name)
        if manual:
            return manual
        argv, cwd, wrapped_env = self.wrap(["sh", "-c", 'command -v -- "$1"', "sh", name])
        result = runner.run(argv, cwd=cwd, env=wrapped_env, timeout=30)
        lines = result.text().strip().splitlines()
        return lines[0].strip() if result.code == 0 and lines else None


def environment_for(project: Project) -> Environment:
    """Project environment: WslEnv for a project in WSL, otherwise WindowsEnv."""
    if project.env_kind == "wsl" and project.wsl_distro:
        return WslEnv(project.wsl_distro)
    return WindowsEnv()


def list_wsl_distros(runner: Runner) -> list[str]:
    """`wsl.exe -l -q` (the output is UTF-16LE). Without WSL or without distributions: an empty list."""
    result = runner.run(["wsl.exe", "-l", "-q"], timeout=15)
    if result.code != 0 or not result.stdout:
        return []
    raw = result.stdout
    text = raw.decode("utf-16-le", errors="replace") if b"\0" in raw else raw.decode("utf-8", errors="replace")
    lines = (line.strip().lstrip("﻿") for line in text.splitlines())
    return [line for line in lines if line]
