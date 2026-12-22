"""Chat session and manager: sending, permissions, questions, Stop, process crash, database record, restore."""
import asyncio
import dataclasses
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from claude_agent_sdk import (
    PermissionResultAllow,
    PermissionResultDeny,
    PermissionUpdate,
    SystemMessage,
    TaskStartedMessage,
    ToolResultBlock,
    UserMessage,
)
from claude_agent_sdk.types import PermissionRuleValue
from sqlmodel import Session as DbSession

from agenticworkspace import db, events, i18n, settings
from agenticworkspace.chat import backend, history, store, trust
from agenticworkspace.chat import session as chats
from agenticworkspace.chat.backend import ImageError
from agenticworkspace.i18n import t
from agenticworkspace.models import ChatRecord
from agenticworkspace.projects import service
from agenticworkspace.terminal.agents import AgentMissing
from agenticworkspace.ui.components.chat_render import outcome
from chat_fakes import (
    ACCEPTED,
    WAIT,
    FakeBackend,
    PermissionAsk,
    fake_factory,
    init,
    result,
    text,
    tool,
)
from conftest import wait_until


@pytest.fixture
def ctx(tmp_path, fake_claude):
    root = tmp_path / "P"
    root.mkdir()
    return service.open_project(str(root))


def _backend(*replies) -> FakeBackend:
    z = FakeBackend(list(replies))
    backend.set_factory(fake_factory(z))
    return z


def _kinds(chat):
    return [(i.kind, i.text) for i in chat.conv.items]


async def _send(chat, text: str) -> None:
    await chat.send(text)
    await wait_until(lambda: not chat.active)


def _first(chat, kind: str):
    return next(i for i in chat.conv.items if i.kind == kind)


async def test_send_adds_message_and_reply(ctx):
    _backend([init(), text("Zdravo!"), result()])
    chat = chats.get().new(ctx)
    await _send(chat, "Živjo")
    assert _kinds(chat) == [("user", "Živjo"), ("text", "Zdravo!")]
    assert (chat.agent_state, chat.session_id, chat.active) == ("finished", "s1", False)
    assert chat.conv.items[0].at


async def test_empty_message_does_nothing(ctx):
    z = _backend([init(), WAIT])
    chat = chats.get().new(ctx)
    await chat.send("   ")
    assert chat.conv.items == []
    await chat.send("prvo")
    await wait_until(lambda: z.received == ["prvo"])
    await chat.send("  ")
    assert z.received == ["prvo"]
    await chat.stop()


# --- message during work (C2) ----------------------------------------------------------------------------------------
async def test_message_during_work_joins_running_work(ctx):
    """Claude Code inserts a message sent during a reply into the running work (real CLI 2.1.349: one result, the
    message does not come back in the stream) — the chat shows it itself, marked "while working", and the reply
    goes on."""
    z = _backend([init(), text("Delam."), WAIT], [ACCEPTED])
    chat = chats.get().new(ctx)
    await chat.send("prvo")
    await wait_until(lambda: ("text", "Delam.") in _kinds(chat))
    assert chat.accepts
    await chat.send("še to")
    assert z.received == ["prvo", "še to"]
    mid = chat.conv.items[-1]
    assert (mid.kind, mid.text, mid.input.get("mid_turn")) == ("user", "še to", True)
    assert chat.active and chat.title == "prvo"
    assert history.recall(ctx.id)[0] == "še to"
    assert "še to" in store.load(ctx.id)[0].items
    await chat.stop()


async def test_message_during_work_with_missing_image(ctx):
    z = _backend([init(), text("Delam."), WAIT], [ImageError("Slike ni več.")])
    chat = chats.get().new(ctx)
    await chat.send("prvo")
    await wait_until(lambda: ("text", "Delam.") in _kinds(chat))
    await chat.send("poglej", ["C:/nekje/slika.png"])
    assert _kinds(chat)[-1] == ("note", "Slike ni več.") and chat.active
    assert z.received == ["prvo", "poglej"]
    await chat.stop()


class _SlowStart(FakeBackend):
    """The first message hangs until the test releases `launch` (like starting `claude`)."""

    def __init__(self) -> None:
        super().__init__([[init(), WAIT], [ACCEPTED]])
        self.launch = asyncio.Event()

    async def send(self, text: str, images=()) -> bool:
        if not self.received:
            await self.launch.wait()
        return await super().send(text, images)


async def test_message_does_not_go_during_start(ctx):
    """Until Claude Code has the first message (process start, trust question), the second does not go: otherwise the
    backend would connect twice."""
    z = _SlowStart()
    backend.set_factory(fake_factory(z))
    chat = chats.get().new(ctx)
    await chat.send("prvo")
    assert chat.active and not chat.accepts
    await chat.send("prehitro")
    assert [i.text for i in chat.conv.items if i.kind == "user"] == ["prvo"]
    assert "zaganja" in (chat.aside_problem("Kaj?") or "")     # the side question waits too
    z.launch.set()
    await wait_until(lambda: chat.accepts)
    await chat.send("now")
    assert z.received == ["prvo", "now"]
    await chat.stop()


# --- side question /btw (C2) -----------------------------------------------------------------------------------------
async def test_side_question_during_work_stays_out_of_chat(ctx):
    """The answer comes on the side: the chat and the session stay as they are; Claude knows the earlier side
    questions."""
    z = _backend([init(), text("Delam."), WAIT])
    chat = chats.get().new(ctx)
    await chat.send("prvo")
    await wait_until(lambda: ("text", "Delam.") in _kinds(chat))
    before = chat.conv.to_json()
    assert await chat.side_question("Kaj delaš?") == "Ob strani: Kaj delaš?"
    assert await chat.side_question("  In potem?  ") == "Ob strani: In potem?"
    assert z.asides == [("Kaj delaš?", []), ("In potem?", [("Kaj delaš?", "Ob strani: Kaj delaš?")])]
    assert chat.conv.to_json() == before and z.received == ["prvo"] and chat.active
    assert history.recall(ctx.id)[0] == "/btw In potem?"
    await chat.stop()


async def test_side_question_in_empty_chat(ctx):
    z = _backend()
    chat = chats.get().new(ctx)
    with pytest.raises(backend.AsideError, match="prazen"):
        await chat.side_question("Kaj?")
    with pytest.raises(backend.AsideError, match="napiši vprašanje"):
        await chat.side_question("   ")
    assert z.cfgs == [] and chat.conv.items == []


async def test_side_question_after_restore_starts_claude_without_message(ctx):
    """After the app starts no process runs yet: a side question starts it (resuming the session), sends no message."""
    _backend([init("s7"), text("A"), result("s7")])
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    await wait_until(lambda: [r.session_id for r in store.load(ctx.id)] == ["s7"])
    chats.get().reset()
    c2 = chats.get().restore(ctx.id)[0]
    z2 = _backend()
    assert await c2.side_question("Kje sva ostala?") == "Ob strani: Kje sva ostala?"
    assert z2.cfg.resume == "s7" and z2.received == [] and not c2.active
    await _send(c2, "drugo")                      # the same process continues
    assert len(z2.cfgs) == 1 and z2.received == ["drugo"]


async def test_side_question_without_answer_or_error(ctx):
    z = _backend()
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    z.aside_replies = [backend.Aside("(No answer available …)", synthetic=True),
                  backend.AsideError("Stranski odgovor ni prišel pravočasno — poskusi znova."),
                  RuntimeError("proces je umrl")]
    with pytest.raises(backend.AsideError, match="ni odgovoril"):
        await chat.side_question("a?")
    with pytest.raises(backend.AsideError, match="pravočasno"):
        await chat.side_question("b?")
    with pytest.raises(backend.AsideError, match="ni bilo mogoče"):
        await chat.side_question("c?")
    assert await chat.side_question("d?") == "Ob strani: d?"
    assert z.asides[-1] == ("d?", [])             # failed questions are not in the side history


async def test_one_side_question_at_a_time(ctx):
    z = _backend()
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    z.aside_replies = [WAIT]
    first = asyncio.ensure_future(chat.side_question("prvo?"))
    await wait_until(lambda: len(z.asides) == 1)
    assert chat.asking
    with pytest.raises(backend.AsideError, match="prejšnje"):
        await chat.side_question("drugo?")
    z.aside_go.set()
    assert await first == "Ob strani: prvo?" and not chat.asking


async def test_no_process_during_reply_message_does_not_go(ctx):
    """The process died (backend discarded) but the end of the reply is not recorded yet: the message does not go
    (it would vanish otherwise)."""
    _backend([init(), text("Delam."), WAIT])
    chat = chats.get().new(ctx)
    await chat.send("prvo")
    await wait_until(lambda: ("text", "Delam.") in _kinds(chat))
    await chat._drop_backend()
    assert chat.active and not chat.accepts and chat.aside_problem("Kaj?")
    await wait_until(lambda: not chat.active)
    assert chat.accepts


async def test_after_stop_message_does_not_join_running_work(ctx):
    _backend([init(), text("Delam."), WAIT])
    chat = chats.get().new(ctx)
    await chat.send("prvo")
    await wait_until(lambda: ("text", "Delam.") in _kinds(chat))
    await chat.stop()
    assert not (chat.active and chat.accepts)
    await wait_until(lambda: not chat.active)


async def test_new_context_not_during_side_question(ctx):
    z = _backend()
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    z.aside_replies = [WAIT]
    first = asyncio.ensure_future(chat.side_question("prvo?"))
    await wait_until(lambda: chat.asking)
    assert await chat.clear_context() is False and chat.session_id == "s1"
    z.aside_go.set()
    await first


class _NoSessionOnFirst(FakeBackend):
    """The process's first message fails because the session to resume is gone (as the real CLI says on
    `--resume`)."""

    async def send(self, text: str, images=()) -> bool:
        if not self.received and self.cfg is not None and self.cfg.resume:
            self.received.append(text)
            raise Exception(_NO_SESSION)
        return await super().send(text, images)


async def test_session_without_resume_after_side_question(ctx):
    """A side question started the process (with `resume`) and the first message says the session is gone: the reply
    runs in a new session (as without a side question), not as "Claude Code stopped"."""
    z = _NoSessionOnFirst()
    backend.set_factory(fake_factory(z))
    chat = chats.get().new(ctx)
    chat.conv.add(chats.Item("u0", "user", text="prej"))
    chat.session_id = "star"
    await chat.side_question("Kje sva?")
    await _send(chat, "živjo")
    assert [c.resume for c in z.cfgs] == ["star", None] and chat.session_id == "s1"
    assert [i.state for i in chat.conv.items if i.kind == "note"] == ["info"]


async def test_new_context_forgets_side_questions(ctx):
    z = _backend()
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    await chat.side_question("a?")
    assert await chat.clear_context()
    await _send(chat, "drugo")
    await chat.side_question("b?")
    assert z.asides[-1] == ("b?", [])


async def test_changes_published(ctx):
    _backend([init(), text("Zdravo!"), result()])
    chat = chats.get().new(ctx)
    changes, states = [], []
    events.subscribe("chat.changed", lambda chat_id, items: changes.append((chat_id, tuple(items))))
    events.subscribe("session.state", lambda session_id: states.append(session_id))
    await _send(chat, "Živjo")
    assert {c for c, _ in changes} == {chat.id}
    assert {i for _, ids in changes for i in ids} == {i.id for i in chat.conv.items}
    assert chat.id in states


async def test_title_from_first_message(ctx):
    _backend()
    chat = chats.get().new(ctx)
    assert chat.title == "Nov pogovor"
    await _send(chat, "x" * 60 + "\ndruga vrstica")
    assert chat.title == "x" * 40 + "…"
    await _send(chat, "drugo sporočilo")
    assert chat.title == "x" * 40 + "…"


async def test_permission_waits_and_allows(ctx):
    d = PermissionAsk("Bash", {"command": "ls"}, title="Claude wants to run ls")
    _backend([init(), d, text("Opravljeno."), result()])
    chat = chats.get().new(ctx)
    await chat.send("zaženi ls")
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    p = _first(chat, "permission")
    assert (p.state, p.tool, p.input, p.text, chat.agent_state) == \
        ("pending", "Bash", {"command": "ls"}, "Claude wants to run ls", "waiting")
    chat.answer_permission(p.id, "allow")
    await wait_until(lambda: not chat.active)
    assert d.outcome == PermissionResultAllow()
    assert (p.state, chat.agent_state) == ("allowed", "finished")


async def test_allow_in_session_passes_suggestions(ctx):
    suggestion = PermissionUpdate(type="addRules", destination="session")
    d = PermissionAsk("Bash", {"command": "ls"}, suggestions=[suggestion])
    _backend([init(), d, result()])
    chat = chats.get().new(ctx)
    await chat.send("zaženi ls")
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    chat.answer_permission(_first(chat, "permission").id, "session")
    await wait_until(lambda: not chat.active)
    assert d.outcome == PermissionResultAllow(updated_permissions=[suggestion])


async def test_allow_in_session_writes_no_permanent_rule(ctx):
    """"Allow in this session" holds only for the session: a CLI suggestion targeting settings (a permanent rule) is
    redirected to the session."""
    rule = PermissionUpdate(type="addRules", destination="localSettings", behavior="allow")
    folder = PermissionUpdate(type="addDirectories", destination="userSettings", directories=["C:/x"])
    d = PermissionAsk("Bash", {"command": "python x.py"}, suggestions=[rule, folder])
    _backend([init(), d, result()])
    chat = chats.get().new(ctx)
    await chat.send("zaženi")
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    chat.answer_permission(_first(chat, "permission").id, "session")
    await wait_until(lambda: not chat.active)
    assert d.outcome == PermissionResultAllow(updated_permissions=[
        dataclasses.replace(rule, destination="session"), dataclasses.replace(folder, destination="session")])


async def test_allow_in_session_with_mode_changes_chat_mode(ctx):
    """A `setMode` suggestion (e.g. accept edits for the session) shows in the chat's mode (picker and record);
    a mode the chat does not offer (bypass permissions) is not accepted."""
    edit = PermissionUpdate(type="setMode", mode="acceptEdits", destination="session")
    bypass = PermissionUpdate(type="setMode", mode="bypassPermissions", destination="session")
    d = PermissionAsk("Edit", {"file_path": "a.txt"}, suggestions=[edit, bypass])
    _backend([init(), d, result()])
    chat = chats.get().new(ctx)
    states = []
    events.subscribe("session.state", lambda session_id: states.append(chat.mode))
    await chat.send("uredi")
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    chat.answer_permission(_first(chat, "permission").id, "session")
    await wait_until(lambda: not chat.active)
    assert d.outcome == PermissionResultAllow(updated_permissions=[edit])
    assert chat.mode == "acceptEdits" and "acceptEdits" in states
    assert store.load(ctx.id)[0].mode == "acceptEdits"


async def _waiting(chat, *suggestions):
    d = PermissionAsk("Bash", {"command": "npm test"}, suggestions=list(suggestions))
    _backend([init(), d, result()])
    await chat.send("zaženi")
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    return d, _first(chat, "permission")


async def test_always_in_project_writes_rule_and_mode(ctx):
    """"Always in this project": Claude Code writes an "allow" rule to the project settings (localSettings), accept
    edits becomes the mode of the project's new chats; access to a folder outside the project stays session-only."""
    rule = PermissionUpdate(type="addRules", destination="session", behavior="allow",
                               rules=[PermissionRuleValue("Bash", "npm test:*")])
    edit = PermissionUpdate(type="setMode", mode="acceptEdits", destination="session")
    folder = PermissionUpdate(type="addDirectories", destination="userSettings", directories=["C:/x"])
    chat = chats.get().new(ctx)
    d, p = await _waiting(chat, rule, edit, folder)
    assert chat.project_remember(p.id) == (["Bash(npm test:*)"], "acceptEdits")
    chat.answer_permission(p.id, "project")
    await wait_until(lambda: not chat.active)
    assert d.outcome == PermissionResultAllow(updated_permissions=[
        dataclasses.replace(rule, destination="localSettings"), edit,
        dataclasses.replace(folder, destination="session")])
    assert (p.state, p.output, chat.mode) == ("allowed", "project", "acceptEdits")
    assert chat.project_remember(p.id) == ([], None)        # decided: nothing more to remember
    assert settings.get("chat.mode", project_id=ctx.id) == "acceptEdits"
    assert chats.get().new(ctx).mode == "acceptEdits"


async def test_always_in_project_in_untrusted_folder_session_only(ctx, monkeypatch):
    """Untrusted folder: Claude Code does not load the project settings, so the rule is not written (no button)."""
    monkeypatch.setattr(trust, "claude_trusts", lambda _path: False)
    rule = PermissionUpdate(type="addRules", destination="localSettings", behavior="allow",
                               rules=[PermissionRuleValue("Bash", "npm test:*")])
    chat = chats.get().new(ctx)
    d = PermissionAsk("Bash", {"command": "npm test"}, suggestions=[rule])
    _backend([init(), d, result()])
    await chat.send("zaženi")
    await wait_until(lambda: any(i.kind == "trust" for i in chat.conv.items))
    chat.answer_trust(_first(chat, "trust").id, False)
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    p = _first(chat, "permission")
    assert chat.project_remember(p.id) == ([], None)
    chat.answer_permission(p.id, "project")
    await wait_until(lambda: not chat.active)
    assert d.outcome == PermissionResultAllow(updated_permissions=[dataclasses.replace(rule, destination="session")])


async def test_always_in_project_remembers_no_deny_or_plan(ctx):
    """Only "allow" rules and accept edits; a "deny" rule or a plan suggestion shows no button."""
    deny = PermissionUpdate(type="addRules", destination="session", behavior="deny",
                              rules=[PermissionRuleValue("Bash", "rm:*")])
    plan = PermissionUpdate(type="setMode", mode="plan", destination="session")
    chat = chats.get().new(ctx)
    _d, p = await _waiting(chat, deny, plan)
    assert chat.project_remember(p.id) == ([], None)
    chat.answer_permission(p.id, "deny")
    await wait_until(lambda: not chat.active)
    assert settings.get("chat.mode", project_id=ctx.id) == "default"


def _web(url: str, domain: str, n: int, **ctx_kw) -> PermissionAsk:
    """A WebFetch request with a CLI suggestion as Claude Code gives it (probe 2026-12-17): a domain rule in
    the project's personal settings, without `decision_reason` and `blocked_path`."""
    d = PermissionAsk("WebFetch", {"url": url}, suggestions=[PermissionUpdate(
        type="addRules", destination="localSettings", behavior="allow",
        rules=[PermissionRuleValue("WebFetch", f"domain:{domain}")])])
    d.ctx = dataclasses.replace(d.ctx, tool_use_id=f"tu-splet-{n}", **ctx_kw)
    return d


async def _concurrent(chat, *requests):
    """Claude issues several tools in one message: tool lines, then all requests wait at once."""
    async def at_once(ask) -> None:
        await asyncio.gather(*(z(ask) for z in requests))
    _backend([init(), *(tool(z.ctx.tool_use_id, z.tool, z.inp) for z in requests), at_once, result()])
    await chat.send("poišči vire")
    await wait_until(lambda: sum(i.kind == "permission" for i in chat.conv.items) == len(requests))
    return [i for i in chat.conv.items if i.kind == "permission"]


@pytest.mark.parametrize(("choice", "recorded"), [("project", "project"), ("session", "session")])
async def test_permanent_decision_answers_waiting_with_same_rule(ctx, choice, recorded):
    """Concurrent requests for the same domain: "Always in this project" / "Allow in this session" on the first also
    allows the second (Claude Code would allow it itself on a sequential request); another domain still waits."""
    a, b, c = (_web("https://api.crossref.org/works/1", "api.crossref.org", 1),
               _web("https://api.crossref.org/works/2", "api.crossref.org", 2),
               _web("https://pubmed.ncbi.nlm.nih.gov/1/", "pubmed.ncbi.nlm.nih.gov", 3))
    chat = chats.get().new(ctx)
    pa, pb, pc = await _concurrent(chat, a, b, c)
    assert [chat.also_allows(p.id) for p in (pa, pb, pc)] == [1, 1, 0]     # the card says so in advance
    started_at = chat.conv.get("tu-splet-2").started
    await asyncio.sleep(0.2)
    chat.answer_permission(pa.id, choice)
    await wait_until(lambda: b.outcome is not None)
    assert b.outcome == PermissionResultAllow()                # the rule was already sent with the first decision
    assert (pb.state, pb.output) == ("allowed", recorded)
    assert chat.conv.get("tu-splet-2").started > started_at    # duration without waiting for the decision
    assert chat.conv.get("tu-splet-3").started < chat.conv.get("tu-splet-2").started
    assert (pc.state, c.outcome, chat.agent_state) == ("pending", None, "waiting")
    assert chat.also_allows(pa.id) == 0 and chat.also_allows(pc.id) == 0     # decided · nothing more of the same rule
    chat.answer_permission(pc.id, "allow")
    await wait_until(lambda: not chat.active)
    assert c.outcome == PermissionResultAllow()
    assert chat.agent_state == "finished" and not chat._pending


async def test_one_time_decision_does_not_answer_others(ctx):
    """"Allow" (once) and "Deny" do not apply to other waiting requests, even of the same domain."""
    a, b = (_web("https://api.crossref.org/works/1", "api.crossref.org", 1),
            _web("https://api.crossref.org/works/2", "api.crossref.org", 2))
    chat = chats.get().new(ctx)
    pa, pb = await _concurrent(chat, a, b)
    chat.answer_permission(pa.id, "allow")
    await wait_until(lambda: a.outcome is not None)
    assert (pb.state, b.outcome) == ("pending", None)
    assert chat.also_allows(pb.id) == 0             # the second is decided
    chat.answer_permission(pb.id, "deny")
    await wait_until(lambda: not chat.active)
    assert chat.conv.get("tu-splet-2").state == "denied" and pa.state == "allowed"


def _shell(command: str, n: int) -> PermissionAsk:
    d = PermissionAsk("Bash", {"command": command}, suggestions=[PermissionUpdate(
        type="addRules", destination="localSettings", behavior="allow",
        rules=[PermissionRuleValue("Bash", "npm test:*")])])
    d.ctx = dataclasses.replace(d.ctx, tool_use_id=f"tu-lupina-{n}")
    return d


def _second(d: PermissionAsk, n: int, **ctx_kw) -> PermissionAsk:
    d.ctx = dataclasses.replace(d.ctx, tool_use_id=f"tu-drugo-{n}", **ctx_kw)
    return d


_KREF = "https://api.crossref.org/works/9"
_KREF_RULE = PermissionUpdate(type="addRules", destination="localSettings", behavior="allow",
                                 rules=[PermissionRuleValue("WebFetch", "domain:api.crossref.org")])


@pytest.mark.parametrize("second", [
    pytest.param(lambda: _web(_KREF, "api.crossref.org", 2, decision_reason="Pravilo »vprašaj«"), id="reason"),
    pytest.param(lambda: _web(_KREF, "api.crossref.org", 2, blocked_path="C:/zunaj"), id="path"),
    pytest.param(lambda: _second(PermissionAsk("WebFetch", {"url": _KREF}), 2), id="no-suggestions"),
    pytest.param(lambda: _second(PermissionAsk("WebFetch", {"url": _KREF}, suggestions=[_KREF_RULE, PermissionUpdate(
        type="addDirectories", destination="session", directories=["C:/x"])]), 2), id="extra-folder"),
    pytest.param(lambda: _second(PermissionAsk("WebSearch", {"query": "x"}, suggestions=[_KREF_RULE]), 2),
                 id="other-tool"),
])
async def test_answer_skips_request_the_rule_does_not_cover(ctx, second):
    """Another request is allowed only when the same tool's "allow" rule is the only reason for the question: another
    reason (an "ask" rule, a hook), a path outside the folders, no suggestions, extra folder access or another tool
    still ask."""
    a = _web("https://api.crossref.org/works/1", "api.crossref.org", 1)
    b = second()
    chat = chats.get().new(ctx)
    pa, pb = await _concurrent(chat, a, b)
    assert chat.also_allows(pa.id) == 0
    chat.answer_permission(pa.id, "project")
    await wait_until(lambda: a.outcome is not None)
    assert pb.state == "pending"
    chat.answer_permission(pb.id, "allow")
    await wait_until(lambda: not chat.active)


async def test_shell_does_not_answer_others_even_with_same_suggestion(ctx):
    """Shell command: a suggestion may cover only part of a compound command or redirect (`npm test > ../x`), so the
    second request is not allowed automatically even with the same suggestion."""
    a, b = _shell("npm test", 1), _shell("npm test > ../zunaj/x", 2)
    chat = chats.get().new(ctx)
    pa, pb = await _concurrent(chat, a, b)
    assert chat.also_allows(pa.id) == 0
    chat.answer_permission(pa.id, "project")
    await wait_until(lambda: a.outcome is not None)
    assert pb.state == "pending"
    chat.answer_permission(pb.id, "deny")
    await wait_until(lambda: not chat.active)


async def test_session_mode_does_not_answer_others(ctx):
    """"Allow in this session" with an accept-edits suggestion does not allow a second card with the mode alone (it
    does not say what exactly it allows; e.g. the CLI still asks about protected paths)."""
    edit = PermissionUpdate(type="setMode", mode="acceptEdits", destination="session")
    a = _second(PermissionAsk("Edit", _EDIT, suggestions=[edit]), 1)
    b = _second(PermissionAsk("Edit", {**_EDIT, "file_path": "C:/P/b.txt"}, suggestions=[edit]), 2)
    chat = chats.get().new(ctx)
    pa, pb = await _concurrent(chat, a, b)
    assert chat.also_allows(pa.id) == 0
    chat.answer_permission(pa.id, "session")
    await wait_until(lambda: a.outcome is not None)
    assert pb.state == "pending"
    chat.answer_permission(pb.id, "allow")
    await wait_until(lambda: not chat.active)


def test_also_allows_unknown_cards(ctx):
    """A card that is not waiting (or does not exist) allows nobody else."""
    assert chats.get().new(ctx).also_allows("ni-je") == 0


def test_suggestion_key_without_target():
    """Comparing suggestions: the target (session / settings) does not matter, empty rule content equals missing."""
    k = chats._update_key
    rule = PermissionUpdate(type="addRules", destination="localSettings", behavior="allow",
                               rules=[PermissionRuleValue("WebFetch", " domain:a.si ")])
    assert k(rule) == k(dataclasses.replace(rule, destination="session",
                                               rules=[PermissionRuleValue("WebFetch", "domain:a.si")]))
    assert k(PermissionUpdate(type="addRules", rules=[PermissionRuleValue("mcp__s__o", None)])) == \
        k(PermissionUpdate(type="addRules", rules=[PermissionRuleValue("mcp__s__o", "")]))
    assert k(PermissionUpdate(type="addRules", rules=None)) == k(PermissionUpdate(type="addRules", rules=[]))
    assert k(rule) != k(dataclasses.replace(rule, behavior="deny"))
    assert k(rule) != k(dataclasses.replace(rule, rules=[PermissionRuleValue("WebFetch", "domain:b.si")]))


@pytest.mark.parametrize(("tool", "rule", "narrow"), [
    ("Bash", PermissionRuleValue("Bash", "npm test:*"), True),
    ("Bash", PermissionRuleValue("Bash", "python -m pytest:*"), True),
    ("PowerShell", PermissionRuleValue("PowerShell", "C:\\Python\\python.exe -m ruff:*"), True),
    ("Bash", PermissionRuleValue("Bash", "./.venv/Scripts/python.exe -m pytest *"), True),
    ("Bash", PermissionRuleValue("Bash", "python tools/gen.py:*"), True),           # script in the project
    ("PowerShell", PermissionRuleValue("PowerShell", "Get-Content *"), True),
    ("PowerShell", PermissionRuleValue("PowerShell", "Get-ChildItem:*"), True),
    ("WebFetch", PermissionRuleValue("WebFetch", "domain:example.com"), True),
    ("mcp__srv__orodje", PermissionRuleValue("mcp__srv__orodje"), True),
    ("Bash", PermissionRuleValue("Bash"), False),                       # the whole tool
    ("Bash", PermissionRuleValue("Bash", "*"), False),
    ("Bash", PermissionRuleValue("Bash", ":*"), False),
    ("Bash", PermissionRuleValue("Bash", "npm * main"), False),
    ("Bash", PermissionRuleValue("Bash", "python:*"), False),           # the interpreter alone
    ("Bash", PermissionRuleValue("Bash", "python -c:*"), False),        # code on the command line
    ("Bash", PermissionRuleValue("Bash", "bash:*"), False),
    ("PowerShell", PermissionRuleValue("PowerShell", "powershell -Command:*"), False),
    ("PowerShell", PermissionRuleValue("PowerShell", "Invoke-Expression:*"), False),
    ("Bash", PermissionRuleValue("Bash", "sudo apt install:*"), False),
    ("Bash", PermissionRuleValue("Bash", "npx something:*"), False),
    ("Bash", PermissionRuleValue("PowerShell", "ls:*"), False),          # a tool other than the asking one
    ("Bash", PermissionRuleValue("Bash", "git status:*"), True),
    ("Bash", PermissionRuleValue("Bash", "git:*"), False),               # subcommand tool, no subcommand
    ("Bash", PermissionRuleValue("Bash", "git push:*"), False),          # also git push --force
    ("Bash", PermissionRuleValue("Bash", "git push origin:*"), False),
    ("Bash", PermissionRuleValue("Bash", "npm run:*"), False),           # any script
    ("Bash", PermissionRuleValue("Bash", "docker run:*"), False),
    ("Bash", PermissionRuleValue("Bash", "curl:*"), False),
    ("Bash", PermissionRuleValue("Bash", "make:*"), False),
    ("Bash", PermissionRuleValue("Bash", "aws s3:*"), False),            # cloud: every subcommand
    ("Bash", PermissionRuleValue("Bash", "rm:*"), False),                # deletes
    ("Bash", PermissionRuleValue("Bash", "python -m:*"), False),         # any module
    ("Bash", PermissionRuleValue("Bash", "git status; rm x:*"), False),  # several parts
    ("Bash", PermissionRuleValue("Bash", "cmd /c:*"), False),
    # allow list: bypasses from the security review
    ("Bash", PermissionRuleValue("Bash", "r\\m:*"), False),                # in Bash \ is not a path separator (= rm)
    ("Bash", PermissionRuleValue("Bash", "C:\\Python\\python.exe -m ruff:*"), False),
    ("Bash", PermissionRuleValue("Bash", "/usr/bin/r[m]:*"), False),
    ("Bash", PermissionRuleValue("Bash", "git s*"), False),                 # * not at a word boundary
    ("Bash", PermissionRuleValue("Bash", "bash <<<:*"), False),
    ("Bash", PermissionRuleValue("Bash", "cmd /s:*"), False),
    ("Bash", PermissionRuleValue("Bash", "pwsh Remove-Item:*"), False),
    ("Bash", PermissionRuleValue("Bash", "deno eval:*"), False),
    ("Bash", PermissionRuleValue("Bash", "python3.12:*"), False),
    ("Bash", PermissionRuleValue("Bash", "python -m pip:*"), False),
    ("Bash", PermissionRuleValue("Bash", "python /tmp/x.py:*"), False),     # script outside the project
    ("Bash", PermissionRuleValue("Bash", "python ../x.py:*"), False),
    ("Bash", PermissionRuleValue("Bash", "pip install:*"), False),
    ("Bash", PermissionRuleValue("Bash", "npm install:*"), False),
    ("Bash", PermissionRuleValue("Bash", "uv pip:*"), False),
    ("Bash", PermissionRuleValue("Bash", "yarn node:*"), False),
    ("Bash", PermissionRuleValue("Bash", "git merge:*"), False),
    ("Bash", PermissionRuleValue("Bash", "tee:*"), False),
    ("Bash", PermissionRuleValue("Bash", "do:*"), False),
    ("PowerShell", PermissionRuleValue("PowerShell", "Microsoft.PowerShell.Management\\Remove-Item:*"), False),
    ("PowerShell", PermissionRuleValue("PowerShell", "clc:*"), False),     # Clear-Content
    ("PowerShell", PermissionRuleValue("PowerShell", "ForEach-Object:*"), False),
    ("mcp__srv__orodje", PermissionRuleValue("mcp__srv"), False),       # the whole server
    ("Read", PermissionRuleValue("Read", "//c/x/**"), False),           # never the file tools
    ("Edit", PermissionRuleValue("Edit"), False),
    ("WebFetch", PermissionRuleValue("WebFetch", "*"), False),
])
def test_permanent_only_narrow_rule(tool, rule, narrow):
    assert chats._narrow_rule(rule, tool) is narrow


COMPOUND = ("Select-String -Path \"C:\\x\\a.output\" -Pattern '^E ' | Select-Object -First 6 | "
              "ForEach-Object { $_.Line }; git status --short")


async def test_always_in_project_exact_command_becomes_prefix_per_part(ctx):
    """For a piped PowerShell command the CLI suggests only the exact command — then every slightly different
    command would ask again. The prefix of each part is written permanently (Claude Code checks each part of a
    compound command separately); the exact command holds for the session. Claude Code always asks about a part
    with a script block `{ … }`, so it gets no rule (checked with CLI 2.1.339)."""
    exact = PermissionUpdate(type="addRules", destination="localSettings", behavior="allow",
                             rules=[PermissionRuleValue("PowerShell", COMPOUND)])
    d = PermissionAsk("PowerShell", {"command": COMPOUND}, suggestions=[exact])
    _backend([init(), d, result()])
    chat = chats.get().new(ctx)
    await chat.send("zaženi")
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    p = _first(chat, "permission")
    rules = ["PowerShell(Select-String *)", "PowerShell(Select-Object *)", "PowerShell(git status *)"]
    assert chat.project_remember(p.id) == (rules, None)
    chat.answer_permission(p.id, "project")
    await wait_until(lambda: not chat.active)
    assert d.outcome == PermissionResultAllow(updated_permissions=[
        dataclasses.replace(exact, destination="session"),
        PermissionUpdate(type="addRules", destination="localSettings", behavior="allow",
                         rules=[PermissionRuleValue("PowerShell", "Select-String *"),
                                PermissionRuleValue("PowerShell", "Select-Object *"),
                                PermissionRuleValue("PowerShell", "git status *")])])
    assert p.output == "project"


async def test_always_in_project_only_dangerous_command_stays_for_session(ctx):
    """An exact command that deletes: no prefix (`Remove-Item *` would delete anything without asking) → no button."""
    exact = PermissionUpdate(type="addRules", destination="localSettings", behavior="allow",
                             rules=[PermissionRuleValue("PowerShell", "Remove-Item -Recurse x")])
    d = PermissionAsk("PowerShell", {"command": "Remove-Item -Recurse x"}, suggestions=[exact])
    _backend([init(), d, result()])
    chat = chats.get().new(ctx)
    await chat.send("zaženi")
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    assert chat.project_remember(_first(chat, "permission").id) == ([], None)


async def test_always_in_project_risky_subcommand_stays_for_session(ctx):
    """For `git push` the CLI suggests `Bash(git push:*)` — permanently it would also allow `git push --force`
    → session only."""
    suggestion = PermissionUpdate(type="addRules", destination="localSettings", behavior="allow",
                               rules=[PermissionRuleValue("Bash", "git push:*")])
    d = PermissionAsk("Bash", {"command": "git push origin dev"}, suggestions=[suggestion])
    _backend([init(), d, result()])
    chat = chats.get().new(ctx)
    await chat.send("zaženi")
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    p = _first(chat, "permission")
    assert chat.project_remember(p.id) == ([], None)
    chat.answer_permission(p.id, "project")
    await wait_until(lambda: not chat.active)
    assert d.outcome == PermissionResultAllow(
        updated_permissions=[dataclasses.replace(suggestion, destination="session")])
    assert p.output == "session"


@pytest.mark.parametrize(("tool", "command", "prefixes", "asks", "block"), [
    ("PowerShell", COMPOUND, ["Select-String", "Select-Object", "git status"], [], True),
    ("PowerShell", ".\\.venv\\Scripts\\python.exe -m pytest -q -x 2>&1",
     [".\\.venv\\Scripts\\python.exe -m pytest"], [], False),
    ("PowerShell", "Remove-Item -Recurse -Force x; git status --short", ["git status"], ["Remove-Item"], False),
    ("PowerShell", "ls src | sort Name | ft", ["Get-ChildItem", "Sort-Object", "Format-Table"], [], False),
    ("PowerShell", "rm x; del y", [], ["rm", "del"], False),
    ("PowerShell", "Set-Content a.txt 1; Out-File b.txt", [], ["Set-Content", "Out-File"], False),
    ("PowerShell", "& \"C:\\x\\tool.exe\" run", [], ["&"], False),
    ("PowerShell", "Invoke-Expression $x", [], ["Invoke-Expression"], False),
    ("PowerShell", "$n = 3; Write-Output $n", ["Write-Output"], [], False),
    ("PowerShell", "Get-Content 'a;b.txt' | Measure-Object", ["Get-Content", "Measure-Object"], [], False),
    ("PowerShell", "Get-Item $(Get-Location)", ["Get-Item"], [], False),
    ("PowerShell", "Write-Output @{a=1}", ["Write-Output"], [], False),       # a hash table is not a script block
    ("Bash", "cd src && npm test -- --watch", ["cd", "npm test"], [], False),
    ("Bash", "echo 'a; b' | grep -c a", ["echo", "grep"], [], False),
    ("Bash", "python -c 'print(1)' || python3 x.py", ["python3 x.py"], ["python"], False),
    ("Bash", "sudo rm -rf / ; rm -rf x", [], ["sudo", "rm"], False),
    ("Bash", "git -C x status", [], ["git"], False),
    ("Bash", "find . -name x -exec rm {} \\; | wc -l", ["wc"], ["find"], False),     # find -exec runs anything
    ("Bash", "claude -p hi", [], ["claude"], False),                     # an agent runs anything
    # risky subcommands: publish or discard work, run any script, change remote resources
    ("Bash", "git add -A && git commit -m x && git push --force", ["git add", "git commit"], ["git push"], False),
    ("Bash", "git reset --hard; git clean -fd", [], ["git reset", "git clean"], False),
    ("Bash", "npm run build; npm test", ["npm test"], ["npm run"], False),
    ("Bash", "docker run --rm img; docker ps", ["docker ps"], ["docker run"], False),
    ("Bash", "curl -s https://x.example | grep a", ["grep"], ["curl"], False),
    ("Bash", "make test", [], ["make"], False),
    ("Bash", "aws s3 ls", [], ["aws"], False),
    ("PowerShell", "git push origin dev; git status", ["git status"], ["git push"], False),
    ("Bash", "cmd /c dir", [], ["cmd"], False),                          # /c: a command on the command line
    # allow list: an unknown command gets no rule
    ("Bash", "r\\m -rf x", [], ["r\\m"], False),
    ("Bash", "tee out.txt; sort a", [], ["tee", "sort"], False),
    ("Bash", "pip install evil && pip list", ["pip list"], ["pip install"], False),
    ("Bash", "python -m pip install x; python -m pytest -q", ["python -m pytest"], ["python -m pip"], False),
    ("Bash", "python3.12 -c 'x'", [], ["python3.12"], False),
    ("Bash", "npm test & git push --force", ["npm test"], ["git push"], False),   # & = in the background, a new part
    ("Bash", "npm test 2>&1 | tail -5", ["npm test", "tail"], [], False),
    ("Bash", "# komentar\ngit status", ["git status"], [], False),
    ("Bash", "for f in a b; do rm $f; done", [], [], True),               # loop: no rule
    ("Bash", "git status; cat > f.txt <<EOF\nline1\nEOF", ["git status"], [], True),   # embedded text
    ("PowerShell", "$x = Remove-Item a; $y = 'b'", [], ["Remove-Item"], False),
    ("PowerShell", "Microsoft.PowerShell.Management\\Remove-Item x", [],
     ["Microsoft.PowerShell.Management\\Remove-Item"], False),
    ("PowerShell", "clc a.txt; sp HKCU:\\x y 1", [], ["clc", "sp"], False),
    ("PowerShell", "Get-ChildItem | Where-Object Length -gt 0", ["Get-ChildItem"], ["Where-Object"], False),
])
def test_command_part_prefixes(tool, command, prefixes, asks, block):
    assert chats.shell_rules(command, tool) == chats.ShellRules(tuple(prefixes), tuple(asks), block)


async def test_always_in_project_broad_rule_session_only(ctx):
    """A suggestion with a broad rule (e.g. `Bash` without content) is not written permanently — the whole
    suggestion stays for the session."""
    broad = PermissionUpdate(type="addRules", destination="localSettings", behavior="allow",
                              rules=[PermissionRuleValue("Bash", "npm test:*"), PermissionRuleValue("Bash")])
    chat = chats.get().new(ctx)
    d, p = await _waiting(chat, broad)
    assert chat.project_remember(p.id) == ([], None)
    chat.answer_permission(p.id, "project")
    await wait_until(lambda: not chat.active)
    assert d.outcome == PermissionResultAllow(updated_permissions=[dataclasses.replace(broad, destination="session")])
    assert p.output == "session"         # nothing remembered → the card does not promise the project


async def test_always_in_project_without_saved_mode_promises_nothing(ctx, monkeypatch):
    """Writing the project mode fails: allow anyway (holds for this chat), but the card does not claim
    "in this project"."""
    edit = PermissionUpdate(type="setMode", mode="acceptEdits", destination="session")
    chat = chats.get().new(ctx)
    d, p = await _waiting(chat, edit)

    def fail(*_a, **_k):
        raise OSError("baza zaklenjena")

    monkeypatch.setattr(settings, "set", fail)
    chat.answer_permission(p.id, "project")
    await wait_until(lambda: not chat.active)
    assert d.outcome == PermissionResultAllow(updated_permissions=[edit])
    assert (p.state, p.output, chat.mode) == ("allowed", "session", "acceptEdits")


@pytest.mark.parametrize("stored", ["bypassPermissions", "", None, OSError("db")])
def test_invalid_project_mode_is_ask(ctx, monkeypatch, stored):
    """An invalid or unreadable `chat.mode` value → "Ask before acting" (no permission bypass)."""
    def get(*_a, **_k):
        if isinstance(stored, Exception):
            raise stored
        return stored

    monkeypatch.setattr(settings, "get", get)
    assert chats._project_mode(ctx.id) == "default"


def test_new_chat_starts_in_project_mode(ctx):
    assert chats.get().new(ctx).mode == "default"
    settings.set("chat.mode", "plan", project_id=ctx.id)
    assert chats.get().new(ctx).mode == "plan"


def test_setting_modes_are_picker_modes():
    assert tuple(k for k, _ in settings.SETTINGS["chat.mode"].options) == chats.SESSION_MODES


async def test_send_during_close_starts_no_reply(ctx, monkeypatch):
    """Closing during the first write (`send` waits for the database) must not start a reply — the `claude` process
    would be orphaned."""
    z = _backend()
    chat = chats.get().new(ctx)
    real = chat._save
    saving = asyncio.Event()
    resume = asyncio.Event()

    async def slow_save() -> None:
        saving.set()
        await resume.wait()
        await real()

    monkeypatch.setattr(chat, "_save", slow_save)
    sent = asyncio.ensure_future(chat.send("Živjo"))
    await saving.wait()
    monkeypatch.setattr(chat, "_save", real)
    closing = asyncio.ensure_future(chat.close())
    await asyncio.sleep(0)
    resume.set()
    await asyncio.gather(sent, closing)
    await asyncio.sleep(0.05)
    assert z.received == [] and z.cfg is None and not chat.active


async def test_deny_with_reason(ctx):
    d1, d2 = PermissionAsk("Bash", {"command": "rm x"}), PermissionAsk("Bash", {"command": "rm y"})
    _backend([init(), d1, d2, result()])
    chat = chats.get().new(ctx)
    await chat.send("pobriši")
    await wait_until(lambda: sum(i.kind == "permission" for i in chat.conv.items) == 1)
    p1 = _first(chat, "permission")
    chat.answer_permission(p1.id, "deny", "ne zdaj")
    await wait_until(lambda: sum(i.kind == "permission" for i in chat.conv.items) == 2)
    p2 = [i for i in chat.conv.items if i.kind == "permission"][1]
    chat.answer_permission(p2.id, "deny")
    await wait_until(lambda: not chat.active)
    assert d1.outcome == PermissionResultDeny(message="ne zdaj")
    assert d2.outcome == PermissionResultDeny(message="Uporabnik je zavrnil.")
    assert (p1.state, p1.output) == ("denied", "ne zdaj")


async def test_question_returns_answers_in_updated_input(ctx):
    payload = {"questions": [{"question": "Barva?", "header": "Barva", "multiSelect": False,
                           "options": [{"label": "Rdeča"}, {"label": "Modra"}]}]}
    d = PermissionAsk("AskUserQuestion", payload)
    _backend([init(), tool("tu1", "AskUserQuestion", payload), d, text("Modra."), result()])
    chat = chats.get().new(ctx)
    await chat.send("vprašaj me")
    await wait_until(lambda: any(i.kind == "question" for i in chat.conv.items))
    q = _first(chat, "question")
    assert (q.state, chat.agent_state) == ("pending", "waiting")
    chat.answer_question(q.id, {"Barva?": "Modra"})
    await wait_until(lambda: not chat.active)
    assert d.outcome == PermissionResultAllow(updated_input={**payload, "answers": {"Barva?": "Modra"}})
    assert (q.state, q.input["answers"]) == ("answered", {"Barva?": "Modra"})
    assert [i.kind for i in chat.conv.items] == ["user", "question", "text"]


async def test_stop_interrupts_and_resolves_waiting(ctx):
    d = PermissionAsk("Bash", {"command": "sleep 30"})
    z = _backend([init(), d, text("ne pride"), result()])
    chat = chats.get().new(ctx)
    await chat.send("čakaj")
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    await chat.stop()
    await wait_until(lambda: not chat.active)
    assert z.interrupted
    assert d.outcome == PermissionResultDeny(message="Ustavljeno.", interrupt=True)
    assert _first(chat, "permission").state == "denied"
    assert ("note", "Ustavljeno.") in _kinds(chat)
    assert ("text", "ne pride") not in _kinds(chat)


async def test_close_while_waiting_leaves_nothing_hanging(ctx):
    d = PermissionAsk("Bash", {"command": "sleep 30"})
    z = _backend([init(), d, result()])
    chat = chats.get().new(ctx)
    await chat.send("čakaj")
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    task = chat._task
    await chat.close()
    assert task.done() and not chat.active
    assert z.closed
    assert d.outcome == PermissionResultDeny(message="Ustavljeno.", interrupt=True)
    assert not [i for i in chat.conv.items if i.kind == "note" and i.state == "error"]


async def test_close_during_long_command(ctx):
    z = _backend([init(), tool("tu1", "Bash", {"command": "sleep 30"}), WAIT])
    chat = chats.get().new(ctx)
    await chat.send("čakaj")
    await wait_until(lambda: chat.conv.get("tu1") is not None)
    await chat.close()
    assert z.closed and not chat.active


async def test_process_crash_and_reconnect_with_resume(ctx):
    z = _backend([init("s1"), tool("tu1", "Bash", {"command": "x"}), RuntimeError("proces je umrl")],
                 [init("s1"), text("Spet tu."), result("s1")])
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    assert (chat.conv.get("tu1").state, chat.agent_state) == ("error", "finished")
    assert ("note", "Claude Code se je nepričakovano ustavil.") in _kinds(chat)
    assert z.closed
    await _send(chat, "drugo")
    assert [c.resume for c in z.cfgs] == [None, "s1"]
    assert ("text", "Spet tu.") in _kinds(chat)


async def test_end_without_result_is_crash(ctx):
    _backend([init("s1"), text("napol")])
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    assert ("note", "Claude Code se je nepričakovano ustavil.") in _kinds(chat)


async def test_missing_claude_gives_note(ctx):
    def factory(cfg, ask):
        raise AgentMissing("Claude Code v okolju »Windows« ni najden. Namesti ga.")

    backend.set_factory(factory)
    chat = chats.get().new(ctx)
    await _send(chat, "živjo")
    n = chat.conv.items[-1]
    assert (n.kind, n.state, n.text) == ("note", "error", "Claude Code v okolju »Windows« ni najden. Namesti ga.")
    assert not chat.active


async def test_no_claude_in_env_gives_note(tmp_path):
    root = tmp_path / "P"
    root.mkdir()
    ctx = service.open_project(str(root))
    ctx = dataclasses.replace(ctx, env=_Env("windows", None))
    _backend()
    chat = chats.get().new(ctx)
    await _send(chat, "živjo")
    assert chat.conv.items[-1].state == "error"
    assert "ni najden" in chat.conv.items[-1].text


async def test_restore_from_db_and_resume(ctx):
    _backend([init("s7"), text("A"), result("s7")])
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    await wait_until(lambda: [r.session_id for r in store.load(ctx.id)] == ["s7"])
    before = chat.conv.to_json()
    chats.get().reset()
    restored = chats.get().restore(ctx.id)
    assert len(restored) == 1
    c2 = restored[0]
    assert (c2.conv.to_json(), c2.session_id, c2.title, c2.active) == (before, "s7", "prvo", False)
    assert chats.get().restore(ctx.id) == []
    z2 = _backend()
    await _send(c2, "drugo")
    assert z2.cfg.resume == "s7"


def test_restore_shows_default_titles_in_active_language(ctx):
    """Default titles are stored as text: the ones saved in Slovenian show in English after a language change; a title
    taken from a message stays as it is."""
    for title in (t(chats.DEFAULT_TITLE), t(chats.IMAGE_TITLE), "Nov pogovor o vremenu"):
        store.save(chats.ChatSession(ctx.id, str(ctx.root), ctx.env, title=title))
    i18n.init("en")
    assert [c.title for c in chats.get().restore(ctx.id)] == ["New chat", "Image", "Nov pogovor o vremenu"]


async def test_mode_and_model(ctx):
    z = _backend()
    chat = chats.get().new(ctx)
    await chat.set_mode("plan")
    await chat.set_model("haiku")
    await _send(chat, "prvo")
    assert (z.cfg.mode, z.cfg.model) == ("plan", "haiku")
    await chat.set_mode("acceptEdits")
    assert (chat.mode, z.mode) == ("acceptEdits", "acceptEdits")
    await wait_until(lambda: [r.mode for r in store.load(ctx.id)] == ["acceptEdits"])


async def test_mark_seen(ctx):
    _backend()
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    assert chat.agent_state == "finished"
    chat.mark_seen()
    assert chat.agent_state is None


async def test_your_turn_after_reply_ends(ctx):
    """After an orderly end of a reply it is the user's turn — even when the reply has been reviewed — until they start
    typing, send or start a new context; the end of the reply publishes `agent.attention` (Windows notification)."""
    _backend([init(), text("Kaj naj naredim?"), result()], [init(), text("Ok."), result()])
    calls = []
    unsubscribe = events.subscribe("agent.attention", lambda **kw: calls.append(kw))
    try:
        chat = chats.get().new(ctx)
        assert not chat.your_turn and not chat.waiting_user
        await _send(chat, "prvo")
        assert chat.your_turn and chat.waiting_user
        assert calls == [{"project_id": ctx.id, "session_id": chat.id, "kind": "finished", "title": "prvo",
                          "detail": ""}]
        chat.mark_seen()
        assert chat.your_turn                               # reviewed reply: still the user's turn
        chat.dismiss_turn()                                 # the user types
        assert not chat.your_turn and not chat.waiting_user
        await _send(chat, "drugo")
        assert chat.your_turn
        assert await chat.clear_context()
        assert not chat.your_turn
    finally:
        unsubscribe()


async def test_draft_in_input_keeps_notice_at_end(ctx):
    """A tab with a draft in the input calls `dismiss_turn` as soon as the state is published — the Windows
    notification still goes: the user typed and left the window."""
    _backend([init(), text("Končano."), result()])
    calls = []
    chat = chats.get().new(ctx)
    unsubscribes = [events.subscribe("agent.attention", lambda **kw: calls.append(kw["kind"])),
              events.subscribe("session.state", lambda **kw: chat.dismiss_turn())]
    try:
        await _send(chat, "prvo")
        assert calls == ["finished"]
        assert not chat.your_turn
    finally:
        for unsubscribe in unsubscribes:
            unsubscribe()


async def test_not_your_turn_after_stop(ctx):
    _backend([init(), WAIT])
    chat = chats.get().new(ctx)
    await chat.send("prvo")
    await wait_until(lambda: chat.accepts)
    await chat.stop()
    await wait_until(lambda: not chat.active)
    assert not chat.your_turn


async def test_decision_publishes_agent_attention(ctx):
    d = PermissionAsk("Bash", {"command": "ls"})
    _backend([init(), d, result()])
    calls = []
    unsubscribe = events.subscribe("agent.attention", lambda **kw: calls.append(kw))
    try:
        chat = chats.get().new(ctx)
        await chat.send("zaženi ls")
        await wait_until(lambda: chat.agent_state == "waiting")
        assert chat.waiting_user and not chat.your_turn
        assert calls == [{"project_id": ctx.id, "session_id": chat.id, "kind": "waiting", "title": "zaženi ls",
                          "detail": "permission"}]
        chat.answer_permission(_first(chat, "permission").id, "allow")
        await wait_until(lambda: not chat.active)
        assert [k["kind"] for k in calls] == ["waiting", "finished"]
    finally:
        unsubscribe()


async def test_wsl_not_supported(ctx):
    with pytest.raises(ValueError):
        chats.get().new(dataclasses.replace(ctx, env=_Env("wsl", "/usr/bin/claude")))


async def test_forget_deletes_record(ctx):
    _backend()
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    await wait_until(lambda: len(store.load(ctx.id)) == 1)
    await chats.get().forget(chat.id)
    assert store.load(ctx.id) == []
    assert chats.get().get_chat(chat.id) is None


async def test_close_project_keeps_record(ctx):
    _backend()
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    await chats.get().close_project(ctx.id)
    assert chats.get().for_project(ctx.id) == []
    assert [r.title for r in store.load(ctx.id)] == ["prvo"]


class _Env:
    label = "Windows"
    env_key = "windows"

    def __init__(self, kind, path):
        self.kind = kind
        self.path = path

    def which(self, name, runner):
        return self.path


class _BackendDuringStart(FakeBackend):
    """Like `SdkBackend` during `connect`: Stop before the first message → the message is not sent
    (`send` returns False)."""

    async def send(self, text: str, images=()) -> bool:
        self.received.append(text)
        self._stop = asyncio.Event()
        await self._stop.wait()
        return False


async def test_stop_during_start_shows_stopped(ctx):
    z = _BackendDuringStart()
    backend.set_factory(fake_factory(z))
    chat = chats.get().new(ctx)
    await chat.send("Živjo")
    await wait_until(lambda: z.received == ["Živjo"])
    await chat.stop()
    await wait_until(lambda: not chat.active)
    assert [(i.kind, i.state, i.text) for i in chat.conv.items if i.kind == "note"] == [("note", "info", "Ustavljeno.")]


# --- deferred minor issues of the final review ------------------------------------------------------------------------
async def test_session_id_saved_during_first_reply(ctx):
    """Review C5: a crash during the first reply does not lose `session_id` (written at the first session id, not only
    at the end)."""
    _backend([init("s-zgodnji"), text("Delam …"), WAIT])
    chat = chats.get().new(ctx)
    await chat.send("dolgo")
    await wait_until(lambda: [r.session_id for r in store.load(ctx.id)] == ["s-zgodnji"])
    await chat.stop()
    await wait_until(lambda: not chat.active)


async def test_close_during_reply_does_not_leave_finished(ctx):
    """Review C8: a closed chat has not "finished" (nobody will review it)."""
    _backend([init(), text("Delam …"), WAIT])
    chat = chats.get().new(ctx)
    await chat.send("dolgo")
    await wait_until(lambda: any(i.kind == "text" for i in chat.conv.items))
    await chat.close()
    assert chat.agent_state is None and not chat.active


async def test_close_all_chats_at_once(ctx, monkeypatch):
    """Review C9: on exit and when a project closes, the chats close in parallel, not one after another."""
    at_once = {"now": 0, "most": 0}

    async def slow(self) -> None:
        at_once["now"] += 1
        at_once["most"] = max(at_once["most"], at_once["now"])
        await asyncio.sleep(0.05)
        at_once["now"] -= 1

    monkeypatch.setattr(chats.ChatSession, "close", slow)
    for close in (chats.get().close_all, lambda: chats.get().close_project(ctx.id)):
        chats.get().new(ctx)
        chats.get().new(ctx)
        at_once["most"] = 0
        await close()
        assert at_once["most"] == 2 and chats.get().all() == []


async def test_one_close_error_does_not_stop_others(ctx, monkeypatch, caplog):
    """Review C9: an error closing one chat does not stop the wait for the others (no `claude` processes are left)."""
    closed = []

    async def close(self) -> None:
        await asyncio.sleep(0.01 if closed else 0)
        closed.append(self.id)
        if len(closed) == 1:
            raise RuntimeError("pokvarjeno zaprtje")
        await asyncio.sleep(0.02)
        closed.append(f"{self.id}-end")

    monkeypatch.setattr(chats.ChatSession, "close", close)
    for close_all in (chats.get().close_all, lambda: chats.get().close_project(ctx.id)):
        closed.clear()
        chats.get().new(ctx)
        chats.get().new(ctx)
        await close_all()
        assert len(closed) == 3 and chats.get().all() == []
    assert "pokvarjeno zaprtje" in caplog.text


def test_concurrent_restore_does_not_duplicate_chat(ctx, monkeypatch):
    """Review C6: two concurrent page builds (restore in a thread) create only one session for one record."""
    chat = chats.get().new(ctx)
    store.save(chat)
    chats.get().reset()
    real = store.load

    def slow(project_id):
        records = real(project_id)
        time.sleep(0.1)
        return records

    monkeypatch.setattr(store, "load", slow)
    with ThreadPoolExecutor(2) as ex:
        list(ex.map(lambda _i: chats.get().restore(ctx.id), range(2)))
    assert len(chats.get().for_project(ctx.id)) == 1


_EDIT = {"file_path": "C:/P/a.txt", "old_string": "a", "new_string": "b"}


async def test_edit_duration_without_permission_wait(ctx):
    _backend([init(), tool("tu-Edit", "Edit", _EDIT), PermissionAsk("Edit", _EDIT),
              UserMessage(content=[ToolResultBlock("tu-Edit", "ok")]), result()])
    chat = chats.get().new(ctx)
    await chat.send("uredi")
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    await asyncio.sleep(0.5)
    chat.answer_permission(_first(chat, "permission").id, "allow")
    await wait_until(lambda: not chat.active)
    action = chat.conv.get("tu-Edit")
    assert action.state == "ok" and action.duration_s < 0.3


async def test_denied_edit_is_not_error(ctx):
    _backend([init(), tool("tu-Edit", "Edit", _EDIT), PermissionAsk("Edit", _EDIT),
              UserMessage(content=[ToolResultBlock("tu-Edit", "Uporabnik je zavrnil.", is_error=True)]), result()])
    chat = chats.get().new(ctx)
    await chat.send("uredi")
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    chat.answer_permission(_first(chat, "permission").id, "deny")
    await wait_until(lambda: not chat.active)
    action = chat.conv.get("tu-Edit")
    assert (action.state, action.duration_s) == ("denied", None)
    assert outcome(action) == "zavrnjeno"


def test_db_leaves_no_deleted_records_on_disk():
    """S5: a deleted chat (edit contents, outputs) is overwritten in the database file and does not stay in
    free pages."""
    from sqlalchemy import text

    from agenticworkspace import db

    with db.init().connect() as conn:
        assert conn.execute(text("PRAGMA secure_delete")).scalar() == 1


_NO_SESSION = "Claude Code returned an error result: No conversation found with session ID: star (exit code: 1)"


async def test_stale_session_starts_new(ctx):
    """Review C14: the Claude Code session is gone (deleted) → the reply runs in a new session with a note, not
    "stopped" every time."""
    z = _backend([Exception(_NO_SESSION)], [init("s-nova"), text("Zdravo."), result("s-nova")])
    chat = chats.get().new(ctx)
    chat.session_id = "star"
    await _send(chat, "živjo")
    assert [c.resume for c in z.cfgs] == ["star", None] and z.received == ["živjo", "živjo"]
    assert chat.session_id == "s-nova"
    notes = [(i.state, i.text) for i in chat.conv.items if i.kind == "note"]
    assert len(notes) == 1 and notes[0][0] == "info" and "novi seji" in notes[0][1]
    assert ("text", "Zdravo.") in _kinds(chat)


async def test_other_crash_on_resume_keeps_session(ctx):
    z = _backend([Exception("Claude Code returned an error result: API Error (exit code: 1)")])
    chat = chats.get().new(ctx)
    chat.session_id = "star"
    await _send(chat, "živjo")
    assert chat.session_id == "star" and len(z.cfgs) == 1
    assert [i.state for i in chat.conv.items if i.kind == "note"] == ["error"]


# --- automatic turn (end of a background task, 2026-12-08) -----------------------------------------------------------
async def test_automatic_turn_runs_as_reply_and_is_visible(ctx):
    """After a reply ends, Claude Code starts a turn by itself when a background task ends: it is visible in the
    chat, "running" until the result, then the chat has "finished"."""
    z = _backend()
    chat = chats.get().new(ctx)
    await _send(chat, "zaženi pregled v ozadju")
    chat.mark_seen()
    z.auto_turn([init(), text("Pregled je končan."), WAIT])
    await wait_until(lambda: chat.active and ("text", "Pregled je končan.") in _kinds(chat))
    assert chat.agent_state is None
    z.replies.append([ACCEPTED])
    await chat.send("med samodejnim krogom")              # as during any reply: it goes into the running work
    assert z.received == ["zaženi pregled v ozadju", "med samodejnim krogom"]
    await chat.stop()                                     # Stop works on the automatic turn too
    await wait_until(lambda: not chat.active)
    assert z.interrupted and chat.agent_state == "finished"
    assert _kinds(chat)[-1] == ("note", "Ustavljeno.")


async def test_next_message_gets_own_reply_after_automatic_turn(ctx):
    """Before, the next reply ended at the automatic turn's result and the replies lagged one turn behind."""
    z = _backend([init(), text("Prvi."), result()], [init(), text("Odgovor na drugo."), result()])
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    z.auto_turn([init(), text("Samodejno."), result()])
    await wait_until(lambda: ("text", "Samodejno.") in _kinds(chat) and not chat.active)
    await _send(chat, "drugo")
    assert _kinds(chat)[-2:] == [("user", "drugo"), ("text", "Odgovor na drugo.")]
    assert len(z.cfgs) == 1


async def test_permission_in_automatic_turn(ctx):
    z = _backend()
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    d = PermissionAsk("PowerShell", {"command": "pytest"})
    z.auto_turn([init(), text("Še preverba:"), d, text("Vse zeleno."), result()])
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    assert chat.active and chat.agent_state == "waiting"
    chat.answer_permission(_first(chat, "permission").id, "allow")
    await wait_until(lambda: not chat.active)
    assert d.outcome == PermissionResultAllow() and ("text", "Vse zeleno.") in _kinds(chat)


async def test_background_agent_permission_does_not_lock_input(ctx):
    """A permission without main-turn messages (background agent, main turn idle): it waits and the input stays
    free."""
    z = _backend()
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    d = PermissionAsk("Bash", {"command": "npm test"})
    z.auto_turn([d, WAIT])
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    assert not chat.active and chat.agent_state == "waiting"
    await _send(chat, "drugo")                          # orderly end: the agent's decision stays and still waits
    assert chat.agent_state == "waiting"
    chat.answer_permission(_first(chat, "permission").id, "allow")
    await wait_until(lambda: d.outcome == PermissionResultAllow())
    assert not chat.active and chat.agent_state is None
    await chat.close()


async def test_stop_during_start_then_process_end_releases_backend(ctx):
    """An unsent message (Stop during start) leaves no outcome that would keep a dead process."""
    z = _BackendDuringStart()
    backend.set_factory(fake_factory(z))
    chat = chats.get().new(ctx)
    await chat.send("Živjo")
    await wait_until(lambda: z.received == ["Živjo"])
    await chat.stop()
    await wait_until(lambda: not chat.active)
    z.auto_turn([])                                       # the process ends
    await wait_until(lambda: chat._backend is None)
    assert [(i.kind, i.state) for i in chat.conv.items if i.kind == "note"] == [("note", "info")]


async def test_process_end_between_replies_is_not_crash(ctx):
    """The process ends while nothing runs: no crash note, the next message starts a new one that resumes."""
    z = _backend([init("s1"), text("A"), result("s1")], [init("s1"), text("B"), result("s1")])
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    z.auto_turn([])                                       # no result: the process ends
    await wait_until(lambda: chat._backend is None)
    assert not chat.active and not [i for i in chat.conv.items if i.kind == "note"]
    await _send(chat, "drugo")
    assert [c.resume for c in z.cfgs] == [None, "s1"] and ("text", "B") in _kinds(chat)


# --- images and effort ------------------------------------------------------------------------------------------------
async def test_send_with_image(ctx):
    z = _backend()
    chat = chats.get().new(ctx)
    await chat.send("", [r"C:\slika.png"])
    await wait_until(lambda: not chat.active)
    u = _first(chat, "user")
    assert (u.text, u.input, chat.title) == ("", {"images": [r"C:\slika.png"]}, "Slika")
    assert (z.received, z.images) == ([""], [[r"C:\slika.png"]])


async def test_empty_without_images_not_sent(ctx):
    z = _backend()
    chat = chats.get().new(ctx)
    await chat.send("  ", [])
    assert chat.conv.items == [] and z.received == []


async def test_image_error_is_note(ctx):
    _backend([backend.ImageError("Slike x.png ni več.")])
    chat = chats.get().new(ctx)
    await chat.send("poglej", [r"C:\x.png"])
    await wait_until(lambda: not chat.active)
    assert _kinds(chat)[-1] == ("note", "Slike x.png ni več.")


async def test_effort_applies_from_process_start_and_is_saved(ctx):
    """The effort of a running process cannot change: the next message starts a new one that resumes the same
    session."""
    z = _backend()
    chat = chats.get().new(ctx)
    await chat.set_effort("low")
    await _send(chat, "prvo")
    assert (z.cfg.effort, z.cfg.resume) == ("low", None)
    await _send(chat, "drugo")
    assert len(z.cfgs) == 1                     # same effort: same process
    await chat.set_effort("max")
    assert not z.closed                         # during a chat the process does not stop
    await _send(chat, "tretje")
    assert len(z.cfgs) == 2 and (z.cfgs[1].effort, z.cfgs[1].resume) == ("max", "s1")
    assert ("note", t(chats.EFFORT_TEXT)) in _kinds(chat)        # "in this session" permissions will be asked again
    await wait_until(lambda: [r.effort for r in store.load(ctx.id)] == ["max"])
    chats.get().reset()
    assert chats.get().restore(ctx.id)[0].effort == "max"


# --- /clear: a new context --------------------------------------------------------------------------------------------
async def test_clear_starts_new_session_without_resume(ctx):
    z = _backend()
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    assert chat.session_id == "s1" and len(z.cfgs) == 1
    assert await chat.clear_context() is True
    assert chat.session_id is None and z.closed
    assert _kinds(chat)[-1] == ("note", t(chats.CLEARED_TEXT))
    await _send(chat, "drugo")
    assert len(z.cfgs) == 2 and z.cfgs[1].resume is None       # a new session, not a resume
    await wait_until(lambda: [r.session_id for r in store.load(ctx.id)] == ["s1"])
    assert z.received == ["prvo", "drugo"]                       # /clear did not go to Claude


async def test_clear_during_reply_does_nothing(ctx):
    z = _backend([init(), text("Delam …"), WAIT])
    chat = chats.get().new(ctx)
    await chat.send("dolgo")
    await wait_until(lambda: len(chat.conv.items) >= 2)
    assert await chat.clear_context() is False
    assert not any(i.text == t(chats.CLEARED_TEXT) for i in chat.conv.items)
    await chat.stop()
    await wait_until(lambda: not chat.active)
    assert z.interrupted


# --- background tasks (2026-12-08) ----------------------------------------------------------------------------------
def _background_start() -> TaskStartedMessage:
    return TaskStartedMessage(subtype="task_started", data={"is_backgrounded": True}, task_id="b1",
                              description="npm run dev", uuid="u", session_id="s1", tool_use_id="tu1",
                              task_type="local_bash")


async def test_background_task_publishes_change_and_dies_with_process(ctx):
    """A change of the task list alone (no item) is published so the strip and the line above the input know about
    it; when the Claude Code process ends, the task no longer runs."""
    z = _backend([init(), tool("tu1", "Bash", {"command": "npm run dev", "run_in_background": True}),
                  _background_start(), result()])
    chat = chats.get().new(ctx)
    pred = time.time()
    await _send(chat, "zaženi strežnik")
    assert chat.turn_started >= pred
    assert [(t.id, t.status) for t in chat.tasks] == [("b1", "running")] and chat.conv.get("tu1").bg == "running"
    published: list = []
    unsubscribe = events.subscribe("chat.changed", lambda chat_id, items: published.append(items))
    try:
        z.auto_turn([SystemMessage(subtype="background_tasks_changed",
                                   data={"tasks": [{"task_id": "b1", "task_type": "local_bash",
                                                    "description": "npm run dev", "start_time": 1}]})])
        await wait_until(lambda: published)
        assert published[0] == [] and not chat.active
        await chat.close()
        assert (chat.tasks[0].status, chat.conv.get("tu1").bg) == ("stopped", "stopped")
    finally:
        unsubscribe()


# --- all permissions -------------------------------------------------------------------------------------------------
async def test_all_permissions_allows_without_card(ctx):
    """The app allows the tool itself: Claude Code stays in `default` (its own "deny" rules still apply)."""
    d = PermissionAsk("Bash", {"command": "rm x"})
    z = _backend([init(), d, text("Končano."), result()])
    chat = chats.get().new(ctx)
    await chat.set_mode(chats.ALL_MODE)
    await _send(chat, "pobriši")
    assert d.outcome == PermissionResultAllow()
    assert _kinds(chat) == [("user", "pobriši"), ("text", "Končano.")]
    assert (chat.mode, z.cfg.mode) == (chats.ALL_MODE, "default")


@pytest.mark.parametrize(("tool_name", "kind"), [("AskUserQuestion", "question"), ("ExitPlanMode", "permission")])
async def test_all_permissions_still_asks_the_user(ctx, tool_name, kind):
    """A question and a plan approval are the user's decisions, not permissions."""
    d = PermissionAsk(tool_name, {"questions": []})
    _backend([init(), d, result()])
    chat = chats.get().new(ctx)
    await chat.set_mode(chats.ALL_MODE)
    await chat.send("načrtuj")
    await wait_until(lambda: any(i.kind == kind for i in chat.conv.items))
    assert d.outcome is None and chat.agent_state == "waiting"
    await chat.stop()
    await wait_until(lambda: not chat.active)


async def test_plan_approval_keeps_all_permissions(ctx):
    """"Allow in this session" on a plan suggests auto-edit: it must not narrow the mode the user chose."""
    edit = PermissionUpdate(type="setMode", mode="acceptEdits", destination="session")
    d = PermissionAsk("ExitPlanMode", {"plan": "1. x"}, suggestions=[edit])
    _backend([init(), d, result()])
    chat = chats.get().new(ctx)
    await chat.set_mode(chats.ALL_MODE)
    await chat.send("načrtuj")
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    chat.answer_permission(_first(chat, "permission").id, "session")
    await wait_until(lambda: not chat.active)
    assert chat.mode == chats.ALL_MODE


async def test_all_permissions_switches_in_both_directions_during_reply(ctx):
    """The switch applies to the next tool of the running reply; a card that already waits keeps waiting for a click."""
    first, second, third = (PermissionAsk("Bash", {"command": c}) for c in ("a", "b", "c"))
    z = _backend([init(), first, second, WAIT], [init(), third, result()])
    chat = chats.get().new(ctx)
    await chat.send("delaj")
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    await chat.set_mode(chats.ALL_MODE)
    assert z.mode == "default"
    await asyncio.sleep(0.05)
    card = _first(chat, "permission")
    assert (card.state, first.outcome) == ("pending", None)
    chat.answer_permission(card.id, "allow")
    await wait_until(lambda: second.outcome == PermissionResultAllow())
    assert sum(i.kind == "permission" for i in chat.conv.items) == 1
    await chat.stop()
    await wait_until(lambda: not chat.active)
    await chat.set_mode("default")
    await chat.send("še")
    await wait_until(lambda: sum(i.kind == "permission" for i in chat.conv.items) == 2)
    assert third.outcome is None
    await chat.stop()
    await wait_until(lambda: not chat.active)


async def test_all_permissions_from_plan_leaves_plan_mode(ctx):
    z = _backend()
    chat = chats.get().new(ctx)
    await chat.set_mode("plan")
    await _send(chat, "prvo")
    await chat.set_mode(chats.ALL_MODE)
    assert (z.cfg.mode, z.mode) == ("plan", "default")


async def test_all_permissions_is_not_stored(ctx):
    """After a restart the chat asks again."""
    _backend()
    chat = chats.get().new(ctx)
    await chat.set_mode(chats.ALL_MODE)
    await _send(chat, "prvo")
    assert [r.mode for r in store.load(ctx.id)] == ["default"]
    chats.get().reset()
    assert [c.mode for c in chats.get().restore(ctx.id)] == ["default"]


def test_all_permissions_is_no_setting_nor_suggestion():
    assert chats.ALL_MODE not in chats.SESSION_MODES + chats.PROJECT_MODES


async def test_all_permissions_allows_nothing_after_stop(ctx):
    """A request that arrives after Stop but before the interrupt takes effect must not run."""
    late = PermissionAsk("Bash", {"command": "rm x"})
    z = _backend([init(), WAIT])
    chat = chats.get().new(ctx)
    await chat.set_mode(chats.ALL_MODE)
    await chat.send("delaj")
    await wait_until(lambda: chat.accepts)
    interrupt = z.interrupt

    async def late_interrupt() -> None:
        await late(z.ask)
        await interrupt()

    z.interrupt = late_interrupt
    await chat.stop()
    await wait_until(lambda: not chat.active)
    assert late.outcome == PermissionResultDeny(message="Ustavljeno.", interrupt=True)


async def test_all_permissions_turned_off_during_reply_asks_again(ctx):
    d = PermissionAsk("Bash", {"command": "a"})
    go = asyncio.Event()

    async def wait_go(_ask) -> None:
        await go.wait()

    _backend([init(), wait_go, d, result()])
    chat = chats.get().new(ctx)
    await chat.set_mode(chats.ALL_MODE)
    await chat.send("delaj")
    await wait_until(lambda: chat.accepts)
    await chat.set_mode("default")
    go.set()
    await wait_until(lambda: any(i.kind == "permission" for i in chat.conv.items))
    assert d.outcome is None
    await chat.stop()
    await wait_until(lambda: not chat.active)


@pytest.mark.parametrize("stored", [chats.ALL_MODE, "neznano"])
def test_restore_ignores_mode_the_app_does_not_store(ctx, stored):
    """A changed database record must not turn "All permissions" on without the user's click."""
    record = store.save(chats.ChatSession(ctx.id, str(ctx.root), ctx.env))
    with DbSession(db.init()) as dbs:
        row = dbs.get(ChatRecord, record)
        row.mode = stored
        dbs.add(row)
        dbs.commit()
    assert [c.mode for c in chats.get().restore(ctx.id)] == ["default"]


async def test_mode_change_is_published_at_once(ctx):
    """The mode applies at once, so every view must show it before Claude Code and the database confirm it."""
    z = _backend()
    chat = chats.get().new(ctx)
    await _send(chat, "prvo")
    seen, at_backend = [], []
    unsubscribe = events.subscribe("session.state", lambda session_id: seen.append(chat.mode))

    async def set_mode(_mode: str) -> None:
        at_backend.append(list(seen))

    z.set_mode = set_mode
    try:
        await chat.set_mode(chats.ALL_MODE)
    finally:
        unsubscribe()
    assert at_backend == [[chats.ALL_MODE]]
