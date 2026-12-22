"""Context usage of a chat: parses the reply of `ClaudeSDKClient.get_context_usage()` (the same numbers as
`/context` in Claude Code). Measured after every reply (`ChatSession._measure`); the label next to the input is drawn
by `ui.components.chat_context`."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class ContextUsage:
    """`parts`: (id, name, tokens) of the categories in the context, in Claude Code order — used, reserve and free;
    deferred tools (not in the context) and empty categories are left out."""

    total: int          # tokens in use
    limit: int          # model window (without the auto-compact reserve taken off)
    percent: float      # total / limit · 100
    parts: tuple[tuple[str, str, int], ...] = ()


def parse(raw: object) -> ContextUsage | None:
    """SDK reply → `ContextUsage`; an unexpected shape (another Claude Code version) → None (no label)."""
    if not isinstance(raw, Mapping):
        return None
    try:
        total = int(raw["totalTokens"])
        # `maxTokens` may be reduced by the compact reserve; `rawMaxTokens` is the real model window ("/1M")
        limit = int(raw.get("rawMaxTokens") or raw.get("maxTokens") or 0)
    except (KeyError, TypeError, ValueError):
        return None
    if total < 0 or limit <= 0:
        return None
    cats = raw.get("categories")
    parts: list[tuple[str, str, int]] = []
    for c in cats if isinstance(cats, list) else ():
        if not isinstance(c, Mapping) or c.get("kind") == "deferred" or c.get("isDeferred"):
            continue
        tokens = c.get("tokens")
        name = str(c.get("name") or c.get("id") or "")
        if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens <= 0 or not name:
            continue
        parts.append((str(c.get("id") or name), name, tokens))
    return ContextUsage(total, limit, total * 100 / limit, tuple(parts))
