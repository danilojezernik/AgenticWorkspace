"""The Chat tab: a chat with Claude Code from structured events (the `chat/` package).

The session lives in the manager (`chat.session`); the tab is only a view of it. On `chat.changed` it remembers the
dirty items, and a timer (`FLUSH_S`) draws each once per tick — fast streaming does not draw the same item several
times. The content of an expanded action line is built only on first open. Following the bottom, the "To the last
message" button, links in replies (the system browser, never an app window) and Ctrl+V with an image in the input are
handled by `assets/chat.js`. A pasted image is saved to the data folder (the terminal paste module, as in the
terminal) and goes with the message as an image block; the preview is a `data:` URL (no new web route, ARCHITECTURE
§8).
"""
from __future__ import annotations

import contextlib
import difflib
import json
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from html import escape
from pathlib import Path
from typing import Any

from nicegui import background_tasks, helpers, run, ui

from agenticworkspace import events
from agenticworkspace.chat import backend, history, links
from agenticworkspace.chat import session as chats
from agenticworkspace.chat.model import Item
from agenticworkspace.chat.session import ALL_MODE, PROJECT_NOTE, SESSION_NOTE, ChatSession
from agenticworkspace.core import images as img
from agenticworkspace.i18n import t, tn
from agenticworkspace.projects import fileops
from agenticworkspace.terminal import paste
from agenticworkspace.ui.components import browser, chat_context, theme, toast
from agenticworkspace.ui.components import chat_render as render
from agenticworkspace.ui.components.agent_sign import AGENT_STATE_TEXT, set_agent_sign, state_text
from agenticworkspace.ui.components.branch_menu import truncated_tooltip
from agenticworkspace.ui.components.chat_side import TICK_S, ChatSide, activity, clock, live
from agenticworkspace.ui.components.syntax import highlight_code
from agenticworkspace.ui.components.terminal_tab import _TabBase, link_url

FLUSH_S = 0.1               # batched drawing: at most one draw of an item per tick
RENDER_TAIL = 200          # a restored long chat: this many latest items are drawn, older ones on request
OUTPUT_LINES = 200          # an expanded line shows this many output lines, the rest behind "Show all"
DETAIL_MAX = 2000           # tool input on the permission card
PREVIEW_MAX = 20000         # preview of a write/edit on the permission card (scrolls in a frame)
NOTE_LINES = 5              # a longer command (lines or characters) gets a length note on the permission card
NOTE_CHARS = 300
_DETAIL_KEYS = ("command", "file_path", "notebook_path", "url", "query")

# pickers below the input: value → label key (translated when shown)
MODES = {"default": "setting.chat.mode.option.default", "acceptEdits": "setting.chat.mode.option.acceptEdits",
         "plan": "setting.chat.mode.option.plan"}
PICKER_MODES = {**MODES, ALL_MODE: "chat.mode.all"}     # the chat also offers "All permissions" (not a setting)
MODELS: dict[str | None, str] = {None: "chat.model.default", "fable": "chat.model.fable", "opus": "chat.model.opus",
                                 "sonnet": "chat.model.sonnet", "haiku": "chat.model.haiku"}
# effort (Claude Code `--effort`); Claude Code treats "very high" as "high" on models without it
EFFORTS: dict[str | None, str] = {None: "chat.effort.default", "low": "chat.effort.low", "medium": "chat.effort.medium",
                                  "high": "chat.effort.high", "xhigh": "chat.effort.xhigh", "max": "chat.effort.max"}
HINT = "chat.input.hint"
ASIDE_TIP = "chat.aside.tip"
DURING_TIP = "chat.during.tip"
# ↑/↓ in the input: to the server only when `cond` holds (otherwise a plain cursor move); `t` = the textarea. ↑ in
# an empty or unchanged recalled input with the cursor on the first line, ↓ on a recalled input with the cursor on
# the last line (multi-line recall: the cursor first moves through the lines, as in the Claude Code CLI)
RECALL_UP = (r"(t.value===''||t.value===t.dataset.awRecall)"
             r"&&!t.value.slice(0,t.selectionStart).includes('\n')")
RECALL_DOWN = (r"t.dataset.awRecall!==undefined&&t.value===t.dataset.awRecall"
               r"&&!t.value.slice(t.selectionEnd).includes('\n')")
_RECALL_JS = ("(e)=>{{const t=e.target;if(e.shiftKey||e.altKey||e.ctrlKey||e.metaKey||e.isComposing)return;"
              "if({cond}){{e.preventDefault();emit(t.value)}}}}")
# Pasted images in a message (limits in `chat.backend`); `assets/chat.js` shrinks them before upload.
IMAGE_MAX_BYTES = backend.IMAGE_MAX_BYTES
IMAGES_MAX = backend.IMAGES_MAX
CLEAR_COMMANDS = frozenset({"/clear", "/new"})     # as in Claude Code: a new context (the app, not Claude)
_BTW = re.compile(r"/btw(?:\s+|$)", re.IGNORECASE)


def btw_question(text: str) -> str | None:
    """`/btw <question>` in the input → the question (may be empty); other text → None."""
    text = text.strip()
    m = _BTW.match(text)
    return text[m.end():].strip() if m else None
TOO_LARGE = "chat.image.too_large_one"
TOO_MUCH = "chat.image.total_too_large"

# tool → icon of the action line (Material names, mapped to Lucide)
_ICON = {
    "Read": "description", "Edit": "edit", "MultiEdit": "edit", "NotebookEdit": "edit", "Write": "edit",
    "Bash": "terminal", "Grep": "search", "Glob": "search", "WebFetch": "public", "WebSearch": "public",
    "Task": "smart_toy", "Agent": "smart_toy", "TodoWrite": "playlist_add_check",
}
_EDIT_TOOLS = frozenset({"Edit", "MultiEdit", "Write", "NotebookEdit"})
# an action that started a background task (`Item.bg`): the outcome on the right of the line
BG_ROW = {"running": "chat.bg_row.running", "ok": "chat.bg_row.done",
          "error": "chat.bg_row.failed", "stopped": "chat.side.bg.stopped"}
# permission card after the decision: border colour and outcome icon (green once/in session, orange permanent, red
# denied)
PERM_TONE_ICON = {"ok": "check_circle", "project": "lock", "denied": "block"}
# a pasted image has a token at the cursor position in the text (like "[Image #1]" in Claude Code); the token of
# both languages is recognized (the prompt history keeps older ones too)
_TOKEN_WORDS = "(?:Slika|Image)"  # sl-ok: words of both catalogs (chat.image.token)
_TOKEN = re.compile(rf"\[{_TOKEN_WORDS} (\d+)\]")


def _mode_label(mode: str) -> str:
    """Label of the permission mode (an unknown mode → "Ask before acting")."""
    return t(PICKER_MODES.get(mode, MODES["default"]))


def tab_key(chat_id: str) -> str:
    """Key of a chat tab in the middle (the label is the chat title, not the key)."""
    return f"c:{chat_id}"


def permission_title(item: Item) -> str:
    """Title of the permission card. Always our own, in the interface language — the title from Claude Code
    (`ctx.title`) may be empty or in another language."""
    if item.tool == "Bash":
        return t("chat.permission.title.run")
    if item.tool == "Write":
        return t("chat.permission.title.write")
    if item.tool in _EDIT_TOOLS:
        return t("chat.permission.title.edit")
    if item.tool in ("WebFetch", "WebSearch"):
        return t("chat.permission.title.web")
    return t("chat.permission.title.tool", tool=item.tool)


def _detail_key(inp: dict) -> str | None:
    return next((k for k in _DETAIL_KEYS if isinstance(inp.get(k), str) and inp[k]), None)


def permission_detail(item: Item) -> str:
    """What exactly the tool will do: the command, path or URL; without these the whole input as JSON (shortened)."""
    inp = item.input or {}
    key = _detail_key(inp)
    if key is not None:
        return render.reveal_hidden(inp[key])
    text = json.dumps(inp, ensure_ascii=False, indent=2) if inp else ""
    return render.reveal_hidden(text if len(text) <= DETAIL_MAX else text[:DETAIL_MAX] + "…")


def permission_params(item: Item) -> str:
    """The other parameters of the call below the command or path (e.g. `dangerouslyDisableSandbox`): the whole call
    is approved, not only the command. The content of a write or edit is in the preview; without a command or path the
    whole input is already in `permission_detail`."""
    inp = item.input or {}
    key = _detail_key(inp)
    if key is None:
        return ""
    skip = {key} | (render.DETAIL_CONTENT if item.tool in _EDIT_TOOLS else set())
    text = render.params_text(inp, skip)
    return text if len(text) <= DETAIL_MAX else text[:DETAIL_MAX] + "\n" + tn("chat.truncated", len(text))


def permission_note(item: Item) -> str:
    """A note below a long command: the command frame scrolls, the part below the fold must not go unnoticed."""
    command = (item.input or {}).get("command")
    if not isinstance(command, str):
        return ""
    lines = len(command.splitlines())
    if lines <= NOTE_LINES and len(command) <= NOTE_CHARS:
        return ""
    return t("chat.permission.long_command", lines=lines, chars=len(command))


def _edit_lines(old: str, new: str) -> list[str]:
    """Diff lines of one edit (` ` stays, `-` removes, `+` adds), without unified diff headers."""
    diff = difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=10**6)
    return [line for line in diff if not line.startswith(("---", "+++", "@@"))]


def _preview_source(item: Item) -> str | list[list[str]] | None:
    """Preview content: the text of a write or the diff lines of every edit; another tool → None."""
    inp = item.input or {}
    if item.tool == "Write":
        return str(inp.get("content") or "")
    if item.tool == "NotebookEdit":
        return str(inp.get("new_source") or "")
    if item.tool == "Edit":
        return [_edit_lines(str(inp.get("old_string") or ""), str(inp.get("new_string") or ""))]
    if item.tool == "MultiEdit":
        return [_edit_lines(str(e.get("old_string") or ""), str(e.get("new_string") or ""))
                for e in inp.get("edits") or [] if isinstance(e, dict)]
    return None


def permission_preview(item: Item) -> str:
    """What the edit will write (the content of a write or the diff of an edit): the user does not approve blindly.
    Other → ""."""
    source = _preview_source(item)
    if source is None:
        return ""
    text = source if isinstance(source, str) else "\n…\n".join("\n".join(lines) for lines in source)
    text = text if len(text) <= PREVIEW_MAX else text[:PREVIEW_MAX] + "\n" + tn("chat.truncated", len(text))
    return render.reveal_hidden(text)


def permission_preview_html(item: Item) -> str:
    """`permission_preview` as highlighted HTML for `<pre>`: a write highlighted by the file extension, an edit as a
    diff (removed/added as in the Diff tab). Invisible characters are revealed BEFORE highlighting (highlighting does
    not hide them)."""
    source = _preview_source(item)
    if not source:
        return ""
    inp = item.input or {}
    path = str(inp.get("file_path") or "") if item.tool != "NotebookEdit" else ""
    if isinstance(source, str):
        text = render.reveal_hidden(source[:PREVIEW_MAX])
        lang = "" if path else "markdown" if inp.get("cell_type") == "markdown" else "python"
        body = render.code_html(text, path=path, lang=lang)
        more = "\n" + escape(tn("chat.truncated", len(source))) if len(source) > PREVIEW_MAX else ""
        return body + more
    return render.diff_html([[render.reveal_hidden(line) for line in lines] for lines in source], path, PREVIEW_MAX)


def permission_outcome(item: Item) -> str:
    if item.state == "allowed":
        if item.output == SESSION_NOTE:
            return t("chat.permission.allowed_session")
        return t("chat.permission.allowed_project") if item.output == PROJECT_NOTE else t("chat.permission.allowed")
    if item.state == "denied":
        return t("chat.permission.denied_reason", reason=item.output) if item.output else t("chat.permission.denied")
    return ""


HINT_RULE_MAX = 120     # characters of one rule in the "Always in this project" description
HINT_RULES_MAX = 5      # rules in the description; the rest only counted


def _quoted(values: Sequence[str]) -> str:
    """Values from the model's command in "…": invisible characters revealed, long ones shortened, too many only
    counted."""
    shown = []
    for v in values[:HINT_RULES_MAX]:
        v = render.reveal_hidden(v)
        shown.append(t("chat.permission.quoted", value=v[:HINT_RULE_MAX] + "…" if len(v) > HINT_RULE_MAX else v))
    more = " " + t("chat.permission.and_more", n=len(values) - HINT_RULES_MAX) if len(values) > HINT_RULES_MAX else ""
    return ", ".join(shown) + more


def still_asks(item: Item) -> str:
    """What "Always in this project" does not cover for a shell command (`chats.shell_rules`): parts that are not on the
    allow list, a script block `{ … }` Claude Code always asks about, and Bash loops, conditions and here-documents."""
    command = item.input.get("command")
    if item.tool not in chats.SHELL_TOOLS or not isinstance(command, str):
        return ""
    found = chats.shell_rules(command, item.tool)
    notes = []
    if found.asks:
        notes.append(t("chat.permission.still_asks", values=_quoted(found.asks)))
    if found.script_block:
        notes.append(t("chat.permission.script_block") if item.tool == "PowerShell"
                     else t("chat.permission.no_rule_for_loops"))
    return " ".join(notes)


def project_hint(rules: list[str], mode: str | None, asks: str = "") -> str:
    """Description of the "Always in this project" button: what is remembered (`ChatSession.project_remember`) and
    what will still ask (`still_asks`). The rule comes from the model's command: each in "…" (the content may have a
    comma)."""
    parts = []
    if rules:
        parts.append(t("chat.permission.remember_rules", rules=_quoted(rules)))
        if asks:
            parts.append(asks)
    if mode:
        parts.append(t("chat.permission.remember_mode", mode=t(MODES[mode]) if mode in MODES else mode))
    return " ".join(parts)


def also_text(n: int, *, project: bool) -> str:
    """Line of a pending card: how many other pending cards "Allow in this session" (and "Always in this project", if
    the card has the button) allows at once (`ChatSession.also_allows`)."""
    return tn("chat.permission.also.project" if project else "chat.permission.also.session", n)


def permission_tone(item: Item) -> str:
    """Colour of a decided card: "ok" (allowed once or in this session), "project" (a permanent rule in the project),
    "denied"; while waiting "" (the emphasis ring)."""
    if item.state == "allowed":
        return "project" if item.output == PROJECT_NOTE else "ok"
    return "denied" if item.state == "denied" else ""


def image_token(n: int) -> str:
    return t("chat.image.token", n=n)


def drop_token(text: str, n: int) -> str:
    """Text without the token of the removed image `n` (and the space after it)."""
    return re.sub(rf"\[{_TOKEN_WORDS} {n}\] ?", "", text)


def drop_tokens(text: str) -> str:
    """Text without any image tokens (an entry from history: the images are not attached again)."""
    return re.sub(rf" ?\[{_TOKEN_WORDS} \d+\]", "", text)


def recall_texts(texts: Sequence[str]) -> list[str]:
    """Entries for ↑/↓: without image tokens (the images are not attached again), without empty ones and without
    consecutive repeats."""
    out: list[str] = []
    for text in texts:
        clean = drop_tokens(text).strip()
        if clean and (not out or out[-1] != clean):
            out.append(clean)
    return out


def renumber_tokens(text: str, numbers: Sequence[int]) -> str:
    """Attachment tokens in order 1, 2, … (like the previews in the bubble): `numbers` = attachment numbers in order,
    the gap after a removed image closes. A token without an attachment stays as it is."""
    new = {old: i for i, old in enumerate(numbers, 1)}
    return _TOKEN.sub(lambda m: image_token(new[int(m[1])]) if int(m[1]) in new else m[0], text)


TRUST_OUTCOME = {"trusted": "chat.trust.trusted", "untrusted": "chat.trust.untrusted",
                 "canceled": "chat.trust.cancelled"}


def _thumb(path: Path, label: str, data: bytes | None = None, mark: str = "") -> None:
    """Preview of a pasted image (a `data:` URL; `data` = content the caller already has); a click or Enter enlarges
    it in a dialog. An image outside the pasted-images folder or already deleted (after 7 days) → a label instead of the
    image. Images are small (`assets/chat.js` shrinks them to ≤ 1 MB), so reading does not hold up the UI thread."""
    if data is None:
        own = paste.pasted_image(str(path))
        try:
            if own is not None and own.stat().st_size <= IMAGE_MAX_BYTES:
                data = own.read_bytes()
        except OSError:
            data = None
    kind = paste.image_kind(data) if data else None
    if data is None or kind is None:
        gone = theme.attrs(ui.element("div").classes("aw-chat-thumb aw-chat-thumb--gone"),
                           {"role": "img", "aria-label": t("chat.image.gone_aria", label=label)})
        with gone:
            ui.icon("image_not_supported")
            ui.tooltip(t("chat.image.gone_tip"))
        return
    mime = "image/jpeg" if kind == "jpg" else f"image/{kind}"
    src = img.data_url(data, mime)
    thumb = theme.attrs(ui.element("img").classes("aw-chat-thumb aw-chat-thumb--zoom"),
                        {"src": src, "alt": label, "title": t("chat.image.zoom_title", name=path.name),
                         "draggable": "false", "role": "button", "tabindex": "0",
                         "aria-label": t("chat.image.zoom_aria", label=label)})
    if mark:
        thumb.mark(mark)
    thumb.on("click", lambda: _zoom(src, label, path.name))
    thumb.on("keydown.enter", lambda: _zoom(src, label, path.name))
    thumb.on("keydown.space", lambda: _zoom(src, label, path.name), js_handler="(e)=>{e.preventDefault();emit()}")


async def _zoom(src: str, label: str, name: str) -> None:
    """The image at full size (at most up to the window edge) in a modal dialog; Esc, a click outside or "Close"
    closes it."""
    with ui.dialog() as dialog, ui.card().classes("aw-dialog aw-chat-zoom").mark("chat-zoom"):
        with ui.element("div").classes("aw-chat-zoom-head"):
            ui.label(label).classes("aw-h2")
            ui.label(name).classes("aw-chat-zoom-name")
            close = ui.button(icon="close", color=None, on_click=dialog.close) \
                .classes("aw-btn aw-btn--icon aw-chat-zoom-x").mark("chat-zoom-close")
            with theme.attrs(close, {"aria-label": t("common.close")}):
                ui.tooltip(t("settings.close_tooltip"))
        theme.attrs(ui.element("img").classes("aw-chat-zoom-img"), {"src": src, "alt": label, "draggable": "false"})
    await dialog                    # resolves also when deleted with its parent (a new draw, a closed tab)
    if not dialog.is_deleted:
        dialog.delete()


def _copy(text: str) -> None:
    ui.clipboard.write(text)
    toast.notify(t("chat.copied"))


def _code_box(body_html: str, classes: str) -> ui.html:
    """Highlighted code (HTML from `chat_render`, every text part escaped) in `<pre>`; the container class sets the
    font, wrapping and scrolling as for plain text in the same place."""
    return ui.html(f"<pre>{body_html}</pre>", sanitize=False).classes(f"{classes} aw-chat-codebox")


def tail_start(items: list[Item]) -> int:
    """Index of the first drawn item of a restored chat: the last `RENDER_TAIL`, aligned back to a user message (a
    reply and a group of reads are not split), but by at most `RENDER_TAIL` items: a long automatic reply without a new
    message is cut; 0 = all."""
    k = max(0, len(items) - RENDER_TAIL)
    if k == 0:
        return 0
    for i in range(k, max(0, k - RENDER_TAIL) - 1, -1):
        if items[i].kind == "user":
            return i
    return k


class ChatTab(_TabBase):
    """A middle tab for one chat (`ChatSession`). `on_diff(file_path)` opens the existing diff tab. `on_open(path,
    line)` opens a file a reply links to in the editor and says whether it took it (a file it does not take, and a tab
    without it, shows the file in Explorer)."""

    def __init__(self, chat: ChatSession, tabs: ui.tabs, panels: ui.tab_panels, on_close: Callable[[ChatTab], Any],
                 on_diff: Callable[[str], Awaitable[None]],
                 on_open: Callable[[str, int | None], Awaitable[bool]] | None = None) -> None:
        self.chat = chat
        self.on_diff = on_diff
        self.on_open = on_open
        self.links: dict[str, links.Target | None] = {}     # path candidates of the replies, checked on disk
        self._cands: dict[str, set[str]] = {}       # drawn reply → its path candidates (`render.md_html`)
        self._resolving = False                     # a disk check of candidates runs (one at a time)
        self._links_epoch = 0                       # grows when a reply ends: an older check may be out of date
        self._aside_seq = 0                         # grows with every side question and `/clear` (who owns the box)
        self._was_active = chat.active              # for the end of a reply (`refresh`)
        self._dirty: set[str] = set()
        self._rows: dict[str, ui.element] = {}
        self._open: set[str] = set()            # expanded lines (stay expanded on a redraw)
        self._full: set[str] = set()            # lines that show the whole output ("Show all")
        self._picked: dict[tuple[str, int], list[str]] = {}    # chosen options of questions (item, question)
        self._groups: dict[str, list[Item] | None] = {}       # leader of a group of reads → the group; member → None
        self._images: list[Path] = []               # pasted images of the next message
        self._image_n: dict[Path, int] = {}          # image → the number of its "[Image n]" token in the input
        self._att_n = 0                             # last attachment number of this message (not repeated)
        self._recall: list[str] = []                # ↑/↓: the project's prompt history entries, newest first
        self._recall_pos = -1                       # recalled entry (-1 = none)
        self._recalled: str | None = None           # text the input shows after a recall (until it changes)
        self._repaint = False                       # only the todo list changed (the strip, the line above the input)
        self._live_sig: object = ()                 # last drawn line above the input
        self._live_clock: ui.label | None = None
        self._live_since = 0.0
        self._ask_id: str | None = None             # a reply with its last paragraph emphasized (`_paint_ask`)
        self._also: dict[str, tuple[ui.label, bool]] = {}   # pending card → `also_text` line, the "Always" button
        self._primary: dict[str, ui.button] = {}    # waiting card → its main button (filled only on the first one)
        self._ctx_shown: object = ()                # last drawn context measurement (`_paint_context`)
        self._split = tail_start(chat.conv.items)    # items before it are older (drawn only on request)
        self._first = self._split                   # first drawn item
        self._disposed = False
        super().__init__(tab_key(chat.id), chat.title, "forum", self._tooltip(), tabs, panels, on_close,
                         menu=False, sign_mark=f"chat-state:{chat.id}")
        self.panel.classes("aw-chatpanel")
        with self.panel:
            self._build()
            self.side = ChatSide(chat, on_diff)        # the "Activity" strip right of the chat
            self._timer = ui.timer(FLUSH_S, self._flush)
            self._tick = ui.timer(TICK_S, self._on_tick)
        self._client = self.panel.client
        self._unsubscribe = [events.subscribe("chat.changed", self._on_changed),
                             events.subscribe("session.state", self._on_state)]
        self._client.on_delete(self.dispose)
        self._dirty.update(i.id for i in chat.conv.items)
        self._flush()
        self.refresh()
        if not helpers.is_user_simulation():
            ui.timer(0, self._attach_js, once=True)

    def _attach_js(self) -> None:
        url = json.dumps(self.image_upload.props["url"])
        self._js(f"window.awChat.follow({self.list.id}, {self.jump.id}); "
                 f"window.awChat.paste({self.input.id}, {url}, {IMAGE_MAX_BYTES})")

    # --- layout -----------------------------------------------------------------------------------------------------
    def _build(self) -> None:
        with ui.element("div").classes("aw-chat"):
            with ui.element("div").classes("aw-chat-view"):
                with theme.attrs(ui.element("div").classes("aw-chat-list").props("role=log"),
                                 {"aria-label": t("chat.tab.log_aria")}) as self.list:
                    with ui.element("div").classes("aw-chat-col") as self.col:
                        self.more_btn = ui.button(t("chat.tab.older"), color=None,
                                                  on_click=self._show_older) \
                            .classes("aw-btn aw-btn--ghost aw-chat-more").props("no-caps").mark("chat-older")
                        self.more_btn.set_visibility(self._split > 0)
                        self.older = ui.element("div").classes("aw-chat-older")
                        self._build_empty()
                # a DOM event from `assets/chat.js` (a plain element has no `$emit`): only its `uri` comes over
                self.list.on("aw_link", self._on_link, args=["uri"])
                self.jump = ui.button(t("chat.tab.jump"), icon="arrow_downward", color=None) \
                    .classes("aw-btn aw-chat-jump").props("no-caps").mark("chat-to-bottom")
                self.jump.on("click", js_handler=f"() => window.awChat.jump({self.list.id}, {self.jump.id})")
            with ui.element("div").classes("aw-chat-composer"):
                # what is happening now (reply, tool, waiting, background) — visible also without the "Activity" strip
                self.live = ui.element("div").classes("aw-chat-live").props("role=status").mark("chat-now")
                self.live.set_visibility(False)
                # side answer (/btw): does not go into the chat, ✕ closes it
                self.aside = theme.attrs(ui.element("div").classes("aw-chat-aside")
                                         .props("role=region aria-live=polite"),
                                         {"aria-label": t("chat.aside.aria")}).mark("chat-aside")
                self.aside.set_visibility(False)
                with ui.element("div").classes("aw-chat-box") as self.box:
                    self.atts = theme.attrs(ui.element("div").classes("aw-chat-atts").props("role=list"),
                                            {"aria-label": t("chat.image.attached_aria")})
                    self.atts.set_visibility(False)
                    self.input = theme.attrs(ui.textarea(placeholder=t("chat.input.placeholder"))
                                             .props("autogrow borderless dense rows=1"),
                                             {"aria-label": t("chat.input.aria")}) \
                        .classes("aw-chat-input").mark("chat-input")
                    self.input.on_value_change(self._on_typing)     # typing turns "Your turn" off
                    self.input.on("keydown.enter", self._on_enter,
                                  js_handler="(e)=>{if(!e.shiftKey&&!e.isComposing){e.preventDefault();"
                                             "emit(e.target.value)}}")
                    # ↑/↓ recall history entries only in an empty input or on an unchanged recalled entry;
                    # otherwise they move the cursor (the server does not even get the event)
                    self.input.on("keydown.up", lambda e: self._on_recall(e, 1),
                                  js_handler=_RECALL_JS.format(cond=RECALL_UP))
                    self.input.on("keydown.down", lambda e: self._on_recall(e, -1),
                                  js_handler=_RECALL_JS.format(cond=RECALL_DOWN))
                    with ui.element("div").classes("aw-chat-bar"):
                        self.mode_btn, _ = self._picker(_mode_label(self.chat.mode), "verified_user", PICKER_MODES,
                                                        "chat-mode", self._set_mode, t("chat.picker.mode"))
                        # a custom model name may be long: shortened with "…" in the button, full in the tooltip
                        model = t(MODELS[self.chat.model]) if self.chat.model in MODELS else self.chat.model or ""
                        self.model_btn, self.model_tip = self._picker(model, None, MODELS, "chat-model",
                                                                      self._set_model,
                                                                      t("chat.picker.model", model=model))
                        self.effort_btn, _ = self._picker(t(EFFORTS.get(self.chat.effort, EFFORTS[None])), None,
                                                          EFFORTS, "chat-effort", self._set_effort,
                                                          t("chat.picker.effort"))
                        # context usage after the last reply; the breakdown in the tooltip (`chat_context`)
                        with ui.element("div").classes("aw-chat-ctx").mark("chat-context") as self.ctx:
                            self.ctx_icon = ui.icon("warning").classes("aw-chat-ctx-ic") \
                                .props("aria-hidden=true").mark("chat-context-warning")
                            self.ctx_sr = ui.label(t(chat_context.WARN_SR)).classes("aw-sr-only")
                            self.ctx_text = ui.label("")
                            self.ctx_amount = ui.label("").classes("aw-chat-ctx-n")
                            self.ctx_tip = ui.tooltip("").classes("aw-tip-lines")
                        self.ctx.set_visibility(False)
                        hint = ui.label(t(HINT)).classes("aw-chat-hint")
                        truncated_tooltip(hint, t(HINT))
                        # during work both: Stop and Send (the message joins the running work); Send is always far right
                        self.stop_btn = ui.button(t("chat.tab.stop"), color=None, on_click=self.chat.stop) \
                            .classes("aw-btn aw-chat-send").props("no-caps").mark("chat-stop")
                        self.send_btn = ui.button(t("chat.tab.send"), color=None, on_click=self._on_send_click) \
                            .classes("aw-btn aw-btn--pri aw-chat-send").props("no-caps").mark("chat-send")
                # Ctrl+V with an image: `assets/chat.js` uploads the file to this element's URL (hidden by CSS, as
                # NiceGUI refuses an upload to an element with `visible=False`); the server picks name and folder
                self.image_upload = ui.upload(on_upload=self._on_image, auto_upload=True,
                                              max_file_size=IMAGE_MAX_BYTES, max_files=1) \
                    .classes("hidden").props("aria-hidden=true")

    def _build_empty(self) -> None:
        """An empty chat: before the first message the user picks the permission mode (the same as the picker below)."""
        self.start_btns: dict[str, ui.button] = {}
        with ui.element("div").classes("aw-chat-empty") as self.empty:
            ui.label(t("chat.tab.empty"))
            with theme.attrs(ui.element("div").classes("aw-empty-actions").props("role=group"),
                             {"aria-label": t("chat.picker.mode")}):
                for mode, key in PICKER_MODES.items():
                    self.start_btns[mode] = ui.button(t(key), color=None, on_click=lambda m=mode: self._set_mode(m)) \
                        .classes("aw-btn").props("no-caps").mark(f"chat-start:{mode}")
            self.start_note = ui.label(t("chat.mode.all_note")).props("role=status").mark("chat-start-note")

    def _paint_mode(self) -> None:
        """The picker and the buttons of an empty chat by the chat's mode; "All permissions" stands out with colour,
        icon and label for as long as it is on."""
        mode = self.chat.mode
        everything = mode == ALL_MODE
        self.mode_btn.set_text(_mode_label(mode))
        self.mode_btn.props(f"icon={'warning' if everything else 'verified_user'}")
        self.mode_btn.classes(add="aw-chat-pick--all" if everything else "",
                              remove="" if everything else "aw-chat-pick--all")
        for value, btn in self.start_btns.items():
            btn.props(f"aria-pressed={'true' if value == mode else 'false'}")
        self.start_note.set_visibility(everything)

    def _picker(self, label: str, icon: str | None, options: dict, mark: str, on_pick: Callable[[Any], Any],
                tip: str) -> tuple[ui.button, ui.tooltip]:
        btn = ui.button(label, icon=icon, color=None).classes("aw-btn aw-btn--ghost aw-chat-pick") \
            .props("no-caps icon-right=expand_more").mark(mark)
        with btn:
            tooltip = theme.menu_tip(tip)
            with ui.menu():
                for value, key in options.items():
                    ui.menu_item(t(key), on_click=lambda v=value: on_pick(v)).mark(f"{mark}:{value}")
        return btn, tooltip

    def _sign_state(self) -> str | None:
        """The tab sign: "waiting for you" on a decision and when it is the user's turn (before "finished"), otherwise
        the agent state."""
        return "waiting" if self.chat.waiting_user else self.chat.agent_state

    def _tooltip(self) -> str:
        text = t("chat.tab.tooltip", title=self.chat.title, cwd=self.chat.cwd)
        state = self._sign_state()
        if self.chat.active and state != "waiting":        # waiting for you instead of "running"
            text = f"{t('chat.side.reply_running')} · {text}"
        if state in AGENT_STATE_TEXT:
            text = f"{state_text(state)} · {text}"
        return text

    # --- state ------------------------------------------------------------------------------------------------------
    def refresh(self) -> None:
        """Title, tooltip, state sign and the Send/Stop button from the actual session state."""
        if self._disposed:
            return
        if self.chat.your_turn and (self.input.value or "").strip():
            self.chat.dismiss_turn()                # was typing already (during the reply): it is already their turn
        self.title_label.set_text(self.chat.title)
        self.tip.set_text(self._tooltip())
        if self.sign is not None:
            set_agent_sign(self.sign, self._sign_state())
        self._paint_mode()                          # also the mode from "Allow in this session"
        self.stop_btn.set_visibility(self.chat.active)
        # DESIGN §2 (one filled button per view): while a decision card waits, only its button is primary
        deciding = self.chat.agent_state == "waiting"
        self.send_btn.classes(add="" if deciding else "aw-btn--pri", remove="aw-btn--pri" if deciding else "")
        self.side.paint()
        self._live_paint()
        self._paint_ask()
        self._paint_context()
        active = self.chat.active
        if self._was_active and not active:
            # the reply ended: what was not on disk during it may be there now (a file the reply itself made)
            self.links = {cand: target for cand, target in self.links.items() if target is not None}
            self._links_epoch += 1
            self._resolve_links()
        self._was_active = active

    def _paint_context(self) -> None:
        """The label "Context N % · used/window" (from 80 % a warning colour and icon); hidden without a measurement."""
        u = self.chat.context
        if u == self._ctx_shown:
            return
        self._ctx_shown = u
        self.ctx.set_visibility(u is not None)
        if u is None:
            return
        warn = chat_context.warn(u)
        self.ctx_text.set_text(chat_context.percent(u))
        self.ctx_amount.set_text(f"· {chat_context.amount(u)}")
        self.ctx_tip.set_text(chat_context.tip(u))
        self.ctx_icon.set_visibility(warn)
        self.ctx_sr.set_visibility(warn)
        self.ctx.classes(add="aw-chat-ctx--warn" if warn else "", remove="" if warn else "aw-chat-ctx--warn")

    def _paint_ask(self) -> None:
        """The last paragraph of a reply that asks or gives an instruction (`render.asks_user`) is emphasized while this
        reply is the last in the chat and no new reply runs (also while typing; sending turns it off)."""
        items = self.chat.conv.items
        last = items[-1] if items else None
        want = last.id if (last is not None and last.kind == "text" and not self.chat.active
                           and render.asks_user(last.text)) else None
        if want == self._ask_id:
            return
        new = self._rows.get(want) if want else None
        if want is not None and new is None:
            return                                  # the reply is not drawn yet: on the next draw (`_flush`)
        old = self._rows.get(self._ask_id) if self._ask_id else None
        if old is not None:
            old.classes(remove="aw-chat-item--ask")
        if new is not None:
            new.classes(add="aw-chat-item--ask")
        self._ask_id = want

    def _live_paint(self) -> None:
        """The line above the input (`chat_side.live`); drawn again only when it changes."""
        line = live(activity(self.chat.conv.items, self.chat.tasks), self.chat.active, self.chat.turn_started,
                    self.chat.your_turn)
        if line == self._live_sig:
            return
        self._live_sig = line
        self._live_clock = None
        turn = line is not None and line.tone == "turn"
        self.live.classes(add="aw-chat-live--turn" if turn else "", remove="" if turn else "aw-chat-live--turn")
        self.box.classes(add="aw-chat-box--turn" if turn else "", remove="" if turn else "aw-chat-box--turn")
        self.live.clear()
        self.live.set_visibility(line is not None)
        if line is None:
            return
        with self.live:
            if line.icon:
                ui.icon(line.icon).classes("aw-chat-live-ic")
            else:
                ui.spinner(size="14px").props("aria-hidden=true")
            ui.label(line.text).classes("aw-chat-live-text")
            if line.target:
                ui.label(line.target).classes("aw-chat-live-tgt").props["title"] = line.target
            if line.extra:
                ui.label(f"· {line.extra}").classes("aw-chat-live-extra")
            if line.since:
                self._live_since = line.since
                self._live_clock = ui.label(clock(time.time() - line.since)).classes("aw-chat-live-time") \
                    .props("aria-hidden=true")

    def _on_tick(self) -> None:
        """Clocks (the strip, the line above the input) every second while a reply or a background task runs."""
        if self._disposed or not (self.chat.active or any(t.background and t.status == "running"
                                                           for t in self.chat.tasks)):
            return
        self.side.tick()
        if self._live_clock is not None and self._live_since and not self._live_clock.is_deleted:
            self._live_clock.set_text(clock(time.time() - self._live_since))

    def _on_state(self, session_id: str) -> None:
        if session_id == self.chat.id:
            self.refresh()

    def _on_changed(self, chat_id: str, items: list[str]) -> None:
        if chat_id == self.chat.id and not self._disposed:
            self._dirty.update(items)
            self._repaint = self._repaint or not items      # only the todo list

    # --- input ------------------------------------------------------------------------------------------------------
    def _on_typing(self, e) -> None:
        if self.chat.your_turn and (e.value or "").strip():
            self.chat.dismiss_turn()

    async def _on_enter(self, e) -> None:
        await self._send(e.args if isinstance(e.args, str) else self.input.value)

    async def _on_send_click(self) -> None:
        await self._send(self.input.value)

    async def _send(self, text: str | None) -> None:
        if (text or "").strip().lower() in CLEAR_COMMANDS and not self._images:
            await self._clear()
            return
        question = btw_question(text or "")
        if question is not None:
            await self._ask_aside(question)     # attached images stay for the next message
            return
        if not ((text or "").strip() or self._images):
            return
        if not self.chat.accepts:
            toast.notify(t("chat.tab.cannot_send"), "warning")
            return
        text = renumber_tokens(text or "", [self._image_n.get(p, 0) for p in self._images])
        sent = [str(p) for p in self._images]
        self.input.set_value("")
        self._recall_pos, self._recalled = -1, None
        self._clear_images()
        await self.chat.send(text or "", sent)

    # --- prompt history ---------------------------------------------------------------------------------------------
    def insert(self, text: str) -> None:
        """A history entry into the field (without image tokens): an empty field gets it, otherwise it goes below what
        is written."""
        text = drop_tokens(text).strip()
        if not text:
            return
        current = self.input.value or ""
        self._put(text if not current.strip() else f"{current.rstrip()}\n\n{text}", recalled=None)

    def focus_input(self) -> None:
        """The message input gets keyboard focus (a chat shown from the "Projects" view: typing without a click)."""
        if self._disposed:
            return
        with contextlib.suppress(Exception):       # the client is already removed
            self.input.run_method("focus")

    def _put(self, text: str, *, recalled: str | None) -> None:
        self._recalled = recalled
        self.input.set_value(text)
        # after the new value is drawn: cursor to the end, focus, the recall token for ↑/↓ in the browser
        self._js(f"window.awChat.settle({self.input.id}, {json.dumps(recalled)})")

    async def _on_recall(self, e, step: int) -> None:
        """↑ (`step` 1) an older entry of the project history, ↓ (-1) a newer one; after the newest an empty input."""
        value = e.args if isinstance(e.args, str) else (self.input.value or "")
        if self._images or (value and value != self._recalled):
            return                                  # with images or after the text changed, ↑/↓ move the cursor
        if not value:                               # a new recall: the list may have got new entries meanwhile
            if step < 0:
                return
            self._recall = recall_texts(await run.io_bound(history.recall, self.chat.project_id))
            self._recall_pos = -1
        pos = self._recall_pos + step
        if pos < 0:
            self._recall_pos = -1
            self._put("", recalled=None)
        elif pos < len(self._recall):
            self._recall_pos = pos
            self._put(self._recall[pos], recalled=self._recall[pos])

    async def _clear(self) -> None:
        """`/clear` in the input: a new context (a new Claude Code session); the message is not sent to Claude."""
        if self.chat.active:
            toast.notify(t("chat.clear.busy"), "warning")
            return
        if self.chat.asking:
            toast.notify(t("chat.clear.asking"), "warning")
            return
        if await self.chat.clear_context():
            self.input.set_value("")
            self.aside.set_visibility(False)        # the side answer is about the previous context
            self._aside_seq += 1                    # … also one whose paths are still being checked (`_ask_aside`)

    # --- side question (/btw) ---------------------------------------------------------------------------------------
    async def _ask_aside(self, question: str) -> None:
        """`/btw <question>`: the answer in a box above the input. What cannot go stays in the input (a notice)."""
        problem = self.chat.aside_problem(question)
        if problem:
            toast.notify(problem, "warning")
            return
        self.input.set_value("")
        self._recall_pos, self._recalled = -1, None
        self._aside_seq += 1
        self._paint_aside(question)
        try:
            answer = await self.chat.side_question(question)
        except backend.AsideError as exc:
            if not self._disposed:
                self._paint_aside(question, error=str(exc))
            return
        if self._disposed:
            return
        # The box is drawn once (a second draw would be read out again), so its paths are checked on disk first — also
        # those this tab remembers as "not there": they may be there by now. The check may take a while (a sleeping
        # disk); a `/clear` or a newer side question in that time owns the box.
        seq = self._aside_seq
        unknown = {cand for cand in render.path_candidates(answer) if self.links.get(cand) is None}
        if unknown:
            await self._check(unknown)
        if not self._disposed and seq == self._aside_seq:
            self._paint_aside(question, answer=answer)

    def _paint_aside(self, question: str, *, answer: str | None = None, error: str | None = None) -> None:
        """The side answer box: a spinner while waiting, then the answer (Markdown) or an error."""
        box = self.aside
        box.clear()
        if error is not None:
            box.classes(add="aw-chat-aside--err")
        else:
            box.classes(remove="aw-chat-aside--err")
        box.set_visibility(True)
        with box:
            with ui.element("div").classes("aw-chat-aside-head"):
                ui.icon("forum").classes("aw-chat-aside-ic").props("aria-hidden=true")
                with ui.label(t("chat.aside.title")).classes("aw-chat-aside-title"):
                    ui.tooltip(t(ASIDE_TIP))
                q = ui.label(question).classes("aw-chat-aside-q")
                q.props["title"] = question
                if answer is not None:
                    copy = ui.button(icon="content_copy", color=None, on_click=lambda text=answer: _copy(text)) \
                        .classes("aw-btn aw-btn--icon").mark("chat-aside-copy")
                    with theme.attrs(copy, {"aria-label": t("chat.aside.copy")}):
                        ui.tooltip(t("chat.aside.copy"))
                close = ui.button(icon="close", color=None, on_click=lambda: box.set_visibility(False)) \
                    .classes("aw-btn aw-btn--icon").mark("chat-aside-close")
                with theme.attrs(close, {"aria-label": t("chat.aside.close")}):
                    ui.tooltip(t("common.close"))
            with ui.element("div").classes("aw-chat-aside-body"):
                if error is not None:
                    with ui.element("div").classes("aw-chat-aside-msg").props("role=alert"):
                        ui.icon("error").classes("aw-chat-aside-err-ic")
                        ui.label(error)
                elif answer is None:
                    with ui.element("div").classes("aw-chat-aside-msg"):
                        ui.spinner(size="14px").props("aria-hidden=true")
                        ui.label(t("chat.aside.answering"))
                else:
                    self._text(answer)

    # --- pasted images ----------------------------------------------------------------------------------------------
    async def _on_image(self, e) -> None:
        """Ctrl+V with an image in the input: saves it to the data folder and attaches it to the next message."""
        if self._disposed:
            return
        size = e.file.size()
        problem = self._image_problem(size)
        if problem:
            toast.notify(problem, "warning")
            return
        data = await e.file.read()
        try:
            path = await run.io_bound(paste.save_image, data)
        except ValueError as exc:
            toast.notify(str(exc), "warning")
            return
        except OSError as exc:
            toast.notify(t("chat.image.save_failed"), "negative", caption=str(exc))
            return
        problem = "" if self._disposed else self._image_problem(size)   # another image may have come meanwhile
        if problem or self._disposed:              # tab closed or over the limit: no orphan on disk
            path.unlink(missing_ok=True)
            if problem:
                toast.notify(problem, "warning")
            return
        self._images.append(path)
        self._att_n += 1
        n = self._att_n
        self._image_n[path] = n
        # the token at the cursor on paste (`assets/chat.js`); the field reports it to the server as typing
        self._js(f"window.awChat.token({self.input.id}, {json.dumps(image_token(n) + ' ')})")
        with self.atts:
            chip = ui.element("div").classes("aw-chat-att").props("role=listitem").mark(f"chat-attachment:{n}")
            with chip:
                _thumb(path, t("chat.image.label", n=n), data, mark=f"chat-image:{n}")
                remove = ui.button(icon="close", color=None, on_click=lambda: self._remove_image(path, chip)) \
                    .classes("aw-btn aw-btn--icon aw-chat-att-x").mark(f"chat-remove-image:{n}")
                with theme.attrs(remove, {"aria-label": t("chat.image.remove_aria", n=n)}):
                    ui.tooltip(t("chat.image.remove"))
        self.atts.set_visibility(True)

    def _image_problem(self, size: int) -> str:
        """Why an image of size `size` cannot be attached; "" = it can."""
        if len(self._images) >= IMAGES_MAX:
            return tn("chat.image.too_many", IMAGES_MAX)
        if size > IMAGE_MAX_BYTES:
            return t(TOO_LARGE)
        total = size
        for p in self._images:
            with contextlib.suppress(OSError):
                total += p.stat().st_size
        return t(TOO_MUCH) if total > backend.IMAGES_TOTAL_MAX else ""

    def _remove_image(self, path: Path, chip: ui.element) -> None:
        """Removes an attachment and its token from the text; with no attachments the numbers start again at 1."""
        if path in self._images:
            self._images.remove(path)
            path.unlink(missing_ok=True)            # an unsent image: nobody needs it any more
        n = self._image_n.pop(path, None)
        if n is not None and self.input.value:
            self.input.set_value(drop_token(self.input.value, n))
        chip.delete()
        self.atts.set_visibility(bool(self._images))
        if not self._images:
            self._att_n = 0

    def _clear_images(self) -> None:
        """The attachments went with the message: the input no longer shows them (the files stay — the bubble shows
        them)."""
        self._images = []
        self._image_n = {}
        self._att_n = 0
        self.atts.clear()
        self.atts.set_visibility(False)

    async def _set_mode(self, mode: str) -> None:
        await self.chat.set_mode(mode)
        self._paint_mode()

    async def _set_model(self, model: str | None) -> None:
        self.model_btn.set_text(t(MODELS[model]))
        self.model_tip.set_text(t("chat.picker.model", model=t(MODELS[model])))
        await self.chat.set_model(model)

    async def _set_effort(self, effort: str | None) -> None:
        self.effort_btn.set_text(t(EFFORTS[effort]))
        await self.chat.set_effort(effort)

    async def _on_link(self, e) -> None:
        """A link in a reply (`assets/chat.js`): a web address (only http(s)) opens in the system browser, a path in
        the editor or in Explorer. The address of a path link carries only the candidate's text; the target comes from
        `links` — what this tab has checked on disk itself — so a forged address opens nothing."""
        uri = e.args.get("uri") if isinstance(e.args, dict) else None
        cand = render.link_candidate(uri)
        if cand is not None:
            target = self.links.get(cand)
            if target is not None:
                await self._open_path(cand, target)
            return
        url = link_url(uri)
        if url:
            await browser.open_url(url)

    async def _open_path(self, cand: str, target: links.Target) -> None:
        """Opens a checked target as it is now: a file in the editor when `on_open` takes it; a folder and every other
        file (outside the project, binary, too large) is shown in Explorer. Nothing is ever started."""
        now = await run.io_bound(links.recheck, target)
        if now is None:
            self.links[cand] = None
            self._dirty.update(item_id for item_id, cands in self._cands.items() if cand in cands)
            name = target.path.rpartition("\\")[2] or target.path       # the root of a drive has no name
            toast.notify(t("chat.link.gone", name=name), type="warning", caption=target.path)
            return
        if not now.is_dir and self.on_open is not None and await self.on_open(now.path, now.line):
            return
        try:
            await run.io_bound(fileops.reveal_path, now.path)
        except fileops.FileOpError as exc:
            toast.notify(str(exc), type="warning")
        except OSError as exc:
            toast.notify(t("tree.reveal_failed", error=exc.strerror or exc), type="negative")

    def _resolve_links(self) -> None:
        """Sends the path candidates of the drawn replies that are not checked yet to the disk check (one check at a
        time; what is drawn meanwhile goes in its next round)."""
        if self._resolving or self._disposed:
            return
        if any(cand not in self.links for cands in self._cands.values() for cand in cands):
            self._resolving = True
            background_tasks.create(self._resolve(), name="chat-links")

    async def _resolve(self) -> None:
        try:
            while not self._disposed:
                unknown = {cand for cands in self._cands.values() for cand in cands if cand not in self.links}
                if not unknown or not await self._check(unknown):
                    break
        finally:
            self._resolving = False

    async def _check(self, cands: set[str]) -> bool:
        """Checks path candidates on disk and keeps the answers in `links`; a reply in the list with a new target is
        drawn again by the next `_flush`. In a thread: a sleeping disk must not stop the interface. False = the app is
        shutting down."""
        epoch = self._links_epoch
        found = await run.io_bound(links.resolve, cands, self.chat.cwd)
        if found is None:
            return False
        if epoch != self._links_epoch:
            # a reply ended while the disk was read: "nothing there" may be out of date, it is asked again
            found = {cand: target for cand, target in found.items() if target is not None}
        self.links.update(found)
        hits = {cand for cand, target in found.items() if target is not None}
        self._dirty.update(item_id for item_id, drawn in self._cands.items() if drawn & hits)
        return True

    # --- drawing ----------------------------------------------------------------------------------------------------
    def _flush(self) -> None:
        """Draws the dirty items: a new one is added at the end, an existing one gets new content. A change of a read
        also draws the neighbouring reads (the group "Read N files" may grow or break up)."""
        if self._disposed or not (self._dirty or self._repaint):
            return
        dirty, self._dirty, self._repaint = self._dirty, set(), False
        items = self.chat.conv.items
        dirty |= self._read_neighbours(dirty, items)
        self._groups = {}
        for entry in render.group_reads(items):
            if isinstance(entry, list):
                self._groups[entry[0].id] = entry
                self._groups.update({i.id: None for i in entry[1:]})
        for n, item in enumerate(items):
            if item.id not in dirty or n < self._first:
                continue
            row = self._rows.get(item.id)
            if row is None:
                with self.older if n < self._split else self.col:
                    row = ui.element("div").classes("aw-chat-item").mark(f"chat-item:{item.id}")
                self._rows[item.id] = row
            else:
                row.clear()
            row.set_visibility(self._groups.get(item.id, ()) is not None)
            with row:
                self._render_item(item)
        self.empty.set_visibility(not items)
        self.side.paint()
        self._live_paint()
        self._paint_ask()
        self._paint_also()
        self._paint_primary()
        self._resolve_links()

    def _paint_primary(self) -> None:
        """DESIGN §2 (one filled button per view): of several waiting decision cards only the first one in the
        conversation has a filled main button; when it is decided, the next one gets it without being re-rendered
        (a typed denial reason stays)."""
        for item_id, btn in list(self._primary.items()):
            if btn.is_deleted:
                del self._primary[item_id]
        first = next((i.id for i in self.chat.conv.items if i.id in self._primary), None)
        for item_id, btn in self._primary.items():
            want = item_id == first
            if want != ("aw-btn--pri" in btn.classes):     # sl-ok: CSS class ("pri"); `_flush` runs often
                btn.classes(add="aw-btn--pri" if want else "", remove="" if want else "aw-btn--pri")

    def _paint_also(self) -> None:
        """The `also_text` line on pending cards. A new request of the same rule or a decision on another card changes
        it without redrawing the card (a typed denial reason stays); a decided card no longer has it."""
        for item_id, (label, project) in list(self._also.items()):
            if label.is_deleted:
                del self._also[item_id]
                continue
            n = self.chat.also_allows(item_id)
            label.set_text(also_text(n, project=project) if n else "")
            label.set_visibility(n > 0)

    def _show_older(self) -> None:
        """"Show older messages": draws all items before the window (above the existing ones)."""
        self._first = 0
        self.more_btn.set_visibility(False)
        self._dirty.update(i.id for i in self.chat.conv.items[:self._split])
        self._flush()

    @staticmethod
    def _read_neighbours(dirty: set[str], items: list[Item]) -> set[str]:
        out: set[str] = set()

        def is_read(n: int) -> bool:
            return 0 <= n < len(items) and items[n].kind == "action" and items[n].tool == "Read"

        for n, item in enumerate(items):
            if item.id in dirty and is_read(n):
                k = n - 1
                while is_read(k):
                    out.add(items[k].id)
                    k -= 1
                k = n + 1
                while is_read(k):
                    out.add(items[k].id)
                    k += 1
        return out

    def _render_item(self, item: Item) -> None:
        if item.id in self._groups and self._groups[item.id] is None:
            return                                  # member of a group of reads: its leader draws it
        items = self.chat.conv.items
        n = next((k for k, i in enumerate(items) if i is item), -1)
        if item.kind != "user" and n > 0 and items[n - 1].kind == "user":
            self._header(items[n - 1].at)
        if item.kind == "user":
            self._user(item)
        elif item.kind == "text":
            self._text(item.text, item.id)
        elif item.kind == "thinking":
            self._row(item.id, "more_horiz", t("chat.thinking"), "", None,
                      lambda: ui.label(item.text).classes("aw-chat-think"))
        elif item.kind == "action":
            group = self._groups.get(item.id)
            if group:
                self._read_group(item.id, group)
            else:
                self._action(item)
        elif item.kind == "permission":
            self._permission(item)
        elif item.kind == "question":
            self._question(item)
        elif item.kind == "trust":
            self._trust(item)
        elif item.kind == "note":
            err = item.state == "error"
            with ui.element("div").classes("aw-chat-note" + (" aw-chat-note--err" if err else "")) \
                    .props("role=alert" if err else "role=status"):
                ui.icon("error" if err else "info")
                ui.label(item.text)

    def _user(self, item: Item) -> None:
        """A user message: attached images, the text (optional) and below it the Copy button and the time."""
        paths = [p for p in (item.input or {}).get("images") or [] if isinstance(p, str)]
        with ui.element("div").classes("aw-chat-me"):
            if paths:
                with ui.element("div").classes("aw-chat-imgs"):
                    for n, p in enumerate(paths, 1):
                        _thumb(Path(p), t("chat.image.label", n=n), mark=f"chat-image:{item.id}:{n}")
            if item.text:
                ui.label(item.text).classes("aw-chat-bubble")
            with ui.element("div").classes("aw-chat-foot"):
                if item.text:
                    copy = ui.button(icon="content_copy", color=None, on_click=lambda text=item.text: _copy(text)) \
                        .classes("aw-btn aw-btn--icon").mark(f"chat-copy:{item.id}")
                    with theme.attrs(copy, {"aria-label": t("chat.copy_message")}):
                        ui.tooltip(t("chat.copy_message"))
                if item.at:
                    ui.label(item.at).classes("aw-chat-time")
                if (item.input or {}).get("mid_turn"):
                    ui.label(f"· {t('chat.during.label')}").classes("aw-chat-time").props["title"] = t(DURING_TIP)

    def _header(self, at: str) -> None:
        with ui.element("div").classes("aw-chat-who"):
            with ui.element("span").classes("aw-chat-av"):
                ui.icon("auto_awesome")
            ui.label("Claude").classes("aw-chat-name")
            if at:
                ui.label(at).classes("aw-chat-time")

    def _text(self, text: str, item_id: str | None = None) -> None:
        """Markdown of a reply. A path is a link once it is found on disk (`links`); the candidates of a reply in the
        list (`item_id`) are kept, so they get checked and the reply is drawn again with what was found."""
        seen: set[str] = set()
        with ui.element("div").classes("aw-chat-msg"):
            for kind, lang, part in render.split_blocks(text):
                if kind == "md":
                    # drawn on the server (render.md_html): raw HTML and images from a reply never reach the WebView
                    ui.html(render.md_html(part, self.links, seen), sanitize=False) \
                        .classes("nicegui-markdown aw-chat-md")
                else:
                    self._code(lang, part)
        if item_id is not None:
            self._cands[item_id] = seen

    def _code(self, lang: str, code: str) -> None:
        with ui.element("div").classes("aw-chat-code"):
            with ui.element("div").classes("aw-chat-code-head"):
                ui.label(lang or t("chat.code.lang_default")).classes("aw-chat-code-lang")
                copy = ui.button(icon="content_copy", color=None, on_click=lambda c=code: ui.clipboard.write(c)) \
                    .classes("aw-btn aw-btn--icon")
                with theme.attrs(copy, {"aria-label": t("chat.code.copy_aria")}):
                    ui.tooltip(t("chat.code.copy"))
            lines = highlight_code(lang, code)
            body = "\n".join(lines) if lines is not None else escape(code)
            ui.html(f"<pre>{body}</pre>", sanitize=False).classes("aw-chat-pre")

    # --- action lines -----------------------------------------------------------------------------------------------
    def _row(self, item_id: str, icon: str, verb: str, target: str, right: Callable[[], None] | None,
             body: Callable[[], None]) -> None:
        """An expandable 28 px line (icon, verb, target, outcome on the right); the content is built on first open."""
        opened = item_id in self._open
        with ui.element("div").classes("aw-chat-act"):
            head = ui.element("div").classes("aw-chat-act-head") \
                .props(f"role=button tabindex=0 aria-expanded={'true' if opened else 'false'}") \
                .mark(f"chat-action:{item_id}")
            with head:
                chev = ui.icon("chevron_right").classes("aw-chat-chev" + (" aw-chat-chev--open" if opened else ""))
                ui.icon(icon).classes("aw-chat-act-ic")
                ui.label(verb).classes("aw-chat-verb")
                if target:
                    ui.label(target).classes("aw-chat-tgt").props["title"] = target
                if right is not None:
                    with ui.element("div").classes("aw-chat-res"):
                        right()
            box = ui.element("div").classes("aw-chat-act-body")
            if opened:
                with box:
                    body()
            box.set_visibility(opened)

        def toggle() -> None:
            now = item_id not in self._open
            if now:
                self._open.add(item_id)
                if not box.default_slot.children:
                    with box:
                        body()
            else:
                self._open.discard(item_id)
            head.props(f"aria-expanded={'true' if now else 'false'}")
            chev.classes(add="aw-chat-chev--open") if now else chev.classes(remove="aw-chat-chev--open")
            box.set_visibility(now)

        head.on("click", toggle)
        head.on("keydown.enter", toggle)
        head.on("keydown.space", toggle, js_handler="(e)=>{e.preventDefault();emit()}")

    def _action(self, item: Item) -> None:
        verb, target = render.action_summary(item)

        def right() -> None:
            if item.state == "denied":           # the tool did not run: no +N −M and no "error"
                ui.label(render.outcome(item)).classes("aw-chat-out")
                theme.attrs(ui.icon("block").classes("aw-chat-mute"), {"aria-label": t("chat.permission.denied")})
                return
            failed = "error"
            if item.bg and item.state != failed:  # background task: its status, not the outcome of the start
                ui.label(t(BG_ROW[item.bg]) if item.bg in BG_ROW else item.bg) \
                    .classes("aw-chat-out" + (" aw-chat-out--err" if item.bg == failed else ""))
                if item.bg == "running":
                    theme.attrs(ui.spinner(size="14px"), {"aria-label": t("chat.bg_row.running_aria")})
                elif item.bg == "ok":
                    theme.attrs(ui.icon("check").classes("aw-chat-ok"), {"aria-label": t("chat.bg_row.done_aria")})
                return
            counts = render.edit_counts(item)
            if counts is not None:
                if counts[0]:
                    ui.label(f"+{counts[0]}").classes("aw-chat-add")
                if counts[1]:
                    ui.label(f"−{counts[1]}").classes("aw-chat-del")
            if item.state == "running":
                theme.attrs(ui.spinner(size="14px"), {"aria-label": t("chat.side.running")})
                return
            text = render.outcome(item)
            if text:
                ui.label(text).classes("aw-chat-out" + (" aw-chat-out--err" if item.state == failed else ""))
            if item.state == "ok":
                theme.attrs(ui.icon("check").classes("aw-chat-ok"), {"aria-label": t("chat.action.success")})
            path = (item.input or {}).get("file_path")
            if item.tool in _EDIT_TOOLS and item.state == "ok" and isinstance(path, str) and path:
                (ui.label(t("chat.action.diff")).classes("aw-chat-link").props("role=link tabindex=0")
                 .mark(f"chat-diff:{item.id}")
                 .on("click", lambda p=path: self.on_diff(p), js_handler="(e)=>{e.stopPropagation();emit()}")
                 .on("keydown.enter", lambda p=path: self.on_diff(p),
                     js_handler="(e)=>{e.stopPropagation();emit()}"))

        self._row(item.id, _ICON.get(item.tool, "build"), verb, target, right, lambda: self._action_body(item))

    def _action_body(self, item: Item) -> None:
        inp = item.input or {}
        if item.tool in render.SHELL_LANG and isinstance(inp.get("command"), str):
            with ui.element("div").classes("aw-chat-cmd"):
                ui.label("$").classes("aw-chat-mute")
                _code_box(render.code_html(render.reveal_hidden(inp["command"]), lang=render.SHELL_LANG[item.tool]),
                          "aw-chat-cmd-text")                           # the button copies the original
                copy = ui.button(icon="content_copy", color=None,
                                 on_click=lambda c=inp["command"]: ui.clipboard.write(c)) \
                    .classes("aw-btn aw-btn--icon").mark(f"chat-copy-command:{item.id}")
                with theme.attrs(copy, {"aria-label": t("chat.action.copy_command")}):
                    ui.tooltip(t("chat.action.copy_command"))
        elif inp:
            ui.label(render.action_detail(inp)).classes("aw-chat-out-text")
        if item.output:
            self._output(item)

    def _output(self, item: Item) -> None:
        lines = item.output.splitlines()
        full = item.id in self._full or len(lines) <= OUTPUT_LINES
        shown = item.output if full else "\n".join(lines[:OUTPUT_LINES])
        path = (item.input or {}).get("file_path")
        read = render.read_html(shown, path) if item.tool == "Read" and isinstance(path, str) else None
        if read is not None:                    # a read file: line numbers + code highlighted by extension
            _code_box(read, "aw-chat-out-text")
        else:
            ui.label(shown).classes("aw-chat-out-text")
        if not full:
            def show_all() -> None:
                self._full.add(item.id)
                self._dirty.add(item.id)

            ui.button(tn("chat.action.show_all", len(lines)), color=None, on_click=show_all) \
                .classes("aw-btn aw-btn--ghost").props("no-caps").mark(f"chat-show-all:{item.id}")

    def _read_group(self, item_id: str, group: list[Item]) -> None:
        def body() -> None:
            for it in group:
                ui.label(render.action_summary(it)[1]).classes("aw-chat-out-text aw-chat-file")

        def right() -> None:
            theme.attrs(ui.icon("check").classes("aw-chat-ok"), {"aria-label": t("chat.action.success")})

        self._row(item_id, "description", t("chat.action.verb.read"), tn("common.files", len(group)), right, body)

    # --- permissions and questions ----------------------------------------------------------------------------------
    @staticmethod
    def _card(item: Item, classes: str, label: str, tone: str = "") -> ui.element:
        """A decision card; after the decision without the emphasis ring (`aw-chat-perm--done`), a permission with the
        outcome colour (`tone`, `permission_tone`)."""
        waiting = item.state == "pending"
        done = "" if waiting else " aw-chat-perm--done" + (f" aw-chat-perm--{tone}" if tone else "")
        card = theme.attrs(ui.element("div").classes(classes + done).props("role=group"),
                           {"aria-label": label}).mark(f"chat-card:{item.id}")
        if waiting:     # a colour circling the border (DESIGN §4.4a); decoration, hidden from screen readers
            with card:
                ui.html('<svg class="aw-chat-ring" aria-hidden="true"><rect pathLength="100"/></svg>',
                        sanitize=False).classes("aw-chat-ring-box")
        return card

    def _permission(self, item: Item) -> None:
        tone = permission_tone(item)
        with self._card(item, "aw-chat-perm", t("chat.permission.aria"), tone):
            with ui.element("div").classes("aw-chat-perm-title"):
                ui.icon("verified_user")
                ui.label(permission_title(item))
            detail = permission_detail(item)
            shell = render.SHELL_LANG.get(item.tool) if isinstance((item.input or {}).get("command"), str) else None
            if detail and shell:                # highlighted; invisible characters revealed in `permission_detail`
                _code_box(render.code_html(detail, lang=shell), "aw-chat-perm-cmd")
            elif detail:
                ui.label(detail).classes("aw-chat-perm-cmd")
            note = permission_note(item)
            if note:
                ui.label(note).classes("aw-chat-perm-out").mark(f"chat-long-command:{item.id}")
            params = permission_params(item)
            if params:
                ui.label(params).classes("aw-chat-perm-params").mark(f"chat-params:{item.id}")
            preview = permission_preview_html(item)
            if preview:
                _code_box(preview, "aw-chat-perm-cmd").mark(f"chat-preview:{item.id}")
            if item.state != "pending":
                with ui.element("div").classes("aw-chat-perm-res"):
                    if tone:
                        ui.icon(PERM_TONE_ICON[tone]).classes(f"aw-chat-perm-ic aw-chat-perm-ic--{tone}") \
                            .props("aria-hidden=true")
                    ui.label(permission_outcome(item)).classes("aw-chat-perm-out")
                return
            hint = project_hint(*self.chat.project_remember(item.id), still_asks(item))
            if hint:    # visible, not only as a tooltip: a permanent permission is decided by it
                ui.label(t("chat.permission.project_hint", hint=hint)).classes("aw-chat-perm-hint") \
                    .mark(f"chat-project-desc:{item.id}")
            also = ui.label("").classes("aw-chat-perm-hint").props("aria-live=polite") \
                .mark(f"chat-also:{item.id}")
            also.set_visibility(False)      # text and visibility: `_paint_also` at the end of the draw
            self._also[item.id] = (also, bool(hint))
            with ui.element("div").classes("aw-chat-perm-acts"):
                self._primary[item.id] = ui.button(
                    t("chat.permission.allow"), color=None,
                    on_click=lambda: self.chat.answer_permission(item.id, "allow")) \
                    .classes("aw-btn").props("no-caps").mark(f"chat-allow:{item.id}")    # fill: `_paint_primary`
                ui.button(t("chat.permission.allow_session"), color=None,
                          on_click=lambda: self.chat.answer_permission(item.id, "session")) \
                    .classes("aw-btn").props("no-caps").mark(f"chat-session:{item.id}")
                if hint:    # only in a trusted folder with a narrow rule or with an auto-edit suggestion
                    always = ui.button(t("chat.permission.allow_project"), color=None,
                                       on_click=lambda: self.chat.answer_permission(item.id, "project")) \
                        .classes("aw-btn").props("no-caps").mark(f"chat-project:{item.id}")
                    always.props["aria-description"] = hint     # not through the props string: a rule may contain `"`
                deny = ui.button(t("chat.permission.deny_more"), color=None).classes("aw-btn aw-btn--ghost") \
                    .props("no-caps").mark(f"chat-deny:{item.id}")
                ui.element("div").classes("aw-chat-gap")
                ui.label(t("chat.waiting_you")).classes("aw-chat-mute")
            with ui.element("div").classes("aw-chat-perm-acts") as reason_row:
                reason = ui.input(placeholder=t("chat.permission.reason")).props("dense outlined") \
                    .classes("aw-chat-reason").mark(f"chat-reason:{item.id}")

                def confirm() -> None:
                    self.chat.answer_permission(item.id, "deny", reason.value or "")

                reason.on("keydown.enter", confirm)
                ui.button(t("chat.permission.deny"), color=None, on_click=confirm).classes("aw-btn").props("no-caps") \
                    .mark(f"chat-deny-confirm:{item.id}")
            reason_row.set_visibility(False)

            def show_reason() -> None:
                reason_row.set_visibility(True)
                if not helpers.is_user_simulation():
                    reason.run_method("focus")

            deny.on("click", show_reason)

    def _trust(self, item: Item) -> None:
        """"Do you trust this folder?" before the first Claude Code start in a folder neither the app nor Claude Code
        trusts."""
        with self._card(item, "aw-chat-perm", t("chat.trust.aria")):
            with ui.element("div").classes("aw-chat-perm-title"):
                ui.icon("folder")
                ui.label(t("chat.trust.title"))
            ui.label(render.reveal_hidden(item.text)).classes("aw-chat-perm-cmd")
            if item.state != "pending":
                ui.label(t(TRUST_OUTCOME[item.state]) if item.state in TRUST_OUTCOME else "") \
                    .classes("aw-chat-perm-out")
                return
            ui.label(t("chat.trust.explain")).classes("aw-chat-perm-out")
            with ui.element("div").classes("aw-chat-perm-acts"):
                self._primary[item.id] = ui.button(
                    t("chat.trust.trust"), color=None, on_click=lambda: self.chat.answer_trust(item.id, True)) \
                    .classes("aw-btn").props("no-caps").mark(f"chat-trust:{item.id}")    # fill: `_paint_primary`
                ui.button(t("chat.trust.dont"), color=None, on_click=lambda: self.chat.answer_trust(item.id, False)) \
                    .classes("aw-btn").props("no-caps").mark(f"chat-distrust:{item.id}")
                ui.element("div").classes("aw-chat-gap")
                ui.label(t("chat.waiting_you")).classes("aw-chat-mute")

    def _question(self, item: Item) -> None:
        questions = [q for q in (item.input or {}).get("questions") or [] if isinstance(q, dict)]
        answers = (item.input or {}).get("answers") or {}
        waiting = item.state == "pending"
        others: list[ui.input] = []
        with self._card(item, "aw-chat-perm aw-chat-ask", t("chat.question.aria")):
            with ui.element("div").classes("aw-chat-perm-title"):
                ui.icon("info")
                ui.label(t("chat.question.title"))
            for qi, q in enumerate(questions):
                text = str(q.get("question") or "")
                with ui.element("div").classes("aw-chat-q"):
                    if q.get("header"):
                        ui.label(str(q["header"])).classes("aw-tag")
                    ui.label(text).classes("aw-chat-q-text")
                if not waiting:
                    ui.label(str(answers.get(text) or t("chat.question.no_answer"))).classes("aw-chat-perm-out")
                    continue
                options = [o for o in q.get("options") or [] if isinstance(o, dict)]
                paints: list[Callable[[], None]] = []
                with ui.element("div").classes("aw-chat-perm-acts aw-chat-opts"):
                    for oi, opt in enumerate(options):
                        self._option(item.id, qi, oi, str(opt.get("label") or ""), str(opt.get("description") or ""),
                                     bool(q.get("multiSelect")), paints)
                others.append(ui.input(placeholder=t("chat.question.other")).props("dense outlined")
                              .classes("aw-chat-reason")
                              .mark(f"chat-other:{item.id}:{qi}"))
            if not waiting:
                return

            def submit() -> None:
                out = {}
                for qi, q in enumerate(questions):
                    other = (others[qi].value or "").strip()
                    out[str(q.get("question") or "")] = other or ", ".join(self._picked.get((item.id, qi), []))
                self.chat.answer_question(item.id, out)

            with ui.element("div").classes("aw-chat-perm-acts"):
                self._primary[item.id] = ui.button(t("chat.question.answer"), color=None, on_click=submit) \
                    .classes("aw-btn").props("no-caps").mark(f"chat-answer:{item.id}")  # fill: `_paint_primary`

    def _option(self, item_id: str, qi: int, oi: int, label: str, description: str, multi: bool,
                paints: list[Callable[[], None]]) -> None:
        """An option button; `paints` are the paint functions of all options of the same question (a single choice
        clears the others)."""
        picked = self._picked.setdefault((item_id, qi), [])
        btn = ui.button(label, color=None).classes("aw-btn aw-chat-opt").props("no-caps") \
            .mark(f"chat-option:{item_id}:{qi}:{oi}")
        if description:
            with btn:
                ui.tooltip(description)

        def paint() -> None:
            on = label in picked
            btn.props(f"aria-pressed={'true' if on else 'false'}")
            btn.classes(add="aw-chat-opt--on") if on else btn.classes(remove="aw-chat-opt--on")

        def pick() -> None:
            if label in picked:
                picked.remove(label)
            elif multi:
                picked.append(label)
            else:
                picked[:] = [label]
            for p in paints:
                p()

        btn.on("click", pick)
        paints.append(paint)
        paint()

    def remount(self) -> None:
        """The tab moved to another group: the browser draws a new DOM, following the bottom and pasting images hook up
        again."""
        url = json.dumps(self.image_upload.props["url"])
        self._js(f"setTimeout(() => {{ window.awChat.follow({self.list.id}, {self.jump.id}); "
                 f"window.awChat.paste({self.input.id}, {url}, {IMAGE_MAX_BYTES}); }}, 200)")

    # --- end of the view --------------------------------------------------------------------------------------------
    def dispose(self) -> None:
        """Unsubscribes the events and stops the timer. It does NOT end the chat (it lives in the manager)."""
        if self._disposed:
            return
        self._disposed = True
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._timer.cancel()
        self._tick.cancel()
        for path in self._images:                   # unsent images (screenshots) do not wait 7 days
            path.unlink(missing_ok=True)
        self._images = []

    def _js(self, code: str) -> None:
        if self._disposed:
            return
        with contextlib.suppress(Exception):       # the client is already removed
            self._client.run_javascript(f"if (window.awChat) {{ {code} }}")
