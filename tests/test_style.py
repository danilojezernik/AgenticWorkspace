"""Style per DESIGN.md (run 409): tokens, scrollbars, banned decoration, contrasts, colours only where allowed."""
from __future__ import annotations

import json
import re
from importlib.resources import files
from pathlib import Path

import pytest

from agenticworkspace import settings
from agenticworkspace.ui.components import theme

PKG = Path(str(files("agenticworkspace")))
REPO = PKG.parent.parent
ASSETS = PKG / "assets"
CSS = (ASSETS / "style.css").read_text(encoding="utf-8")
HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")
TOKEN_BLOCKS = {":root": "light", "body.body--dark": "dark",
                 **{f"body.aw-theme-{t.key}": t.key for t in theme.THEMES if t.key not in theme.BASE_THEMES}}
THEMES = [t.key for t in theme.THEMES]


def _parse_rules(css: str) -> list[tuple[str, str]]:
    """(selector, body) of all top-level rules and rules inside @media; comments and @font-face are left out."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"@font-face\s*\{[^}]*\}", "", css)
    css = re.sub(r"@keyframes[^{]*\{(?:[^{}]*\{[^}]*\})*[^}]*\}", "", css)
    css = re.sub(r"@media[^{]*\{", "", css)
    return [(s.strip().lstrip("}").strip(), t) for s, t in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


RULES = _parse_rules(CSS)


def _tokens(theme_key: str) -> dict[str, str]:
    """Tokens of a theme; dark inherits from `:root`, an extra theme from the base light or dark what it does not
    override."""
    blocks = [s for s, t in TOKEN_BLOCKS.items() if t == theme_key]
    blocks = [":root", *(["body.body--dark"] if theme.get_theme(theme_key).dark else []), *blocks]
    out: dict[str, str] = {}
    for block in dict.fromkeys(blocks):
        for selector, body in RULES:
            if selector == block:
                out.update({k: v.strip() for k, v in re.findall(r"(--aw-[\w-]+)\s*:\s*([^;]+)", body)})
    return out


def _luminance(colour: str) -> float:
    r, g, b = (int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5))
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_scrollbars_are_global_and_in_theme_colours() -> None:
    assert "*::-webkit-scrollbar{" in CSS
    assert "*::-webkit-scrollbar-thumb{" in CSS
    assert "::-webkit-scrollbar-corner" in CSS
    thumb = next(t for s, t in RULES if s == "*::-webkit-scrollbar-thumb")
    assert "var(--aw-sb-thumb)" in thumb
    # With them Chromium ignores ::-webkit-scrollbar and goes back to the system (white) look.
    no_comments = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    assert "scrollbar-color" not in no_comments
    assert "scrollbar-width" not in no_comments
    for theme_key in THEMES:
        z = _tokens(theme_key)
        assert {"--aw-sb-size", "--aw-sb-track", "--aw-sb-thumb", "--aw-sb-thumb-hover"} <= set(z)


def test_no_glows_glass_or_gradients() -> None:
    assert "radial-gradient" not in CSS
    assert "backdrop-filter" not in CSS
    assert "drop-shadow" not in CSS
    for selector, body in RULES:
        if "aw-cm-sel" in selector:
            # the single-colour layer of the current conflict tone (one colour, no transition) is no gradient — §2.3
            body = body.replace("linear-gradient(var(--aw-mg-sel) 0 0)", "")
        if selector in (".aw-image>img", ".aw-imgdiff-box>img"):
            body = body.replace(CHECKERBOARD, "")      # a checkerboard with sharp edges is no gradient — DESIGN §2.3
        if "gradient(" in body:
            assert "aw-code--unres" in selector, f"gradient outside the unresolved-part pattern: {selector}"
            assert body.count("gradient(") == 1 and "repeating-linear-gradient(" in body
    for removed in ("--aw-glow-a", "--aw-glow-b", "--aw-frame", "--aw-panel"):
        assert not re.search(re.escape(removed) + r"\b(?!-)", CSS), removed


CHECKERBOARD = "repeating-conic-gradient(var(--aw-line) 0 25%,var(--aw-raise) 0 50%) 0 0/16px 16px"


def test_image_surface() -> None:
    """Image preview (design 2026-11-29-predogled-slik): scrolling in the surface, the image centred with `margin:auto`
    (no cut left edge when zoomed), margin 16 px = `awImage.MARGIN`, Tailwind's `max-width:100%` turned off."""
    surface = _rule(".aw-image")
    for prop in ("overflow:auto", "display:flex", "padding:16px", "background:var(--aw-base)"):
        assert prop in surface, prop
    img = _rule(".aw-image>img")
    for prop in ("margin:auto", "max-width:none", "flex:none"):
        assert prop in img, prop
    assert any(s == ".aw-image:focus-visible" for s, _ in RULES)


def test_image_checkerboard_is_pattern_without_transition() -> None:
    """Transparency stands out from the tab background: 8 px squares of two tokens, sharp edges (no transition) — the
    only `repeating-conic-gradient` in the style (image viewer and image comparison); the two tokens differ in every
    theme."""
    assert CSS.count("repeating-conic-gradient(") == CSS.count(CHECKERBOARD) == 2
    assert CHECKERBOARD in _rule(".aw-image>img") and CHECKERBOARD in _rule(".aw-imgdiff-box>img")
    for theme_key in THEMES:
        z = _tokens(theme_key)
        assert contrast(z["--aw-line"], z["--aw-raise"]) >= 1.2, theme_key


def test_svg_split_and_narrow() -> None:
    """SVG: code on the left, image on the right; in a narrow group (< 560 px) code on top, image below — by its own
    container `aw-svg` (`aw-group` is only on the tab row, panels are not inside it)."""
    assert "container:aw-svg / inline-size" in _rule(".aw-svg")
    assert re.search(r"@container aw-svg \(max-width:559px\)\{[^@]*?\.aw-svg__row\{[^}]*flex-direction:column", CSS)
    assert "display:none" in _rule(".aw-svg--code .aw-svg__image")
    assert "display:none" in _rule(".aw-svg--image .aw-svg__code")


def test_narrow_svg_bar_keeps_save() -> None:
    """SVG toggle (156 px) + zoom (206 px) + Save need ≥ 524 px: in a narrower editor file bar the zoom hides (it stays
    on Ctrl+wheel and keys), otherwise Save is cut off (Chromium, a 412 px group). The container is only the editor
    bar — other `.aw-filebar` (git_log) have unnamed `@container` descendants."""
    assert "container:aw-filebar / inline-size" in _rule(".aw-filebar:has(>.aw-image-tools-slot)")
    assert re.search(r"@container aw-filebar \(max-width:559px\)\{[^@]*?"
                     r"\.aw-image-tools\[role=group\]~\.aw-image-tools\{display:none\}", CSS)


def test_narrowest_bar_cuts_nothing() -> None:
    """A group goes down to 160 px (`groups.js`). Chromium: SVG (toggle 161 + Save 80) cuts Save below 300 px, the
    raster zoom (206 px) cuts "1:1" below 250 px. Below 300 px Save is an icon only (the name stays for screen readers,
    pattern `.aw-lg-ref-name`), below 250 px the image controls hide (Ctrl+wheel and keys stay)."""
    narrow = re.search(r"@container aw-filebar \(max-width:299px\)\{(.*?)\n\}", CSS, re.S)
    assert narrow, "missing @container aw-filebar (max-width:299px)"
    body = narrow.group(1).replace(" ", "")
    assert (".aw-image-tools-slot~.q-btn.q-btn__content>.block{position:absolute;width:1px;height:1px;"
            "overflow:hidden;clip-path:inset(50%);white-space:nowrap}") in body.replace("\n", "")
    assert ".aw-image-tools-slot~.q-btn.q-icon.on-left{margin-right:0}" in body.replace("\n", "")
    assert re.search(r"@container aw-filebar \(max-width:249px\)\{\s*\.aw-image-tools\{display:none\}", CSS)


def test_narrowest_html_page_bar() -> None:
    """Chromium, a 160 px group: name 0 px and Save cut off by 1 px (Preview 34 + browser 57 + Save 34), at 200 px "in…"
    remains. Below 250 px the HTML page buttons in the editor bar hide (they stay in the tree menu), in the Preview tab
    Refresh stays and only "Open in browser ▾" hides."""
    narrow = re.search(r"@container aw-filebar \(max-width:249px\)\{(.*?)\n\}", CSS, re.S)
    assert narrow, "missing @container aw-filebar (max-width:249px)"
    assert ".aw-image-tools-slot>.aw-web-tools,.aw-web-tools>.aw-splitbtn{display:none}" in \
        narrow.group(1).replace(" ", "").replace("\n", "")


def test_bar_below_chat_input_does_not_overlap() -> None:
    """The selects (mode, model, effort) do not shrink below their text — with `min-width:0` they overlapped the key
    hint. The hint has basis 0 and "…", below a 720 px input it hides; the bar wraps, Send stays on the right."""
    pick = _rule("body .q-btn.aw-btn.aw-chat-pick")
    assert "flex:none" in pick and "min-width:0" not in pick
    assert "text-overflow:ellipsis" in _rule(".aw-chat-pick .q-btn__content>.block")
    hint = _rule(".aw-chat-hint")
    assert "flex:1 1 0" in hint and "text-overflow:ellipsis" in hint
    assert "flex-wrap:wrap" in _rule(".aw-chat-bar")
    assert "margin-left:auto" in _rule("body .q-btn.aw-btn.aw-chat-send")
    assert re.search(r"@container aw-chat-composer \(max-width:720px\)\{\s*\.aw-chat-hint\{display:none\}", CSS)


def test_hex_colours_only_in_token_blocks() -> None:
    for selector, body in RULES:
        if selector in TOKEN_BLOCKS:
            continue
        assert not HEX.search(body), f"raw colour in rule {selector!r}"
        assert "rgb(" not in body and "rgba(" not in body, f"raw colour in rule {selector!r}"


def test_no_hex_colours_in_ui_outside_theme() -> None:
    colour = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\b")
    violations = []
    for path in (PKG / "ui").rglob("*.py"):
        if path.name == "theme.py" and path.parent.name == "components":
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if colour.search(line):
                violations.append(f"{path.relative_to(PKG)}:{n}")
    assert not violations, violations


def test_required_tokens_exist_in_every_theme() -> None:
    required = {"--aw-ink", "--aw-surf", "--aw-code", "--aw-base", "--aw-raise", "--aw-line", "--aw-line-strong",
                 "--aw-text", "--aw-mute", "--aw-gutter", "--aw-active-line", "--aw-scrim", "--aw-shadow",
                 "--aw-stripe",
                 "--aw-acc", "--aw-acc-text", "--aw-acc-btn", "--aw-acc-btn-hover", "--aw-acc-tint", "--aw-acc-ring",
                 "--aw-s1", "--aw-s6", "--aw-r-sm", "--aw-r", "--aw-r-lg", "--aw-fs-title", "--aw-fs-head", "--aw-fs",
                 "--aw-fs-tag", "--aw-fs-code", "--aw-fs-term", "--aw-h-top", "--aw-h-head", "--aw-h-status",
                 "--aw-w-rail", "--aw-row-h", "--aw-ctl-h",
                 "--aw-r-island", "--aw-gap", "--aw-sel-quiet", "--aw-sel-quiet-bd", "--aw-untracked",
                 "--aw-raise-ink"}
    for theme_key in THEMES:
        assert required <= set(_tokens(theme_key)), required - set(_tokens(theme_key))
    dark_block = next(t for s, t in RULES if s == "body.body--dark")
    for token in ("--aw-ink", "--aw-surf", "--aw-code", "--aw-raise", "--aw-text", "--aw-mute", "--aw-sb-thumb"):
        assert token + ":" in dark_block, f"the dark theme does not set {token}"


def test_frame_islands_and_compact_sizes() -> None:
    for theme_key, levels in (("dark", ("#17121c", "#1f1926")), ("light", ("#f3efee", "#fffcfc"))):
        z = _tokens(theme_key)
        assert (z["--aw-ink"], z["--aw-surf"]) == levels
        assert z["--aw-surf"] == z["--aw-code"] == z["--aw-base"]
    z = _tokens("dark")
    assert (z["--aw-h-top"], z["--aw-h-head"], z["--aw-h-status"], z["--aw-w-rail"]) == ("40px", "32px", "24px", "44px")
    assert (z["--aw-row-h"], z["--aw-ctl-h"], z["--aw-fs"]) == ("24px", "26px", "13px")
    assert (z["--aw-r-sm"], z["--aw-r"], z["--aw-r-lg"]) == ("3px", "6px", "6px")
    assert (z["--aw-r-island"], z["--aw-gap"]) == ("6px", "4px")
    comfortable = next(t for s, t in RULES if s == "body.aw-comfortable")
    for pair in ("--aw-row-h:28px", "--aw-r-island:8px", "--aw-gap:6px"):
        assert pair in comfortable, pair
    body = next(t for s, t in RULES if s == "body")
    assert "background:var(--aw-ink)" in body


def test_no_violet() -> None:
    for old in ("#8b5cf6", "#7c4df0", "#6d3fe0", "#a78bfa", "#5b30c4", "#2a2440", "#e9e3fb", "#7c3aed",
                "#c4a6ff", "#b59cff", "#6a46d9"):
        assert old not in CSS.lower(), old


def _rule(selector: str) -> str:
    """Joined bodies of all rules whose selector list contains exactly `selector`."""
    return " ".join(t for s, t in RULES if selector in [x.strip() for x in s.split(",")])


def test_tab_content_starts_right_below_file_header() -> None:
    """Editor, diff and image comparison start right below the file header in every theme: NiceGUI's default panel
    gap (16 px) would leave an empty band between them (in Islands even a dark one, as code is lighter than the
    island)."""
    assert "gap:0" in _rule(".aw-center .q-tab-panel:has(>.aw-filebar)")
    assert not any("q-tab-panel:has(>.aw-filebar)" in s and "aw-theme" in s for s, _ in RULES)


def test_project_list_only_on_overflow() -> None:
    """The ▾ of all projects in the top bar is visible only when the project tabs do not fit in the bar
    (`assets/tabs.js` sets `aw-ptabs--overflow`)."""
    assert "display:none" in _rule(".aw-title .aw-ptabs-more").replace(" ", "")
    visible = _rule(".aw-title .aw-ptabs.aw-ptabs--overflow+.aw-ptabs-more").replace(" ", "")
    assert "display:inline-flex" in visible


def test_tooltip_not_narrower_than_text() -> None:
    """A tooltip at the window edge (left menu) does not squeeze or break a word ("Project / s"): width by content, a
    long text wraps only at the maximum width."""
    tip = _rule("body .q-tooltip")
    assert "width:max-content" in tip and "max-width:360px" in tip
    assert "overflow-wrap:anywhere" not in tip


def test_file_bar_on_one_line() -> None:
    """In a narrow group of the split center "UTF-8 · CRLF" (and the mixed line endings warning) does not wrap into two
    lines: the label stays on one line and shortens with "…" (the data is also in the status bar)."""
    label = _rule(".aw-filebar>.aw-note")
    for prop in ("white-space:nowrap", "overflow:hidden", "text-overflow:ellipsis", "min-width:0"):
        assert prop in label, prop


def test_file_name_wins_over_note() -> None:
    """The HTML page buttons (Preview, "Open in browser ▾") narrow the bar: in a ~350 px group the name was shortened to
    "inde…" while "UTF-8 · CRLF" stayed whole. The name has its width as basis (not 0 like `.aw-fill`); the note has
    basis 0 and gets only the rest. Shared shrinking (`flex-shrink`) is not enough: taking even 0.3 px from the name
    draws "…"."""
    name = _rule(".aw-filebar>.aw-name.aw-fill")
    assert "flex:1 1 auto" in name and "width:auto" in name
    assert "flex:1000 1 0" in _rule(".aw-filebar>.aw-note")


def test_tab_not_wider_than_visible_strip() -> None:
    """A tab is not wider than the visible strip of the row (minus margins 2 × 2 px), so in a narrow group the name with
    "…" and the ✕ of the active tab are always visible."""
    assert "max-width:min(220px,calc(100%-4px))" in _rule(".aw-tabs .q-tab").replace(" ", "")


def test_tab_row_without_arrows_and_hidden_only_on_overflow() -> None:
    """DESIGN §6.3: no scroll arrows (wheel scrolling, hidden tabs in the ▾ menu); ▾ is visible only when the tabs do
    not fit (Quasar adds `q-tabs--scrollable` to the row)."""
    assert "display:none" in _rule(".aw-tabs .q-tabs__arrow").replace(" ", "")
    assert "display:none" in _rule(".aw-tabgroup>.aw-tab-more").replace(" ", "")
    visible = _rule(".aw-tabgroup>.aw-tabs.q-tabs--scrollable+.aw-tab-more").replace(" ", "")
    assert "display:inline-flex" in visible and "flex:none" in visible


def test_empty_quasar_label_takes_no_space() -> None:
    """Tabs with their own content (editor, diff, terminal) have an empty Quasar `.q-tab__label`, which in a narrow
    group would take 6 px of spacing from the tab name."""
    assert "display:none" in _rule(".aw-tabs .q-tab__label:empty").replace(" ", "")


def test_islands_and_gaps() -> None:
    for region in (".aw-pane", ".aw-center", ".aw-cgroup", ".aw-card", ".aw-drawer"):
        assert "border-radius:var(--aw-r-island)" in _rule(region), region
    loc = _rule(".aw-split>.q-splitter__separator")
    assert "var(--aw-gap)" in loc and "background:transparent" in loc
    body = _rule(".aw-body")
    assert "padding:0 var(--aw-gap) var(--aw-gap) 0" in body     # a gap to the window edge on the right and bottom
    assert "background:var(--aw-ink)" in body
    assert "border-right" not in _rule(".aw-rail")
    assert "border:1px solid var(--aw-line)" in _rule(".aw-center .aw-card")   # Merge Tool cards


def test_inactive_group_without_active_tab_accent() -> None:
    """Split center: in an inactive group the active tab is neutral — outline and weight (from the base rule), no
    fill; with focus in the group the blue accent applies (the rule excludes :focus-within)."""
    sel = ".aw-cgroup:not(.aw-cgroup--on):not(:focus-within) .aw-tabs .q-tab--active"
    quiet = _rule(sel)
    assert "background:transparent" in quiet and "inset 0 0 0 1px var(--aw-sel-quiet-bd)" in quiet
    assert "font-weight" not in quiet and "font-weight:500" in _rule(".aw-tabs .q-tab--active")
    assert "background:var(--aw-tab-hover)" in _rule(sel + ":hover")


def test_split_button_is_not_splitter() -> None:
    """`.aw-split` is the layout splitter (100 % width and height); the split button must have its own class,
    otherwise it inherits those sizes and overflows the width in a narrow panel (bug from the Changes panel)."""
    assert "height:100%" in _rule(".aw-split")
    assert "inline-flex" not in _rule(".aw-split")
    assert "display:inline-flex" in _rule(".aw-splitbtn") and "width" not in _rule(".aw-splitbtn")
    for module in ("changes_panel.py", "push_dialog.py"):
        code = (PKG / "ui" / "components" / module).read_text(encoding="utf-8")
        assert 'classes("aw-split")' not in code and 'classes("aw-splitbtn")' in code, module


def test_components_after_intellij() -> None:
    active = _rule(".aw-tabs .q-tab--active")
    assert "background:var(--aw-sel-quiet)" in active and "var(--aw-sel-quiet-bd)" in active
    assert "border-radius:var(--aw-r)" in active
    focused = _rule(".aw-tabgroup:focus-within .aw-tabs .q-tab--active")
    assert "background:var(--aw-acc-tint)" in focused and "var(--aw-acc-ring)" in focused
    # center: focus in a group's editor/terminal colours its active tab (the row with "+", §6.3)
    assert focused == _rule(".aw-cgroup:focus-within>.aw-tabgroup--lead>.aw-tabs .q-tab--active")
    assert "inset 0 2px 0" not in CSS                      # no line on top of the tab
    selected = _rule(".aw-row--on")
    assert "background:var(--aw-acc-tint)" in selected and "acc-ring" not in selected
    assert "background:var(--aw-sel-quiet)" in _rule(".aw-pane:not(:focus-within) .aw-row--on")
    menu = _rule("body .q-btn.aw-rail-btn--on")
    # an enabled view: tint + ring, the icon in the text colour (no colour accent)
    assert "background:var(--aw-acc-tint)" in menu and "var(--aw-acc-ring)" in menu
    assert "color:var(--aw-text)" in menu
    assert "aw-rail-btn--on:before" not in CSS
    assert "color:var(--aw-text)" in _rule(".aw-phead")
    assert "color:var(--aw-mute)" in _rule(".aw-stat--d")
    assert "color:var(--aw-untracked)" in _rule(".aw-stat--q")
    # the branch badge is a transparent button (opens the branch menu), not a label shaped like a badge
    assert ".aw-chip.aw-branch" not in CSS
    assert "max-width:240px" in _rule(".aw-title .aw-branch")


@pytest.mark.parametrize("theme_key", THEMES)
def test_states_on_frame_visible(theme_key: str) -> None:
    # on the frame (top bar, left menu, status bar) --aw-raise is almost the same as --aw-ink: hover and an enabled
    # Terminal would be invisible; there --aw-raise takes the stronger --aw-raise-ink
    z = _tokens(theme_key)
    assert contrast(z["--aw-raise-ink"], z["--aw-ink"]) >= 1.08
    # the state is darker than the frame in light themes, lighter in dark ones (a white --aw-raise would stand out as
    # an island in light)
    assert (_luminance(z["--aw-raise-ink"]) > _luminance(z["--aw-ink"])) == theme.get_theme(theme_key).dark
    for frame in (".aw-title", ".aw-rail", ".aw-status"):
        assert "--aw-raise:var(--aw-raise-ink)" in _rule(frame), frame
    assert "background:var(--aw-sel-quiet-bd)" in _rule("body .q-btn.aw-rail-btn:active")   # --aw-line = frame


def test_buttons_without_quasar_shadow() -> None:
    # q-btn--standard draws a shadow in ::before; with --ghost (transparent border) it would show as a dark patch
    assert "box-shadow:none" in _rule("body .q-btn.aw-btn:before")


# Original colours of the CodeMirror themes (darcula / vscodeLight) per `aw-hl-*` class of Chat and diffs
# (`syntax._cls`); the editor gets the same colour through `assets/syntax.js`.
EDITOR_COLOURS = {
    "light": {"k": "#0000ff", "kc": "#af00db", "a": "#0000ff", "n": "#098658", "s": "#a31515", "c": "#008000",
               "m": "#008000", "t": "#267f99", "cls": "#267f99", "tag": "#267f99", "f": "#795e26", "v": "#0070c1",
               "p": "#0070c1", "o": "#383a42", "h": "#0070c1"},
    "dark": {"k": "#CC7832", "kc": "#CC7832", "a": "#bd93f9", "n": "#bd93f9", "s": "#6A8759", "c": "#61A151",
              "m": "#A9B7C6", "t": "#ffb86c", "cls": "#A9B7C6", "tag": "#ff79c6", "f": "#A9B7C6", "v": "#A9B7C6",
              "p": "#FFC66D", "o": "#A9B7C6", "h": "#f8f8f2"},
}


@pytest.mark.parametrize("theme_key", THEMES)
def test_diff_syntax_in_editor_colours(theme_key: str) -> None:
    """The editor colours each kind of code with the token its original colour maps to (`assets/syntax.js`); Chat
    and diffs use the class token — both must be the same colour in every theme."""
    tokens = _tokens(theme_key)
    dark = theme.get_theme(theme_key).dark
    colours = EDITOR_COLOURS["dark" if dark else "light"]
    mapping = _syntax_map()[theme.editor_theme(dark)]
    for cls, colour in colours.items():
        editor = tokens[f"--aw-cm-{mapping[colour.lower()]}"] if colour.lower() in mapping else colour.lower()
        assert tokens.get(f"--aw-cm-{cls}", "").lower() == editor.lower(), (theme_key, cls)
        assert f".aw-hl-{cls}{{color:var(--aw-cm-{cls})" in CSS, cls
    code = (PKG / "ui" / "components" / "syntax.py").read_text(encoding="utf-8").split("def _cls(", 1)[1]
    code = code.split("\ndef ", 1)[0]
    classes = {r for v in code.splitlines() if "return" in v for r in re.findall(r'"(\w+)"', v)}
    assert classes == set(colours)                                                  # every class has a colour


def test_editor_theme() -> None:
    from typing import get_args

    from nicegui.elements.codemirror.constants import SUPPORTED_THEMES  # supported_themes is an instance property

    assert theme.editor_theme(True) == "darcula"
    assert theme.editor_theme(False) == "vscodeLight"
    assert {"darcula", "vscodeLight"} <= set(get_args(SUPPORTED_THEMES))
    # vscodeLight sets Menlo/Consolas on `.ͼ….cm-editor .cm-scroller` (higher specificity) — code must stay in the
    # code font (--aw-mono) in both themes
    assert ".aw-editor .cm-scroller{overflow:auto;font-family:var(--aw-mono) !important}" in CSS


def test_editor_has_text_cursor_and_visible_selection() -> None:
    # pywebview (text_select=False) injects body{user-select:none;cursor:default} in the real window: without this rule
    # there is an arrow over code instead of an I-beam
    content = _rule(".cm-editor .cm-content")
    assert "cursor:text" in content and "user-select:text" in content
    # CodeMirror draws the selection in a layer below the lines; the opaque active line background would cover it in
    # the caret line (a one-line selection would be invisible), so it goes off while selecting, like in IntelliJ
    assert "background:transparent !important" in _rule(
        ".aw-editor .cm-editor:has(.cm-selectionBackground) .cm-activeLine")


def test_plex_font_local() -> None:
    no_comments = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    assert '--aw-ui:"IBM Plex Sans"' in CSS and '--aw-mono:"IBM Plex Mono"' in CSS
    # Inter and JetBrains Mono only in the Islands theme (its token block, @font-face and the theme code font stack)
    no_islands = re.sub(r"@font-face\s*\{[^}]*\}", "", no_comments).replace(
        next(t for s, t in RULES if s == "body.aw-theme-islands"), "")
    assert "Inter" not in no_islands and "JetBrains" not in no_islands and "Figtree" not in CSS
    assert '--aw-ui:"Inter"' in _rule("body.aw-theme-islands")
    assert "JetBrains" not in theme.TERMINAL_FONT
    assert theme.TERMINAL_FONT.startswith('"IBM Plex Mono"')
    assert [t.key for t in theme.THEMES if t.mono] == ["islands"]
    assert theme.get_theme("islands").mono == theme.JETBRAINS_FONT
    assert theme.JETBRAINS_FONT.startswith('"JetBrains Mono"')
    paths = re.findall(r'url\("(/assets/fonts/[^"]+)"\)', CSS)
    assert len(paths) == 16 and len(set(paths)) == 16 and all("Latin" in p for p in paths)
    for p in paths:
        assert (PKG / p.removeprefix("/")).read_bytes()[:4] == b"wOF2", p
    fonts = PKG / "assets" / "fonts"
    # the folder holds only used fonts and licences (Figtree is removed)
    licences = ["OFL.txt", "OFL-Inter.txt", "OFL-JetBrainsMono.txt"]
    assert sorted(f.name for f in fonts.iterdir()) == sorted([Path(p).name for p in paths] + licences)
    assert "IBM" in (fonts / "OFL.txt").read_text(encoding="utf-8")
    assert "Inter" in (fonts / "OFL-Inter.txt").read_text(encoding="utf-8")
    assert "JetBrains Mono" in (fonts / "OFL-JetBrainsMono.txt").read_text(encoding="utf-8")
    assert CSS.count("@font-face") == 16 and CSS.count("font-display:swap") == 16 and CSS.count("unicode-range") == 16
    assert "http" not in no_comments


TEXT_TOKENS = ("--aw-text", "--aw-mute", "--aw-acc-text", "--aw-ok", "--aw-warn", "--aw-danger", "--aw-info",
             "--aw-modified", "--aw-renamed", "--aw-untracked")
SURFACES = ("--aw-ink", "--aw-surf", "--aw-code", "--aw-raise", "--aw-acc-tint", "--aw-sel-quiet", "--aw-raise-ink")


@pytest.mark.parametrize("theme_key", THEMES)
def test_text_contrast_on_all_surfaces(theme_key: str) -> None:
    z = _tokens(theme_key)
    bad = [f"{b} on {p}: {contrast(z[b], z[p]):.2f}" for b in TEXT_TOKENS for p in SURFACES
             if contrast(z[b], z[p]) < 4.5]
    assert not bad, bad
    assert contrast(z["--aw-gutter"], z["--aw-code"]) >= 4.5
    for button in ("--aw-acc-btn", "--aw-acc-btn-hover", "--aw-acc-btn-active"):
        assert contrast(z["--aw-on-acc"], z[button]) >= 4.5, button
    for p in ("--aw-ink", "--aw-surf", "--aw-code", "--aw-raise"):
        assert contrast(z["--aw-line-strong"], z[p]) >= 3, p
        assert contrast(z["--aw-sb-thumb-hover"], z[p]) >= 3, p


def test_text_size_not_below_12_px() -> None:
    for selector, body in RULES:
        for px in re.findall(r"font(?:-size)?\s*:[^;]*?(\d+(?:\.\d+)?)px", body):
            if selector == ".aw-dot":       # the unsaved dot: an element without text
                continue
            assert float(px) >= 12, f"{selector}: {px}px"
    for theme_key in ("light", "dark"):
        z = _tokens(theme_key)
        assert int(z["--aw-fs"][:-2]) >= 13 and int(z["--aw-fs-tag"][:-2]) >= 12
        assert int(z["--aw-fs-code"][:-2]) >= 14 and int(z["--aw-fs-term"][:-2]) >= 14


def test_terminal_has_padding_on_xterm_and_one_scrollbar() -> None:
    wrapper = next(t for s, t in RULES if s == ".aw-term")
    assert "padding:0" in wrapper and "overflow:hidden" in wrapper and "auto" not in wrapper
    xterm = next(t for s, t in RULES if s == ".aw-term .xterm")
    assert "padding:" in xterm


@pytest.mark.parametrize("theme_key", THEMES)
def test_terminal_theme_matches_tokens(theme_key: str) -> None:
    z, t = _tokens(theme_key), theme.TERMINAL_THEMES[theme_key]
    assert t["background"] == z["--aw-term-bg"] == t["cursorAccent"]
    assert t["foreground"] == t["cursor"] == z["--aw-acc"]
    assert t["selectionBackground"] == z["--aw-line-dash" if theme.get_theme(theme_key).dark else "--aw-raise-ink"]
    assert "background:var(--aw-term-bg)" in _rule(".aw-term")
    ansi = ["black", "red", "green", "yellow", "blue", "magenta", "cyan", "white"]
    names = ansi + ["bright" + i.capitalize() for i in ansi]
    assert set(names) <= set(t)
    for name in names:
        # the dark "black" is meant for backgrounds; as text minimumContrastRatio lifts it
        if theme.get_theme(theme_key).dark and name == "black":
            continue
        assert contrast(t[name], t["background"]) >= 4.5, name
    assert theme.terminal_theme(theme.get_theme(theme_key).dark, theme_key) == t


def test_quasar_colours_point_to_tokens() -> None:
    assert set(theme.QUASAR_COLORS) == {"primary", "secondary", "accent", "dark", "dark_page", "positive", "negative",
                                        "info", "warning"}
    for theme_key, primary in (("dark", "#ece6ee"), ("light", "#31263b")):
        z = _tokens(theme_key)
        for value in theme.QUASAR_COLORS.values():
            name = re.fullmatch(r"var\((--aw-[\w-]+)\)", value)
            assert name and HEX.fullmatch(z[name.group(1)]), value
        assert z["--aw-acc-btn"] == primary


def test_project_design_skill_exists() -> None:
    skill = REPO / ".claude" / "skills" / "ide-ui-ux-design" / "SKILL.md"
    if not (REPO / "SPEC.md").exists():
        pytest.skip("the package is installed without the repository")
    text = skill.read_text(encoding="utf-8")
    assert text.startswith("---\nname: ide-ui-ux-design\n")
    # SKILL.md is Slovene by convention: the section titles and words below are its data
    for section in ("## Kdaj uporabiti", "Postavitev", "Tipografija, barve, ikone, razmiki",  # sl-ok
                     "Drevo, zavihki, orodne vrstice, paneli", "Terminal in prilagajanje velikosti", "Vidna stanja",
                     "Postopek vizualnega pregleda", "Kontrolni seznam"):
        assert section in text, section
    for item in ("900 × 600", "1280 × 800", "maksimirano", "temna", "svetla", "OSNUTEK"):  # sl-ok
        assert (item in text) == (item != "OSNUTEK"), item


def test_branch_menu_styles() -> None:
    bm = _rule(".aw-bm")
    assert "max-height:70vh" in bm and "overflow" in bm
    assert "min-height:var(--aw-row-h)" in _rule(".aw-bm-item")
    assert "text-overflow:ellipsis" in _rule(".aw-bm-name")
    # the row spans the whole width of a menu with overflow:auto — an outer ring would be cut off left and right
    assert "outline-offset:-2px" in _rule(".aw-bm-item:focus-visible")


def test_pressed_button_without_border() -> None:
    """DESIGN: selected / pressed = `--aw-acc-tint`, rounding instead of a border (border transparent — sizes stay)."""
    for selector in ("body .q-btn.aw-btn.aw-btn--pressed", 'body .q-btn.aw-btn[aria-pressed="true"]',
                     "body .q-btn.aw-btn.aw-row--on"):
        body = _rule(selector)
        assert "background:var(--aw-acc-tint)" in body, selector
        # the ring is an inner shadow (Hex: tint + ring); the border stays transparent so sizes do not change on toggle
        assert "inset 0 0 0 1px var(--aw-acc-ring)" in body and "border-color:transparent" in body, selector


@pytest.mark.parametrize("theme_key", ["light", "dark"])
def test_tab_hover_weaker_than_pill(theme_key: str) -> None:
    """Hover of an inactive tab must not be mistaken for the active pill: lightness between the island and the pill."""
    z = _tokens(theme_key)
    island, hover, pill = (_luminance(z[k]) for k in ("--aw-surf", "--aw-tab-hover", "--aw-sel-quiet"))
    assert min(island, pill) < hover < max(island, pill)
    assert "background:var(--aw-tab-hover)" in _rule(".aw-tabs .q-tab:hover")
    # ✕ on hover: visible on the grey pill and on the blue one (focus); --aw-line equals the pills
    assert "background:var(--aw-sel-quiet-bd)" in _rule(".aw-tab-x:hover")
    on_blue = ".aw-tabgroup:focus-within .aw-tabs .q-tab--active .aw-tab-x:hover"
    assert "background:var(--aw-acc-ring)" in _rule(on_blue)


def test_inactive_tab_not_translucent() -> None:
    """Quasar gives `.q-tab--inactive` opacity .85; `--aw-mute` on an island would drop below 4.5 : 1 in light themes
    (real window: Light 4.23, Sand 4.07). The token carries the colour (contrast in every theme:
    test_text_contrast_on_all_surfaces), the tab stays opaque; a dragged one stays translucent (specificity 0,3,0
    over 0,2,0)."""
    assert "opacity:1" in _rule(".aw-tabs .q-tab--inactive")
    assert "opacity:.45" in _rule(".aw-tabs .q-tab.aw-tab--dragged")


def test_card_in_every_island_has_border() -> None:
    """`.aw-card` is a borderless island only on the frame; inside an island (same colour `--aw-surf`) it would vanish
    without a border."""
    for island in (".aw-center", ".aw-pane", ".aw-panel", ".aw-drawer"):
        assert "border:1px solid var(--aw-line)" in _rule(f"{island} .aw-card"), island


def test_merge_tool_scrolls_in_low_center_footer_stays_visible() -> None:
    """900×600 with the dock open leaves the center ~290 px: the panes must not drop to height 0, the footer buttons
    not below the dock."""
    assert "overflow-y:auto" in _rule(".aw-merge-panel")
    assert "flex:1 0 auto" in _rule(".aw-merge-panel>.aw-fill")      # the body does not shrink below its content
    panes = _rule(".aw-merge-split")
    assert re.search(r"min-height:(1[5-9]\d|2\d\d)px", panes)
    assert "flex:1 1 0px" in panes     # a basis of 0 %/auto would stretch the panes to the content height
    footer = _rule(".aw-merge-foot")
    assert "position:sticky" in footer and "bottom:0" in footer and "background:var(--aw-surf)" in footer


def test_disabled_state_beats_quasar() -> None:
    """Quasar has `.q-btn.disabled{opacity:.7!important}` in the quasar_importants layer; with !important a layer beats
    unlayered style, so our rule must be in NiceGUI's `overrides` layer (before quasar_importants)."""
    i = CSS.index("@layer overrides{")
    block = CSS[i:CSS.index("}}", i)]
    assert "body .q-btn.aw-btn.disabled" in block and "body .q-item.disabled" in block
    assert "opacity:.45 !important" in block
    assert CSS.count("opacity:.45 !important") == 1          # no unlayered rule that would not work


def test_git_log_fills_column_and_adapts_columns() -> None:
    """The list in the Git window fills the height of its column (otherwise the table does not scroll). In a narrow
    list (JetBrains) the hash drops first, then the author and finally the date."""
    listing = CSS[CSS.index(".aw-gitwin .aw-glog-list{"):]
    assert "height:100%" in listing[:listing.index("}")]
    assert "container-type:inline-size" in CSS[CSS.index(".aw-glog-list{"):][:200]

    def below(px: int) -> str:
        block = CSS[CSS.index(f"@container (max-width:{px}px)"):]
        return block[:block.index("\n")]

    assert ".aw-lg-hash{display:none}" in below(900)
    assert ".aw-lg-author{display:none}" in below(560)
    assert ".aw-lg-date{display:none}" in below(300)


EXTRA_THEMES = [t.key for t in theme.THEMES if t.key not in theme.BASE_THEMES]


def test_theme_list() -> None:
    assert [t.key for t in theme.THEMES] == ["light", "dark", "islands", "graphite", "midnight", "contrast", "sand"]
    assert [t.dark for t in theme.THEMES] == [False, True, True, True, True, True, False]
    assert set(theme.TERMINAL_THEMES) == {t.key for t in theme.THEMES}
    assert [k for k, _ in settings.SETTINGS["ui.theme"].options] == ["system", *(t.key for t in theme.THEMES)]
    for t in theme.THEMES:                                  # swatch in the theme menu = frame and island of the theme
        z = _tokens(t.key)
        assert t.swatch == (z["--aw-ink"], z["--aw-surf"]), t.key
        assert z["--aw-surf"] == z["--aw-base"], t.key
        if t.key != "islands":                                # Islands: code surface lighter, as in IntelliJ (§17)
            assert z["--aw-surf"] == z["--aw-code"], t.key


@pytest.mark.parametrize("theme_key", EXTRA_THEMES)
def test_extra_theme_is_body_class(theme_key: str) -> None:
    t = theme.get_theme(theme_key)
    assert theme.resolve(theme_key, system_dark=not t.dark).key == theme_key  # a chosen theme ignores the system
    assert theme.body_class(theme_key) == f"aw-theme-{theme_key}" and f"body.aw-theme-{theme_key}{{" in CSS
    # the extra theme block must come AFTER the base dark one (same specificity: the later one wins)
    assert CSS.index(f"body.aw-theme-{theme_key}{{") > CSS.index("body.body--dark{")
    assert theme.terminal_theme(t.dark, theme_key) == theme.TERMINAL_THEMES[theme_key]
    # the system switched away from what the stored theme shows: the base palette of that lightness
    assert theme.terminal_theme(not t.dark, theme_key) == theme.TERMINAL_THEMES["light" if t.dark else "dark"]
    from agenticworkspace import db
    db.set_setting("ui.theme", theme_key)
    assert settings.get("ui.theme") == theme_key
    assert theme.terminal_theme(t.dark) == theme.TERMINAL_THEMES[theme_key]  # without a key: the stored theme


def test_base_themes_have_no_class_and_unknown_is_default() -> None:
    assert theme.body_class("light") == theme.body_class("dark") == theme.body_class("system") == ""
    assert theme.body_class("unknown") == "" and theme.get_theme("unknown") is None
    from agenticworkspace import db
    db.set_setting("ui.theme", "unknown")
    assert settings.get("ui.theme") == "islands"                # an unknown stored value → the default theme


def test_no_blue_accent() -> None:
    """Only the Islands theme has the blue accent (IntelliJ) — in its token block; nowhere else."""
    islands_block = next(t for s, t in RULES if s == "body.aw-theme-islands")
    no_islands = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S).replace(islands_block, "").lower()
    terminals = str({k: v for k, v in theme.TERMINAL_THEMES.items() if k != "islands"}).lower()
    for old in ("#3871e1", "#3366d1", "#2f5ec0", "#d3e0fa", "#a7c5ff", "#2954a8", "#233558", "#2e4d89", "#548af7",
                "#2f6ae0"):
        assert old not in no_islands, old
        assert old not in terminals, old
    z = _tokens("islands")
    assert (z["--aw-acc-tint"], z["--aw-acc-ring"]) == ("#233558", "#2e4d89")   # measured on an IntelliJ screenshot
    assert (z["--aw-ink"], z["--aw-surf"], z["--aw-text"]) == ("#26282c", "#191a1c", "#d1d3d9")


def test_islands_theme_shape() -> None:
    """Islands: rounder borderless islands, panel titles in sentence case, a full selection without a ring; all only
    for the theme class, the rules of other themes stay."""
    z = _tokens("islands")
    assert (z["--aw-r-island"], z["--aw-gap"], z["--aw-r-lg"]) == ("10px", "5px", "8px")
    def exact(selector: str) -> str:                         # :is(a,b) — do not split the selector list at commas
        return next(t for s, t in RULES if s == selector)

    assert "--aw-r-island:12px" in exact("body.aw-theme-islands.aw-comfortable")
    assert "border-color:var(--aw-surf)" in exact("body.aw-theme-islands :is(.aw-pane,.aw-panel,.aw-cgroup)")
    title = exact("body.aw-theme-islands .aw-eyebrow")
    assert "text-transform:none" in title and "var(--aw-ui)" in title
    assert "box-shadow:none" in exact("body.aw-theme-islands .aw-row--on:not(.aw-row--error)")
    assert "var(--aw-btn-bd,var(--aw-acc))" in _rule("body .q-btn.aw-btn")
    assert z["--aw-code-text"] == "#bcbec4"                  # code text is not almost white as in darcula
    assert (z["--aw-code"], z["--aw-surf"]) == ("#1e1f22", "#191a1c")   # code lighter than the island (IntelliJ)
    assert "background:var(--aw-surf)" in exact(           # the bottom panel and terminal stay on the island
        "body.aw-theme-islands :is(.aw-dock,.aw-termwrap)")
    assert "color:var(--aw-code-text)" in exact("body.aw-theme-islands .aw-editor .cm-editor")
    for selector, body in RULES:                           # Islands shape tokens are read only in theme rules
        if ("--aw-ft-" in body or "--aw-code-text" in body
                or ("--aw-btn-bd" in body and selector != "body .q-btn.aw-btn")):
            parts = re.split(r",(?![^()]*\))", selector)     # commas outside :is(…)
            assert all(s.strip().startswith("body.aw-theme-islands") for s in parts), selector


def test_tab_group_line_not_covered() -> None:
    """The group (.aw-tabgroup) draws the bottom line; children with their own background would cover it and it would
    only peek out in the gap."""
    assert "inset 0 -1px 0" in _rule(".aw-tabgroup")
    for child in (".aw-tabgroup > .aw-tabs", ".aw-tabgroup > .aw-dock-head"):
        assert re.search(r"background:\s*transparent", _rule(child)), child


def test_hex_light_tokens() -> None:
    z = _tokens("light")
    assert (z["--aw-ink"], z["--aw-surf"], z["--aw-line"], z["--aw-text"], z["--aw-acc"]) == (
        "#f3efee", "#fffcfc", "#dbd7da", "#01011b", "#31263b")
    assert z["--aw-acc-btn"] == "#31263b" and z["--aw-on-acc"] == "#fffcfc"
    for new_token in ("--aw-text-2", "--aw-line-soft", "--aw-line-dash", "--aw-acc-halo", "--aw-term-bg"):
        assert new_token in z, new_token


@pytest.mark.parametrize("theme_key", THEMES)
def test_secondary_text_contrast(theme_key: str) -> None:
    z = _tokens(theme_key)
    for base in ("--aw-surf", "--aw-raise", "--aw-ink", "--aw-acc-tint"):
        assert contrast(z["--aw-text-2"], z[base]) >= 4.5, base


@pytest.mark.parametrize("theme_key", THEMES)
def test_secondary_text_on_hovered_menu_row(theme_key: str) -> None:
    z = _tokens(theme_key)
    assert contrast(z["--aw-text-2"], z["--aw-line"]) >= 4.5


@pytest.mark.parametrize("muted", [".aw-bm-detail", ".aw-bm-ab", ".aw-bm-up", ".aw-kbd"])
def test_muted_menu_text_is_secondary_on_hover(muted: str) -> None:
    """A hovered/selected menu row is `--aw-line`; `--aw-mute` on it drops below 4.5 : 1 in three themes."""
    [(selector, _)] = [(s, t) for s, t in RULES if muted in s and ".q-item:is(" in s and "--aw-text-2" in t]
    for state in (":hover", ":focus", ".q-manual-focusable--focused"):
        assert state in selector, state


def test_menu_button_tooltip_hidden_while_menu_open() -> None:
    assert "body:has(.q-menu) .q-tooltip.aw-tip-menu{display:none}" in CSS


@pytest.mark.parametrize("theme_key", THEMES)
def test_theme_swatch_comes_from_tokens(theme_key: str) -> None:
    z = _tokens(theme_key)
    assert theme.get_theme(theme_key).swatch == (z["--aw-ink"], z["--aw-surf"])


def test_hex_shapes() -> None:
    z = _tokens("light")
    assert (z["--aw-r"], z["--aw-r-btn"], z["--aw-r-top"], z["--aw-r-island"]) == ("6px", "7px", "9px", "6px")
    assert "border-radius:var(--aw-r-btn)" in _rule("body .q-btn.aw-btn")
    top = _rule("body .q-btn.aw-btn--top")
    assert "border-radius:var(--aw-r-top)" in top and "height:30px" in top and "font-weight:600" in top
    assert "var(--aw-acc-tint)" in _rule("body .q-btn.aw-btn--top-acc")
    assert "dashed" in CSS and "var(--aw-line-dash)" in CSS
    for island in (".aw-pane", ".aw-cgroup"):             # each tab group is a center island
        assert "border:1px solid var(--aw-line)" in _rule(island), island
    assert "border-bottom:1px solid var(--aw-line-soft)" in _rule(".aw-phead")
    assert "var(--aw-line-soft)" in _rule(".aw-tabs")
    assert "border-top:1px dashed var(--aw-line-dash)" in _rule(".aw-commit")
    eyebrow = _rule(".aw-eyebrow")
    assert "text-transform:uppercase" in eyebrow and "letter-spacing:.08em" in eyebrow
    assert "color:var(--aw-text-2)" in eyebrow
    tip = _rule("body .q-tooltip")
    assert "background:var(--aw-text)" in tip and "color:var(--aw-surf)" in tip
    focus = _rule("body .q-field--outlined.q-field--focused .q-field__control:after")
    assert "var(--aw-acc)" in focus and "0 0 0 3px var(--aw-acc-halo)" in focus
    checkbox = _rule("body .q-checkbox__bg")
    assert "width:14px" in checkbox and "border-radius:2px" in checkbox


def test_accent_not_on_text() -> None:
    for selector, body in RULES:
        colour = re.search(r"(?<![-\w])color\s*:\s*var\((--aw-acc(?:-text)?)\)", body)
        assert not colour, selector            # allowed only: border, box-shadow, background, caret


def test_commit_buttons_stay_in_panel() -> None:
    # "Commit & Push…" (split button) shrinks, "Commit" does not; the row does not wrap past the panel width
    assert "flex-wrap:nowrap" in _rule(".aw-commit-actions")
    for selector in (".aw-commit-actions .aw-splitbtn", ".aw-commit-actions .aw-splitbtn-main"):
        assert "min-width:0" in _rule(selector) and "flex:1 1 0" in _rule(selector), selector


def test_commit_buttons_narrow_padding_in_narrow_panel() -> None:
    # at the minimum panel width (264 px) "Commit in Push…" / "Commit & Push…" fit without "…": both buttons of the row
    # get the narrower padding (the ▾ part keeps its own 0)
    narrow = [b for b in re.findall(r"@container \(max-width:300px\)\{((?:[^{}]*\{[^{}]*\})*)\s*\}", CSS)
              if "aw-commit-kbd" in b]
    assert len(narrow) == 1
    rules = _parse_rules(narrow[0])
    padded = next(s for s, t in rules if "padding:0 var(--aw-s2)" in t)
    assert {x.strip() for x in padded.split(",")} == {"body .aw-commit-actions>.q-btn.aw-btn",
                                                       "body .aw-commit-actions .q-btn.aw-btn.aw-splitbtn-main"}


def test_panel_titles_and_top_bar_buttons() -> None:
    code = "".join(p.read_text(encoding="utf-8") for p in sorted((PKG / "ui" / "workspace").glob("*.py")))
    assert code.count("aw-eyebrow") >= 2                     # "Files", "Changes"
    assert code.count('"aw-btn aw-btn--top"') == 1 and '"aw-btn aw-btn--top aw-btn--top-acc"' in code
    assert 'ui.button(name.capitalize(), icon=icon' in code and 'ui.button("Commit", icon="check"' in code


def test_only_loaded_font_weights() -> None:
    """Only the weights Sans 400/500/600 and Mono 400/500 are loaded — the browser would fake others (synthetic
    bold)."""
    stripped = re.sub(r"@font-face\s*\{[^}]*\}", "", re.sub(r"/\*.*?\*/", "", CSS, flags=re.S))
    assert not re.search(r"font(?:-weight)?:\s*(?:[1-3789]00|bold)\b", stripped)
    assert not re.search(r"font:\s*[6-9]00[^;}]*var\(--aw-mono\)", stripped)


def test_narrow_group_hides_tab_icons() -> None:
    """A group of the split center below 200 px: the file kind icon hides (the name gets ~20 px), the "modified" dot
    and ✕ stay; the container is named so the query does not apply to dock tabs."""
    stripped = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    assert re.search(r"\.aw-cgroup>\.aw-tabgroup--lead\{[^}]*container:\s*aw-group\s*/\s*inline-size", stripped)
    m = re.search(r"@container aw-group \(max-width:\s*200px\)\s*\{(.*?\})\s*\}", stripped, flags=re.S)
    assert m, "no query for a narrow group"
    hide = re.search(r"([^{}]+)\{[^}]*display:\s*none", m.group(1))
    assert hide and ":not(.aw-tab-x)" in hide.group(1) and ":not(.aw-dot)" in hide.group(1)


def test_notification_action_as_link() -> None:
    """The only action of a notification (e.g. "Push" after a merge) is a link: text colour, always underlined
    (DESIGN §1, §7)."""
    rules = [t for s, t in _parse_rules(CSS) if ".aw-toast__action" in s]
    assert any(re.search(r"(?<![-\w])color:\s*var\(--aw-text\)", t) and "text-decoration:underline" in t
               for t in rules)


def test_notification_action_has_focus_outline() -> None:
    """Quasar adds `.no-outline` to notification buttons (`outline:0 !important` in a layer) — the action has its own
    outline in `@layer overrides` with `!important` (DESIGN §7 focus)."""
    stripped = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    m = re.search(r"@layer overrides\{[^{}]*\.aw-toast__action:focus-visible\{([^}]*)\}", stripped)
    assert m and re.search(r"outline:\s*2px solid var\(--aw-acc-text\)\s*!important", m.group(1))


def test_waiting_sign_in_empty_center_stays_14_px() -> None:
    """The icon size in the task rows of the empty center does not apply to the agent state sign (DESIGN §5.3:
    "waiting" 14 px)."""
    rules = [s for s, t in RULES if ".aw-empty-task" in s and ".q-icon" in s and "font-size" in t]
    assert rules and all(":not(.aw-agent-sign)" in s for s in rules), rules


def test_chat_text_not_below_13_px() -> None:
    """12 px only for `.aw-tag`, `.aw-count`, `.aw-kbd`, `.aw-eyebrow` (DESIGN §2.2); in Chat (the time too) ≥ 13 px."""
    rules = [(s, t) for s, t in RULES if ".aw-chat" in s]
    assert rules
    for selector, body in rules:
        assert "--aw-fs-tag" not in body, selector
        for px in re.findall(r"font(?:-size)?\s*:[^;]*?(\d+(?:\.\d+)?)px", body):
            assert float(px) >= 13, f"{selector}: {px}px"


def test_tab_with_long_name_leaves_no_gap_before_plus() -> None:
    """A width limit in percent is ignored at the natural width of the tab strip: the strip would grow by the whole
    name and leave empty space before "+". So the tab content has a limit in px (tab 220 px = 200 px content
    + 2 × 10 px)."""
    assert "max-width:200px" in _rule(".aw-tabs .q-tab__content")


def test_decided_card_without_accent_ring() -> None:
    """The `--aw-acc-ring` ring marks only a card waiting for you; after the decision the outline is neutral."""
    assert "border-color:var(--aw-line)" in _rule(".aw-chat-perm--done")


def test_chat_and_activity_side_by_side() -> None:
    """The chat panel is a row (chat | "Activity" strip). `.aw-panels .q-tab-panel` (column) has specificity 0,2,0:
    with `.aw-chatpanel` alone the panel would stay a column, the strip would take the whole height, the chat height 0
    and the input would show at the top, covered by the strip. Without `gap:0` NiceGUI's panel gap (16 px) would stay
    between the chat and the strip."""
    panel = _rule(".aw-panels .q-tab-panel.aw-chatpanel")
    assert "flex-direction:row" in panel and "gap:0" in panel


def test_buttons_have_focus_ring() -> None:
    """Quasar adds `.no-outline` to buttons (`outline:0 !important`): the 2 px ring for `.aw-btn` is in
    `@layer overrides`."""
    stripped = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    m = re.search(r"@layer overrides\{[^{}]*body \.q-btn\.aw-btn:focus-visible\{([^}]*)\}", stripped)
    assert m and re.search(r"outline:\s*2px solid var\(--aw-acc-text\)\s*!important", m.group(1))


def test_permission_sections_separated_with_shared_rules_too() -> None:
    """Settings → Permissions: between "This project" and "All projects" there may be the project's shared rules (read
    only) — the section spacing must not require the sections to be neighbours (screenshot 2026-12-17: "All projects"
    right below them)."""
    assert "margin-top:var(--aw-s5)" in _rule(".aw-perm-sec~.aw-perm-sec")


def test_permission_card_explanation_in_ui_font() -> None:
    """"Always in this project": the explanation is interface text (Sans, muted), selectable; Mono stays for the
    parameters."""
    body = _rule(".aw-chat-perm-hint")
    assert body and "--aw-mono" not in body and "var(--aw-text-2)" in body
    assert "--aw-mono" in _rule(".aw-chat-perm-params")
    selection = next(m for m in re.finditer(r":is\(([^)]*)\)\{user-select:text", CSS) if ".aw-chat-perm-params" in m[1])
    assert ".aw-chat-perm-hint" in selection[1]


def test_environment_in_top_bar_does_not_shorten() -> None:
    """The environment is whole or hidden (below 1100 px): the scrolling project tabs give the space (DESIGN, top bar
    shrinking). In the real window on 2026-12-17 it shortened to "Win…" with 7 projects."""
    assert "flex:none" in _rule(".aw-title .aw-env")
    assert re.search(r"@media \(max-width:1099px\)\{\.aw-title \.aw-env\{display:none\}\}", CSS)


# --- syntax colours (editor, Chat, diffs share the `--aw-cm-*` tokens) --------------------------------------------
SYNTAX_KINDS = ("k", "kc", "a", "n", "s", "c", "m", "t", "cls", "tag", "f", "v", "p", "o", "h")
SYNTAX_TOKENS = [f"--aw-cm-{k}" for k in SYNTAX_KINDS]
CODE_BACKGROUNDS = ("--aw-code", "--aw-active-line", "--aw-surf", "--aw-term-bg", "--aw-add-bg", "--aw-del-bg")
SYNTAX_JS = (PKG / "assets" / "syntax.js").read_text(encoding="utf-8")


def _syntax_map() -> dict[str, dict[str, str]]:
    """The colour map of `assets/syntax.js` (CodeMirror theme → original colour → token suffix)."""
    return json.loads(re.search(r"const MAP = (\{.*?\});", SYNTAX_JS, flags=re.S).group(1))


@pytest.mark.parametrize("theme_key", THEMES)
def test_syntax_colours_readable_on_every_code_background(theme_key: str) -> None:
    """DESIGN §2.4: every syntax colour ≥ 4.5 : 1 on the editor, its active line, code in Chat and diff lines;
    line numbers too (also on the active line)."""
    z = _tokens(theme_key)
    bad = [f"{tok} on {bg}: {contrast(z[tok], z[bg]):.2f}" for tok in SYNTAX_TOKENS for bg in CODE_BACKGROUNDS
           if contrast(z[tok], z[bg]) < 4.5]
    assert not bad, bad
    for bg in ("--aw-code", "--aw-active-line", "--aw-term-bg"):
        assert contrast(z["--aw-gutter"], z[bg]) >= 4.5, bg


def _bundle_theme_colours(export: str) -> set[str]:
    """Colours of a CodeMirror theme's style list (`darculaDarkStyle`, `vscodeLightStyle`) in the installed NiceGUI
    bundle: the minified name of the exported array, then its literal up to the matching bracket."""
    import nicegui

    dist = Path(nicegui.__file__).parent / "elements" / "codemirror" / "dist"
    for path in dist.glob("index-*.js"):
        src = path.read_text(encoding="utf-8")
        alias = re.search(rf"\b{export}:([\w$]+)", src)
        if alias is None:
            continue
        start = re.search(rf"[,;\s]{re.escape(alias.group(1))}=\[", src).end() - 1
        depth = 0
        for end in range(start, len(src)):
            depth += {"[": 1, "]": -1}.get(src[end], 0)
            if depth == 0:
                break
        return {c.lower() for c in re.findall(r'color:"(#[0-9a-fA-F]{6})"', src[start:end])}
    raise AssertionError(f"{export} not found in {dist}")


@pytest.mark.parametrize(("name", "export"), [("darcula", "darculaDarkStyle"), ("vscodeLight", "vscodeLightStyle")])
def test_syntax_map_covers_every_theme_colour(name: str, export: str) -> None:
    """After a NiceGUI upgrade a new or changed theme colour would keep its original (maybe unreadable) value."""
    colours = _bundle_theme_colours(export)
    assert colours, export
    assert colours <= set(_syntax_map()[name]), colours - set(_syntax_map()[name])


def test_syntax_script_is_loaded_and_scoped_to_editors() -> None:
    assert set(_syntax_map()) == {theme.editor_theme(True), theme.editor_theme(False)}
    assert ".cm-editor " in SYNTAX_JS and "var(--aw-cm-" in SYNTAX_JS
    assert 'asset_url("syntax.js")' in (PKG / "ui" / "components" / "theme.py").read_text(encoding="utf-8")


def test_js_globals_used_from_python_exist() -> None:
    """Every `window.awX` the Python side calls is defined by an asset script or by Python itself."""
    used = {m for f in PKG.rglob("*.py") for m in re.findall(r"window\.(aw[A-Z]\w*)", f.read_text("utf-8"))}
    defined = {m for f in [*ASSETS.glob("*.js"), *PKG.rglob("*.py")]
               for m in re.findall(r"window\.(aw[A-Z]\w*)\s*=", f.read_text("utf-8"))}
    assert used <= defined, sorted(used - defined)
