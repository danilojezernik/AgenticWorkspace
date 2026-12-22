"""Windows notification when the agent is waiting for you (`agent.attention`): server → page (`windows.js`) →
window subprocess (`os_notice.py`), which shows it only when the window is not in the foreground; a click brings up
the window and shows the session."""
import json
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest
from nicegui import events as ng_events
from nicegui.testing import User

from agenticworkspace import events, os_notice
from agenticworkspace.chat import session as chats
from agenticworkspace.projects import service
from agenticworkspace.terminal.agent_status import FINISHED, WAITING
from agenticworkspace.ui.workspace import attention
from conftest import wait_until
from test_title_bar import FakeWindow
from test_ui_projects import _session, two_projects  # noqa: F401 — fixture

# --- server ---------------------------------------------------------------------------------------------------------


def test_notice_text():
    assert attention.notice("finished", "Popravi teste", "", "Prvi", chat=True, key="1:a") == \
        {"title": "Claude je končal — na vrsti si", "body": "Prvi · Popravi teste", "key": "1:a"}
    assert attention.notice("waiting", "Popravi teste", "permission", "Prvi", chat=True, key="1:a")["title"] == \
        "Claude čaka na dovoljenje"
    assert attention.notice("waiting", "Popravi teste", "question", "", chat=True, key="1:a")["title"] == \
        "Claude čaka na odgovor na vprašanje"
    assert attention.notice("waiting", "Gradnja", "", "Drugi", chat=False, key="2:t") == \
        {"title": "Agent čaka na tvoj odgovor", "body": "Drugi · Gradnja", "key": "2:t"}


async def _started(user: User) -> None:
    """`user.open` returns before `life.start()` (the page is still loading the tree): wait for the page to take over
    notices."""
    await wait_until(lambda: attention.owns(user.client.id))


def _fire(user: User, tip: str, args) -> None:
    """A page event (`emitEvent` from windows.js) through the layout's listeners."""
    layout = user.client.layout
    e = ng_events.GenericEventArguments(sender=layout, client=user.client, args=args)
    for listener in list(layout._event_listeners.values()):
        if listener.type == tip:
            listener.handler(e)


async def test_agent_in_other_project_notifies_and_click_shows_session(user: User, two_projects,  # noqa: F811
                                                                           monkeypatch) -> None:
    sent = []
    monkeypatch.setattr(attention, "show", lambda client, payload: sent.append(payload))
    a, b = two_projects
    session = _session(a, "Gradnja")
    try:
        await user.open(f"/work?project={a.id}")
        await user.open(f"/work?project={b.id}")
        await _started(user)
        events.publish("agent.attention", project_id=a.id, session_id=session.id, kind="finished", title="Gradnja",
                       detail="")
        assert sent == [{"title": "Agent je končal — na vrsti si", "body": "Prvi · Gradnja",
                            "key": f"{a.id}:{session.id}"}]
        _fire(user, "aw_notice_click", f"{a.id}:{session.id}")       # a click on the notice (window in front already)
        await wait_until(lambda: service.last_project_id() == a.id)
    finally:
        session.terminate()


async def test_click_on_notice_of_ended_session(user: User, two_projects) -> None:  # noqa: F811
    a, _b = two_projects
    await user.open(f"/work?project={a.id}")
    await _started(user)
    _fire(user, "aw_notice_click", f"{a.id}:ni-je-vec")
    await user.should_see("Seja je medtem končana.")
    _fire(user, "aw_notice_click", "pokvarjen")                     # an invalid key: nothing
    _fire(user, "aw_notice_click", None)


async def test_chat_publishes_notice_named_claude(user: User, two_projects, monkeypatch) -> None:  # noqa: F811
    sent = []
    monkeypatch.setattr(attention, "show", lambda client, payload: sent.append(payload))
    a, _b = two_projects
    chat = chats.get().new(a)
    await user.open(f"/work?project={a.id}")
    await _started(user)
    events.publish("agent.attention", project_id=a.id, session_id=chat.id, kind="waiting", title="Nov pogovor",
                   detail="trust")
    assert sent[0]["title"] == "Claude čaka na zaupanje mapi"


def test_terminal_agent_publishes_notice(two_projects) -> None:  # noqa: F811
    a, _b = two_projects
    session = _session(a, "Claude Code")
    calls = []
    unsubscribe = events.subscribe("agent.attention", lambda **kw: calls.append(kw))
    try:
        session._set_agent_state(FINISHED)
        session._set_agent_state(FINISHED)                                       # no change: nothing
        session._set_agent_state(None)
        session._set_agent_state(WAITING)
        assert [(k["kind"], k["title"], k["session_id"], k["project_id"]) for k in calls] == \
            [("finished", "Claude Code", session.id, a.id), ("waiting", "Claude Code", session.id, a.id)]
    finally:
        unsubscribe()
        session.terminate()


# --- window subprocess ----------------------------------------------------------------------------------------------


class FakeNotice:
    def __init__(self, in_front: bool = False, succeeds: bool = True) -> None:
        self.in_front = in_front
        self.succeeds = succeeds
        self.shown: list[tuple[str, str]] = []
        self.raised = 0
        self.on_click = None

    def prepare(self, window) -> bool:
        return self.succeeds

    def foreground(self) -> bool:
        return self.in_front

    def show(self, title: str, text: str, key: str) -> None:
        self.shown.append((title, text, key))

    def bring_front(self) -> None:
        self.raised += 1


def test_notice_only_when_window_not_in_front() -> None:
    window, nat = FakeWindow(), FakeNotice(in_front=True)
    assert os_notice.Notices(window, nat).install()
    assert set(window.api) == {"aw_notice"}
    assert window.api["aw_notice"]("Claude je končal", "Prvi · seja", "1:a") is False
    assert nat.shown == []
    nat.in_front = False
    assert window.api["aw_notice"]("N" * 100, "B" * 300, "1:a") is True
    assert nat.shown == [("N" * 63, "B" * 255, "1:a")]                  # NotifyIcon limits


def test_notice_click_raises_window_and_tells_page() -> None:
    window, nat = FakeWindow(), FakeNotice()
    os_notice.Notices(window, nat).install()
    nat.on_click("1:a")
    assert nat.raised == 1
    assert window.js == ['window.awNotice && window.awNotice.click("1:a")']


def test_no_environment_no_notices() -> None:
    window = FakeWindow()
    assert os_notice.Notices(window, FakeNotice(succeeds=False)).install() is False
    assert window.api == {}


# --- page (windows.js) ----------------------------------------------------------------------------------------------

NOTICE_TEST = r"""
const calls = [], emitted = [];
global.window = { innerWidth: 1280, innerHeight: 800, addEventListener() {},
                  emitEvent: (name, a) => emitted.push([name, a]) };
global.document = { addEventListener() {}, body: { style: {} }, querySelectorAll: () => [] };
require(process.argv[1]);
window.awNotice.show({ title: "N", body: "B", key: "1:a" });          // browser: no window
window.pywebview = { api: { aw_notice: (...a) => { calls.push(a); return Promise.resolve(true); } } };
window.awNotice.show({ title: "N", body: "B", key: "1:a" });
window.awNotice.click("1:a");
console.log(JSON.stringify({ calls, emitted }));
"""


def test_windows_js_notice() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node ni nameščen")
    js = Path(str(files("agenticworkspace"))) / "assets" / "windows.js"
    out = subprocess.run([node, "-e", NOTICE_TEST, str(js)], capture_output=True, text=True,
                         encoding="utf-8", timeout=30, check=True).stdout
    assert json.loads(out) == {"calls": [["N", "B", "1:a"]], "emitted": [["aw_notice_click", "1:a"]]}
