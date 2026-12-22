"""A thin backend over `ClaudeSDKClient` with a replaceable factory (tests get a fake, never the real `claude`).

It **always** runs the user's `claude` (`find_cli`); the bundled `claude_agent_sdk/_bundled/claude.exe` is not used.
Claude Code settings are only read (`setting_sources`); the permission mode is always given explicitly, otherwise the
user's `defaultMode` (e.g. `auto`) would bypass the questions in the chat. On Windows `claude` starts without a console
window (`hide_console`): the app is a windowed one, so the system would open a new window (Windows Terminal) for a
console program.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import logging
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any, Protocol

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, PermissionResult, ToolPermissionContext

from agenticworkspace.chat.context import ContextUsage, parse
from agenticworkspace.core.env import Environment
from agenticworkspace.core.proc import Runner
from agenticworkspace.i18n import t, tn
from agenticworkspace.terminal import agents, paste

log = logging.getLogger("agenticworkspace.chat")

Ask = Callable[[str, dict[str, Any], ToolPermissionContext], Awaitable[PermissionResult]]


@dataclass(frozen=True)
class BackendConfig:
    """How to start Claude Code for one chat."""

    cwd: str
    cli_path: str
    resume: str | None = None
    mode: str = "default"
    model: str | None = None
    trusted: bool = False       # folder trusted (chat.trust): only then the project settings and its CLAUDE.md
    effort: str | None = None   # effort (`--effort`); applies from process start, a change → a new process that resumes


@dataclass(frozen=True)
class Aside:
    """The answer to a side question. `synthetic`: Claude Code did not get an answer (the text is a substitute)."""

    text: str
    synthetic: bool = False


class AsideError(Exception):
    """The side question could not be asked; the text is for the user."""


ASIDE_TIMEOUT_S = 120.0     # a side answer of a large model on a long chat can take a while; the CLI has its own limit
CONTEXT_TIMEOUT_S = 20.0    # `get_context_usage` counts tokens (maybe with an API request); the label waits


class Backend(Protocol):
    """One `claude` process. Messages are read **all the time** (`messages`), not only during a reply: after a
    background task (an agent, a background command) ends, Claude Code starts a new turn itself, with no user
    message."""

    async def send(self, text: str, images: Sequence[str] = ()) -> bool:
        """Sends a message (with optional pasted images); the reply comes via `messages`. False = not sent (Stop while
        the process starts)."""
        ...

    def messages(self) -> AsyncIterator[object]:
        """All SDK process messages while it lives; the end of the stream = the process ended (a process error is
        thrown)."""
        ...

    async def side_question(self, question: str, history: Sequence[tuple[str, str]]) -> Aside:
        """A side question (/btw): Claude answers from the chat, without tools, even during work; it does not go into
        the session. `history` = earlier side questions and answers. AsideError = no answer (message for the user)."""
        ...

    async def context_usage(self) -> ContextUsage | None:
        """Context usage (like `/context`); None = the process is not running yet or the reply is not understood. Throws
        on error."""
        ...

    async def interrupt(self) -> None: ...
    async def set_mode(self, mode: str) -> None: ...
    async def set_model(self, model: str | None) -> None: ...
    async def close(self) -> None: ...


BackendFactory = Callable[[BackendConfig, Ask], Backend]


def _log_stderr(line: str) -> None:
    log.debug("claude: %s", line.rstrip())


# Largest single message from `claude`. A tool result with an image or a PDF (Read, an MCP screenshot) comes as base64
# on one line: an image of 796 KB = a 1.36 MB message, while the SDK default limit (1 MB) throws CLIJSONDecodeError
# and stops the chat.
# A Messages API request has a 32 MB limit (platform.claude.com/docs/en/api/overview, "request size limits"; more →
# 413), so 64 MB covers every valid message.
MESSAGE_MAX_BYTES = 64 * 1024 * 1024


def build_options(cfg: BackendConfig, ask: Ask) -> ClaudeAgentOptions:
    return ClaudeAgentOptions(
        max_buffer_size=MESSAGE_MAX_BYTES,
        cwd=cfg.cwd,
        cli_path=cfg.cli_path,
        resume=cfg.resume,
        permission_mode=cfg.mode,  # type: ignore[arg-type]  # values from the mode picker
        model=cfg.model,
        effort=cfg.effort,  # type: ignore[arg-type]  # values from the effort picker
        can_use_tool=ask,
        include_partial_messages=True,
        setting_sources=["user", "project", "local"] if cfg.trusted else ["user"],
        stderr=_log_stderr,
    )


def find_cli(env: Environment, runner: Runner | None) -> str:
    """Path to the user's `claude` in the project environment; without it `AgentMissing` with instructions."""
    spec = agents.AGENTS["claude"]
    path = env.which(spec.exe, runner)  # type: ignore[arg-type]
    if not path:
        raise agents.AgentMissing(t("agent.not_found", name=spec.name, env=env.label, hint=t(spec.install_hint)))
    if PureWindowsPath(path).suffix.lower() in (".cmd", ".bat"):
        # the SDK rejects command wrappers (npm): they would go through cmd.exe
        raise agents.AgentMissing(
            t("agent.cmd_wrapper", name=spec.name, file=PureWindowsPath(path).name, exe=spec.exe))
    return path


class _NoConsoleAnyio:
    """`anyio` for the SDK transport: `open_process` adds `CREATE_NO_WINDOW`, everything else is the real `anyio`. The
    SDK does not expose process flags; `claude` works only through pipes (stdin/stdout) and needs no console."""

    def __init__(self, real: Any) -> None:
        self._real = real

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    async def open_process(self, *args: Any, **kwargs: Any) -> Any:
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return await self._real.open_process(*args, **kwargs)


def hide_console() -> bool:
    """On Windows the SDK should start `claude` without a console window. Returns whether the guard is installed
    (elsewhere or when the SDK internals change: False — the test `test_sdk_starts_process_via_anyio` warns about
    it)."""
    if sys.platform != "win32":
        return False
    try:
        from claude_agent_sdk._internal.transport import subprocess_cli
    except ImportError:
        log.warning("Chat: the SDK transport cannot be adapted — claude may open in a console window.")
        return False
    real = getattr(subprocess_cli, "anyio", None)
    if real is None:
        return False
    if not isinstance(real, _NoConsoleAnyio):
        subprocess_cli.anyio = _NoConsoleAnyio(real)  # type: ignore[assignment]
    return True


IMAGE_TYPES = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
# Images in one message: Claude accepts an image up to 5 MB in base64 (= a 3.75 MB file), and the whole request has
# a limit (~32 MB) — so at most 20 MB of files in all (≈ 27 MB base64). `assets/chat.js` shrinks images before upload.
IMAGE_MAX_BYTES = 3_750_000
IMAGES_MAX = 10
IMAGES_TOTAL_MAX = 20_000_000


class ImageError(ValueError):
    """A pasted image cannot be sent (deleted, not an image, outside the app folder)."""


def user_message(text: str, images: Sequence[str]) -> dict[str, Any]:
    """A user message for Claude Code (stream-json input): images as base64 blocks before the text. The path must be a
    pasted image in the data folder (`folder()` of the terminal paste module); the type is detected from the content.
    ImageError = the image is gone, unsupported or outside the folder."""
    if len(images) > IMAGES_MAX:
        raise ImageError(tn("chat.image.too_many", IMAGES_MAX))
    content: list[dict[str, Any]] = []
    total = 0
    for p in images:
        path = paste.pasted_image(p)
        if path is None:
            raise ImageError(t("chat.image.gone", name=Path(p).name))
        try:
            size = path.stat().st_size
            if size > IMAGE_MAX_BYTES:
                raise ImageError(t("chat.image.too_large", name=path.name))
            total += size
            if total > IMAGES_TOTAL_MAX:
                raise ImageError(t("chat.image.total_too_large"))
            data = path.read_bytes()
        except OSError as exc:
            raise ImageError(t("chat.image.unreadable", name=path.name)) from exc
        kind = paste.image_kind(data)
        if kind is None:
            raise ImageError(t("chat.image.not_image", name=path.name))
        content.append({"type": "image", "source": {"type": "base64", "media_type": IMAGE_TYPES[kind],
                                                    "data": base64.b64encode(data).decode("ascii")}})
    if text.strip() or not content:
        content.append({"type": "text", "text": text})
    return {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}


async def _once(message: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    yield message


_END = object()     # end of the message stream (the process ended or the backend closed)


@dataclass(frozen=True)
class _Failed:
    exc: BaseException


class SdkBackend:
    """The real backend: connects on the first `send` (not in the constructor); mode and model apply from the
    connection on.

    From the connection on, `_pump` reads every process message as soon as it arrives. The SDK has a buffer of 100
    messages: if nobody drains it between replies (an automatic turn after a background task ends), it stops reading
    the `claude` output, which freezes, and the next message with images hangs writing to stdin (2026-12-08)."""

    def __init__(self, cfg: BackendConfig, ask: Ask) -> None:
        self.cfg = cfg
        self._ask = ask
        self._mode = cfg.mode
        self._model = cfg.model
        self._client: ClaudeSDKClient | None = None
        self._closed = False        # `close()` while connecting: a connected process disconnects at once
        self._interrupted = False   # Stop while connecting: this reply's message is not sent
        self._queue: asyncio.Queue[object] = asyncio.Queue()    # unbounded: reading the process never waits
        self._pump: asyncio.Task[None] | None = None
        self._connecting = asyncio.Lock()   # a message during work/a side question during start: a single process

    async def _connected(self) -> ClaudeSDKClient:
        async with self._connecting:
            return await self._connect_once()

    async def _connect_once(self) -> ClaudeSDKClient:
        if self._client is None:
            if not hide_console() and sys.platform == "win32":
                log.warning("Chat: claude may open in a console window (the SDK transport is not adapted).")
            cfg = dataclasses.replace(self.cfg, mode=self._mode, model=self._model)
            client = ClaudeSDKClient(build_options(cfg, self._ask))
            try:
                await client.connect()          # starting `claude` takes time; the chat may stop or close meanwhile
            except BaseException:               # also cancelling the task: the process must not stay an orphan
                with contextlib.suppress(Exception):
                    await client.disconnect()
                raise
            if self._closed:
                await client.disconnect()
                raise ConnectionAbortedError("The chat is closed.")
            self._client = client
            self._pump = asyncio.get_running_loop().create_task(self._read(client))
            # changed while connecting: the process has the options from before (before the first message)
            if self._mode != cfg.mode:
                await self.set_mode(self._mode)
            if self._model != cfg.model:
                await self.set_model(self._model)
        return self._client

    async def _read(self, client: ClaudeSDKClient) -> None:
        try:
            async for msg in client.receive_messages():
                self._queue.put_nowait(msg)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — a process crash is thrown by `messages`
            self._queue.put_nowait(_Failed(exc))
        finally:
            self._queue.put_nowait(_END)

    async def send(self, text: str, images: Sequence[str] = ()) -> bool:
        self._interrupted = False
        message = await asyncio.to_thread(user_message, text, images) if images else None
        client = await self._connected()
        if self._interrupted:
            return False
        await client.query(_once(message) if message is not None else text)
        return True

    async def messages(self) -> AsyncIterator[object]:
        while True:
            item = await self._queue.get()
            if item is _END:
                return
            if isinstance(item, _Failed):
                raise item.exc
            yield item

    async def side_question(self, question: str, history: Sequence[tuple[str, str]]) -> Aside:
        client = await self._connected()
        # SDK 0.2.190 has no method for `side_question`: the same internal path as `interrupt` (a test warns on upgrade)
        control = getattr(getattr(client, "_query", None), "_send_control_request", None)
        if not callable(control):
            raise AsideError(t("chat.aside.unsupported"))
        request = {"subtype": "side_question", "question": question,
                   "history": [{"question": q, "response": a} for q, a in history]}
        try:
            r = await control(request, timeout=ASIDE_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if "timeout" in str(exc).lower():
                raise AsideError(t("chat.aside.timeout")) from exc
            log.warning("Chat: the side question failed: %s", exc)
            raise AsideError(t("chat.aside.failed")) from exc
        return Aside(str(r.get("response") or ""), synthetic=bool(r.get("synthetic")))

    async def context_usage(self) -> ContextUsage | None:
        client = self._client
        if client is None:
            return None
        return parse(await asyncio.wait_for(client.get_context_usage(), CONTEXT_TIMEOUT_S))

    async def interrupt(self) -> None:
        if self._client is not None:
            await self._client.interrupt()
        else:
            self._interrupted = True

    async def set_mode(self, mode: str) -> None:
        self._mode = mode
        if self._client is not None:
            await self._client.set_permission_mode(mode)  # type: ignore[arg-type]

    async def set_model(self, model: str | None) -> None:
        self._model = model
        if self._client is not None:
            await self._client.set_model(model)

    async def close(self) -> None:
        self._closed = True
        client, self._client = self._client, None
        pump, self._pump = self._pump, None
        try:
            if client is not None:
                await client.disconnect()
        finally:
            if pump is not None:
                pump.cancel()
            self._queue.put_nowait(_END)        # the `messages` reader ends even without a connected process


_factory: BackendFactory | None = None


def set_factory(f: BackendFactory | None) -> None:
    """Replaces the backend factory (tests); `None` restores the default `SdkBackend`."""
    global _factory
    _factory = f


def factory() -> BackendFactory:
    return _factory or SdkBackend
