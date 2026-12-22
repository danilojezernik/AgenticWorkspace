"""Agent registry: Claude Code and Codex (a new agent is one entry in `AGENTS`; the dock's "+" menu is built from it).

The initial task is passed as a POSITIONAL argument (`<agent> "<task>"`) — the officially supported way to give an
interactive session an initial instruction. Resuming (`resume`) adds the agent's flags for the last conversation
in the folder (`claude --continue`, `codex resume --last`), without the initial task; Claude Code only if it has a
saved conversation in the folder. After the start the app NEVER sends automatic input to the session.

State mark (`AgentSpec.status_args`, right after the executable): Claude Code gets three hooks with `--settings`
that only print `{"terminalSequence": …}` with a "waiting/finished/prompt" mark (`agent_status`) — they decide
nothing. Codex gets the built-in TUI notifications as OSC 9 with `-c` (all kinds, also when the window is in front).
Both apply only to this session; the app does not change the user's files (`~/.claude/…`, `~/.codex/config.toml`,
the project's `.claude/`, `.codex/`)."""
from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from agenticworkspace.core.env import Environment
from agenticworkspace.core.proc import Runner
from agenticworkspace.i18n import t


class AgentMissing(Exception):
    """The agent cannot be started; `str(exc)` is an understandable message with instructions."""


@dataclass(frozen=True)
class AgentSpec:
    """A supported agent (Claude Code, Codex): program, install hint, conversation resume, state marks."""
    id: str
    name: str
    exe: str
    install_hint: str               # catalog key of the install instructions
    resume: tuple[str, ...] = ()    # arguments for resuming the last conversation in the folder
    # whether the agent has a conversation to resume in the folder; None = without one it starts a new one itself
    has_history: Callable[[Environment, str, Runner], bool] | None = None
    status_args: tuple[str, ...] = ()    # args that make the agent print a state mark (agent_status)
    status_args_posix: tuple[str, ...] | None = None    # same for POSIX (WSL); None = `status_args`
    all_permissions: tuple[str, ...] = ()    # args for a session that never asks; empty = the choice is not offered


@dataclass(frozen=True)
class Launch:
    argv: list[str]
    cwd: str | None
    env: dict[str, str]


def _echo_hook(state: str, printer: str) -> dict:
    """A hook that only prints a mark: Claude Code writes the `terminalSequence` output to the terminal itself. The
    `\\u…` escapes are JSON, not characters — the shell must not interpret them: on Windows `echo '…'` (Git Bash,
    PowerShell; checked live), in WSL `printf '%s\\n' '…'`, because `echo` in zsh turns the escapes into characters
    (invalid JSON)."""
    sequence = r'{"terminalSequence":"\u001b]777;notify;aw;' + state + r'\u0007"}'
    return {"type": "command", "command": f"{printer} '{sequence}'"}


def _status_settings(printer: str) -> dict:
    return {"hooks": {
        "Notification": [{"matcher": "permission_prompt|elicitation_dialog|elicitation_url_dialog|agent_needs_input",
                          "hooks": [_echo_hook("waiting", printer)]}],
        "Stop": [{"hooks": [_echo_hook("finished", printer)]}],
        "UserPromptSubmit": [{"hooks": [_echo_hook("prompt", printer)]}],
    }}


CLAUDE_STATUS_SETTINGS: dict = _status_settings("echo")
CLAUDE_SETTINGS_JSON = json.dumps(CLAUDE_STATUS_SETTINGS, separators=(",", ":"))
CLAUDE_SETTINGS_JSON_POSIX = json.dumps(_status_settings(r"printf '%s\n'"), separators=(",", ":"))
# Codex 0.159.0: tui.notifications (kinds), notification_method (auto|osc9), notification_condition (unfocused|always)
CODEX_STATUS_ARGS = (
    "-c", 'tui.notifications=["agent-turn-complete","approval-requested","plan-mode-prompt","async-question"]',
    "-c", 'tui.notification_method="osc9"', "-c", 'tui.notification_condition="always"')

AGENTS: dict[str, AgentSpec] = {
    "claude": AgentSpec(
        "claude", "Claude Code", "claude",
        "agent.install.claude",
        ("--continue",), lambda env, cwd, runner: _claude_history(env, cwd, runner),
        ("--settings", CLAUDE_SETTINGS_JSON), ("--settings", CLAUDE_SETTINGS_JSON_POSIX),
        ("--dangerously-skip-permissions",)),
    "codex": AgentSpec(
        "codex", "Codex", "codex",
        "agent.install.codex",
        ("resume", "--last"), status_args=CODEX_STATUS_ARGS),
}
_CLAUDE_HISTORY_SH = 'ls -- "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects/$1/"*.jsonl >/dev/null 2>&1'
_JS_FROM_SHIM = re.compile(r'"%(?:~dp0|dp0%)\\?([^"]*?\.(?:c|m)?js)"', re.IGNORECASE)


def _claude_dir(path: str) -> str:
    """Claude Code's conversation folder name for `path`: every character except letters and digits becomes "-"."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def _claude_history(env: Environment, cwd: str, runner: Runner) -> bool:
    """Whether Claude Code has a saved conversation in folder `cwd`
    (`<CLAUDE_CONFIG_DIR or ~/.claude>/projects/<folder>/*.jsonl`). An interactive `claude --continue` without one
    prints "No conversation found to continue" and exits. In WSL it is checked in the distribution (Claude's settings
    are there). An error or an unknown folder name (very long paths) = a new conversation."""
    if env.kind == "windows":
        folder = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects" / _claude_dir(cwd)
        try:
            return folder.is_dir() and any(folder.glob("*.jsonl"))
        except OSError:
            return False
    try:
        argv, wcwd, wenv = env.wrap(["sh", "-c", _CLAUDE_HISTORY_SH, "sh", _claude_dir(env.to_env_path(cwd))])
        return runner.run(argv, cwd=wcwd, env=wenv, timeout=30).code == 0
    except (OSError, ValueError):
        return False


def _resolve_windows_path(path: str, spec: AgentSpec) -> list[str]:
    """`.cmd`/`.bat` wrappers (npm) would pass the task through cmd.exe (special characters!). So we resolve them to
    `node <script>`; if that is not possible, we start nothing."""
    if Path(path).suffix.lower() not in (".cmd", ".bat"):
        return [path]
    shim = Path(path)
    try:
        text = shim.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    match = _JS_FROM_SHIM.search(text)
    if match:
        script = shim.parent / match.group(1).replace("\\", "/").lstrip("/")
        node = shim.parent / "node.exe"
        node_path = str(node) if node.is_file() else shutil.which("node")
        if script.is_file() and node_path:
            return [node_path, str(script)]
    raise AgentMissing(t("agent.cmd_wrapper_task", name=spec.name, file=shim.name, exe=spec.exe))


def build_launch(agent_id: str, env: Environment, cwd: str, task: str, runner: Runner, *,
                 resume: bool = False, all_permissions: bool = False) -> Launch:
    """Builds the agent launch in the project's folder/environment. `task` is one argument (it does not go through a
    shell); `resume` = continue the last conversation in the folder (`AgentSpec.resume`; without a saved conversation
    `has_history` starts a new one), the task is not added then. `all_permissions` = the agent never asks (only on the
    user's explicit choice); ValueError if the agent has no such option."""
    spec = AGENTS.get(agent_id)
    if spec is None:
        raise AgentMissing(t("agent.unknown", id=agent_id))
    if all_permissions and not spec.all_permissions:
        raise ValueError(f"{spec.name} has no all-permissions option.")
    path = env.which(spec.exe, runner)
    if not path:
        raise AgentMissing(t("agent.not_found", name=spec.name, env=env.label, hint=t(spec.install_hint)))
    if env.kind == "windows":
        base = [*_resolve_windows_path(path, spec), *spec.status_args]
    else:
        base = [path, *(spec.status_args if spec.status_args_posix is None else spec.status_args_posix)]
    if all_permissions:
        base += spec.all_permissions
    task = task.strip()
    if resume and spec.resume and (spec.has_history is None or spec.has_history(env, cwd, runner)):
        argv = [*base, *spec.resume]
    else:
        argv = [*base, task] if task else base
    wrapped_argv, wrapped_cwd, wrapped_env = env.wrap(argv, cwd)
    return Launch(wrapped_argv, wrapped_cwd, wrapped_env)
