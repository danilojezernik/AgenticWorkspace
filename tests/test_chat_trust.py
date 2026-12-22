"""Trusting the project folder: project settings (.claude, hooks, CLAUDE.md) only in a trusted folder (security
review S2)."""
import asyncio
import json
import threading

import pytest

from agenticworkspace import settings
from agenticworkspace.chat import backend, trust
from agenticworkspace.chat import session as chats
from agenticworkspace.chat.backend import BackendConfig, build_options
from agenticworkspace.chat.model import Conversation, Item
from agenticworkspace.chat.trust import claude_trusts as real_claude_trusts
from agenticworkspace.projects import service
from chat_fakes import FakeBackend, fake_factory
from conftest import wait_until


async def ask(tool, inp, ctx):  # pragma: no cover — not called
    raise AssertionError


def _konfig(tmp_path, monkeypatch, projects: dict) -> None:
    folder = tmp_path / "claude-konfig"
    folder.mkdir(exist_ok=True)
    (folder / ".claude.json").write_text(json.dumps({"projects": projects}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(folder))


# --- reading trust from Claude Code -------------------------------------------------------------------------------
def test_claude_trusts_folder_from_config(tmp_path, monkeypatch):
    _konfig(tmp_path, monkeypatch, {
        "C:/Delo/Projekt": {"hasTrustDialogAccepted": True},
        "C:\\Delo\\Drugi": {"hasTrustDialogAccepted": True},
        "C:/Delo/Nezaupan": {"hasTrustDialogAccepted": False},
    })
    assert real_claude_trusts("C:\\Delo\\Projekt")
    assert real_claude_trusts("c:/delo/projekt/")          # separators, letter case and a trailing slash do not matter
    assert real_claude_trusts("C:/Delo/Drugi")
    assert not real_claude_trusts("C:/Delo/Nezaupan")
    assert not real_claude_trusts("C:/Delo/Projekt/podmapa")   # only the exact folder where Claude Code asked
    assert not real_claude_trusts("C:/Delo")


@pytest.mark.parametrize("content", [None, "{pokvarjeno", "[]", '{"projects": []}'])
def test_no_or_broken_config_is_not_trusted(tmp_path, monkeypatch, content):
    folder = tmp_path / "claude-konfig"
    folder.mkdir()
    if content is not None:
        (folder / ".claude.json").write_text(content, encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(folder))
    assert not real_claude_trusts("C:/Delo/Projekt")


def test_options_without_trust_only_user_settings():
    assert build_options(BackendConfig("C:/P", "C:/claude.exe"), ask).setting_sources == ["user"]
    assert build_options(BackendConfig("C:/P", "C:/claude.exe", trusted=True), ask).setting_sources == \
        ["user", "project", "local"]


def test_restored_pending_trust_is_canceled():
    conv = Conversation.from_json(Conversation([Item("z0", "trust", text="C:/P", state="pending")]).to_json())
    assert conv.items[0].state == "canceled"


# --- session: the question before the first start -----------------------------------------------------------------
@pytest.fixture
def ctx(tmp_path, fake_claude, monkeypatch):
    monkeypatch.setattr(trust, "claude_trusts", real_claude_trusts)    # `fake_claude` otherwise trusts every folder
    _konfig(tmp_path, monkeypatch, {})
    root = tmp_path / "P"
    root.mkdir()
    return service.open_project(str(root))


def _backend() -> FakeBackend:
    z = FakeBackend()
    backend.set_factory(fake_factory(z))
    return z


def _trust_item(chat) -> Item | None:
    return next((i for i in chat.conv.items if i.kind == "trust"), None)


async def test_untrusted_folder_asks_before_start_and_trust(ctx):
    z = _backend()
    chat = chats.get().new(ctx)
    await chat.send("Živjo")
    await wait_until(lambda: _trust_item(chat) is not None)
    item = _trust_item(chat)
    assert (item.state, item.text, chat.agent_state, z.cfg) == ("pending", str(ctx.root), "waiting", None)
    chat.answer_trust(item.id, True)
    await wait_until(lambda: not chat.active)
    assert item.state == "trusted" and z.cfg is not None and z.cfg.trusted
    assert settings.get("chat.trust_project", project_id=ctx.id) is True
    assert z.received == ["Živjo"]


async def test_distrust_runs_without_project_settings_and_does_not_ask_again(ctx):
    z = _backend()
    chat = chats.get().new(ctx)
    await chat.send("prvo")
    await wait_until(lambda: _trust_item(chat) is not None)
    chat.answer_trust(_trust_item(chat).id, False)
    await wait_until(lambda: not chat.active)
    assert z.cfg is not None and not z.cfg.trusted
    assert settings.get("chat.trust_project", project_id=ctx.id) is False
    chat._backend = None                    # as after a crash or a restore: the backend is created again
    await chat.send("drugo")
    await wait_until(lambda: not chat.active)
    assert sum(i.kind == "trust" for i in chat.conv.items) == 1 and not z.cfg.trusted
    assert z.received == ["prvo", "drugo"]


async def test_trust_in_app_does_not_ask(ctx):
    settings.set("chat.trust_project", True, project_id=ctx.id)
    z = _backend()
    chat = chats.get().new(ctx)
    await chat.send("Živjo")
    await wait_until(lambda: not chat.active)
    assert _trust_item(chat) is None and z.cfg.trusted


async def test_folder_trusted_in_claude_code_does_not_ask(ctx, tmp_path, monkeypatch):
    _konfig(tmp_path, monkeypatch, {str(ctx.root): {"hasTrustDialogAccepted": True}})
    z = _backend()
    chat = chats.get().new(ctx)
    await chat.send("Živjo")
    await wait_until(lambda: not chat.active)
    assert _trust_item(chat) is None and z.cfg.trusted


async def test_stop_during_trust_question(ctx):
    z = _backend()
    chat = chats.get().new(ctx)
    await chat.send("Živjo")
    await wait_until(lambda: _trust_item(chat) is not None)
    await chat.stop()
    await wait_until(lambda: not chat.active)
    assert _trust_item(chat).state == "canceled" and z.cfg is None and z.received == []
    assert [(i.state, i.text) for i in chat.conv.items if i.kind == "note"] == [("info", "Ustavljeno.")]


async def test_stop_when_side_question_asks_for_trust(ctx):
    """A side question starts `claude` and asks about trust, the message waits for the same start; Stop cancels both —
    there is no second trust question."""
    from agenticworkspace.chat.backend import AsideError
    z = _backend()
    chat = chats.get().new(ctx)
    chat.conv.add(Item("u0", "user", text="prej"))
    aside = asyncio.ensure_future(chat.side_question("Kaj?"))
    await wait_until(lambda: _trust_item(chat) is not None)
    await chat.send("Živjo")
    await chat.stop()
    with pytest.raises(AsideError):
        await aside
    await wait_until(lambda: not chat.active)
    assert [i.state for i in chat.conv.items if i.kind == "trust"] == ["canceled"]
    assert z.cfg is None and z.received == []


async def test_stop_while_reading_trust(ctx, monkeypatch):
    """Stop while trust is still being read (database and file in a thread): no backend is created, `claude` does not
    start."""
    reading, release = threading.Event(), threading.Event()

    def slow(_project_id, _path) -> bool:
        reading.set()
        release.wait(5)
        return True

    monkeypatch.setattr(trust, "trusted", slow)
    z = _backend()
    chat = chats.get().new(ctx)
    await chat.send("Živjo")
    await wait_until(reading.is_set)
    await chat.stop()
    release.set()
    await wait_until(lambda: not chat.active)
    assert z.cfg is None and z.received == []
    assert [(i.state, i.text) for i in chat.conv.items if i.kind == "note"] == [("info", "Ustavljeno.")]


async def test_status_line_during_trust_question(ctx):
    from agenticworkspace.ui.workspace.centre import chat_status

    _backend()
    chat = chats.get().new(ctx)
    await chat.send("Živjo")
    await wait_until(lambda: _trust_item(chat) is not None)
    assert chat_status(chat) == "Pogovor: čaka nate"
    await chat.stop()
    await wait_until(lambda: not chat.active)
