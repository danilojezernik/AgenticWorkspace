"""Agent state marks in the terminal output: "waiting for you" and "finished".

The agent writes the mark into its own output (an OSC that xterm.js ignores): Claude Code through hooks from
`--settings` (`ESC]777;notify;aw;<waiting|finished|prompt>`), Codex with built-in notifications
(`ESC]9;<text>`). The parser recognises only these sequences for a known agent and ignores everything else. A mark
split between two PTY read chunks is assembled from a short remainder. Nothing is guessed: no mark, no state."""
from __future__ import annotations

import re

WAITING = "waiting"
FINISHED = "finished"
PROMPT = "prompt"

# Starts of the OSC 9 text with which Codex waits for the user (approval, file edits, plan, question); any
# other notification (a reply preview or "Agent turn complete") means the end of the turn (texts from Codex 0.159.0).
CODEX_APPROVAL_PREFIXES: tuple[str, ...] = ("Approval requested", "Codex wants to edit ", "Plan mode prompt: ",
                                            "Question: ")

_CLAUDE_PREFIX = "777;notify;aw;"
_CLAUDE_EVENTS = {"waiting": WAITING, "finished": FINISHED, "prompt": PROMPT}
_MAX_REST = 512                          # an unterminated OSC longer than this is not our mark — dropped
_BODY_END = re.compile("[\x07\x1b]")
_CONEMU = re.compile(r"\d+(;|$)")


class StatusParser:
    """Extracts state events (WAITING, FINISHED, PROMPT) from agent output arriving in chunks; an unfinished
    sequence waits for the next chunk. Returns nothing for agents without state marks."""
    def __init__(self, agent_id: str) -> None:
        self._agent = agent_id if agent_id in ("claude", "codex") else None
        self._rest = ""

    def feed(self, text: str) -> list[str]:
        """Events (WAITING, FINISHED, PROMPT) from an output chunk, in order."""
        if self._agent is None:
            return []
        buf, self._rest = self._rest + text, ""
        out: list[str] = []
        i = 0
        while True:
            start = buf.find("\x1b]", i)
            if start < 0:
                if buf.endswith("\x1b"):
                    self._rest = "\x1b"          # maybe the start of an OSC at the chunk boundary
                return out
            m = _BODY_END.search(buf, start + 2)
            end = m.start() if m else len(buf)
            if m is None or (buf[end] == "\x1b" and end + 1 == len(buf)):
                if len(buf) - start <= _MAX_REST:
                    self._rest = buf[start:]     # unterminated: waits for the next chunk
                elif m is not None:
                    self._rest = "\x1b"          # too long, dropped; the ESC that interrupts it may start a mark
                return out
            if buf[end] == "\x07":
                i = end + 1
            elif buf[end + 1] == "\\":
                i = end + 2
            else:
                i = end                          # ESC without ST interrupts the OSC
                continue
            event = self._event(buf[start + 2:end])
            if event:
                out.append(event)

    def _event(self, body: str) -> str | None:
        if self._agent == "claude":
            if body.startswith(_CLAUDE_PREFIX):
                return _CLAUDE_EVENTS.get(body[len(_CLAUDE_PREFIX):])
            return None
        if not body.startswith("9;"):
            return None
        message = body[2:]
        if _CONEMU.match(message):                   # ConEmu subcommand (`4;…` progress, `9;…` folder)
            return None
        return WAITING if message.startswith(CODEX_APPROVAL_PREFIXES) else FINISHED
