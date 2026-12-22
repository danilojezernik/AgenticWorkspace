"""The "Activity" strip next to the chat (chat_side) and the adjustable chat width."""
import pytest
from claude_agent_sdk import (
    SystemMessage,
    TaskNotificationMessage,
    TaskStartedMessage,
    ToolResultBlock,
    UserMessage,
)
from nicegui import ui

from agenticworkspace import settings
from agenticworkspace.chat import backend
from agenticworkspace.chat import session as chats
from agenticworkspace.chat.convert import BgTask
from agenticworkspace.chat.model import Item
from agenticworkspace.i18n import t, tn
from agenticworkspace.projects import service
from agenticworkspace.ui.components import theme
from agenticworkspace.ui.components.chat_side import (
    TURN_TEXT,
    Live,
    activity,
    clock,
    files_total,
    folder_hint,
    has_content,
    live,
    short_path,
)
from agenticworkspace.ui.components.chat_tab import ChatTab
from chat_fakes import WAIT, FakeBackend, fake_factory, init, result, text, tool
from conftest import wait_until


def _action(n: int, tool: str, inp: dict, state: str = "ok", output: str = "") -> Item:
    return Item(f"a{n}", "action", tool=tool, input=inp, state=state, output=output)


def test_running_tool_and_waiting():
    items = [_action(1, "Read", {"file_path": "C:/P/a.py"}), _action(2, "Bash", {"command": "pytest"}, "running")]
    a = activity(items)
    assert a.running is items[1] and a.waiting == ""
    items.append(Item("p3", "permission", tool="Bash", state="pending"))
    assert activity(items).waiting == "permission"


def test_last_todo_list():
    old = _action(1, "TodoWrite", {"todos": [{"content": "A", "status": "pending"}]})
    new = _action(2, "TodoWrite", {"todos": [
        {"content": "A", "status": "completed", "activeForm": "Delam A"},
        {"content": "B", "status": "in_progress", "activeForm": "Delam B"},
        {"content": "C", "status": "pending"}, {"status": "pending"}]})
    assert activity([old, new]).todos == [("completed", "A"), ("in_progress", "Delam B"), ("pending", "C")]


def test_todos_from_task_create_and_update():
    items = [_action(1, "TaskCreate", {"subject": "Prvo"}, output="Task #1 created successfully: Prvo"),
             _action(2, "TaskCreate", {"subject": "Drugo"}, output="Task #2 created successfully: Drugo"),
             _action(3, "TaskUpdate", {"taskId": "1", "status": "completed"}),
             _action(4, "TaskUpdate", {"taskId": "2", "status": "in_progress"})]
    assert activity(items).todos == [("completed", "Prvo"), ("in_progress", "Drugo")]


def test_changed_files_summed_by_path():
    items = [_action(1, "Write", {"file_path": "C:/P/a.py", "content": "x\ny\n"}),
             _action(2, "Edit", {"file_path": "C:/P/a.py", "old_string": "x", "new_string": "z"}),
             _action(3, "Edit", {"file_path": "C:/P/b.py", "old_string": "a", "new_string": "b"}, "denied"),
             _action(4, "Read", {"file_path": "C:/P/c.py"})]
    assert activity(items).files == [("C:/P/a.py", 3, 1)]


def test_line_above_input():
    """What is happening now: waiting comes first, then the tool with the reply clock, then only the background;
    otherwise no line."""
    running = _action(1, "Bash", {"command": "pytest"}, "running")
    background = BgTask("b1", "npm run dev", "local_bash", background=True, started=5.0)
    assert live(activity([running]), True, 100.0) == Live("", "Zaganja ukaz", "pytest", "", 100.0)
    assert live(activity([]), True, 100.0) == Live("", "Odgovor teče", "", "", 100.0)
    assert live(activity([running], [background]), True, 100.0).extra == "v ozadju: 1 opravilo"
    waiting = [running, Item("p2", "permission", tool="Bash", state="pending")]
    assert live(activity(waiting), True, 100.0) == Live("verified_user", "Čaka nate: dovoljenje")
    assert live(activity([], [background]), False, 0.0) == Live("", "V ozadju: npm run dev", since=5.0)
    other = BgTask("b2", "ping", "local_bash", background=True, started=3.0)
    assert live(activity([], [background, other]), False, 0.0) == Live("", "V ozadju tečeta 2 opravili", since=3.0)
    finished = BgTask("b3", "x", background=True, status="ok")
    subagent = BgTask("a1", "Preglej", "local_agent")       # in the foreground: not "in the background"
    assert live(activity([], [finished, subagent]), False, 0.0) is None


def test_your_turn_line():
    """After the reply ends: "Your turn" (emphasized), with background tasks as an extra; a decision comes first."""
    background = BgTask("b1", "npm run dev", "local_bash", background=True, started=5.0)
    assert live(activity([]), False, 0.0, your_turn=True) == Live("priority_high", t(TURN_TEXT), tone="turn")
    assert live(activity([], [background]), False, 0.0, your_turn=True) == \
        Live("priority_high", t(TURN_TEXT), extra="v ozadju: 1 opravilo", tone="turn")
    waiting = [Item("p2", "permission", tool="Bash", state="pending")]
    assert live(activity(waiting), True, 100.0, your_turn=True) == Live("verified_user", "Čaka nate: dovoljenje")
    assert t(TURN_TEXT) == "Na vrsti si — Claude čaka na tvoj odgovor"


def test_subagent_shows_last_tool():
    agent = _action(1, "Agent", {"description": "Preglej"}, "running")
    agent_task = BgTask("a1", "Preglej", "local_agent", tool_use_id="a1", last_tool="Grep")
    assert live(activity([agent], [agent_task]), True, 1.0).text == "Dela s podagentom (Grep)"


def test_task_count():
    assert [tn("chat.side.bg_extra", n) for n in (1, 2, 3, 4, 5, 11, 101, 102)] == [f"v ozadju: {n} {w}" for n, w in (
        (1, "opravilo"), (2, "opravili"), (3, "opravila"), (4, "opravila"), (5, "opravil"), (11, "opravil"),
        (101, "opravilo"), (102, "opravili"))]
    assert [tn("chat.side.bg_running", n) for n in (1, 2, 3, 5)] == [
        "V ozadju teče 1 opravilo", "V ozadju tečeta 2 opravili", "V ozadju tečejo 3 opravila",
        "V ozadju teče 5 opravil"]


def test_clock_and_short_path():
    assert (clock(7.9), clock(754), clock(-1)) == ("0:07", "12:34", "0:00")
    assert short_path(r"C:\P\src\a.py", r"C:\P") == r"src\a.py"
    assert short_path(r"D:\drugje\a.py", r"C:\P") == r"D:\drugje\a.py"
    assert short_path(r"C:\drugje\a.py", r"C:\P") == r"C:\drugje\a.py"


def test_strip_only_with_content():
    """The strip has content only with todos, background tasks or changed files — the running tool and waiting are
    shown by the line above the input, not the strip."""
    assert not has_content(activity([]))
    assert not has_content(activity([_action(1, "Bash", {"command": "pytest"}, "running")]))
    assert not has_content(activity([Item("p1", "permission", tool="Bash", state="pending")]))
    assert has_content(activity([_action(1, "TodoWrite", {"todos": [{"content": "A", "status": "pending"}]})]))
    assert has_content(activity([_action(1, "Write", {"file_path": "C:/P/a.py", "content": "x"})]))
    assert has_content(activity([], [BgTask("b1", "x", background=True, status="ok")]))


def test_sum_and_last_folder():
    assert files_total([("a", 3, 1), ("b", 0, 4), ("c", 2, 0)]) == (5, 5)
    assert files_total([]) == (0, 0)
    assert folder_hint(r"C:\P\src\ui\components\a.py", r"C:\P") == "components"
    assert folder_hint(r"C:\P\a.py", r"C:\P") == ""
    assert folder_hint(r"D:\drugje\x\a.py", r"C:\P") == "x"


def test_chat_width_from_setting():
    assert theme.chat_width() == "1200px"           # default: wide
    settings.set("chat.width", "full")
    assert theme.chat_width() == "none"
    settings.set("chat.width", "narrow")
    assert theme.chat_width() == "760px"


@pytest.fixture
def ctx(tmp_path, fake_claude):
    root = tmp_path / "P"
    root.mkdir()
    return service.open_project(str(root))


async def test_strip_hidden_without_content_and_without_now(user, ctx):
    """The running tool is shown only by the line above the input; the strip shows with todos and
    files (todos first)."""
    path = str(ctx.root / "src" / "a.py")
    todos = {"todos": [{"content": "Uredi a.py", "status": "completed"},
                          {"content": "Zaženi teste", "status": "in_progress", "activeForm": "Zaganjam teste"},
                          {"content": "Posodobi opis", "status": "pending"}]}
    z = FakeBackend([[init(), tool("t1", "Bash", {"command": "pytest -q"}), WAIT],
                      [init(), tool("t2", "TodoWrite", todos), UserMessage(content=[ToolResultBlock("t2", "ok")]),
                       tool("t3", "Edit", {"file_path": path, "old_string": "a", "new_string": "b\nc"}),
                       UserMessage(content=[ToolResultBlock("t3", "ok")]), result()]])
    backend.set_factory(fake_factory(z))
    chat = chats.get().new(ctx)

    @ui.page("/test-chat-activity")
    def page() -> None:
        with ui.tabs() as tabs:
            pass
        with ui.tab_panels(tabs).classes("w-full") as panels:
            pass

        async def on_diff(_p: str) -> None:
            pass

        tab = ChatTab(chat, tabs, panels, on_close=lambda _t: None, on_diff=on_diff)
        tabs.set_value(tab.key)

    await user.open("/test-chat-activity")
    pas = next(iter(user.find(marker="chat-activity").elements))
    assert "aw-chat-side--empty" in pas.classes and not pas.default_slot.children
    await chat.send("testi")
    await user.should_see(marker="chat-now")        # running tool: the line above the input
    await user.should_see("Zaganja ukaz")
    assert "aw-chat-side--empty" in pas.classes      # only a running tool: the strip stays hidden and empty
    assert not pas.default_slot.children
    await chat.stop()
    await wait_until(lambda: not chat.active)
    await chat.send("naprej")
    await wait_until(lambda: not chat.active)
    await user.should_see(marker=f"chat-activity-file:{path}")
    assert "aw-chat-side--empty" not in pas.classes
    titles = [e.text for e in pas.descendants() if "aw-chat-sec-title" in e.classes]
    assert titles == ["Opravila", "Spremenjene datoteke"]
    await user.should_see(marker="chat-activity-progress")
    await user.should_see(marker="chat-activity-total")
    await user.should_see("1/3")


async def test_background_command_visible_in_line_strip_and_above_input(user, ctx):
    started = TaskStartedMessage(subtype="task_started", data={"is_backgrounded": True}, task_id="b1",
                                 description="npm run dev", uuid="u", session_id="s1", tool_use_id="t1",
                                 task_type="local_bash")
    outcome = UserMessage(content=[ToolResultBlock("t1", "Command running in background with ID: b1")])
    z = FakeBackend([[init(), tool("t1", "Bash", {"command": "npm run dev", "run_in_background": True}),
                       started, outcome, result()]])
    backend.set_factory(fake_factory(z))
    chat = chats.get().new(ctx)

    @ui.page("/test-chat-background")
    def page() -> None:
        with ui.tabs() as tabs:
            pass
        with ui.tab_panels(tabs).classes("w-full") as panels:
            pass

        async def on_diff(_p: str) -> None:
            pass

        tab = ChatTab(chat, tabs, panels, on_close=lambda _t: None, on_diff=on_diff)
        tabs.set_value(tab.key)

    await user.open("/test-chat-background")
    await chat.send("zaženi strežnik")
    await wait_until(lambda: not chat.active)
    await user.should_see("teče v ozadju")                         # action line in the chat
    await user.should_see(marker="chat-background:b1")              # the "Activity" strip
    await user.should_see("· v ozadju: 1 opravilo")               # your turn; background as an extra
    chat.dismiss_turn()                                            # the user types
    await user.should_see("V ozadju: npm run dev")                 # above the input, though no reply runs
    end = TaskNotificationMessage(subtype="task_notification", data={}, task_id="b1", status="completed",
                                    output_file="x", summary="končan (exit code 0)", uuid="u", session_id="s1",
                                    tool_use_id="t1")
    z.auto_turn([end, SystemMessage(subtype="background_tasks_changed", data={"tasks": []})])
    await user.should_see("končano v ozadju")
    await user.should_not_see(marker="chat-now")


async def test_your_turn_above_input_and_on_tab(user, ctx):
    """End of a reply: the "Your turn" line, an emphasized input border and the "waiting for you" sign on the tab;
    typing turns it all off."""
    backend.set_factory(fake_factory(FakeBackend([[init(), text("Kaj naj naredim?"), result()],
                                                    [init(), text("V redu."), result()]])))
    chat = chats.get().new(ctx)

    @ui.page("/test-chat-your-turn")
    def page() -> None:
        with ui.tabs() as tabs:
            pass
        with ui.tab_panels(tabs).classes("w-full") as panels:
            pass

        async def on_diff(_p: str) -> None:
            pass

        tab = ChatTab(chat, tabs, panels, on_close=lambda _t: None, on_diff=on_diff)
        tabs.set_value(tab.key)

    await user.open("/test-chat-your-turn")
    await chat.send("prvo")
    await wait_until(lambda: not chat.active)
    await user.should_see(t(TURN_TEXT))
    line = next(iter(user.find(marker="chat-now").elements))
    box = next(e for e in user.client.elements.values() if "aw-chat-box" in e.classes)
    sign = next(iter(user.find(marker=f"chat-state:{chat.id}").elements))
    assert "aw-chat-live--turn" in line.classes and "aw-chat-box--turn" in box.classes
    assert "aw-agent-sign--waiting" in sign.classes
    await user.should_see(marker=f"chat-item:{chat.conv.items[-1].id}")     # drawn on the tick (FLUSH_S)
    reply = next(iter(user.find(marker=f"chat-item:{chat.conv.items[-1].id}").elements))
    await wait_until(lambda: "aw-chat-item--ask" in reply.classes)  # a question: last paragraph emphasized
    user.find(marker="chat-input").type("h")
    await user.should_not_see(t(TURN_TEXT))
    assert not chat.your_turn
    assert "aw-chat-box--turn" not in box.classes and "aw-agent-sign--waiting" not in sign.classes
    assert "aw-chat-item--ask" in reply.classes                   # stays while the reply is being written
    await chat.send("naprej")
    await wait_until(lambda: "aw-chat-item--ask" not in reply.classes)
