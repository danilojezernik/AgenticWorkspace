"""TerminalView (ARCHITECTURE §18.3): size → PTY, replay, input closed during the replay."""
import inspect
import json
import re
from importlib.resources import files
from pathlib import Path

import pytest
from nicegui import Client, ui
from nicegui import events as ng_events
from nicegui.elements.xterm.xterm import Xterm
from nicegui.testing import User

from agenticworkspace import events, paths, settings
from agenticworkspace.terminal import manager, paste
from agenticworkspace.terminal.manager import Launch
from agenticworkspace.ui.components import terminal_tab, theme
from agenticworkspace.ui.components.terminal_tab import TerminalView
from conftest import wait_until, wait_until_sync
from test_terminal import FakePty


class EndedPty(FakePty):
    """After the end returns the code at once, so the reader thread does not wait for it."""

    def exit_code(self):
        return 0 if self.ended else None


@pytest.fixture
def session(tmp_path):
    manager.get().use_factory(EndedPty)
    s = manager.get().start(1, "terminal", None, "Windows", str(tmp_path), Launch(["lupina"], str(tmp_path), {}))
    yield s
    s.terminate()                      # the reader thread records the end before the test's db is replaced
    wait_until_sync(lambda: not s.active)
    events._handlers.pop("settings.changed", None)     # this test's views do not unsubscribe by themselves (no browser)


def _page(session) -> list[TerminalView]:
    views: list[TerminalView] = []

    @ui.page("/view")
    def view() -> None:
        theme.apply_theme()
        views.append(TerminalView(session, dark=True))

    return views


def _input(view: TerminalView, data: str) -> None:
    """A "data" event as xterm emits it (through the element's listeners)."""
    args = ng_events.GenericEventArguments(sender=view.xterm, client=view.xterm.client, args=data)
    for listener in list(view.xterm._event_listeners.values()):
        if listener.type == "data":
            listener.handler(args)


def _resizi(session) -> list:
    return [z for z in session._pty.written if isinstance(z, tuple)]


async def test_apply_size_sends_size_to_pty(user: User, session) -> None:
    views = _page(session)
    await user.open("/view")
    view = views[0]
    view.apply_size(0, 0)                                  # hidden or unmeasured view
    assert _resizi(session) == [] and session.size is None
    view.apply_size(40, 120)
    assert _resizi(session) == [("resize", 40, 120)] and session.size == (40, 120)
    view.apply_size(40, 120)                               # the same size is not sent twice
    assert _resizi(session) == [("resize", 40, 120)]


async def test_resize_event_goes_through_apply_size(user: User, session) -> None:
    views = _page(session)
    await user.open("/view")
    xterm = views[0].xterm
    args = ng_events.GenericEventArguments(sender=xterm, client=xterm.client, args={"cols": 132, "rows": 43})
    for listener in list(xterm._event_listeners.values()):
        if listener.type == "resize":
            listener.handler(args)
    assert _resizi(session) == [("resize", 43, 132)]          # always (rows, cols)


async def test_input_closed_during_replay(user: User, session) -> None:
    views = _page(session)
    await user.open("/view")
    view = views[0]
    assert view.replaying is False                         # empty session: the replay finishes at once
    view.replaying = True
    _input(view, "\x1b[?1;2c")                              # e.g. xterm's reply to an old query
    assert session._pty.written == []
    view._end_replay()
    _input(view, "dir\r")
    assert session._pty.written == ["dir\r"]


async def test_new_view_shows_output_so_far(user: User, session, monkeypatch) -> None:
    written: list[tuple[int, str]] = []
    monkeypatch.setattr(Xterm, "write", lambda self, data: written.append((self.id, data)))
    session._append("PS C:\\projekt> echo zdravo\r\nzdravo\r\n")
    views = _page(session)
    await user.open("/view")
    first = views[0]
    assert written == [(first.xterm.id, "PS C:\\projekt> echo zdravo\r\nzdravo\r\n")]
    session._append("nova vrstica\r\n")
    await wait_until(lambda: len(written) == 2)
    assert written[1] == (first.xterm.id, "nova vrstica\r\n")     # polling continues from the offset reached
    first.dispose()
    await user.open("/view")                             # same session, new view: all kept output, no new session
    second = views[1]
    assert written[-1] == (second.xterm.id, "PS C:\\projekt> echo zdravo\r\nzdravo\r\nnova vrstica\r\n")
    assert len(manager.get().for_project(1)) == 1 and session.active


async def test_dispose_stops_view_and_keeps_session(user: User, session, monkeypatch) -> None:
    written: list[str] = []
    monkeypatch.setattr(Xterm, "write", lambda self, data: written.append(data))
    views = _page(session)
    await user.open("/view")
    view = views[0]
    view.dispose()
    session._append("po odklopu\r\n")
    _input(view, "x")
    await user.should_see("Seja teče")
    assert written == [] and session._pty.written == [] and session.active


async def test_scrollback_and_font_from_settings(user: User, session) -> None:
    settings.set("terminal.scrollback", 2000)
    settings.set("terminal.font_size", 16)
    options = terminal_tab.xterm_options(True)
    assert options["scrollback"] == 2000 and options["fontSize"] == 16
    views = _page(session)
    await user.open("/view")
    await user.should_see("Na dno")
    calls: list[int] = []
    views[0].set_font_size = calls.append               # type: ignore[method-assign]
    views[0]._on_setting(key="ui.theme")
    settings.set("terminal.font_size", 18)
    views[0]._on_setting(key="terminal.font_size")
    assert calls == [18]


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _paste(view: TerminalView, data: bytes) -> object:
    """Like the client on Ctrl+V with an image: the file goes through the view's hidden upload element."""
    return view.image_upload.handle_uploads([ui.upload.SmallFileUpload(name="image.png", content_type="image/png",
                                                                       _data=data)])


async def test_pasted_image_saved_and_path_pasted(user: User, session, monkeypatch) -> None:
    views = _page(session)
    await user.open("/view")
    view = views[0]
    calls: list[str] = []
    monkeypatch.setattr(view, "_js", calls.append)
    await _paste(view, PNG)
    await wait_until(lambda: calls)
    images = list((paths.data_dir() / "pasted-images").glob("image-*.png"))
    assert len(images) == 1 and images[0].read_bytes() == PNG
    assert calls == [f"window.awTerm.paste({view.xterm.id}, {json.dumps(str(images[0]))})"]
    assert session._pty.written == []                        # the path goes through xterm (paste), not around it


async def test_paste_without_image_notifies_and_does_not_paste(user: User, session, monkeypatch) -> None:
    views = _page(session)
    await user.open("/view")
    view = views[0]
    calls: list[str] = []
    notices: list[tuple] = []
    monkeypatch.setattr(view, "_js", calls.append)
    monkeypatch.setattr(terminal_tab.toast, "notify", lambda msg, type="info", **kw: notices.append((msg, type)))
    await _paste(view, b"<svg/>")
    await wait_until(lambda: notices)
    assert notices == [("Na odložišču ni slike v zapisu PNG, JPEG, GIF ali WebP.", "warning")]
    assert calls == [] and not (paths.data_dir() / "pasted-images").exists()


def _notices(monkeypatch) -> list[tuple]:
    notices: list[tuple] = []
    monkeypatch.setattr(terminal_tab.toast, "notify", lambda msg, type="info", **kw: notices.append((msg, type)))
    return notices


async def test_after_disconnect_image_not_pasted_and_notifies(user: User, session, monkeypatch) -> None:
    views = _page(session)
    await user.open("/view")
    view = views[0]
    calls: list[str] = []
    monkeypatch.setattr(view, "_js", calls.append)
    notices = _notices(monkeypatch)
    view.dispose()
    await _paste(view, PNG)
    await wait_until(lambda: notices)
    assert calls == [f"window.awTerm.detach({view.xterm.id})"]          # only a disconnect, no paste
    assert notices == [("Slika ni prilepljena — terminal je bil zaprt.", "warning")]
    assert not (paths.data_dir() / "pasted-images").exists()


async def test_image_saved_after_view_closed_is_deleted(user: User, session, monkeypatch) -> None:
    views = _page(session)
    await user.open("/view")
    view = views[0]
    calls: list[str] = []
    monkeypatch.setattr(view, "_js", calls.append)
    notices = _notices(monkeypatch)
    save = paste.save_image

    def save_and_close(data: bytes):                      # the view closes while saving (e.g. tab closed)
        path = save(data)
        view._disposed = True
        return path

    monkeypatch.setattr(paste, "save_image", save_and_close)
    await _paste(view, PNG)
    await wait_until(lambda: notices)
    assert calls == [] and notices == [("Slika ni prilepljena — terminal je bil zaprt.", "warning")]
    assert list((paths.data_dir() / "pasted-images").iterdir()) == []      # no orphan on disk


async def test_client_gets_image_address(user: User, session) -> None:
    views = _page(session)
    await user.open("/view")
    view = views[0]
    options = view.attach_options()
    assert options["uploadUrl"] == view.image_upload.props["url"]
    assert options["uploadUrl"].endswith(f"/upload/{view.image_upload.id}")
    assert "hidden" in view.image_upload.classes and view.image_upload.visible   # hidden by CSS: the upload works
    assert view.image_upload.props["max-file-size"] == paste.MAX_IMAGE_BYTES
    assert view.image_upload.props["max-files"] == 1


def _window_drop(monkeypatch, *files: str) -> list[str]:
    """Like NiceGUI in window mode: an `app.native` "drop" event with full paths (pywebviewFullPath)."""
    calls: list[str] = []
    monkeypatch.setattr(Client, "run_javascript", lambda self, code, **kw: calls.append(code))
    terminal_tab.on_native_drop(ng_events.NativeEventArguments(type="drop", args={"files": list(files)}))
    return calls


async def test_window_drop_passes_path_to_page(user: User, session, monkeypatch) -> None:
    _page(session)
    await user.open("/view")
    calls = _window_drop(monkeypatch, r"C:\x\a.png", r"C:\x\b c.txt")
    text = json.dumps(paste.paste_text([r"C:\x\a.png", r"C:\x\b c.txt"]))
    # only connected pages; file names match paths to the right drop (two quick drops on different terminals)
    assert calls == [f'window.awTerm && window.awTerm.dropText({text}, "", ["a.png", "b c.txt"])']


async def test_drop_without_path_or_unsafe_name_reports_reason(user: User, session, monkeypatch) -> None:
    _page(session)
    await user.open("/view")
    assert _window_drop(monkeypatch, "") == ['window.awTerm && window.awTerm.dropText("", "", [])']   # not on disk
    calls = _window_drop(monkeypatch, r"C:\x\$(calc).txt")
    assert len(calls) == 1 and calls[0].startswith('window.awTerm && window.awTerm.dropText("", "') \
        and "lupina" in calls[0] and calls[0].endswith(', ["$(calc).txt"])')
    assert _window_drop(monkeypatch) == []


async def _link_click(view: TerminalView, uri) -> None:
    """An "aw_link" event as `assets/terminal.js` emits it on a click on a link in the terminal."""
    args = ng_events.GenericEventArguments(sender=view.xterm, client=view.xterm.client, args={"uri": uri})
    for listener in list(view.xterm._event_listeners.values()):
        if listener.type == "aw_link":
            result = listener.handler(args)
            if inspect.isawaitable(result):
                await result


async def test_terminal_link_opens_in_browser(user: User, session, monkeypatch) -> None:
    views = _page(session)
    await user.open("/view")
    opened: list[str] = []

    async def fake_open(url: str) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr(terminal_tab.browser, "open_url", fake_open)
    await _link_click(views[0], "http://localhost:3000")
    await _link_click(views[0], "HTTPS://example.com/a?b=1")
    # only http(s): anything else (even an OSC 8 link, which any program can write) does not open
    for unsafe in ("javascript:alert(1)", "file:///C:/Windows/system32/calc.exe", "about:blank", "http://",
                    "ms-settings:", "", None, 42, "http://x/" + "a" * 9000,
                    # invisible, bidi and control chars (DEL, C1, zero width, RLO, NBSP): the address is not what shows
                    "http://a.si/\x7f", "http://a.si/\x85", "http://a​.si/", "http://a.si/‮gpj.exe",
                    "http://a.si/ x", "http://a.si/ "):
        await _link_click(views[0], unsafe)
    assert opened == ["http://localhost:3000", "HTTPS://example.com/a?b=1"]


def test_window_reports_drop_to_app_without_own_listener() -> None:
    # NiceGUI in window mode listens to "drop" itself (pywebview DOM API) and prevents the default; a second listener
    # on the same `document` would handle every drop twice
    root = Path(str(files("agenticworkspace")))
    assert 'app.native.on("drop", terminal_tab.on_native_drop)' in (root / "app.py").read_text(encoding="utf-8")
    assert not (root / "file_drop.py").exists()
    assert "file_drop" not in (root / "window_process.py").read_text(encoding="utf-8")


def test_one_path_to_size() -> None:
    code = (Path(str(files("agenticworkspace"))) / "ui" / "components" / "terminal_tab.py").read_text(encoding="utf-8")
    assert "once=True" not in "".join(v for v in code.splitlines() if "_fit" in v)
    assert ".xterm.fit(" not in code
    assert len(re.findall(r"\.resize\(", code)) == 1       # only in apply_size
    assert code.split(".resize(")[0].rsplit("\n    def ", 1)[1].startswith("apply_size(")


def test_terminal_js_contract() -> None:
    js = (Path(str(files("agenticworkspace"))) / "assets" / "terminal.js").read_text(encoding="utf-8")
    for name in ("attach", "detach", "fit", "setFontSize", "setFontFamily", "setThemeAll", "setFontAll", "replay",
                "scrollToBottom", "focus"):
        assert re.search(rf"\b{name}: function", js), name
    # theme switch: open terminals get the palette AND the theme's code font (Islands has JetBrains Mono)
    dock = (Path(str(files("agenticworkspace"))) / "ui" / "components" / "terminal_dock.py").read_text(encoding="utf-8")
    set_dark = dock.split("    def set_dark(", 1)[1].split("\n    def ", 1)[0]
    assert "theme.code_font()" in set_dark and "setFontAll(" in set_dark and "setThemeAll(" in set_dark
    assert '$emit("aw_ready")' in js                       # without it a view in the real window never starts output
    assert "window.awLayout" in js and "watchWidth" in js and "aw_width" in js
    assert "ResizeObserver" in js and "proposeDimensions" in js and "document.fonts" in js
    assert "offsetParent === null" in js                   # a hidden terminal is not measured
    assert "attachCustomKeyEventHandler" in js and "contextmenu" in js
    # a clipboard image goes to the server (the view's hidden ui.upload), a dropped file gets its path from the window
    for name in ("paste", "dropText"):
        assert re.search(rf"\b{name}: function", js), name
    assert 'addEventListener("paste", onPaste, true)' in js and "uploadUrl" in js and "FormData" in js
    assert '"dragover"' in js and '"drop"' in js and "aw-term--drop" in js and "window.pywebview" in js
    assert re.search(r"\bdropText: function \(text, message, names\)", js)
    assert "navigator.clipboard.read()" in js              # right click: a clipboard image like Ctrl+V
    assert "drops.push(" in js and "sameNames(" in js       # every drop waits for its own paths
    assert '"aw-toast aw-toast--"' in js and 'position: "bottom-right"' in js    # like toast.notify (DESIGN §7)
    # NiceGUI prevents dropping elsewhere (native_mode: dragover on document); our own block would close the editor
    assert 'dropEffect = "none"' not in js and 'document.addEventListener("dragover"' not in js
    assert "http://" not in js and "https://" not in js    # no CDN
    src = Path(theme.__file__).read_text(encoding="utf-8")
    assert 'asset_url("terminal.js")' in src and 'asset_url("style.css")' in src
    # version in the path: after an update WebView does not take the old asset from its cache
    url = theme.asset_url("terminal.js")
    assert url.startswith("/assets/terminal.js?v=") and url != "/assets/terminal.js?v=0"
