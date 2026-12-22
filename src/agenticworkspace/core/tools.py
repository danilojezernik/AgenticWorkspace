"""Tool detection (git, shells, WSL, Claude Code, Codex, gh). Only READS: calls `--version` and searches PATH;
installs and changes nothing. The result is not stored."""
from __future__ import annotations

import re
from dataclasses import dataclass

from agenticworkspace.core.env import Environment, WindowsEnv, list_wsl_distros
from agenticworkspace.core.proc import Runner
from agenticworkspace.i18n import t

_VERSION = re.compile(r"\d+(?:\.\d+)+\S*")


@dataclass(frozen=True)
class ToolInfo:
    """State of an external tool in an environment: found, path, version, or an explanation of the problem with an
    instruction."""
    id: str
    name: str
    env_key: str
    found: bool
    path: str | None
    version: str | None
    problem: str | None         # explanation of what does not work (interface language)
    hint: str | None            # instruction for Windows
    optional: bool = False


@dataclass(frozen=True)
class _Spec:
    id: str
    name: str
    exe: str
    version_args: tuple[str, ...] | None
    why: str                    # key in the catalog
    hint: str                   # key in the catalog
    optional: bool = False
    name_key: str | None = None


_WINDOWS_TOOLS = (
    _Spec("git", "Git", "git", ("--version",), "tool.git.why", "tool.git.hint"),
    _Spec("powershell", "PowerShell", "powershell",
          ("-NoProfile", "-NonInteractive", "-Command", "$PSVersionTable.PSVersion.ToString()"),
          "tool.powershell.why", "tool.powershell.hint"),
    _Spec("pwsh", "PowerShell 7 (pwsh)", "pwsh", ("-NoProfile", "-NonInteractive", "-Command",
                                                  "$PSVersionTable.PSVersion.ToString()"),
          "tool.pwsh.why", "tool.pwsh.hint", optional=True),
    _Spec("cmd", "cmd", "cmd", None, "tool.cmd.why", "tool.cmd.hint", name_key="tool.cmd.name"),
    _Spec("wsl", "WSL", "wsl", None, "tool.wsl.why", "tool.wsl.hint", optional=True),
    _Spec("claude", "Claude Code", "claude", ("--version",), "tool.claude.why", "tool.claude.hint"),
    _Spec("codex", "Codex", "codex", ("--version",), "tool.codex.why", "tool.codex.hint", optional=True),
    _Spec("gh", "GitHub CLI (gh)", "gh", ("--version",), "tool.gh.why", "tool.gh.hint", optional=True),
)
_WSL_TOOLS = (
    _WINDOWS_TOOLS[0],
    _Spec("claude", "Claude Code", "claude", ("--version",), "tool.in_wsl.claude.why", "tool.in_wsl.claude.hint"),
    _Spec("codex", "Codex", "codex", ("--version",), "tool.in_wsl.codex.why", "tool.in_wsl.codex.hint",
          optional=True),
    _WINDOWS_TOOLS[-1],
)


def _hint_for(spec: _Spec, env: Environment) -> str:
    if env.kind == "wsl" and spec.id == "git":
        return t("tool.in_wsl.git.hint")
    if env.kind == "wsl" and spec.id == "gh":
        return t("tool.in_wsl.gh.hint")
    return t(spec.hint)


def _name(spec: _Spec) -> str:
    """Display name: proper names stay, descriptive ones (cmd) are in the catalog."""
    return t(spec.name_key) if spec.name_key else spec.name


def _version(env: Environment, runner: Runner, path: str, spec: _Spec) -> str | None:
    if spec.version_args is None:
        return None
    argv, cwd, wrapped_env = env.wrap([path, *spec.version_args])
    result = runner.run(argv, cwd=cwd, env=wrapped_env, timeout=20)
    if result.code != 0:
        return None
    match = _VERSION.search(result.text())
    return match.group(0) if match else (result.text().strip().splitlines() or [None])[0]


def detect(env: Environment, runner: Runner) -> list[ToolInfo]:
    """Detects tools in the given environment. A path found in one environment never applies to another."""
    specs = _WINDOWS_TOOLS if env.kind == "windows" else _WSL_TOOLS
    found: list[ToolInfo] = []
    for spec in specs:
        path = env.which(spec.exe, runner)
        if path is None:
            found.append(ToolInfo(spec.id, _name(spec), env.env_key, False, None, None, t(spec.why),
                                  _hint_for(spec, env), spec.optional))
            continue
        version = _version(env, runner, path, spec)
        broken = spec.version_args is not None and version is None
        found.append(ToolInfo(
            spec.id, _name(spec), env.env_key, not broken, path, version,
            t("tool.broken.why") if broken else None, t("tool.broken.hint") if broken else None, spec.optional))
    return found


def detect_all(runner: Runner) -> dict[str, tuple[str, list[ToolInfo]]]:
    """Windows + all WSL distributions: `env_key → (environment label, tools)`."""
    from agenticworkspace.core.env import WslEnv

    result: dict[str, tuple[str, list[ToolInfo]]] = {}
    windows = WindowsEnv()
    result[windows.env_key] = (windows.label, detect(windows, runner))
    for distro in list_wsl_distros(runner):
        env = WslEnv(distro)
        result[env.env_key] = (env.label, detect(env, runner))
    return result
