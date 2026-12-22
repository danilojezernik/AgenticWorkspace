"""Pure chat model: a list of items (messages, text, actions, permissions, questions, notes).

The model knows nothing of the SDK or the UI; it is stored as JSON (a list of dicts) in `ChatRecord.items`.
"""
from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass, field
from typing import Any, Literal

from agenticworkspace.i18n import t

ItemKind = Literal["user", "text", "thinking", "action", "permission", "question", "note", "trust"]

# Longest tool result we keep and draw (a longer one is shortened).
OUTPUT_MAX = 20_000


@dataclass(slots=True)
class Item:
    """One chat item.

    `state`: action `running|ok|error|denied` (permission denied); permission `pending|allowed|denied`; question
    `pending|answered|denied`; note `info|error`; folder trust `pending|trusted|untrusted|canceled` (`text` = the
    folder). `at` is the time `HH:MM`. `bg`: a background task the action started (a command with `run_in_background`, a
    background subagent) — `running|ok|error|stopped`; empty = the action is not in the background.
    """

    id: str
    kind: ItemKind
    text: str = ""
    tool: str = ""
    input: dict[str, Any] = field(default_factory=dict)
    state: str = ""
    output: str = ""
    started: float = 0.0
    duration_s: float | None = None
    at: str = ""
    bg: str = ""


_FIELDS = {f.name for f in dataclasses.fields(Item)}


def _restore(item: Item) -> Item:
    """An item that was still waiting or running at close can no longer continue (a background task died with the
    Claude Code process too)."""
    if item.bg == "running":
        item.bg = "stopped"
    if item.kind == "action" and item.state == "running":
        item.state = "error"
        item.output = t("chat.action.interrupted_on_close")
    elif item.kind in ("permission", "question") and item.state == "pending":
        item.state = "denied"
    elif item.kind == "trust" and item.state == "pending":
        item.state = "canceled"
    return item


class Conversation:
    """Ordered list of items with lookup by id."""

    def __init__(self, items: list[Item] | None = None) -> None:
        self.items: list[Item] = list(items or [])

    def add(self, item: Item) -> Item:
        self.items.append(item)
        return item

    def new_id(self, prefix: str) -> str:
        """A new id `prefix<n>` not yet in the chat (after a restore that skipped an item, `len` is not enough)."""
        ids = {i.id for i in self.items}
        n = len(self.items)
        while f"{prefix}{n}" in ids:
            n += 1
        return f"{prefix}{n}"

    def get(self, item_id: str) -> Item | None:
        for item in reversed(self.items):
            if item.id == item_id:
                return item
        return None

    def to_json(self) -> str:
        return json.dumps([dataclasses.asdict(i) for i in self.items], ensure_ascii=False)

    @classmethod
    def from_json(cls, s: str) -> Conversation:
        """Restores a chat from a record; an invalid record gives an empty chat, unknown keys are ignored."""
        try:
            data = json.loads(s)
        except (TypeError, ValueError):
            return cls()
        if not isinstance(data, list):
            return cls()
        items: list[Item] = []
        for d in data:
            if not isinstance(d, dict) or "id" not in d or "kind" not in d:
                continue
            try:
                items.append(_restore(Item(**{k: v for k, v in d.items() if k in _FIELDS})))
            except TypeError:
                continue
        return cls(items)
