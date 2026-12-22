"""Deferred PTY start (`wait_for_size`): the process is born with the measured display size, at the latest after the
deadline with the default one."""
import ast
import threading
import time
from importlib.resources import files
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import events
from agenticworkspace.terminal import manager
from agenticworkspace.terminal.agents import Launch
from agenticworkspace.ui.components import theme
from agenticworkspace.ui.components.terminal_tab import TerminalView
from conftest import wait_until_sync
from test_terminal import FakePty


class SlowPty(FakePty):
    """The start lasts until the test releases it: meanwhile a new measurement or a tab close arrives."""

    entered = threading.Event()
    go_on = threading.Event()

    def __init__(self, argv, **kw) -> None:
        SlowPty.entered.set()
        SlowPty.go_on.wait(5)
        super().__init__(argv, **kw)


class HeldPty(FakePty):
    """Writing the early input ("ab") waits until the test sends new input meanwhile."""

    in_write = threading.Event()
    release = threading.Event()

    def write(self, data) -> None:
        if data == "ab":
            HeldPty.in_write.set()
            HeldPty.release.wait(5)
        super().write(data)


class BrokenPty(FakePty):
    def __init__(self, argv, **kw) -> None:
        raise RuntimeError("pokvarjena tovarna")


_EVENTS = (SlowPty.entered, SlowPty.go_on, HeldPty.in_write, HeldPty.release)


@pytest.fixture(autouse=True)
def _manager():
    manager.reset()
    for e in _EVENTS:
        e.clear()
    yield
    SlowPty.go_on.set()                              # no start thread stays stuck
    HeldPty.release.set()
    manager.reset()


def _session(tmp_path, factory=FakePty, **kw) -> manager.Session:
    manager.get().use_factory(factory)
    return manager.get().start(1, "terminal", None, "Windows", str(tmp_path), Launch(["x"], str(tmp_path), {}), **kw)


def _started(s: manager.Session) -> None:
    """Wait until start_pending has fully finished (PTY, size alignment, early input)."""
    wait_until_sync(lambda: s._pty is not None and s._input_ready)


def test_first_measurement_starts_pty_with_measured_size(tmp_path) -> None:
    s = _session(tmp_path, wait_for_size=5)
    assert s.pending and s._pty is None and s.active
    s.write("ab")                                       # what was typed before the start is not lost
    s.write("c")
    assert s.resize(0, 0) is False and s.resize(1, 5) is False and s.pending   # hidden/unmeasured: keeps waiting
    assert s.resize(40, 120) is True
    _started(s)
    assert (s._pty.kw["rows"], s._pty.kw["cols"]) == (40, 120)                 # (rows, cols), not the other way round
    assert s._pty.written == ["abc"] and s.size == (40, 120) and not s.pending
    s.write("d")
    s.resize(40, 120)                                   # same size: no call
    assert s._pty.written == ["abc", "d"]


def test_without_measurement_deadline_starts_default_or_given_size(tmp_path) -> None:
    default = _session(tmp_path, wait_for_size=0.05)
    dana = _session(tmp_path, wait_for_size=0.05, size=(25, 90))
    _started(default)
    _started(dana)
    assert "rows" not in default._pty.kw                                      # PtyProcess: 30 × 100 by default
    assert (dana._pty.kw["rows"], dana._pty.kw["cols"]) == (25, 90)
    assert default.active and dana.active


def test_close_before_process_start_does_not_start(tmp_path) -> None:
    s = _session(tmp_path, wait_for_size=0.1)
    s.write("a")
    s.terminate()
    s.write("b")                                        # after closing: silently dropped
    time.sleep(0.3)                                     # the deadline passed: the timer is cancelled
    assert s._pty is None and s.state == "exited" and not s.pending and s._early_input == []
    assert s.resize(40, 120) is False


def test_measurement_during_start_reaches_pty(tmp_path) -> None:
    s = _session(tmp_path, factory=SlowPty, wait_for_size=5)
    assert s.resize(40, 120)
    assert SlowPty.entered.wait(2)                     # the start runs with 40 × 120 and waits for the test
    assert s._pty is None and s.resize(50, 150)         # surely mid-start: accepted, the PTY gets it after the start
    SlowPty.go_on.set()
    _started(s)
    assert (s._pty.kw["rows"], s._pty.kw["cols"]) == (40, 120) and s.size == (50, 150)
    assert s._pty.written == [("resize", 50, 150)]


def test_input_during_early_write_does_not_overtake_it(tmp_path) -> None:
    s = _session(tmp_path, factory=HeldPty, wait_for_size=5)
    s.write("ab")
    s.resize(40, 120)
    assert HeldPty.in_write.wait(2)                  # the early input is just being written to the PTY
    writer = threading.Thread(target=s.write, args=("c",))
    writer.start()
    time.sleep(0.1)                                     # without the lock "c" would now overtake "ab"
    HeldPty.release.set()
    writer.join(2)
    _started(s)
    assert s._pty.written == ["ab", "c"]


def test_factory_error_in_thread_ends_session(tmp_path) -> None:
    s = _session(tmp_path, factory=BrokenPty, wait_for_size=5)
    s.write("x")
    assert s.resize(40, 120)                            # start in a separate thread
    wait_until_sync(lambda: not s.active and s._input_ready)                  # start_pending has finished
    assert s.state == "failed" and "pokvarjena tovarna" in (s.message or "")
    assert s._pty is None and s._early_input == []
    assert "pokvarjena tovarna" in s.read_from(0)[0]    # the error is visible in the terminal


def test_close_during_start_ends_process(tmp_path) -> None:
    s = _session(tmp_path, factory=SlowPty, wait_for_size=5)
    s.resize(40, 120)
    assert SlowPty.entered.wait(2)
    s.terminate()
    SlowPty.go_on.set()
    wait_until_sync(lambda: s._pty is not None and s._pty.ended)
    wait_until_sync(lambda: not s.active)
    assert s.state == "exited"


def test_sessions_do_not_share_sizes(tmp_path) -> None:
    a = _session(tmp_path, wait_for_size=5)
    b = _session(tmp_path, wait_for_size=5)
    a.resize(30, 80)
    b.resize(45, 160)
    _started(a)
    _started(b)
    a.resize(31, 81)
    assert (a._pty.kw["rows"], b._pty.kw["rows"]) == (30, 45)
    assert a._pty.written == [("resize", 31, 81)] and b._pty.written == []
    assert (a.size, b.size) == ((31, 81), (45, 160))


async def test_view_starts_deferred_session_with_measured_size(user: User, tmp_path) -> None:
    s = _session(tmp_path, wait_for_size=5)
    views: list[TerminalView] = []

    @ui.page("/deferred")
    def page() -> None:
        theme.apply_theme()
        views.append(TerminalView(s, dark=True))

    try:
        await user.open("/deferred")
        assert s.pending                                # the view is not measured yet: the process does not run
        views[0].apply_size(0, 0)                     # hidden tab
        assert s.pending
        views[0].apply_size(37, 72)
        wait_until_sync(lambda: s._pty is not None)
        assert (s._pty.kw["rows"], s._pty.kw["cols"]) == (37, 72) and s.size == (37, 72)
    finally:
        s.terminate()
        wait_until_sync(lambda: not s.active)
        events._handlers.pop("settings.changed", None)  # without a browser the view does not unsubscribe by itself


def _start_calls(code: str) -> list[ast.Call]:
    """Calls `<module>.get().start(...)` and `run.io_bound(<module>.get().start, ...)`."""
    def je_start(n: ast.AST) -> bool:
        return (isinstance(n, ast.Attribute) and n.attr == "start" and isinstance(n.value, ast.Call)
                and isinstance(n.value.func, ast.Attribute) and n.value.func.attr == "get")

    calls = []
    for n in ast.walk(ast.parse(code)):
        if isinstance(n, ast.Call) and (je_start(n.func) or (
                isinstance(n.func, ast.Attribute) and n.func.attr == "io_bound" and n.args and je_start(n.args[0]))):
            calls.append(n)
    return calls


def test_ui_starts_sessions_deferred() -> None:
    """Every session start from the UI waits for the xterm measurement — otherwise the shell is born 30 × 100 and the
    first screen (prompt, Claude Code) draws at the wrong width."""
    found = 0
    for path in sorted(Path(str(files("agenticworkspace") / "ui")).rglob("*.py")):
        for call in _start_calls(path.read_text(encoding="utf-8")):
            found += 1
            assert "wait_for_size" in {k.arg for k in call.keywords}, f"{path.name}:{call.lineno} brez wait_for_size"
    assert found >= 3                                 # new terminal, terminal for an action, agent
