"""The context usage label next to the chat input ("Context 14 % · 142k/1M") and its tooltip with the breakdown.
Data: `chat.context.ContextUsage` after the last reply."""
from __future__ import annotations

from agenticworkspace import i18n
from agenticworkspace.chat.context import ContextUsage
from agenticworkspace.i18n import t

WARN_PERCENT = 80       # from here on a warning colour and icon, and advice in the tooltip

# Claude Code categories (`/context`) → name key; an unknown one keeps the name Claude Code gives
PART_NAMES = {
    "system_prompt": "chat.context.part.system_prompt",
    "system_tools": "chat.context.part.system_tools",
    "mcp_tools": "chat.context.part.mcp_tools",
    "custom_agents": "chat.context.part.custom_agents",
    "memory_files": "chat.context.part.memory_files",
    "skills": "chat.context.part.skills",
    "messages": "chat.context.part.messages",
    "compact_buffer": "chat.context.part.compact_buffer",
    "autocompact_buffer": "chat.context.part.autocompact_buffer",
    "free_space": "chat.context.part.free_space",
}
# text keys (translated when shown)
WARN_TEXT = "chat.context.warn"
WARN_SR = "chat.context.warn_sr"    # for the screen reader before the label (the icon and colour are only visual)
MEASURED_TEXT = "chat.context.measured"


def _round(x: float) -> int:
    return int(x + 0.5)


def _num(x: float) -> str:
    """Below 10 with one decimal (a comma in Slovenian; no ",0"), otherwise a whole number."""
    if x < 9.95:
        text = f"{x:.1f}".rstrip("0").rstrip(".")
        return text.replace(".", ",") if i18n.lang() == "sl" else text
    return str(_round(x))


def short(n: int) -> str:
    """Tokens in short: 142 · 8,5k · 142k · 1M · 1,5M."""
    if n < 1000:
        return str(n)
    if n < 999_500:
        return f"{_num(n / 1000)}k"
    return f"{_num(n / 1_000_000)}M"


def _full(n: int) -> str:
    """A whole number with thousands separators (a dot in Slovenian, a comma in English)."""
    return f"{n:,}".replace(",", ".") if i18n.lang() == "sl" else f"{n:,}"


def percent(u: ContextUsage) -> str:
    """The first part of the label (always visible)."""
    return t("chat.context.percent", p=_round(u.percent))


def amount(u: ContextUsage) -> str:
    """The second part of the label (hidden in a narrow chat; the numbers stay in the tooltip)."""
    return f"{short(u.total)}/{short(u.limit)}"


def label(u: ContextUsage) -> str:
    return f"{percent(u)} · {amount(u)}"


def warn(u: ContextUsage) -> bool:
    """As the label shows: "80 %" (rounded) already warns."""
    return _round(u.percent) >= WARN_PERCENT


def tip(u: ContextUsage) -> str:
    """The tooltip (lines, each as wide as the tooltip): usage of the window, Claude Code categories, when it was
    measured; nearly full → advice."""
    lines = [t("chat.context.used", used=_full(u.total), limit=_full(u.limit), p=_round(u.percent))]
    lines += [f"{t(PART_NAMES[pid]) if pid in PART_NAMES else name}: {short(tokens)}" for pid, name, tokens in u.parts]
    lines.append(t(MEASURED_TEXT))
    if warn(u):
        lines.append(t(WARN_TEXT))
    return "\n".join(lines)
