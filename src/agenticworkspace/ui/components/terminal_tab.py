"""Terminal (ui.xterm) and agent tabs. Session output is read by polling (`Session.read_from`); input goes to the
session only from the user's keyboard/paste — never automatically."""
from __future__ import annotations

import contextlib
import json
import ntpath
import unicodedata
import urllib.parse
from collections.abc import Callable

from nicegui import Client, helpers, run, ui

from agenticworkspace import events, settings
from agenticworkspace.core import proc
from agenticworkspace.core.env import Environment
from agenticworkspace.i18n import t
from agenticworkspace.models import ParallelTask
from agenticworkspace.projects.service import ProjectContext
from agenticworkspace.terminal import agents, manager, paste
from agenticworkspace.terminal.manager import Session
from agenticworkspace.ui.components import browser, theme, toast
from agenticworkspace.ui.components.agent_sign import AGENT_STATE_TEXT, agent_sign, set_agent_sign, state_text

POLL_S = 0.05
REPLAY_TIMEOUT_S = 3.0
CLOSED_MESSAGE = "terminal.paste.closed"
LINK_MAX = 8192
_LINK_BAD = frozenset({"Cc", "Cf", "Zl", "Zp", "Zs"})   # control, format (zero width, direction), spaces


def link_url(uri: object) -> str | None:
    """A link address from the terminal that may open in the browser: only http(s) with a host. Any program can write an
    OSC 8 link (even `cat` of a foreign file), so `file:`, `javascript:` and the like never. No spaces and no control,
    invisible or bidirectional characters (DEL, C1, zero width, RLO …): what opens is what is shown."""
    if not isinstance(uri, str) or len(uri) > LINK_MAX or any(
            ch.isspace() or unicodedata.category(ch) in _LINK_BAD for ch in uri):
        return None
    try:
        parts = urllib.parse.urlsplit(uri)
    except ValueError:
        return None
    return uri if parts.scheme in ("http", "https") and parts.hostname else None


def xterm_options(dark: bool) -> dict:
    return {"fontFamily": theme.code_font(),
            "fontSize": int(settings.get("terminal.font_size")), "cursorBlink": True,
            "lineHeight": 1.0, "letterSpacing": 0, "minimumContrastRatio": 4.5,
            "scrollback": int(settings.get("terminal.scrollback")), "theme": theme.terminal_theme(dark)}


def status_text(session: Session) -> str:
    """Only the actually known state; an unknown code gives a neutral "session open"."""
    if session.state == "running":
        return t("terminal.status.running")
    if session.state == "exited":
        return (t("terminal.status.exited_code", code=session.exit_code) if session.exit_code is not None
                else t("terminal.status.exited"))
    if session.state == "failed":
        return session.message or t("terminal.status.failed_code", code=session.exit_code)
    return t("terminal.status.open")


def on_native_drop(e) -> None:
    """Dropping files in the window: NiceGUI (window mode) reports full paths (pywebview `pywebviewFullPath`) as an
    `app.native` "drop" event. The page knows which terminal is the target (`assets/terminal.js` remembers it on drop),
    so the text goes to all connected pages; without a drop on a terminal `awTerm.dropText` discards it. Empty text =
    the path is unknown or unsafe (the reason in the second argument) → the page shows a hint. File names (third
    argument) match paths to the right drop when two quick drops on different terminals wait at the same time."""
    files = [str(f or "") for f in (e.args or {}).get("files") or []]
    if not files:
        return
    try:
        text, reason = paste.paste_text(files), ""
    except ValueError as exc:
        text, reason = "", str(exc)
    names = [ntpath.basename(f) for f in files if f]
    code = (f"window.awTerm && window.awTerm.dropText({json.dumps(text)}, {json.dumps(reason)}, "
            f"{json.dumps(names, ensure_ascii=False)})")
    for client in list(Client.instances.values()):
        if client.has_socket_connection:
            client.run_javascript(code)


class TerminalView:
    """Status strip + xterm + "To bottom" button. A view of the same session can be built several times (move, reopen):
    each new view first replays the kept output (`replaying`), and only then accepts input.

    Size: the client (`assets/terminal.js`) measures the visible terminal and emits a "resize" event; `apply_size` is
    the only way from there to `Session.resize` (PTY)."""

    def __init__(self, session: Session, dark: bool) -> None:
        self.session = session
        self.replaying = True                      # True → input (also xterm's replies to old queries) is dropped
        self._offset: int | None = None            # None until the client terminal is ready
        self._disposed = False
        self._was_active = session.active
        with ui.element("div").classes("aw-termwrap"):
            self.strip = ui.label(status_text(session)).classes("aw-termstrip").props("role=status")
            self.xterm = ui.xterm(xterm_options(dark), on_data=self._on_data,
                                  on_resize=lambda e: self.apply_size(e.rows, e.cols)).classes("aw-term")
            self.xterm.on("aw_ready", self._begin)
            self.xterm.on("aw_replayed", self._end_replay)
            self.xterm.on("aw_link", self._on_link)
            ui.button(t("terminal.tab.to_bottom"), icon="arrow_downward", color=None).classes("aw-term-bottom") \
                .props("no-caps") \
                .mark("to-bottom").on("click", js_handler=f"() => window.awTerm.scrollToBottom({self.xterm.id})")
            # Ctrl+V with an image: the client posts the file to this element's address (hidden by CSS, as NiceGUI would
            # refuse an upload to an element with `visible=False`); the server picks the name and folder
            self.image_upload = ui.upload(on_upload=self._on_image, auto_upload=True,
                                          max_file_size=paste.MAX_IMAGE_BYTES, max_files=1) \
                .classes("hidden").props("aria-hidden=true")
        self._client = self.xterm.client
        self._poller = ui.timer(POLL_S, self._poll)
        self._unsubscribe = events.subscribe("settings.changed", self._on_setting)
        self._client.on_delete(self.dispose)
        # without a connection (a frozen window or an already left page waiting for deletion) the view does not read the
        # session: output waits in the session, and the session-end message does not come twice (old and new view)
        self._client.on_disconnect(lambda: self._set_polling(False))
        self._client.on_connect(lambda: self._set_polling(True))
        if helpers.is_user_simulation():           # no browser: no "aw_ready" event
            self._begin()
        else:
            options = json.dumps(self.attach_options())
            ui.timer(0, lambda: self._js(f"window.awTerm.attach({self.xterm.id}, {options})"), once=True)

    def attach_options(self) -> dict:
        return {"fontFamily": theme.code_font(), "fontSize": int(settings.get("terminal.font_size")),
                "uploadUrl": self.image_upload.props["url"]}

    # --- size -------------------------------------------------------------------------------------------------------
    def apply_size(self, rows: int, cols: int) -> None:
        """Passes the sizes measured by the client to the PTY. `Session.resize` rejects too small or unchanged sizes."""
        self.session.resize(rows, cols)

    def set_font_family(self, family: str) -> None:
        self._js(f"window.awTerm.setFontFamily({self.xterm.id}, {json.dumps(family)})")   # new character size → fit

    def set_font_size(self, px: int) -> None:
        self._js(f"window.awTerm.setFontSize({self.xterm.id}, {int(px)})")       # then fit → "resize" → apply_size

    def fit(self) -> None:
        """An immediate measuring attempt (e.g. after moving the view); a hidden terminal is not measured."""
        self._js(f"window.awTerm.fit({self.xterm.id})")

    def focus(self) -> None:
        self._js(f"window.awTerm.focus({self.xterm.id})")

    async def _on_link(self, e) -> None:
        """A click on a link in the terminal (`assets/terminal.js`): the system browser, like "Open on GitHub"."""
        url = link_url(e.args.get("uri") if isinstance(e.args, dict) else None)
        if url:
            await browser.open_url(url)

    # --- input and output -------------------------------------------------------------------------------------------
    def _on_data(self, e) -> None:
        if not self.replaying and not self._disposed:
            self.session.write(e.data)

    async def _on_image(self, e) -> None:
        """A pasted image: saves it in the data folder and pastes its path through xterm (`terminal.paste` respects the
        program's paste mode — so the agent recognizes it as a pasted image path)."""
        if self._disposed:
            toast.notify(t(CLOSED_MESSAGE), "warning")
            return
        if e.file.size() > paste.MAX_IMAGE_BYTES:
            toast.notify(t("terminal.paste.too_large", mb=paste.MAX_IMAGE_BYTES // (1024 * 1024)), "warning")
            return
        try:
            path = await run.io_bound(paste.save_image, await e.file.read())
            text = paste.paste_text([str(path)])
        except ValueError as exc:
            toast.notify(str(exc), "warning")
            return
        except OSError as exc:
            toast.notify(t("terminal.paste.save_failed"), "negative", caption=str(exc))
            return
        if self._disposed:                         # tab closed or moved while saving: no orphan
            path.unlink(missing_ok=True)
            toast.notify(t(CLOSED_MESSAGE), "warning")
            return
        self._js(f"window.awTerm.paste({self.xterm.id}, {json.dumps(text)})")

    def _begin(self, _e=None) -> None:
        """The client terminal is ready: replay the session's kept output."""
        if self._offset is not None or self._disposed:
            return
        text, self._offset = self.session.read_from(self.session.replay_from())
        if not text:
            self._end_replay()
        elif helpers.is_user_simulation():
            self.xterm.write(text)
            self._end_replay()
        else:
            xid = self.xterm.id
            self._js(f"window.awTerm.replay({xid}, {json.dumps(text)})"
                     f".then(() => getElement({xid}).$emit('aw_replayed'))")
            with self.xterm:
                ui.timer(REPLAY_TIMEOUT_S, self._end_replay, once=True)

    def _end_replay(self, _e=None) -> None:
        if not self.replaying:
            return
        self.replaying = False
        self.fit()                                 # after the replay send the actual size

    def _poll(self) -> None:
        if self._offset is not None and not self.replaying:
            text, self._offset = self.session.read_from(self._offset)
            if text:
                self.xterm.write(text)
        label = status_text(self.session)
        if self.strip.text != label:
            self.strip.set_text(label)
        if self._was_active and not self.session.active:
            self._was_active = False
            events.publish("message", project_id=self.session.project_id, level="info",
                           text=t("terminal.ended_message", title=self.session.title, state=label.lower()))

    def _set_polling(self, on: bool) -> None:
        if not self._disposed:
            self._poller.active = on

    def _on_setting(self, key: str = "", **_: object) -> None:
        if self._client.id not in Client.instances:      # the page is already closed: unsubscribe the view
            self.dispose()
        elif key == "terminal.font_size":
            self.set_font_size(int(settings.get(key)))
        elif key == "ui.code_font":
            self.set_font_family(theme.code_font())

    # --- end of the view --------------------------------------------------------------------------------------------
    def dispose(self) -> None:
        """Stops polling and detaches the client observers. Does NOT end the session."""
        if self._disposed:
            return
        self._js(f"window.awTerm.detach({self.xterm.id})")
        self._disposed = True
        self._unsubscribe()
        self._poller.cancel()

    def _js(self, code: str) -> None:
        if self._disposed:
            return
        with contextlib.suppress(Exception):       # the client is already removed
            self._client.run_javascript(f"if (window.awTerm) {{ {code} }}")


class _TabBase:
    """A tab with a readable caption. The key (`s:<session id>`, `a:<n>`) is not the caption: `ui.tab(label="")`, the
    visible one is `aw-tab-title`. The session ID is only in the tooltip and in "Processes"."""

    def __init__(self, key: str, title: str, icon: str, tooltip: str, tabs: ui.tabs, panels: ui.tab_panels,
                 on_close: Callable, *, on_rename: Callable | None = None, on_move: Callable | None = None,
                 move_label: str = "", menu: bool = True, sign_mark: str | None = None) -> None:
        self.key = key
        self.on_close = on_close
        self.place = "center"
        self.move_item: ui.menu_item | None = None
        with tabs:
            with ui.tab(key, label="").props("no-caps") as self.tab:
                ui.icon(icon).classes("text-base")
                self.title_label = ui.label(title).classes("aw-tab-title").mark("tab-title")
                self.sign = agent_sign(sign_mark) if sign_mark else None
                self.tip = ui.tooltip(tooltip)
                (theme.attrs(ui.icon("close").classes("aw-tab-x").props("role=button tabindex=0"),
                             {"aria-label": t("common.close_tab")}).mark("tab-close")
                 .on("click", lambda: self.on_close(self), js_handler="(e) => {e.stopPropagation(); emit()}"))
                if menu:        # in the centre EditorGroups builds the tab menu (shared items + Rename, Move)
                    with ui.context_menu():
                        rename = ui.menu_item(t("common.rename"),
                                              on_click=lambda: on_rename(self) if on_rename else None)
                        self.move_item = ui.menu_item(move_label or t("terminal.tab.move"),
                                                      on_click=lambda: on_move(self) if on_move else None)
                        ui.separator()
                        ui.menu_item(t("common.close"), on_click=lambda: self.on_close(self))
                        if on_rename is None:
                            rename.disable()
                        if on_move is None:
                            self.move_item.disable()
        if on_rename is not None:
            self.tab.on("dblclick", lambda: on_rename(self))
        with panels:
            with ui.tab_panel(self.tab).classes("aw-termpanel") as self.panel:
                pass

    @property
    def active_session(self) -> Session | None:
        return None

    def set_place(self, place: str) -> None:
        self.place = place
        if self.move_item is not None:
            next(iter(self.move_item.default_slot.children)).set_text(
                t("terminal.tab.open_center") if place == "bottom" else t("terminal.tab.move_bottom"))


def _tooltip(ctx_name: str, env_label: str, cwd: str, session: Session | None = None,
             task: ParallelTask | None = None) -> str:
    text = t("terminal.tab.tip", project=ctx_name, env=env_label, cwd=cwd)
    if session is not None:
        shell_text = f"{session.shell_label} · " if session.shell_label else ""
        text = t("terminal.tab.tip_session", title=session.title, shell=shell_text, env=env_label, project=ctx_name,
                 cwd=cwd, state=status_text(session), id=session.id)
        if session.all_permissions:
            text = t("terminal.tab.tip_all", tip=text)
    if task is not None:
        text = t("terminal.tab.tip_task", branch=task.branch, base=task.base, tip=text)
    if session is not None and session.agent_state in AGENT_STATE_TEXT:
        text = f"{state_text(session.agent_state)} · {text}"
    return text


class TerminalTab(_TabBase):
    def __init__(self, session: Session, project_name: str, tabs: ui.tabs, panels: ui.tab_panels,
                 on_close: Callable, dark: bool, *, on_rename: Callable | None = None,
                 on_move: Callable | None = None, place: str | None = None,
                 task: ParallelTask | None = None) -> None:
        self.session = session
        self.project_name = project_name
        self.task = task                    # parallel task whose folder the session runs in (fork icon, tooltip)
        icon = "call_split" if task is not None else "auto_awesome" if session.kind == "agent" else "terminal"
        super().__init__(f"s:{session.id}", session.title, icon, _tooltip(project_name, session.env_label,
                                                                          session.cwd, session, task),
                         tabs, panels, on_close, on_rename=on_rename, on_move=on_move,
                         menu=(place or session.place) == "bottom", sign_mark=f"agent-state:{session.id}")
        self.set_place(place or session.place)
        self._sign_state()
        with self.panel:
            self.view = TerminalView(session, dark)

    def remount(self, dark: bool) -> None:
        """A new view in the same panel (after a move between centre groups): the old one detaches and is deleted, the
        new one replays the session's output. Does not restart the session."""
        self.view.dispose()
        self.panel.clear()
        with self.panel:
            self.view = TerminalView(self.session, dark)

    def refresh(self) -> None:
        """Caption and tooltip from the session's actual state (rename, process end)."""
        s = self.session
        if self.title_label.text != s.title:
            self.title_label.set_text(s.title)
        self.tip.set_text(_tooltip(self.project_name, s.env_label, s.cwd, s, self.task))
        self._sign_state()

    def _sign_state(self) -> None:
        """The "waiting/finished" sign and the tab name for a screen reader (name · state sentence)."""
        state = self.session.agent_state
        if self.sign is not None:
            set_agent_sign(self.sign, state)
        label = f"{self.session.title} · {state_text(state)}" if state in AGENT_STATE_TEXT else None
        if self.tab.props.get("aria-label") != label:
            if label is None:
                self.tab.props.pop("aria-label", None)
            else:
                self.tab.props["aria-label"] = label
            self.tab.update()

    @property
    def active_session(self) -> Session | None:
        return self.session if self.session.active else None


class AgentTab(_TabBase):
    """The "New task" form: entering an instruction → starting the real agent. An empty instruction = an interactive
    session without an initial task. After the start the form is replaced by the same session's `TerminalTab` (dock)."""

    def __init__(self, ctx: ProjectContext, n: int, tabs: ui.tabs, panels: ui.tab_panels, on_close: Callable,
                 dark: bool, on_started: Callable[[AgentTab, Session], None]) -> None:
        self.ctx = ctx
        self.dark = dark
        self.on_started = on_started
        self.session: Session | None = None
        spec = agents.AGENTS[str(settings.get("agent.default"))]
        self.spec = spec
        super().__init__(f"a:{n}", t("terminal.agent_form.tab", n=n), "auto_awesome",
                         _tooltip(ctx.name, ctx.env.label, str(ctx.root)), tabs, panels, on_close, menu=False)
        with self.panel:
            with ui.column().classes("aw-agentform w-full gap-2") as self.form:
                with ui.row().classes("items-center gap-2 w-full"):
                    ui.label(t("terminal.agent_form.title", name=spec.name)).classes("aw-h2")
                    ui.label(ctx.env.label).classes("aw-chip")
                    ui.label(ctx.name).classes("aw-note aw-mono")
                self.task = theme.attrs(ui.textarea(placeholder=t("terminal.agent_form.placeholder"))
                                        .props("outlined dense autogrow input-class=aw-mono"),
                                        {"aria-label": t("terminal.agent_form.aria")}).classes("w-full aw-field")
                self.all_box: ui.checkbox | None = None
                if spec.all_permissions:
                    self.all_box = ui.checkbox(t("terminal.agent_form.all_permissions")).props("dense size=xs") \
                        .mark("agent-form-all")
                self.error = ui.label().classes("aw-banner aw-banner--warn w-full").props("role=alert")
                self.error.set_visibility(False)
                with ui.row().classes("items-center gap-2"):
                    self.start_btn = ui.button(t("terminal.agent_form.start"), icon="play_arrow", color=None,
                                               on_click=self.start).classes("aw-btn aw-btn--pri") \
                        .props("no-caps")
                    ui.label(t("terminal.agent_form.note")) \
                        .classes("aw-note")

    @property
    def active_session(self) -> Session | None:
        return self.session if self.session is not None and self.session.active else None

    async def start(self) -> None:
        self.start_btn.disable()
        self.error.set_visibility(False)
        env: Environment = self.ctx.env
        try:
            cwd, _home = manager.default_cwd(str(self.ctx.root), env, self.ctx.id)
            task = str(self.task.value or "")
            everything = self.all_box is not None and bool(self.all_box.value)
            launch = await run.io_bound(agents.build_launch, self.spec.id, env, cwd, task, proc.get_runner(),
                                        all_permissions=everything)
            session = await run.io_bound(
                manager.get().start, self.ctx.id, "agent", None, env.label, cwd, launch, self.spec.id,
                shell_label=self.spec.name, wait_for_size=manager.START_WAIT_S, all_permissions=everything)
        except agents.AgentMissing as exc:
            self.error.set_text(str(exc))
            self.error.set_visibility(True)
            self.start_btn.enable()
            return
        self.session = session
        self.form.set_visibility(False)
        self.on_started(self, session)         # the dock replaces the form with the session's tab (§18.5)
