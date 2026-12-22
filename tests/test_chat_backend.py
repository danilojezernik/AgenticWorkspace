"""Chat backend: Agent SDK options, finding the user's `claude` and the replaceable factory."""
import asyncio
import logging

import pytest

from agenticworkspace.chat import backend
from agenticworkspace.chat.backend import BackendConfig, SdkBackend, build_options, find_cli
from agenticworkspace.terminal.agents import AgentMissing
from chat_fakes import FakeBackend


async def ask(tool, inp, ctx):  # pragma: no cover — not called
    raise AssertionError


class Env:
    kind = "windows"
    label = "Windows"
    env_key = "windows"

    def __init__(self, path):
        self.path = path

    def which(self, name, runner):
        assert name == "claude"
        return self.path


def test_options_always_with_user_cli():
    o = build_options(BackendConfig(cwd="C:/p", cli_path="C:/u/claude.exe", resume="s1"), ask)
    assert (o.cli_path, o.resume, o.include_partial_messages, o.setting_sources) == \
        ("C:/u/claude.exe", "s1", True, ["user"])     # project settings only in a trusted folder (chat.trust)
    assert (o.cwd, o.permission_mode, o.model, o.can_use_tool) == ("C:/p", "default", None, ask)


def test_options_mode_and_model():
    o = build_options(BackendConfig(cwd="C:/p", cli_path="c.exe", mode="plan", model="haiku"), ask)
    assert (o.permission_mode, o.model, o.resume) == ("plan", "haiku", None)


def test_buffer_accepts_image_from_tool():
    # Read of an image (796 KB JPEG) returns a ~1.36 MB message; the SDK default limit (1 MB) stopped the chat
    # (2026-12-17).
    # The line goes through the real SDK transport reader (no process), in chunks as from a pipe.
    import json

    from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

    image = "A" * 1_400_000
    line = json.dumps({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": image}}]}]}}) + "\n"

    class Process:
        async def wait(self):
            return 0

    async def output():
        for i in range(0, len(line), 65536):
            yield line[i:i + 65536]

    async def read_one():
        t = SubprocessCLITransport(prompt="", options=build_options(BackendConfig(cwd="C:/p", cli_path="c.exe"), ask))
        t._process, t._stdout_stream = Process(), output()
        return [m async for m in t.read_messages()]

    (m,) = asyncio.run(read_one())
    assert m["message"]["content"][0]["content"][0]["source"]["data"] == image


def test_stderr_goes_to_log(caplog):
    o = build_options(BackendConfig(cwd="C:/p", cli_path="c.exe"), ask)
    with caplog.at_level(logging.DEBUG, logger="agenticworkspace.chat"):
        o.stderr("vrstica iz claude")
    assert "vrstica iz claude" in caplog.text


def test_find_cli_returns_path():
    assert find_cli(Env(r"C:\u\claude.exe"), None) == r"C:\u\claude.exe"


def test_find_cli_without_claude_raises_agent_missing():
    with pytest.raises(AgentMissing, match="ni najden"):
        find_cli(Env(None), None)


def test_find_cli_rejects_command_wrapper():
    with pytest.raises(AgentMissing, match="ovojnica"):
        find_cli(Env(r"C:\npm\claude.cmd"), None)


def test_default_factory_is_sdk_fake_in_tests():
    f = backend.factory()
    assert isinstance(f(BackendConfig(cwd="C:/p", cli_path="c.exe"), ask), FakeBackend)
    backend.set_factory(None)
    try:
        assert backend.factory() is SdkBackend
    finally:
        from chat_fakes import fake_factory
        backend.set_factory(fake_factory(FakeBackend()))


def test_sdk_backend_does_not_connect_on_creation():
    b = SdkBackend(BackendConfig(cwd="C:/p", cli_path="C:/ni/claude.exe"), ask)
    assert b._client is None


class _SlowClient:
    """Instead of `ClaudeSDKClient`: `connect` waits for `connected` (starting `claude` takes a second or more);
    `receive_messages` returns what is put into `output` (`None` = the process ended, `Exception` = a crash)."""

    instances: list = []

    def __init__(self, options) -> None:
        self.options = options
        self.connected = asyncio.Event()
        self.disconnected = False
        self.queries: list[str] = []
        self.output: asyncio.Queue = asyncio.Queue()
        self.set: list[tuple[str, str | None]] = []      # mode and model changes after the start
        _SlowClient.instances.append(self)

    async def connect(self) -> None:
        await self.connected.wait()

    async def disconnect(self) -> None:
        self.disconnected = True

    async def query(self, text: str) -> None:
        self.queries.append(text)

    async def receive_messages(self):
        while (m := await self.output.get()) is not None:
            if isinstance(m, Exception):
                raise m
            yield m

    async def interrupt(self) -> None:
        pass

    async def set_permission_mode(self, mode: str) -> None:
        self.set.append(("mode", mode))

    async def set_model(self, model: str | None) -> None:
        self.set.append(("model", model))


@pytest.fixture
def slow(monkeypatch):
    _SlowClient.instances = []
    monkeypatch.setattr(backend, "ClaudeSDKClient", _SlowClient)
    return _SlowClient.instances


async def _collect(tok) -> list:
    return [m async for m in tok]


async def _connecting(instances) -> _SlowClient:
    for _ in range(100):
        if instances:
            return instances[0]
        await asyncio.sleep(0.01)
    raise AssertionError("odjemalec ni nastal")


async def test_closing_while_connecting_disconnects_process(slow):
    """Closing the chat in the first seconds (during `connect`) must not leave a `claude` process alive."""
    b = SdkBackend(BackendConfig("C:/P", "C:/claude.exe"), ask)
    sending = asyncio.ensure_future(b.send("x"))
    o = await _connecting(slow)
    await b.close()
    o.connected.set()
    with pytest.raises(ConnectionAbortedError):
        await sending
    assert o.disconnected and o.queries == []
    assert await _collect(b.messages()) == []           # the message reader ends even without a connected process


async def test_cancel_while_connecting_disconnects_process(slow):
    b = SdkBackend(BackendConfig("C:/P", "C:/claude.exe"), ask)
    sending = asyncio.ensure_future(b.send("x"))
    o = await _connecting(slow)
    sending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sending
    assert o.disconnected


async def test_stop_while_connecting_does_not_send_message(slow):
    """Stop during start: the message is not sent (the reply does not run later), the next one is."""
    b = SdkBackend(BackendConfig("C:/P", "C:/claude.exe"), ask)
    sending = asyncio.ensure_future(b.send("x"))
    o = await _connecting(slow)
    await b.interrupt()
    o.connected.set()
    assert await sending is False and o.queries == [] and not o.disconnected
    assert await b.send("y") is True and o.queries == ["y"]
    await b.close()


async def test_messages_are_read_all_the_time_also_between_replies(slow):
    """2026-12-08: after a reply ended, Claude Code started a turn itself when a background task ended; since nobody
    read it, the SDK buffer (100 messages) filled up, `claude` froze, and the next message with images hung. The backend
    now reads everything from the connection on — messages wait in a queue even if nobody reads `messages`."""
    b = SdkBackend(BackendConfig("C:/P", "C:/claude.exe"), ask)
    sending = asyncio.ensure_future(b.send("x"))
    o = await _connecting(slow)
    o.connected.set()
    assert await sending is True
    for i in range(250):                            # more than the SDK buffer, with no `messages` reader
        o.output.put_nowait(i)
    for _ in range(50):
        if o.output.empty():
            break
        await asyncio.sleep(0)
    assert o.output.empty()                          # the client is drained without anyone reading `messages`
    o.output.put_nowait(RuntimeError("proces je umrl"))
    tok = b.messages()
    assert [await tok.__anext__() for _ in range(250)] == list(range(250))
    with pytest.raises(RuntimeError, match="umrl"):
        await tok.__anext__()
    await b.close()


async def test_two_messages_while_connecting_one_process(slow):
    """A message during work or a side question during start: the backend connects once, not twice."""
    b = SdkBackend(BackendConfig("C:/P", "C:/claude.exe"), ask)
    first = asyncio.ensure_future(b.send("x"))
    o = await _connecting(slow)
    second = asyncio.ensure_future(b.send("y"))
    await asyncio.sleep(0.02)
    o.connected.set()
    assert await asyncio.wait_for(asyncio.gather(first, second), 2) == [True, True]   # a 2nd process waits forever
    assert len(slow) == 1 and sorted(o.queries) == ["x", "y"]
    await b.close()


# --- side question (/btw) -----------------------------------------------------------------------------------------
class _Control:
    """Instead of the SDK's internal `Query`: remembers control requests and returns `reply` (or throws it)."""

    def __init__(self, reply) -> None:
        self.reply = reply
        self.requests: list[tuple[dict, float]] = []

    async def _send_control_request(self, request: dict, timeout: float = 60.0) -> dict:
        self.requests.append((request, timeout))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


async def _with_control(slow, reply) -> tuple[SdkBackend, _Control]:
    b = SdkBackend(BackendConfig("C:/P", "C:/claude.exe"), ask)
    sending = asyncio.ensure_future(b.send("x"))
    o = await _connecting(slow)
    o._query = _Control(reply)
    o.connected.set()
    await sending
    return b, o._query


async def test_side_question_is_control_request(slow):
    """Claude Code (≥ 2.1.212) has the control request `side_question` — an answer from the chat, without tools, not
    stored in the session record (the real CLI 2.1.349, 2026-12-17); SDK 0.2.190 has no method for it, so it goes via
    the
    SDK's internal path."""
    b, k = await _with_control(slow, {"response": "Teče `sleep 8`.", "synthetic": False})
    odg = await b.side_question("Kaj delaš?", [("Prej?", "Nič.")])
    assert odg == backend.Aside("Teče `sleep 8`.", synthetic=False)
    (request, timeout), = k.requests
    assert request == {"subtype": "side_question", "question": "Kaj delaš?",
                       "history": [{"question": "Prej?", "response": "Nič."}]}
    assert timeout == backend.ASIDE_TIMEOUT_S
    await b.close()


async def test_side_question_without_answer(slow):
    b, _ = await _with_control(slow, {"response": "(No answer available …)", "synthetic": True})
    assert (await b.side_question("?", [])).synthetic
    await b.close()


@pytest.mark.parametrize(("error", "message"), [
    (Exception("Control request timeout: side_question"), "pravočasno"),
    (Exception("Unsupported control request subtype: side_question"), "ni bilo mogoče"),
])
async def test_side_question_error(slow, error, message):
    b, _ = await _with_control(slow, error)
    with pytest.raises(backend.AsideError, match=message):
        await b.side_question("?", [])
    await b.close()


async def test_side_question_sdk_without_internal_path(slow):
    """A new SDK version without `_query._send_control_request`: a clear error, not `AttributeError`
    (the test warns)."""
    b, _ = await _with_control(slow, {})
    slow[0]._query = object()
    with pytest.raises(backend.AsideError, match="ne podpira"):
        await b.side_question("?", [])
    await b.close()


def test_sdk_has_internal_path_for_control_requests():
    """The side question goes via `ClaudeSDKClient._query._send_control_request` — on an SDK upgrade check that the
    path still exists (and whether the SDK now offers a public method)."""
    from claude_agent_sdk._internal.query import Query
    assert callable(getattr(Query, "_send_control_request", None))


# --- effort, images, no console window ----------------------------------------------------------------------------
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def test_options_effort():
    assert build_options(BackendConfig(cwd="C:/p", cli_path="c.exe"), ask).effort is None
    assert build_options(BackendConfig(cwd="C:/p", cli_path="c.exe", effort="xhigh"), ask).effort == "xhigh"


def test_message_with_image_is_base64_block_before_text():
    import base64

    from agenticworkspace.terminal import paste
    path = paste.save_image(PNG)
    m = backend.user_message("Kaj vidiš?", [str(path)])
    assert (m["type"], m["message"]["role"], m["parent_tool_use_id"]) == ("user", "user", None)
    image, text_block = m["message"]["content"]
    assert image == {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                 "data": base64.b64encode(PNG).decode("ascii")}}
    assert text_block == {"type": "text", "text": "Kaj vidiš?"}


def test_image_only_message_without_empty_text():
    from agenticworkspace.terminal import paste
    m = backend.user_message("  ", [str(paste.save_image(PNG))])
    assert [b["type"] for b in m["message"]["content"]] == ["image"]


def test_image_outside_folder_or_deleted_is_rejected(tmp_path):
    from agenticworkspace.terminal import paste
    foreign = tmp_path / "tuja.png"
    foreign.write_bytes(PNG)
    with pytest.raises(backend.ImageError, match="prilepljenimi"):
        backend.user_message("x", [str(foreign)])
    path = paste.save_image(PNG)
    path.unlink()
    with pytest.raises(backend.ImageError, match="ni več"):
        backend.user_message("x", [str(path)])


async def test_sdk_backend_sends_image_as_message(slow):
    from agenticworkspace.terminal import paste
    path = paste.save_image(PNG)
    b = SdkBackend(BackendConfig("C:/P", "C:/claude.exe"), ask)
    sending = asyncio.ensure_future(b.send("poglej", [str(path)]))
    o = await _connecting(slow)
    o.connected.set()
    await sending
    await b.close()
    (sent,) = o.queries
    messages = [m async for m in sent]
    assert [b["type"] for b in messages[0]["message"]["content"]] == ["image", "text"]


async def test_no_console_window_adds_create_no_window():
    import subprocess

    calls = []

    class Anyio:
        special = "x"

        async def open_process(self, cmd, **kw):
            calls.append(kw)
            return "proces"

    wrapper = backend._NoConsoleAnyio(Anyio())
    assert await wrapper.open_process(["claude"], creationflags=0x10) == "proces"
    assert calls[0]["creationflags"] == 0x10 | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert wrapper.special == "x"          # everything else is the real anyio


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="le Windows")
def test_sdk_starts_process_via_anyio():
    """A warning on an SDK upgrade: the console window guard wraps the transport module's `anyio`."""
    import inspect

    from claude_agent_sdk._internal.transport import subprocess_cli
    assert "anyio.open_process(" in inspect.getsource(subprocess_cli.SubprocessCLITransport.connect)
    assert backend.hide_console() is True
    assert isinstance(subprocess_cli.anyio, backend._NoConsoleAnyio)
    assert backend.hide_console() is True and not isinstance(subprocess_cli.anyio._real, backend._NoConsoleAnyio)


def test_image_limits_in_message(monkeypatch):
    from agenticworkspace.terminal import paste
    with pytest.raises(backend.ImageError, match="največ 10"):
        backend.user_message("x", ["a.png"] * 11)
    big = paste.save_image(PNG + b"\x00" * backend.IMAGE_MAX_BYTES)
    with pytest.raises(backend.ImageError, match="prevelika"):
        backend.user_message("x", [str(big)])
    monkeypatch.setattr(backend, "IMAGES_TOTAL_MAX", 50)
    too_many = [str(paste.save_image(PNG)) for _ in range(3)]
    with pytest.raises(backend.ImageError, match="skupaj"):
        backend.user_message("x", too_many)


def test_unc_path_is_rejected_without_access(monkeypatch):
    """A path from a chat record that is not in the pasted-images folder is rejected lexically — `resolve()` of a UNC
    path would open a network connection."""
    from pathlib import Path

    from agenticworkspace.terminal import paste

    def no_resolve(self, strict=False):
        raise AssertionError("resolve se ne sme klicati")

    monkeypatch.setattr(Path, "resolve", no_resolve)
    assert paste.pasted_image(r"\gostitelj\deljeno\slika.png") is None
    assert paste.pasted_image(str(paste.folder() / ".." / "slika.png")) is None
    assert paste.pasted_image("slika.png") is None


@pytest.mark.parametrize("changed", [True, False])
async def test_mode_and_model_changed_while_connecting_apply(slow, changed) -> None:
    """The process starts with the options from before `connect`: a change made meanwhile must reach it before the
    first message (otherwise it would e.g. stay in "Plan" while the picker shows another mode)."""
    async def ask(tool, inp, ctx):
        return None

    b = SdkBackend(BackendConfig(cwd="C:/p", cli_path="C:/ni/claude.exe", mode="plan"), ask)
    sending = asyncio.ensure_future(b.send("živjo"))
    client = await _connecting(slow)
    if changed:
        await b.set_mode("default")
        await b.set_model("haiku")
    client.connected.set()
    assert await sending
    assert (client.options.permission_mode, client.queries) == ("plan", ["živjo"])
    assert client.set == ([("mode", "default"), ("model", "haiku")] if changed else [])
    await b.close()
