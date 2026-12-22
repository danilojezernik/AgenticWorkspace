"""Context usage at the chat input: parsing the SDK reply (`get_context_usage`), measuring after every reply in the
session and the label "14 % · 142k/1M" with a breakdown tip."""
import asyncio

import pytest
from nicegui import ui

from agenticworkspace.chat import backend, context
from agenticworkspace.chat import session as chats
from agenticworkspace.chat.backend import BackendConfig, SdkBackend
from agenticworkspace.projects import service
from agenticworkspace.ui.components import chat_context
from agenticworkspace.ui.components.chat_tab import ChatTab
from chat_fakes import FakeBackend, fake_factory, init, result, text
from conftest import wait_until


def _raw(total: int = 31_675, limit: int = 1_000_000, **kw) -> dict:
    """Shape of the real `claude` reply (CLI 2.1.349, 2026-12-17), shortened."""
    d = {
        "categories": [
            {"id": "system_prompt", "name": "System prompt", "tokens": 142, "color": "promptBorder", "kind": "used"},
            {"id": "system_tools", "name": "System tools", "tokens": 16_954, "color": "inactive", "kind": "used"},
            {"id": "system_tools_deferred", "name": "System tools (deferred)", "tokens": 11_457, "color": "inactive",
             "isDeferred": True, "kind": "deferred"},
            {"id": "custom_agents", "name": "Custom agents", "tokens": 0, "color": "permission", "kind": "used"},
            {"id": "memory_files", "name": "Memory files", "tokens": 1423, "color": "claude", "kind": "used"},
            {"id": "skills", "name": "Skills", "tokens": 9960, "color": "warning", "kind": "used"},
            {"id": "messages", "name": "Messages", "tokens": total - 28_479, "color": "x", "kind": "used"},
            {"id": "compact_buffer", "name": "Compact buffer", "tokens": 3000, "color": "inactive", "kind": "buffer"},
            {"id": "new_thing", "name": "New thing", "tokens": 5, "color": "x", "kind": "used"},
            {"id": "free_space", "name": "Free space", "tokens": limit - total - 3000, "color": "x", "kind": "free"},
        ],
        "totalTokens": total, "maxTokens": limit, "rawMaxTokens": limit, "percentage": round(total * 100 / limit),
        "model": "claude-opus-5-5", "isAutoCompactEnabled": False, "gridRows": [[{"x": 1}]],
    }
    d.update(kw)
    return d


# --- parsing --------------------------------------------------------------------------------------------------------

def test_parse_sdk_reply():
    u = context.parse(_raw())
    assert (u.total, u.limit) == (31_675, 1_000_000)
    assert u.percent == pytest.approx(3.1675)
    # deferred tools are not in the context, empty categories are left out, the order stays
    assert [p[0] for p in u.parts] == ["system_prompt", "system_tools", "memory_files", "skills", "messages",
                                       "compact_buffer", "new_thing", "free_space"]
    assert u.parts[0] == ("system_prompt", "System prompt", 142)


def test_parse_limit_without_compact_reserve():
    """`maxTokens` may be reduced by the auto-compact reserve; the label shows the model's real window."""
    u = context.parse(_raw(total=500_000, maxTokens=967_000))
    assert u.limit == 1_000_000 and u.percent == pytest.approx(50.0)
    assert context.parse({**_raw(), "rawMaxTokens": None}).limit == 1_000_000


@pytest.mark.parametrize("raw", [None, {}, "x", {"totalTokens": 5, "maxTokens": 0, "rawMaxTokens": 0},
                                    {"totalTokens": "veliko", "maxTokens": 10}, {"totalTokens": -1, "maxTokens": 10}])
def test_parse_unexpected_reply_is_none(raw):
    assert context.parse(raw) is None


def test_parse_skips_broken_categories():
    u = context.parse({"totalTokens": 10, "maxTokens": 100, "categories": [
        "x", {"id": "messages", "name": "Messages", "tokens": "?"}, {"name": "Skills", "tokens": 4}]})
    assert u.parts == (("Skills", "Skills", 4),)


# --- label and tip --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("n,text_", [(0, "0"), (142, "142"), (999, "999"), (1000, "1k"), (8_540, "8,5k"),
                                         (9_960, "10k"), (31_675, "32k"), (142_300, "142k"), (200_000, "200k"),
                                         (999_600, "1M"), (1_000_000, "1M"), (1_500_000, "1,5M")])
def test_short_token_count(n, text_):
    assert chat_context.short(n) == text_


def test_context_label():
    u = context.parse(_raw(total=142_300))
    assert chat_context.label(u) == "Kontekst 14 % · 142k/1M"
    assert (chat_context.percent(u), chat_context.amount(u)) == ("Kontekst 14 %", "142k/1M")
    assert not chat_context.warn(u)
    assert chat_context.label(context.parse(_raw(total=200, limit=200_000))) == "Kontekst 0 % · 200/200k"


def test_warning_from_80_percent():
    """As the label shows it: 79.5 % rounds to 80 % and already warns."""
    assert not chat_context.warn(context.parse(_raw(total=794_999)))
    assert chat_context.warn(context.parse(_raw(total=795_000)))


def test_tip_with_breakdown():
    tip = chat_context.tip(context.parse(_raw(total=142_300)))
    lines = tip.split("\n")
    assert lines[0] == "Zasedeno 142.300 od 1.000.000 žetonov (14 %)"
    assert "Sistemski poziv: 142" in lines
    assert "Sistemska orodja: 17k" in lines
    assert "Datoteke spomina (CLAUDE.md): 1,4k" in lines
    assert "Veščine: 10k" in lines
    assert "Sporočila: 114k" in lines
    assert "Rezerva za strnjevanje: 3k" in lines
    assert "New thing: 5" in lines                      # unknown category: the name as Claude Code gives it
    assert lines[-2:] == ["Prosto: 855k", "Izmerjeno po zadnjem odgovoru."]
    assert "skoraj poln" not in tip


def test_tip_nearly_full_suggests_clear():
    tip = chat_context.tip(context.parse(_raw(total=850_000)))
    assert tip.split("\n")[-1] == "Kontekst je skoraj poln — /clear začne nov kontekst."


# --- SDK backend ----------------------------------------------------------------------------------------------------

class _Client:
    def __init__(self, reply) -> None:
        self.reply = reply

    async def get_context_usage(self):
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


async def test_sdk_backend_without_process_does_not_measure():
    b = SdkBackend(BackendConfig("C:/P", "C:/claude.exe"), None)
    assert await b.context_usage() is None


async def test_sdk_backend_parses_get_context_usage():
    b = SdkBackend(BackendConfig("C:/P", "C:/claude.exe"), None)
    b._client = _Client(_raw(total=142_300))
    assert await b.context_usage() == context.parse(_raw(total=142_300))
    b._client = _Client(RuntimeError("Unknown control request"))
    with pytest.raises(RuntimeError):
        await b.context_usage()
    b._client = None


# --- session --------------------------------------------------------------------------------------------------------

@pytest.fixture
def ctx(tmp_path, fake_claude):
    root = tmp_path / "P"
    root.mkdir()
    return service.open_project(str(root))


def _backend(*replies) -> FakeBackend:
    z = FakeBackend(list(replies))
    backend.set_factory(fake_factory(z))
    return z


async def test_session_measures_context_after_reply(ctx):
    z = _backend()
    z.usage = context.parse(_raw(total=142_300))
    chat = chats.get().new(ctx)
    assert chat.context is None
    await chat.send("prvo")
    await wait_until(lambda: chat.context is not None)
    assert chat.context.total == 142_300 and z.measures == 1
    z.usage = context.parse(_raw(total=150_000))
    await chat.send("drugo")
    await wait_until(lambda: chat.context.total == 150_000)


@pytest.mark.parametrize("error", [RuntimeError("Unknown control request"), TimeoutError()])
async def test_session_without_measurement_on_error_continues(ctx, error):
    z = _backend()
    z.usage = error
    chat = chats.get().new(ctx)
    await chat.send("prvo")
    await wait_until(lambda: z.measures == 1 and not chat.active)
    await asyncio.sleep(0.05)
    assert chat.context is None and chat.your_turn


async def test_clear_forgets_context(ctx):
    z = _backend()
    z.usage = context.parse(_raw())
    chat = chats.get().new(ctx)
    await chat.send("prvo")
    await wait_until(lambda: chat.context is not None)
    assert await chat.clear_context()
    assert chat.context is None


async def test_model_change_measures_again(ctx):
    """Another model may have a different window (e.g. 200k): the label refreshes without a new message."""
    z = _backend()
    z.usage = context.parse(_raw())
    chat = chats.get().new(ctx)
    await chat.send("prvo")
    await wait_until(lambda: chat.context is not None)
    z.usage = context.parse(_raw(limit=200_000))
    await chat.set_model("sonnet")
    await wait_until(lambda: chat.context.limit == 200_000)
    assert z.measures == 2


async def test_newer_measurement_replaces_older(ctx):
    """An older measurement that finishes later does not overwrite a newer one (cancelled)."""
    z = _backend()
    first, second = asyncio.Event(), asyncio.Event()
    z.usage_waits = [first, second]
    z.usage = context.parse(_raw(total=142_300))
    chat = chats.get().new(ctx)
    await chat.send("prvo")
    await wait_until(lambda: z.measures == 1 and not chat.active)
    z.usage = context.parse(_raw(total=171_000, limit=200_000))
    await chat.set_model("sonnet")
    assert z.measures == 2
    second.set()
    await wait_until(lambda: chat.context is not None)
    first.set()
    await asyncio.sleep(0.05)
    assert chat.context.limit == 200_000


@pytest.mark.parametrize("how", ["clear", "effort", "close"])
async def test_old_process_measurement_does_not_land(ctx, how):
    """`/clear`, a new process (effort change) or closing during a measurement: it is cancelled and sets no label."""
    z = _backend()
    old = asyncio.Event()
    z.usage_waits = [old]
    z.usage = context.parse(_raw(total=850_000))
    chat = chats.get().new(ctx)
    await chat.send("prvo")
    await wait_until(lambda: z.measures == 1 and not chat.active)
    measuring = chat._measuring
    if how == "clear":
        assert await chat.clear_context()
    elif how == "effort":
        await chat.set_effort("high")
        z.usage = context.parse(_raw(total=200_000))
        await chat.send("drugo")                    # a new process resumes the session; the old one closes
        await wait_until(lambda: chat.context is not None)
    else:
        await chat.close()
    await wait_until(lambda: measuring.done())
    assert measuring.cancelled()
    old.set()
    await asyncio.sleep(0.05)
    assert chat.context is None if how != "effort" else chat.context.total == 200_000


async def test_model_change_after_crash_forgets_measurement(ctx):
    """No process (after a crash), no new measurement: the old model's window no longer holds, so the label hides."""
    z = _backend([init(), text("V redu."), result()], [init(), RuntimeError("padec")])
    z.usage = context.parse(_raw())
    chat = chats.get().new(ctx)
    await chat.send("prvo")
    await wait_until(lambda: chat.context is not None)
    await chat.send("drugo")
    await wait_until(lambda: not chat.active)
    assert chat.context is not None                 # a failed turn does not clear the measurement
    await chat.set_model("sonnet")
    assert chat.context is None and z.measures == 1


async def test_model_change_without_process_does_not_measure(ctx):
    z = _backend()
    chat = chats.get().new(ctx)
    await chat.set_model("sonnet")
    await asyncio.sleep(0.05)
    assert z.measures == 0 and chat.context is None


# --- label at the input ---------------------------------------------------------------------------------------------

async def test_context_label_at_input(user, ctx):
    z = FakeBackend([[init(), text("V redu."), result()], [init(), text("Še."), result()]])
    z.usage = context.parse(_raw(total=142_300))
    backend.set_factory(fake_factory(z))
    chat = chats.get().new(ctx)

    @ui.page("/test-chat-context")
    def page() -> None:
        with ui.tabs() as tabs:
            pass
        with ui.tab_panels(tabs).classes("w-full") as panels:
            pass

        async def on_diff(_p: str) -> None:
            pass

        tab = ChatTab(chat, tabs, panels, on_close=lambda _t: None, on_diff=on_diff)
        tabs.set_value(tab.key)

    await user.open("/test-chat-context")
    label = next(e for e in user.client.elements.values() if "chat-context" in e._markers)
    assert not label.visible                                   # no measurement before the first reply
    await chat.send("prvo")
    await user.should_see("Kontekst 14 %")
    await user.should_see("· 142k/1M")                          # hidden by CSS in a narrow chat
    assert label.visible and "aw-chat-ctx--warn" not in label.classes
    await user.should_see("Zasedeno 142.300 od 1.000.000 žetonov (14 %)", retries=1)
    z.usage = context.parse(_raw(total=850_000))
    await chat.send("drugo")
    await user.should_see("Kontekst 85 %")
    await user.should_see("· 850k/1M")
    assert "aw-chat-ctx--warn" in label.classes
    await user.should_see("Skoraj poln:")                       # screen reader: the warning is not only colour and icon
    await user.should_see(marker="chat-context-warning")
    await wait_until(lambda: not chat.active)
    assert await chat.clear_context()
    await wait_until(lambda: not label.visible)
