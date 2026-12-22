"""A project folder on the command line: `AgenticWorkspace.exe <folder>` (e.g. "Open in …" in AI Studio).

The first launch adds the folder as a project and remembers it; the start screen `/` opens it once (after the first-run
tools overview). A second launch hands the folder to the running instance (`single_instance.request_show`), which adds
it and publishes `OPEN_REQUEST` (`request_open`) — the open window switches to it (a workspace asks about unsaved work
first). A missing folder is no error: the application starts as usual."""
from __future__ import annotations

import logging
import os

from agenticworkspace import events
from agenticworkspace.projects import service

OPEN_REQUEST = "project.open_request"       # events topic, payload `project_id`

_log = logging.getLogger("agenticworkspace.launch")
_pending: list[int] = []


def absolute(raw: str | None) -> str | None:
    """The folder as an absolute path — the running instance has its own working folder. A quoted path with a trailing
    backslash arrives from cmd as `C:\\x"`; the quote is dropped."""
    text = (raw or "").strip().strip('"').strip()
    return os.path.normpath(os.path.abspath(text)) if text else None


def open_folder(folder: str) -> int | None:
    """Adds the folder as a project (on top of the recent ones); its id, or None when the folder does not exist or
    cannot be added — a folder on the command line never stops the startup."""
    try:
        return service.open_project(folder).id
    except ValueError:
        _log.warning("folder from the command line does not exist: %s", folder)
    except Exception:  # noqa: BLE001 — database or disk error: the application starts as usual
        _log.exception("cannot open the folder from the command line: %s", folder)
    return None


def remember(project_id: int | None) -> None:
    """The start screen opens this project (once), unless an open page takes it over first (`claim`)."""
    _pending.clear()
    if project_id is not None:
        _pending.append(project_id)


def take_pending() -> int | None:
    return _pending.pop() if _pending else None


def claim(project_id: int) -> bool:
    """An open page takes over the request: True only for the pending project and only once (the start screen and a
    workspace that is still registered must not both switch)."""
    if _pending != [project_id]:
        return False
    _pending.clear()
    return True


def request_open(project_id: int) -> None:
    """Second launch with a folder: the open page that can switch to it claims it; with none (tools overview,
    settings, the page still loading) the start screen opens it next."""
    remember(project_id)
    events.publish(OPEN_REQUEST, project_id=project_id)
