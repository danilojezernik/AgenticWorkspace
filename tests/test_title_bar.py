"""Own window title bar (`title_bar.py`, `window_process.py`): buttons — ☐ ✕ in the page's top bar."""
import re
import sys
from types import SimpleNamespace

from nicegui.testing import User

from agenticworkspace import new_window, os_notice, title_bar, window_process
from agenticworkspace.ui.components import theme
from conftest import wait_until


class _Event:
    def __init__(self) -> None:
        self.handlers = []

    def __iadd__(self, f):
        self.handlers.append(f)
        return self


class FakeWindow:
    def __init__(self) -> None:
        self.events = SimpleNamespace(resized=_Event(), closing=_Event())
        self.api: dict = {}
        self.js: list[str] = []
        self.calls: list[str] = []

    def expose(self, *functions) -> None:
        self.api.update({f.__name__: f for f in functions})

    def evaluate_js(self, js: str) -> None:
        self.js.append(js)

    def minimize(self) -> None:
        self.calls.append("minimize")

    def maximize(self) -> None:
        self.calls.append("maximize")

    def restore(self) -> None:
        self.calls.append("restore")

    def destroy(self) -> None:
        self.calls.append("destroy")


class FakeEnvironment:
    def __init__(self, succeeds: bool = True, maximized: bool = False) -> None:
        self.succeeds = succeeds
        self.maximized = maximized
        self.edges: list[int] = []
        self.on_active = None

    def prepare(self, window) -> bool:
        return self.succeeds

    def is_zoomed(self) -> bool:
        return self.maximized

    def is_active(self) -> bool:
        return True

    def start_resize(self, hit: int) -> None:
        self.edges.append(hit)


def _bar(**kw) -> tuple[title_bar.TitleBar, FakeWindow, FakeEnvironment]:
    window, env = FakeWindow(), FakeEnvironment(**kw)
    return title_bar.TitleBar(window, env), window, env


def test_failed_setup_keeps_system_bar() -> None:
    bar, window, env = _bar(succeeds=False)
    assert bar.install() is False
    assert window.api == {} and window.events.resized.handlers == [] and window.js == []
    assert env.on_active is None


def test_after_install_page_gets_functions_and_shows_buttons() -> None:
    bar, window, env = _bar()
    assert bar.install() is True
    assert set(window.api) == {"aw_titlebar_minimize", "aw_titlebar_maximize", "aw_titlebar_state", "aw_titlebar_edge",
                             "aw_titlebar_close"}
    assert window.js == [title_bar.READY_JS]
    assert window.events.resized.handlers == [bar.on_resized]
    assert env.on_active == bar.on_active


def test_window_buttons() -> None:
    bar, window, env = _bar()
    bar.install()
    window.api["aw_titlebar_minimize"]()
    assert window.api["aw_titlebar_maximize"]() is True
    env.maximized = True
    assert window.api["aw_titlebar_state"]() == {"maximized": True, "active": True}
    assert window.api["aw_titlebar_maximize"]() is False
    window.api["aw_titlebar_close"]()                  # destroy triggers "closing" → close_guard asks the page
    assert window.calls == ["minimize", "maximize", "restore", "destroy"]


def test_top_edge_only_known_edges_and_not_when_maximized() -> None:
    bar, window, env = _bar()
    bar.install()
    window.api["aw_titlebar_edge"]("top")
    window.api["aw_titlebar_edge"]("top-right")
    window.api["aw_titlebar_edge"]("spodaj; rm")        # unknown: nothing
    env.maximized = True
    window.api["aw_titlebar_edge"]("top")            # a maximized window has no edges
    assert env.edges == [12, 14]


def test_maximized_state_goes_to_page_only_on_change() -> None:
    bar, window, env = _bar()
    bar.install()
    window.js.clear()
    bar.on_resized(800, 600)
    bar.on_resized(820, 600)
    env.maximized = True
    bar.on_resized(1920, 1040)
    assert window.js == [title_bar.STATE_JS.format('{"maximized": false}'),
                       title_bar.STATE_JS.format('{"maximized": true}')]


def test_window_in_background() -> None:
    bar, window, _ = _bar()
    bar.install()
    window.js.clear()
    bar.on_active(False)
    bar.on_active(True)
    assert window.js == [title_bar.ACTIVE_JS.format("false"), title_bar.ACTIVE_JS.format("true")]


def test_page_error_does_not_break_window() -> None:
    bar, window, _ = _bar()
    window.evaluate_js = lambda js: (_ for _ in ()).throw(RuntimeError("stran ni naložena"))
    assert bar.install() is True
    bar.on_active(False)


def test_environment_error_keeps_system_bar(monkeypatch) -> None:
    class Broken:
        on_active = None

        def prepare(self, window):
            raise OSError("ni WebView2")

    monkeypatch.setattr(title_bar, "Win32", Broken)
    window = FakeWindow()
    assert title_bar.install(window) is False
    assert window.api == {}


def test_win32_without_window_reports_no_maximized() -> None:
    assert title_bar.Win32().is_zoomed() is False


def test_window_subprocess_patch_first_then_guard_and_bar(monkeypatch) -> None:
    window = FakeWindow()
    calls = []
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(windows=[window]))
    monkeypatch.setattr(title_bar.PATCH, "apply", lambda: calls.append("patch"))
    monkeypatch.setattr(new_window.PATCH, "apply", lambda: calls.append("new windows"))
    monkeypatch.setattr(title_bar, "install", lambda w: calls.append(w))
    monkeypatch.setattr(os_notice, "install", lambda w: calls.append(("notice", w)))
    window_process.install()
    # both patches apply before pywebview creates the window (it binds handlers on creation and when WebView2 is ready)
    assert calls == ["patch", "new windows", window, ("notice", window)]
    assert set(window.api) == {"aw_close_ack", "aw_close_confirm"}
    assert len(window.events.closing.handlers) == 1


def test_subprocess_without_window_does_nothing(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(windows=[]))
    monkeypatch.setattr(title_bar.PATCH, "apply", lambda: None)
    monkeypatch.setattr(new_window.PATCH, "apply", lambda: None)
    monkeypatch.setattr(title_bar, "install", lambda w: (_ for _ in ()).throw(AssertionError))
    window_process.install()


class _FakeSettings:
    def __init__(self, supports: bool) -> None:
        self.supports = supports
        self.value = False

    @property
    def IsNonClientRegionSupportEnabled(self) -> bool:      # noqa: N802 — name from WebView2
        return self.value

    @IsNonClientRegionSupportEnabled.setter
    def IsNonClientRegionSupportEnabled(self, v: bool) -> None:     # noqa: N802
        if not self.supports:
            raise AttributeError("ICoreWebView2Settings9 ni na voljo")
        self.value = v


def _fake_edgechrome(monkeypatch, calls: list) -> type:
    class EdgeChrome:
        def __init__(self, form) -> None:
            calls.append("init")

        def on_webview_ready(self, sender, args) -> None:
            calls.append(("nalozi", sender.CoreWebView2.Settings.IsNonClientRegionSupportEnabled))

    monkeypatch.setitem(sys.modules, title_bar.WebView2Patch.MODULE, SimpleNamespace(EdgeChrome=EdgeChrome))
    return EdgeChrome


def _initialization(supports: bool = True, succeeds: bool = True):
    settings = _FakeSettings(supports)
    return SimpleNamespace(CoreWebView2=SimpleNamespace(Settings=settings)), SimpleNamespace(IsSuccess=succeeds)


def test_patch_enables_dragging_before_first_page(monkeypatch) -> None:
    calls: list = []
    cls = _fake_edgechrome(monkeypatch, calls)
    patch = title_bar.WebView2Patch()
    assert patch.apply() is True
    edge = cls("form")
    assert patch.constructed.is_set()
    edge.on_webview_ready(*_initialization())
    assert calls == ["init", ("nalozi", True)]                     # the setting IS before pywebview loads the page
    assert patch.ready.is_set() and patch.enabled


def test_patch_without_webview2_support_keeps_loading(monkeypatch) -> None:
    calls: list = []
    cls = _fake_edgechrome(monkeypatch, calls)
    patch = title_bar.WebView2Patch()
    patch.apply()
    cls("form").on_webview_ready(*_initialization(supports=False))
    assert calls == ["init", ("nalozi", False)]                    # the page loads anyway
    assert patch.ready.is_set() and not patch.enabled


def test_patch_does_not_wrap_twice_or_raise(monkeypatch) -> None:
    calls: list = []
    cls = _fake_edgechrome(monkeypatch, calls)
    patch = title_bar.WebView2Patch()
    patch.apply()
    wrapped = cls.on_webview_ready
    assert patch.apply() is True and cls.on_webview_ready is wrapped
    monkeypatch.setitem(sys.modules, title_bar.WebView2Patch.MODULE, SimpleNamespace(EdgeChrome=object()))
    assert title_bar.WebView2Patch().apply() is False                 # without on_webview_ready: does not raise


def test_patch_without_edgechromium(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, title_bar.WebView2Patch.MODULE, SimpleNamespace())
    patch = title_bar.WebView2Patch()
    assert patch.apply() is False and not patch.applied


def test_win32_without_patch_or_early_window_keeps_bar() -> None:
    patch = title_bar.WebView2Patch()
    window = SimpleNamespace(events=SimpleNamespace(shown=SimpleNamespace(wait=lambda t: True)))
    assert title_bar.Win32(patch).prepare(window) is False        # the patch is not installed
    patch.applied = True
    assert title_bar.Win32(patch).prepare(window) is False        # the window was created before the patch


def test_no_drag_does_not_cover_whole_window() -> None:
    """Quasar always has invisible notification lists over the whole window in the page
    (`.q-notifications__list--center`, fixed). `no-drag` on their container `.q-notifications` is inherited and WebView2
    subtracts the whole window: no dragging. Only a single notification gets `no-drag`. Chromium computes
    `app-region: none` as no-drag, so the stylesheet does not use it."""
    css = re.sub(r"/\*.*?\*/", "", (theme.static_dir() / "style.css").read_text(encoding="utf-8"), flags=re.S)
    no_drag = " ".join(re.findall(r"([^{}]+)\{[^{}]*app-region\s*:\s*no-drag", css))
    assert re.search(r"\.q-notification(?![\w-])", no_drag)
    assert not re.search(r"\.q-notifications(?![\w-])", no_drag)
    assert not re.search(r"app-region\s*:\s*none", css)


def test_window_button_icons_without_colors() -> None:
    for name in ("minimize", "maximize", "restore", "close"):
        svg = theme._win_icon(name)
        assert 'stroke="currentColor"' in svg and "#" not in svg


async def test_window_buttons_on_start_screen(user: User) -> None:
    await user.open("/")
    for kind in ("minimize", "maximize", "close"):
        await user.should_see(marker=f"window-{kind}")
    buttons = user.find(marker="window-buttons").elements.pop()
    bar = buttons.parent_slot.parent
    assert "aw-title" in bar.classes
    assert bar.default_slot.children[-1] is buttons              # far right, after Settings


async def test_window_buttons_on_workspace(user: User, tmp_path) -> None:
    from agenticworkspace.projects import service
    (tmp_path / "p").mkdir()
    service.open_project(str(tmp_path / "p"))
    await user.open("/work")
    await wait_until(lambda: bool(user.find(marker="window-buttons").elements))
    buttons = user.find(marker="window-buttons").elements.pop()
    bar = buttons.parent_slot.parent
    assert "aw-title" in bar.classes
    assert bar.default_slot.children[-1] is buttons
    close_button = user.find(marker="window-close").elements.pop()
    assert close_button.props["data-aw-titlebar-btn"] == "close" and close_button.props["aria-label"] == "Zapri"
