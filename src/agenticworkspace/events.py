"""Process "bus" (pub/sub) between services and screens. A publish from a thread moves to the NiceGUI loop if one is
set.

Topics: `project.files_changed(project_id, paths)`, `git.changed(project_id)`, `session.state(session_id)`,
`conflict.detected(project_id)`, `message(project_id, level, text)`, `git.oplog(project_id)` (Git operation record),
`settings.changed(key)` (published by the Settings screen after a saved change; open views adapt without a restart),
`github.changed(status)` (the GitHub panel read a fresh sign-in; the start screen takes it over), `chat.changed(chat_id,
items)` (a chat session changed the items with the given ids), `agent.attention(project_id, session_id, kind, title,
detail)` (the agent is waiting for the user or finished its answer: Windows notification), `project.open_request(
project_id)` (a second launch with a folder: the open page switches to that project — launch.py)."""
from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Any

Handler = Callable[..., Any]
TOPICS = ("project.files_changed", "git.changed", "session.state", "conflict.detected", "message",
          "settings.changed", "git.oplog", "github.changed", "chat.changed", "agent.attention", "project.open_request")
_lock = threading.Lock()
_handlers: dict[str, list[Handler]] = {}
_loop: asyncio.AbstractEventLoop | None = None


def set_loop(loop: asyncio.AbstractEventLoop | None) -> None:
    global _loop
    _loop = loop


def subscribe(topic: str, handler: Handler) -> Callable[[], None]:
    with _lock:
        _handlers.setdefault(topic, []).append(handler)

    def unsubscribe() -> None:
        with _lock:
            if handler in _handlers.get(topic, []):
                _handlers[topic].remove(handler)

    return unsubscribe


def publish(topic: str, **payload: Any) -> None:
    with _lock:
        handlers = list(_handlers.get(topic, []))
    for handler in handlers:
        loop = _loop
        if loop is not None and loop.is_running() and not _in_loop(loop):
            loop.call_soon_threadsafe(_call, handler, payload)
        else:
            _call(handler, payload)


def _in_loop(loop: asyncio.AbstractEventLoop) -> bool:
    try:
        return asyncio.get_running_loop() is loop
    except RuntimeError:
        return False


def _call(handler: Handler, payload: dict[str, Any]) -> None:
    try:
        handler(**payload)
    except Exception:  # noqa: BLE001 — one bad subscriber must not break the others
        import logging
        logging.getLogger("agenticworkspace.events").exception("Event handler failed")


def clear() -> None:
    """For tests."""
    with _lock:
        _handlers.clear()
