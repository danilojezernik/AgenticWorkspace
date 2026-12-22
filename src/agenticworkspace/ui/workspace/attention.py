"""A Windows notification when an agent waits for you (`agent.attention`). The server builds the text and sends it
to the page (`assets/windows.js` → `window.awNotice`); the window (`os_notice.py`) shows it only when it is not in
front — in a browser and in tests that API does not exist and nothing happens. A click on the notification returns
to the page as the event `aw_notice_click` with the session key."""
from __future__ import annotations

import json
from typing import Any

from agenticworkspace.i18n import t

JS = "window.awNotice && window.awNotice.show({})"
WAITS_FOR = {
    "permission": "attention.waits_for.permission",
    "question": "attention.waits_for.answer",
    "trust": "attention.waits_for.trust",
}

# clients of live workspace pages in order of start: only the last one sends a notification — after a project
# switch the old page lives a while. Without a workspace page (the start screen) there are no notifications: the
# page is the way to the window.
_pages: list[str] = []


def claim(client_id: str) -> None:
    release(client_id)
    _pages.append(client_id)


def release(client_id: str) -> None:
    if client_id in _pages:
        _pages.remove(client_id)


def owns(client_id: str) -> bool:
    return bool(_pages) and _pages[-1] == client_id


def notice(kind: str, title: str, detail: str, project: str, *, chat: bool, key: str) -> dict[str, str]:
    """The title says who and what; the body where (project · session); the key "project:session" returns on click."""
    who = "Claude" if chat else "Agent"
    if kind == "finished":
        heading = t("attention.finished", who=who)
    else:
        heading = t("attention.waiting", who=who, what=t(WAITS_FOR.get(detail, "attention.waits_for.reply")))
    body = f"{project} · {title}" if project else title
    return {"title": heading, "body": body, "key": key}


def show(client: Any, payload: dict[str, str]) -> None:
    client.run_javascript(JS.format(json.dumps(payload)))


def parse_key(key: object) -> tuple[int, str] | None:
    """"project:session" from a click on the notification; anything else → None."""
    if not isinstance(key, str):
        return None
    pid, _, sid = key.partition(":")
    if not pid.isdigit() or not sid:
        return None
    return int(pid), sid
