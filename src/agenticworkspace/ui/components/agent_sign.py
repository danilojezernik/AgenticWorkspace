"""Agent state sign "waiting for you" / "finished" (a mark in the agent's output, `terminal.agent_status`): the session
tab, the task row in the "+" menu and the empty centre, the project tab. Only the session's actual state — no
guessing."""
from __future__ import annotations

from collections.abc import Iterable

from nicegui import ui

from agenticworkspace.i18n import t
from agenticworkspace.terminal.manager import Session

# agent state mark (agent_status): the sentence key for the tooltip and aria-label (`state_text`) and the sign (icon,
# shape and colour class)
AGENT_STATE_TEXT = {"waiting": "agent.state.waiting", "finished": "agent.state.finished"}
_AGENT_SIGN = {"waiting": ("priority_high", "aw-agent-sign--waiting"),
               "finished": ("circle", "aw-agent-sign--finished")}


def state_text(state: str) -> str:
    """The agent state sentence (`state` from `AGENT_STATE_TEXT`) in the UI language."""
    return t(AGENT_STATE_TEXT[state])


def agent_sign(mark: str, state: str | None = None) -> ui.icon:
    """The agent state sign (between the name and ✕); hidden without a state. For a screen reader the text next to it
    carries the state."""
    icon = ui.icon("circle").classes("aw-agent-sign").props("aria-hidden=true").mark(mark)
    set_agent_sign(icon, state)
    return icon


def set_agent_sign(icon: ui.icon, state: str | None) -> None:
    name, cls = _AGENT_SIGN.get(state or "", ("circle", ""))
    if icon.props.get("name") != name:
        icon.set_name(name)
    icon.classes(remove="aw-agent-sign--waiting aw-agent-sign--finished", add=cls)
    icon.set_visibility(state in _AGENT_SIGN)


def summary(sessions: Iterable[Session]) -> str | None:
    """The combined state of several sessions: "waiting" if any waits, otherwise "finished" if any has finished,
    otherwise None."""
    states = {s.agent_state for s in sessions}
    return "waiting" if "waiting" in states else "finished" if "finished" in states else None
