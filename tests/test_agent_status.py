"""The "waiting for you / finished" sign: the mark parser in the agent's output and the agent state in the session."""

import queue
import threading

import pytest

from agenticworkspace import events
from agenticworkspace.terminal import agent_status as st
from agenticworkspace.terminal import manager
from agenticworkspace.terminal.agents import Launch
from conftest import wait_until_sync


def test_claude_marks():
    p = st.StatusParser("claude")
    assert p.feed("a\x1b]777;notify;aw;prompt\x07b\x1b]777;notify;aw;finished\x1b\\") == [st.PROMPT, st.FINISHED]
    assert p.feed("\x1b]777;notify;aw;waiting\x07") == [st.WAITING]


def test_mark_split_between_two_chunks():
    p = st.StatusParser("claude")
    assert p.feed("x\x1b]777;notify;a") == []
    assert p.feed("w;finished\x07y") == [st.FINISHED]


def test_foreign_and_unknown_are_ignored():
    p = st.StatusParser("claude")
    assert p.feed("\x1b]777;notify;other;finished\x07\x1b]777;notify;aw;neznano\x07\x1b]0;naslov\x07") == []
    assert p.feed("\x1b]9;Approval requested: ls\x07") == []          # OSC 9 does not count for Claude Code


def test_codex_notifications():
    p = st.StatusParser("codex")
    assert p.feed("\x1b]9;Approval requested: rm x\x07") == [st.WAITING]
    assert p.feed("\x1b]9;Narejeno, dodal sem test.\x07") == [st.FINISHED]
    # Codex 0.159.0 notice texts (codex.exe): approval requests, questions, plan → "waiting"
    for text in ("Approval requested by worker", "Codex wants to edit 3 files", "Plan mode prompt: Implement?",
                     "Question: Which branch?"):
        assert p.feed(f"\x1b]9;{text}\x07") == [st.WAITING], text
    assert p.feed("\x1b]9;Agent turn complete\x07") == [st.FINISHED]
    assert p.feed("\x1b]9;4;1;50\x07") == []                          # taskbar progress (ConEmu)
    assert p.feed("\x1b]9;9;C:\\Users\\user\x07\x1b]9;12\x07") == []     # ConEmu subcommands (shell folder, …)
    assert p.feed("\x1b]777;notify;aw;finished\x07") == []              # the Claude Code mark does not count for Codex


def test_unknown_agent_and_long_remainder():
    assert st.StatusParser("drug").feed("\x1b]777;notify;aw;finished\x07") == []
    p = st.StatusParser("claude")
    p.feed("\x1b]777;" + "x" * 10_000)                                 # unterminated: the remainder is bounded
    assert p.feed("\x07\x1b]777;notify;aw;finished\x07") == [st.FINISHED]


def test_long_osc_cut_by_esc_at_chunk_boundary():
    """An ESC at the end of a chunk that cuts an overlong OSC may start our mark in the next chunk."""
    p = st.StatusParser("claude")
    assert p.feed("\x1b]0;" + "x" * 600 + "\x1b") == []
    assert p.feed("]777;notify;aw;finished\x07") == [st.FINISHED]


# --- Step 2: agent state in the session -------------------------------------------------------------------------------
class ChunkPty:
    """Fake PTY: `read()` returns chunks from a queue until the test sets `ended`."""

    def __init__(self, argv, **kw) -> None:
        self.pid, self.chunks, self.ended, self.written = 1, queue.Queue(), False, []

    def read(self):
        while not self.ended:
            try:
                return self.chunks.get(timeout=0.01)
            except queue.Empty:
                pass
        raise EOFError

    def write(self, data):
        self.written.append(data)

    def resize(self, rows, cols):
        pass

    def alive(self):
        return not self.ended

    def exit_code(self):
        return 0

    def terminate(self):
        self.ended = True


@pytest.fixture
def session(tmp_path):
    manager.reset()
    manager.get().use_factory(ChunkPty)

    def start(kind="agent"):
        return manager.get().start(1, kind, None, "Windows", str(tmp_path), Launch(["x"], None, {}), "claude")

    yield start
    manager.reset()


_counter = iter(range(10_000))


def _emit_mark(s, state: str) -> None:
    """The agent prints a mark; returns once the session has read the chunk (one more chunk with unique text after the
    mark)."""
    token = f"kos{next(_counter)}"
    s._pty.chunks.put(f"a\x1b]777;notify;aw;{state}\x07b")
    s._pty.chunks.put(token)
    wait_until_sync(lambda: token in s.read_from(0)[0])


def test_agent_session_follows_marks(session) -> None:
    s = session()
    published: list[str] = []
    unsubscribe = events.subscribe("session.state", lambda session_id: published.append(session_id))
    try:
        assert s.agent_state is None
        _emit_mark(s, "waiting")
        assert s.agent_state == "waiting"
        _emit_mark(s, "prompt")
        assert s.agent_state is None
        _emit_mark(s, "finished")
        assert s.agent_state == "finished"
        s.mark_seen()
        assert s.agent_state is None
        _emit_mark(s, "prompt")                                  # no change: no publish
    finally:
        unsubscribe()
    assert published.count(s.id) == 4


def test_plain_terminal_has_no_state(session) -> None:
    s = session("terminal")
    _emit_mark(s, "waiting")
    assert s.agent_state is None


def test_input_clears_waiting(session) -> None:
    s = session()
    _emit_mark(s, "waiting")
    s.write("\x1b[12;1R")                                    # terminal reply about the cursor position
    s.write("\x1b[I")                                        # focus
    assert s.agent_state == "waiting"
    s.write("y")
    assert s.agent_state is None
    _emit_mark(s, "waiting")
    s.write("\x1b[200~x\x1b[201~")                           # paste
    assert s.agent_state is None


def test_input_does_not_clear_finished(session) -> None:
    s = session()
    _emit_mark(s, "finished")
    s.write("y")
    assert s.agent_state == "finished"


def test_seen_does_not_override_concurrent_waiting(session) -> None:
    """Checking "finished" and clearing it are atomic: a reader thread that sets "waiting" meanwhile does not lose the
    mark."""
    s = session()
    _emit_mark(s, "finished")
    with s._state_lock:                                     # the reader thread holds the state lock …
        t = threading.Thread(target=s.mark_seen)
        t.start()
        t.join(0.1)
        assert t.is_alive()                                 # … mark_seen waits for it
        s.agent_state = st.WAITING                             # … and meanwhile sets "waiting"
    t.join(2)
    assert s.agent_state == st.WAITING


def test_session_end_clears_state(session) -> None:
    s = session()
    _emit_mark(s, "waiting")
    s._pty.ended = True
    wait_until_sync(lambda: not s.active)
    assert s.agent_state is None
