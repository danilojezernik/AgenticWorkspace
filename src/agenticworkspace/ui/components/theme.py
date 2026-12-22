"""Theme and screen frame after DESIGN.md: static assets, light/dark theme, density, shared building blocks."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import TypeVar

from nicegui import app, ui

from agenticworkspace import DISPLAY_NAME, i18n, settings, splash
from agenticworkspace.ui.components import dialogs, icons

_mounted = False

# xterm theme (DESIGN.md §2.4). The library needs literal values; background, text, cursor and selection are the
# same as the tokens --aw-term-bg / --aw-acc (selection: --aw-raise-ink or --aw-line-dash) in style.css
# (checked by tests/test_style.py).
TERMINAL_THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "background": "#1a1520", "foreground": "#ece6ee", "cursor": "#ece6ee", "cursorAccent": "#1a1520",
        "selectionBackground": "#40364a",
        "black": "#24262c", "red": "#f47067", "green": "#57c785", "yellow": "#d9b44a",
        "blue": "#6cb0f5", "magenta": "#b792f7", "cyan": "#4cc4c4", "white": "#c9ccd3",
        "brightBlack": "#7f838d", "brightRed": "#ff8f85", "brightGreen": "#7ee2a0", "brightYellow": "#ecd06f",
        "brightBlue": "#93c7ff", "brightMagenta": "#cdb3ff", "brightCyan": "#7adfdf", "brightWhite": "#f2f3f5",
    },
    "light": {
        "background": "#fbf8f7", "foreground": "#31263b", "cursor": "#31263b", "cursorAccent": "#fbf8f7",
        "selectionBackground": "#e7e2e3",
        "black": "#1d1f24", "red": "#b42318", "green": "#167238", "yellow": "#7a5900",
        "blue": "#0b62c4", "magenta": "#6d3fe0", "cyan": "#0f6f78", "white": "#5a5f6b",
        "brightBlack": "#6b707c", "brightRed": "#9c1c12", "brightGreen": "#0f5f2c", "brightYellow": "#654a00",
        "brightBlue": "#084f9f", "brightMagenta": "#5b30c4", "brightCyan": "#0b5a62", "brightWhite": "#3a3e47",
    },
    # extra themes: background, text and selection from the theme's tokens; ANSI colours from the base palette, moved
    # away from the background where needed to reach a 4.5 : 1 contrast
    "graphite": {
        "background": "#222325", "foreground": "#e9eaeb", "cursor": "#e9eaeb", "cursorAccent": "#222325",
        "selectionBackground": "#46484c", "black": "#24262c", "red": "#f47067", "green": "#57c785",
        "yellow": "#d9b44a", "blue": "#6cb0f5", "magenta": "#b792f7", "cyan": "#4cc4c4", "white": "#c9ccd3",
        "brightBlack": "#898d97", "brightRed": "#ff8f85", "brightGreen": "#7ee2a0", "brightYellow": "#ecd06f",
        "brightBlue": "#93c7ff", "brightMagenta": "#cdb3ff", "brightCyan": "#7adfdf", "brightWhite": "#f2f3f5",
    },
    "midnight": {
        "background": "#0e131d", "foreground": "#e5e8ef", "cursor": "#e5e8ef", "cursorAccent": "#0e131d",
        "selectionBackground": "#2e374b", "black": "#24262c", "red": "#f47067", "green": "#57c785",
        "yellow": "#d9b44a", "blue": "#6cb0f5", "magenta": "#b792f7", "cyan": "#4cc4c4", "white": "#c9ccd3",
        "brightBlack": "#7f838d", "brightRed": "#ff8f85", "brightGreen": "#7ee2a0", "brightYellow": "#ecd06f",
        "brightBlue": "#93c7ff", "brightMagenta": "#cdb3ff", "brightCyan": "#7adfdf", "brightWhite": "#f2f3f5",
    },
    "contrast": {
        "background": "#0a0a0a", "foreground": "#ffffff", "cursor": "#ffffff", "cursorAccent": "#0a0a0a",
        "selectionBackground": "#616161", "black": "#24262c", "red": "#f47067", "green": "#57c785",
        "yellow": "#d9b44a", "blue": "#6cb0f5", "magenta": "#b792f7", "cyan": "#4cc4c4", "white": "#c9ccd3",
        "brightBlack": "#7f838d", "brightRed": "#ff8f85", "brightGreen": "#7ee2a0", "brightYellow": "#ecd06f",
        "brightBlue": "#93c7ff", "brightMagenta": "#cdb3ff", "brightCyan": "#7adfdf", "brightWhite": "#f2f3f5",
    },
    "sand": {
        "background": "#f6f2ea", "foreground": "#3b3026", "cursor": "#3b3026", "cursorAccent": "#f6f2ea",
        "selectionBackground": "#eae1cd", "black": "#1d1f24", "red": "#b42318", "green": "#167238",
        "yellow": "#7a5900", "blue": "#0b62c4", "magenta": "#6d3fe0", "cyan": "#0f6f78", "white": "#5a5f6b",
        "brightBlack": "#666b77", "brightRed": "#9c1c12", "brightGreen": "#0f5f2c", "brightYellow": "#654a00",
        "brightBlue": "#084f9f", "brightMagenta": "#5b30c4", "brightCyan": "#0b5a62", "brightWhite": "#3a3e47",
    },
    "islands": {
        "background": "#191a1c", "foreground": "#ced0d6", "cursor": "#ced0d6", "cursorAccent": "#191a1c",
        "selectionBackground": "#393b40", "black": "#24262c", "red": "#f47067", "green": "#57c785",
        "yellow": "#d9b44a", "blue": "#6cb0f5", "magenta": "#b792f7", "cyan": "#4cc4c4", "white": "#c9ccd3",
        "brightBlack": "#7f838d", "brightRed": "#ff8f85", "brightGreen": "#7ee2a0", "brightYellow": "#ecd06f",
        "brightBlue": "#93c7ff", "brightMagenta": "#cdb3ff", "brightCyan": "#7adfdf", "brightWhite": "#f2f3f5",
    },
}
TERMINAL_FONT = '"IBM Plex Mono", "Cascadia Mono", Consolas, monospace'
# code font of the Islands theme (after IntelliJ); the files are local like IBM Plex (assets/fonts)
JETBRAINS_FONT = '"JetBrains Mono", "Cascadia Mono", Consolas, monospace'


def code_font(key: str | None = None) -> str:
    """Font stack for code and the terminal: the user's font (`ui.code_font`, installed in the system) before the stack
    of theme `key` (default: the saved `ui.theme`) — if it is missing, the browser takes the next one. The name is
    checked on save and once more here (it goes into CSS)."""
    t = get_theme(settings.get("ui.theme") if key is None else key)
    base = t.mono if t is not None and t.mono else TERMINAL_FONT
    name = str(settings.get("ui.code_font") or "").strip()
    return f'"{name}", {base}' if settings.FONT_NAME.fullmatch(name) else base

# Quasar colours (DESIGN.md §2.5) as references to tokens: the values are in style.css, so they follow the "system"
# theme too (the server does not know which theme the system has). `ui.colors` writes them on <body>.
QUASAR_COLORS: dict[str, str] = {
    "primary": "var(--aw-acc-btn)", "secondary": "var(--aw-acc-text)", "accent": "var(--aw-acc-text)",
    "dark": "var(--aw-q-dark)", "dark_page": "var(--aw-q-dark-page)",
    "positive": "var(--aw-ok)", "negative": "var(--aw-danger)", "info": "var(--aw-info)", "warning": "var(--aw-warn)",
}




@dataclass(frozen=True)
class Theme:
    key: str                    # value of the `ui.theme` setting
    dark: bool
    swatch: tuple[str, str]     # preview in the theme menu: frame, island (the same values as --aw-ink / --aw-surf)
    mono: str = ""              # own font stack for code and the terminal (empty = TERMINAL_FONT)

    @property
    def label(self) -> str:
        """The theme's name: the same text as its option in Settings."""
        return i18n.t(f"setting.ui.theme.option.{self.key}")


# Themes (DESIGN.md §2.11): "light" is `:root`, "dark" `body.body--dark`; extra themes are the class
# `aw-theme-<key>` on <body>, which overrides the tokens of the base light or dark theme (style.css).
BASE_THEMES = ("light", "dark")
THEMES: tuple[Theme, ...] = (
    Theme("light", False, ("#f3efee", "#fffcfc")),
    Theme("dark", True, ("#17121c", "#1f1926")),
    Theme("islands", True, ("#26282c", "#191a1c"), mono=JETBRAINS_FONT),
    Theme("graphite", True, ("#1e1f21", "#27282a")),
    Theme("midnight", True, ("#0c1019", "#111623")),
    Theme("contrast", True, ("#090909", "#0c0c0c")),
    Theme("sand", False, ("#f1ebde", "#f9f6f0")),
)
_BY_KEY = {t.key: t for t in THEMES}
_BODY_CLASSES = " ".join(f"aw-theme-{t.key}" for t in THEMES if t.key not in BASE_THEMES)


def get_theme(key: str) -> Theme | None:
    """Theme for a `ui.theme` value; `None` means "follow the system" ("system" or an unknown value)."""
    return _BY_KEY.get(key)


def resolve(theme_key: str, system_dark: bool) -> Theme:
    """The actual theme for the `ui.theme` setting: "system" (or an unknown value) follows the system."""
    return get_theme(theme_key) or _BY_KEY["dark" if system_dark else "light"]


def body_class(key: str) -> str:
    """Theme class on <body>: the base themes are `:root` and `body--dark` (no class), an extra one has
    `aw-theme-<key>`."""
    return f"aw-theme-{key}" if key in _BY_KEY and key not in BASE_THEMES else ""


def set_body_theme(key: str) -> None:
    """The chosen theme's class on <body>, the other themes' classes removed (switching without a reload)."""
    ui.query("body").classes(remove=_BODY_CLASSES, add=body_class(key))


def terminal_theme(dark: bool, key: str | None = None) -> dict[str, str]:
    """xterm palette for theme `key` (default: the saved `ui.theme`). "System" or a theme that does not match `dark`
    (the system switched) gets the base light or dark palette."""
    t = _BY_KEY.get(settings.get("ui.theme") if key is None else key)
    if t is not None and t.dark == dark:
        return dict(TERMINAL_THEMES[t.key])
    return dict(TERMINAL_THEMES["dark" if dark else "light"])


def editor_theme(dark: bool) -> str:
    """CodeMirror theme: dark Darcula as in IntelliJ, light the closest to IntelliJ Light."""
    return "darcula" if dark else "vscodeLight"


def static_dir() -> Path:
    return Path(str(files("agenticworkspace") / "assets"))


def mount_static() -> None:
    """Static route `/assets` (style.css, fonts, logo) — local, no CDN."""
    global _mounted
    if not _mounted:
        app.add_static_files("/assets", str(static_dir()))
        _mounted = True


def asset_url(name: str) -> str:
    """`/assets/<name>?v=<modification time>`: after an app update WebView does not take the old asset from its
    cache."""
    try:
        ver = int((static_dir() / name).stat().st_mtime)
    except OSError:
        ver = 0
    return f"/assets/{name}?v={ver}"


def logo_svg() -> str:
    return (static_dir() / "logo.svg").read_text(encoding="utf-8")


SPLASH_DONE_JS = "window.awSplashDone && window.awSplashDone()"
_splash_hold: set[str] = set()            # clients whose page removes the splash image itself (once it is built)


def splash_html() -> str:
    """Splash image in the window: covers the page until it is built — a continuation of the image from `splash.py`, so
    there is no empty window between it and the program. Shown only on the FIRST page in the window (`sessionStorage`),
    not on every navigation. The style is inline because `style.css` loads later; after 10 s it goes away by itself if
    the server does not answer."""
    return (
        f'<div id="aw-splash" style="position:fixed;inset:0;z-index:2147483000;display:none;align-items:center;'
        f'justify-content:center;background:{splash.BACKGROUND};transition:opacity .2s ease-out">'
        f'<img src="{asset_url("splash@2x.png")}" width="560" height="320" alt="" '
        f'style="max-width:90vw;height:auto;border-radius:8px"></div>'      # corners like a system window (Win 11)
        "<script>(function(){var el=document.getElementById('aw-splash'),seen='1',gone=false;"
        "function done(){if(gone)return;gone=true;"
        "if(window.matchMedia&&window.matchMedia('(prefers-reduced-motion: reduce)').matches){el.remove();return}"
        "el.style.opacity='0';setTimeout(function(){el.remove()},220)}"
        "window.awSplashDone=done;"
        "try{seen=sessionStorage.getItem('aw-splash');sessionStorage.setItem('aw-splash','1')}catch(e){}"
        "if(seen){gone=true;el.remove();return}"
        "el.style.display='flex';setTimeout(done,10000)})();</script>"
    )


# Window button icons: thin strokes as in JetBrains / Windows (10 × 10, 1 px), the theme's text colour.
_WIN_ICONS = {
    "minimize": '<path d="M0 5.5h10"/>',
    "maximize": '<rect x=".5" y=".5" width="9" height="9"/>',
    "restore": '<path d="M2.5 2.5V.5h7v7h-2"/><rect x=".5" y="2.5" width="7" height="7"/>',
    "close": '<path d="M.5.5l9 9M9.5.5l-9 9"/>',
}
EDGE_HTML = ('<div class="aw-titlebar-edge" aria-hidden="true"><div data-aw-titlebar-edge="top-left"></div>'
             '<div data-aw-titlebar-edge="top"></div><div data-aw-titlebar-edge="top-right"></div></div>')


def _win_icon(name: str) -> str:
    return (f'<svg class="aw-titlebar-ic aw-titlebar-ic--{name}" width="10" height="10" viewBox="0 0 10 10" '
            f'fill="none" stroke="currentColor" stroke-width="1" aria-hidden="true">{_WIN_ICONS[name]}</svg>')


def window_buttons() -> None:
    """Window buttons — ☐ ✕ at the right end of the top bar. Visible only in the real window with its own title bar
    (`title_bar.py`, class `aw-titlebar-own` on <html>); hidden in the browser and tests."""
    with ui.element("div").classes("aw-titlebar-btns").mark("window-buttons"):
        for kind, label_key, names in (("minimize", "window.minimize", ("minimize",)),
                                       ("maximize", "window.maximize", ("maximize", "restore")),
                                       ("close", "window.close", ("close",))):
            label = i18n.t(label_key)
            button = ui.element("button").classes(f"aw-titlebar-btn aw-titlebar-btn--{kind}") \
                .props(f"type=button tabindex=-1 data-aw-titlebar-btn={kind}").mark(f"window-{kind}")
            with attrs(button, {"aria-label": label, "title": label}):
                ui.html("".join(_win_icon(i) for i in names), sanitize=False)


def hold_splash() -> None:
    """A page that keeps building after it connects (the workspace screen) removes the splash image itself with
    `splash_done()`."""
    _splash_hold.add(ui.context.client.id)


def splash_done(client=None) -> None:
    client = client or ui.context.client
    _splash_hold.discard(client.id)
    client.run_javascript(SPLASH_DONE_JS)


def text_script() -> str:
    """`window.AW_TEXT` for the page scripts: the `js` branch of the active catalog; `</` and `<!--` are escaped so
    no text can end or confuse the script element."""
    data = json.dumps(i18n.js_texts(), ensure_ascii=False).replace("</", "<\\/").replace("<!--", "<\\!--")
    return f"<script>window.AW_TEXT = {data};</script>"


def apply_theme() -> ui.dark_mode:
    """Set the theme, density and style for the current page (call at the start of every page). Returns the theme
    element so the page can switch it without a reload (`set_value`)."""
    ui.add_head_html(f'<link rel="stylesheet" href="{asset_url("style.css")}">')
    ui.add_head_html(text_script())             # before the scripts that read window.AW_TEXT
    ui.add_head_html(f'<script src="{asset_url("terminal.js")}"></script>')  # window.awTerm, window.awLayout (local)
    ui.add_head_html(f'<script src="{asset_url("windows.js")}"></script>')  # moving and resizing modal windows (local)
    ui.add_head_html(f'<script src="{asset_url("groups.js")}"></script>')  # dividers of the split centre (local)
    ui.add_head_html(f'<script src="{asset_url("tabs.js")}"></script>')  # hidden tabs ▾, mouse wheel (local)
    ui.add_head_html(f'<script src="{asset_url("drag.js")}"></script>')  # dragging centre tabs (local)
    ui.add_head_html(f'<script src="{asset_url("image.js")}"></script>')  # image preview: zoom (local)
    ui.add_head_html(f'<script src="{asset_url("chat.js")}"></script>')  # Chat: following the bottom (local)
    ui.add_head_html(f'<script src="{asset_url("syntax.js")}"></script>')  # editor syntax colours from `--aw-cm-*`
    ui.add_head_html(icons.head_html())     # Lucide icon masks
    ui.add_body_html(icons.body_html())     # name mapping (after Quasar, before the app mounts)
    ui.on("aw_close_request", dialogs.request_quit)     # × on the window: the app shows the question (close_guard.py)
    ui.add_body_html(EDGE_HTML)          # top edge for resizing a window with its own title bar (title_bar.py)
    if getattr(app.native, "main_window", None) is not None:        # only in the real window, not in a browser or tests
        client = ui.context.client
        ui.add_body_html(splash_html())
        client.on_connect(lambda: None if client.id in _splash_hold else splash_done(client))
    size = settings.get("ui.font_size")
    font = code_font()
    mono = "" if font == TERMINAL_FONT else f"--aw-mono:{font};"
    ui.add_head_html(f"<style>:root{{--aw-code-fs:{size}px;{mono}--aw-chat-w:{chat_width()};}}</style>")
    theme_key = settings.get("ui.theme")
    t = get_theme(theme_key)
    mode = ui.dark_mode(None if t is None else t.dark)
    set_body_theme(theme_key)
    ui.colors(**QUASAR_COLORS)
    if settings.get("ui.density") == "comfortable":
        ui.query("body").classes(add="aw-comfortable")
    else:
        ui.query("body").classes(remove="aw-comfortable")
    _apply_chat_side()
    return mode


CHAT_WIDTHS = {"narrow": "760px", "medium": "960px", "wide": "1200px", "full": "none"}


def chat_width() -> str:
    """Maximum width of the chat column (`--aw-chat-w`) from the `chat.width` setting."""
    return CHAT_WIDTHS.get(str(settings.get("chat.width")), CHAT_WIDTHS["wide"])


def _apply_chat_side() -> None:
    """The "Activity" strip next to the chat (`chat.activity`): off = a class on body hides it."""
    if settings.get("chat.activity"):
        ui.query("body").classes(remove="aw-chat-no-activity")
    else:
        ui.query("body").classes(add="aw-chat-no-activity")


def tag(text: str, kind: str = "scope") -> ui.element:
    return ui.label(text).classes(f"aw-tag aw-tag--{kind}")


E = TypeVar("E", bound=ui.element)


def menu_tip(text: str) -> ui.tooltip:
    """Tooltip of a button that opens a menu: hidden while any menu is open (it would cover the first items
    otherwise)."""
    return ui.tooltip(text).classes("aw-tip-menu")


def attrs(el: E, values: dict[str, str]) -> E:
    """Set attributes directly, bypassing the parsing of the `props()` string.

    Paths, branch names, authors and project names may contain `"`, `'` or `\\`: in a `props()` string a quote would
    inject a new attribute (e.g. `onmouseover`), and a backslash would crash `ast.literal_eval`. So every such string
    goes here.
    """
    el.props.update(values)
    return el


def empty(icon: str, text: str, *, action: tuple[str, str, Callable[[], object]] | None = None) -> None:
    """Empty state: an icon, one sentence and (optionally) an action `(text, icon, callback)`."""
    with ui.column().classes("aw-empty w-full"):
        ui.icon(icon)
        ui.label(text)
        if action:
            label, action_icon, handler = action
            btn = ui.button(label, icon=action_icon, color=None, on_click=handler)
            btn.classes("aw-btn aw-btn--pri").props("no-caps").mark("empty-action")


AVATAR_COLORS = 8


def initials(name: str) -> str:
    """Two letters for a tile (project, account): "agent-api" → "AA", "shop" → "SH"."""
    parts = [p for p in name.replace("_", "-").replace(".", "-").replace(" ", "-").split("-") if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    word = parts[0] if parts else (name or "?")
    return word[:2].upper()


def avatar_color(name: str) -> int:
    """A stable tile colour (0–7, tokens `--aw-lane-*`) from the name — the same name always gets the same colour."""
    return int(hashlib.sha1(name.encode("utf-8"), usedforsecurity=False).hexdigest(), 16) % AVATAR_COLORS


def page_head(title: str, subtitle: str = "") -> None:
    """Screen title (one h1 per screen) and a short description."""
    with ui.column().classes("aw-page-head"):
        ui.label(title).classes("aw-h1")
        if subtitle:
            ui.label(subtitle).classes("aw-note")


def apply_look(key: str) -> None:
    """Density, size and family of the code font, and the chat width and strip, without reloading the page (the Settings
    window)."""
    if key == "ui.density":
        if settings.get("ui.density") == "comfortable":
            ui.query("body").classes(add="aw-comfortable")
        else:
            ui.query("body").classes(remove="aw-comfortable")
    elif key == "ui.font_size":
        size = int(settings.get("ui.font_size"))
        ui.run_javascript(f"document.documentElement.style.setProperty('--aw-code-fs', '{size}px')")
    elif key == "ui.code_font":
        ui.run_javascript(f"document.documentElement.style.setProperty('--aw-mono', {json.dumps(code_font())})")
    elif key == "chat.width":
        ui.run_javascript(f"document.documentElement.style.setProperty('--aw-chat-w', {json.dumps(chat_width())})")
    elif key == "chat.activity":
        _apply_chat_side()


def apply_text_look(mode: ui.dark_mode, key: str) -> None:
    """Text screens (start, tools): theme, density and font from the Settings window apply at once."""
    if key == "ui.theme":
        theme_key = settings.get("ui.theme")
        t = get_theme(theme_key)
        set_body_theme(theme_key)
        mode.set_value(None if t is None else t.dark)
        apply_look("ui.code_font")        # a theme may have its own code font (Islands: JetBrains Mono)
    else:
        apply_look(key)


@contextmanager
def frame(active: str = "") -> Iterator[Callable[[], object]]:
    """Frame of the text screens: the top bar (pages on the left, Settings on the right), content, status bar.
    Returns a callable that opens the Settings window."""
    mode = apply_theme()
    ui.query(".nicegui-content").classes("aw-win aw-win--frame gap-0 p-0")

    def open_settings() -> object:
        from agenticworkspace.ui import settings as settings_ui  # circular import: settings imports theme
        return settings_ui.open_settings(on_applied=lambda key: apply_text_look(mode, key))

    with ui.header(elevated=False).classes("aw-title"):
        ui.html(logo_svg()).classes("aw-logo")
        ui.label(DISPLAY_NAME).classes("font-semibold")
        ui.element("div").classes("aw-sep")
        for key, path, name in (("frame.start", "/", "start"), ("frame.tools", "/tools", "tools")):
            button = ui.button(i18n.t(key), on_click=lambda p=path: ui.navigate.to(p), color=None)
            button.classes("aw-btn aw-btn--ghost aw-btn--sm").props("flat no-caps")
            if name == active:
                button.classes("aw-row--on").props('aria-current="page"')
        ui.element("div").classes("flex-1")
        ui.button(i18n.t("frame.settings"), icon="settings", on_click=open_settings, color=None) \
            .classes("aw-btn aw-btn--ghost aw-btn--sm").props("flat no-caps").mark("frame-settings") \
            .tooltip(i18n.t("frame.settings_tooltip"))
        window_buttons()
    with ui.column().classes("aw-main nicegui-column"):
        yield open_settings
    with ui.footer(elevated=False).classes("aw-status"):
        ui.label(i18n.t("frame.local_data")).classes("aw-note")
