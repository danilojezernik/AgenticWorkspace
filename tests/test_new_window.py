"""New windows from WebView2 (`new_window.py`): a `target=_blank` link or `window.open` (an HTML page preview is
foreign code) goes to the system browser only as an http(s) URL triggered by the user. pywebview itself hands every
URL to `webbrowser.open` (which calls `os.startfile` on Windows) — `search-ms:`, `file:` or a program path would
launch something."""
import sys
from types import SimpleNamespace

import pytest

from agenticworkspace import new_window


@pytest.mark.parametrize("uri", [
    "https://example.com/", "http://example.com/a?b=c#d", "HTTPS://EXAMPLE.COM",
    "http://127.0.0.1:8001/preview/zeton/o.html",         # a project subpage (a relative link in the preview)
])
def test_allowed_urls(uri: str) -> None:
    assert new_window.allowed(uri, True)


@pytest.mark.parametrize("uri", [
    "search-ms:query=x&crumb=location:\\\\strežnik\\mapa", "file:///C:/Windows/System32/calc.exe",
    "C:\\Windows\\notepad.exe", "ms-settings:", "mailto:a@example.com", "javascript:alert(1)", "about:blank",
    "", "https:", "https:///pot", "//example.com/", " https://example.com/",
    # `os.startfile` does not escape the browser's command line (`-url "%1"`): a quote would inject an argument
    'https://example.com/#" -osint -new-tab', "https://example.com/a b", "https://example.com/\x00",
    "https://example.com/<x>", "https://example.com/`", "https://example.com\\@zlo.si/", "https://primer.si/čšž",
])
def test_rejected_urls(uri: str) -> None:
    assert not new_window.allowed(uri, True)


def test_no_user_action_nothing() -> None:
    """A page that calls `window.open` by itself (on load, on a timer) must not open tabs in the browser."""
    assert not new_window.allowed("https://example.com/", False)


class FakeArgs:
    """`CoreWebView2NewWindowRequestedEventArgs` (pythonnet): `get_Uri()`, `IsUserInitiated`, `set_Handled()`."""

    def __init__(self, uri: str | None, by_user: bool | None = True) -> None:
        self.uri = uri
        self.by_user = by_user
        self.handled = None

    def get_Uri(self) -> str:
        if self.uri is None:
            raise RuntimeError("COM")
        return self.uri

    @property
    def IsUserInitiated(self) -> bool:
        if self.by_user is None:                   # older WebView2 or a changed wrapper
            raise AttributeError("IsUserInitiated")
        return self.by_user

    def set_Handled(self, value: bool) -> None:
        self.handled = value


class _Event:
    def __init__(self) -> None:
        self.handlers: list = []

    def __iadd__(self, f):
        self.handlers.append(f)
        return self


def _fake_edgechrome(monkeypatch, opened: list) -> type:
    """Like pywebview: the handler calls the module's `webbrowser.open`, `on_webview_ready` loads the first page."""
    module = SimpleNamespace(webbrowser=SimpleNamespace(open=lambda uri, *a, **k: opened.append(uri) or True))

    class EdgeChrome:
        loaded: list = []

        def on_new_window_request(self, sender, args) -> None:
            args.set_Handled(True)
            module.webbrowser.open(str(args.get_Uri()))

        def on_webview_ready(self, sender, args) -> None:
            EdgeChrome.loaded.append(sender)

    module.EdgeChrome = EdgeChrome
    monkeypatch.setitem(sys.modules, new_window.NewWindowPatch.MODULE, module)
    return EdgeChrome


def test_patch_passes_only_allowed_to_pywebview(monkeypatch) -> None:
    opened: list = []
    cls = _fake_edgechrome(monkeypatch, opened)
    assert new_window.NewWindowPatch().apply() is True
    edge = cls()
    requests = [FakeArgs("https://example.com/"), FakeArgs("search-ms:query=x"),
               FakeArgs("https://example.com/b", by_user=False), FakeArgs("https://example.com/c", None),
               FakeArgs(None)]
    for args in requests:
        edge.on_new_window_request(object(), args)
    assert opened == ["https://example.com/"]
    assert all(a.handled is True for a in requests)          # WebView2 never opens its own window


def test_late_wrap_opens_nothing(monkeypatch) -> None:
    """A handler bound before wrapping (WebView2 faster than the `install` thread, another version) calls the
    original: the browser does not open it, because the wrapper did not approve the URL — closed, not open."""
    opened: list = []
    cls = _fake_edgechrome(monkeypatch, opened)
    bound = cls().on_new_window_request
    new_window.NewWindowPatch().apply()
    bound(object(), FakeArgs("https://example.com/"))
    assert opened == []


def test_external_protocols_canceled(monkeypatch) -> None:
    """`allow-popups` also lets the sandbox navigate to `search-ms:` …: WebView2 cancels it before asking."""
    cls = _fake_edgechrome(monkeypatch, [])
    new_window.NewWindowPatch().apply()
    event = _Event()
    sender = SimpleNamespace(CoreWebView2=SimpleNamespace(LaunchingExternalUriScheme=event))
    cls().on_webview_ready(sender, SimpleNamespace(IsSuccess=True))
    assert cls.loaded == [sender]                          # the first page loads as before
    args = SimpleNamespace(Uri="search-ms:query=x", Cancel=False)
    for f in event.handlers:
        f(sender.CoreWebView2, args)
    assert len(event.handlers) == 1 and args.Cancel is True


def test_old_webview2_without_event_loads_page(monkeypatch) -> None:
    cls = _fake_edgechrome(monkeypatch, [])
    new_window.NewWindowPatch().apply()
    sender = SimpleNamespace(CoreWebView2=SimpleNamespace())
    cls().on_webview_ready(sender, SimpleNamespace(IsSuccess=True))
    assert cls.loaded == [sender]


def test_patch_does_not_wrap_twice(monkeypatch) -> None:
    cls = _fake_edgechrome(monkeypatch, [])
    patch = new_window.NewWindowPatch()
    patch.apply()
    wrapped, ready = cls.on_new_window_request, cls.on_webview_ready
    assert patch.apply() is True
    assert cls.on_new_window_request is wrapped and cls.on_webview_ready is ready


def test_patch_without_edgechromium_does_not_raise(monkeypatch) -> None:
    """Another engine or another pywebview version: the window opens without the patch (pywebview does its own
    thing)."""
    monkeypatch.setitem(sys.modules, new_window.NewWindowPatch.MODULE, None)       # import raises ImportError
    assert new_window.NewWindowPatch().apply() is False
    monkeypatch.setitem(sys.modules, new_window.NewWindowPatch.MODULE, SimpleNamespace(EdgeChrome=object()))
    assert new_window.NewWindowPatch().apply() is False                            # no handler
