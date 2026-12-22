"""Trusting the project folder for Chat: the project settings (`.claude/settings*.json` — hooks, `env`, permissions)
and its CLAUDE.md load only in a trusted folder.

Claude Code in the terminal asks on its first run in a folder whether you trust it and writes the answer to its own
config (`~/.claude.json` or `$CLAUDE_CONFIG_DIR/.claude.json`: `projects[<path>].hasTrustDialogAccepted`); in SDK mode
there is no such question. Chat therefore treats the folder as trusted if Claude Code trusts it (the config is only
read) or the user did in the app (the project setting `chat.trust_project`); otherwise it asks itself before the first
reply (`ChatSession`).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from agenticworkspace import settings

SETTING = "chat.trust_project"


def config_path() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(base) / ".claude.json" if base else Path.home() / ".claude.json"


def _key(path: str) -> str:
    return path.replace("\\", "/").rstrip("/").casefold()


def claude_trusts(path: str) -> bool:
    """Whether Claude Code has already trusted the folder `path`. Only the exact folder (where it asked), not
    subfolders; no config or a broken one → no."""
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        return False
    want = _key(path)
    return any(isinstance(v, dict) and v.get("hasTrustDialogAccepted") is True and _key(str(k)) == want
               for k, v in projects.items())


def trusted(project_id: int, path: str) -> bool:
    """The project folder is trusted in the app or in Claude Code (synchronous: reads the database and a file)."""
    return bool(settings.get(SETTING, project_id=project_id)) or claude_trusts(path)


def remember(project_id: int) -> None:
    """The user trusted the project folder in Chat (undo: Settings → Agent)."""
    settings.set(SETTING, True, project_id=project_id)
