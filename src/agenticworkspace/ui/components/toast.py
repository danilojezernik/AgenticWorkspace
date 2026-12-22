"""IDE-style notifications (DESIGN.md §7): a card at the bottom right above the status bar — a kind icon, a bold
title and an optional detail on a second line. An error does not fade by itself (a "Close" button), other
notifications do after a few seconds. A notification may have at most one action (e.g. "Push" after a merge); such
a one stays longer."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal, NamedTuple

from nicegui import ui

from agenticworkspace.i18n import t

Kind = Literal["positive", "negative", "warning", "info"]

_ICON = {"positive": "check_circle", "negative": "error", "warning": "warning", "info": "info"}
TIMEOUT_MS = 5000
ACTION_TIMEOUT_MS = 10000


class Action(NamedTuple):
    """The notification's only action: a text button; a click closes the notification (Quasar) and calls `handler`."""
    label: str
    handler: Callable[[], Any]
    aria: str = ""                  # accessible name when the label does not say enough (e.g. a shortcut)


def split(message: str, caption: str | None) -> tuple[str, str | None]:
    """The first line is the title, the rest goes to the detail (e.g. a hint on a Git error)."""
    head, _, rest = str(message).strip().partition("\n")
    parts = [p for p in (rest.strip(), (caption or "").strip()) if p]
    return head, "\n".join(parts) or None


def notify(message: object, type: Kind = "info", *, caption: str | None = None,  # noqa: A002 — like ui.notify
           multi_line: bool = False, action: Action | None = None) -> None:
    kind = type if type in _ICON else "info"
    title, detail = split(str(message), caption)
    options: dict = {"position": "bottom-right", "icon": _ICON[kind], "classes": f"aw-toast aw-toast--{kind}",
                     "group": False}
    if detail:
        options["caption"] = detail
    if action is None:
        options.update(timeout=0 if kind == "negative" else TIMEOUT_MS, multi_line=multi_line or detail is not None)
        if kind == "negative":
            options["close_button"] = t("common.close")
        ui.notify(title, **options)
        return
    # `ui.notify` goes straight to `Quasar.Notify.create` (without `:handler`); the `ui.notification` element turns
    # `:handler` into a function that fires the element's event — that is how a click reaches Python
    options.update(message=title, timeout=0 if kind == "negative" else ACTION_TIMEOUT_MS,
                   multiLine=multi_line or detail is not None)
    if kind == "negative":
        options["closeBtn"] = t("common.close")
    n = ui.notification(options=options).mark("toast-action")
    n.props["options"]["actions"] = [{"label": action.label, "flat": True, "noCaps": True, "class": "aw-toast__action",
                                      "aria-label": action.aria or action.label,
                                      ":handler": f"() => getElement({n.id}).$emit('action')"}]
    n.on("action", lambda: action.handler())
