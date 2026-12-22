"""The user's data folder: data and settings never next to the code (an installed application is read-only)."""
from __future__ import annotations

import os
from pathlib import Path

from agenticworkspace.identity import APP_NAME

_override: Path | None = None


def use(path: Path | None) -> None:
    """Another data folder (`--data-dir`, tests); None = the default `%APPDATA%\\<APP_NAME>`."""
    global _override
    _override = Path(path) if path is not None else None


def data_dir() -> Path:
    """The data folder (created if missing)."""
    if _override is not None:
        base = _override
    else:
        roaming = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        base = Path(roaming) / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base
