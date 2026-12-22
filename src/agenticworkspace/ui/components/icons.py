"""Lucide icons through one mapping, and coloured file icons (DESIGN.md §2.9).

The code uses Material icon names everywhere (`ui.icon("folder")`, `icon="close"`); Quasar's `iconMapFn` maps them
on render to the class `aw-ic aw-ic-<lucide>`, and the style draws the icon with a mask from the local file
`assets/icons/<lucide>.svg` in the text colour. A name missing from `ICONS` stays a Material icon — nothing is blank.

File icons (`tree.icon_for` → `fi-<icon>`, projects/file_icons) are coloured: `iconMapFn` gives them the class
`aw-fi aw-fi-<icon>`, and the style draws the image `assets/file-icons/<icon>.svg` (in light themes
`<icon>_light.svg`, where it exists), not a mask.
"""
from __future__ import annotations

import json
from functools import cache
from importlib.resources import files
from pathlib import Path

from agenticworkspace.projects import file_icons

# Material name → Lucide name; meaning before shape. Every icon name in the code must be here (tests/test_icons.py).
ICONS: dict[str, str] = {
    # files and folders
    "folder": "folder", "folder_open": "folder-open", "folder_off": "folder-x", "description": "file-text",
    "article": "file-text", "storage": "database", "drive_file_move": "file-symlink", "difference": "file-diff",
    # image and HTML page preview
    "zoom_in": "zoom-in", "zoom_out": "zoom-out", "fit_screen": "scan", "image_not_supported": "image-off",
    "image": "image", "visibility": "eye", "table": "table",
    # frame, views, settings
    "workspaces": "layout-grid", "hub": "git-fork", "terminal": "square-terminal", "settings": "settings",
    "build": "wrench", "palette": "palette", "contrast": "contrast", "vertical_split": "panel-right",
    "view_sidebar": "panel-left", "open_in_full": "maximize-2", "close_fullscreen": "minimize-2",
    "open_in_new": "external-link", "auto_awesome": "sparkles", "smart_toy": "bot",
    "auto_fix_high": "wand-sparkles", "forum": "messages-square",
    # actions
    "add": "plus", "remove": "minus", "horizontal_rule": "minus", "edit": "pencil", "close": "x", "clear": "x",
    "check": "check", "done": "check", "refresh": "refresh-cw", "search": "search", "search_off": "search-x",
    "download": "arrow-down-to-line", "upload": "arrow-up-from-line", "sync_alt": "arrow-down-up",
    "more_vert": "ellipsis-vertical", "more_horiz": "ellipsis", "content_copy": "copy", "delete_sweep": "trash-2",
    "delete_outline": "trash-2", "key": "key",
    "save": "save", "undo": "undo-2", "redo": "redo-2", "restore": "history", "history": "history",
    "restart_alt": "rotate-ccw", "play_arrow": "play", "list": "list", "playlist_add_check": "list-checks",
    "link": "link", "link_off": "unlink", "lock": "lock", "public": "globe", "login": "log-in",
    "account_circle": "circle-user", "verified_user": "shield-check", "sell": "tag", "star": "star",
    # arrows: the collapsible arrows (tree, groups, pickers) are our own `caret-*` in the Lucide style, but on a 20 px
    # grid — at 16 px the stroke is 1.2 px (Lucide 24 px gives only 1 px), sharper and closer to the JetBrains arrows
    "chevron_right": "caret-right", "chevron_left": "caret-left", "expand_more": "caret-down",
    "expand_less": "caret-up", "arrow_drop_down": "caret-down", "keyboard_arrow_down": "caret-down",
    "keyboard_arrow_up": "caret-up", "keyboard_arrow_left": "caret-left",
    "keyboard_arrow_right": "caret-right", "arrow_forward": "arrow-right", "arrow_back": "arrow-left",
    "arrow_downward": "arrow-down", "arrow_upward": "arrow-up",
    # Git
    "account_tree": "git-branch", "fork_right": "git-branch", "call_merge": "git-merge", "merge_type": "git-merge",
    "merge": "git-merge", "commit": "git-commit-horizontal", "call_split": "split", "move_down": "cherry",
    "move_up": "arrow-up-to-line", "compare_arrows": "git-compare", "cloud_queue": "cloud", "cloud_off": "cloud-off",
    "schedule": "clock", "access_time": "clock",
    # states
    "check_circle": "circle-check", "error": "circle-x", "cancel": "circle-x", "error_outline": "circle-alert",
    "priority_high": "circle-alert", "warning": "triangle-alert", "warning_amber": "triangle-alert",
    "info": "info", "block": "ban", "pending": "loader-circle", "remove_circle_outline": "circle-minus",
    "circle": "circle", "lens": "circle", "radio_button_unchecked": "circle",
}


def icons_dir() -> Path:
    return Path(str(files("agenticworkspace") / "assets" / "icons"))


_FILE_ICONS_URL = "/assets/file-icons"


def file_icons_dir() -> Path:
    return Path(str(files("agenticworkspace") / "assets" / "file-icons"))


@cache
def _version() -> int:
    """Last modification time of the icons: after an app update WebView does not take the old ones from its cache."""
    try:
        return int(max(p.stat().st_mtime for d in (icons_dir(), file_icons_dir()) for p in d.glob("*.svg")))
    except (OSError, ValueError):
        return 0


@cache
def head_html() -> str:
    """Style for `<head>`: every Lucide icon gets a class with the URL of its mask (drawn by `.q-icon.aw-ic` in
    style.css), every file icon a class with its image (`.q-icon.aw-fi`), in light themes the `_light` variant where it
    exists."""
    ver = _version()
    rules = "".join(f'.aw-ic-{name}{{--aw-ic-src:url("/assets/icons/{name}.svg?v={ver}")}}'
                    for name in sorted(set(ICONS.values())))
    rules += "".join(f'.aw-fi-{name}{{--aw-fi-src:url("{_FILE_ICONS_URL}/{name}.svg?v={ver}")}}'
                     for name in file_icons.all_icons())
    rules += "".join(f'body:not(.body--dark) .aw-fi-{name}'
                     f'{{--aw-fi-src:url("{_FILE_ICONS_URL}/{name}_light.svg?v={ver}")}}'
                     for name in sorted(file_icons.LIGHT))
    return f"<style>{rules}</style>"


@cache
def body_html() -> str:
    """Script for `<body>`: runs after Quasar (in `<head>` with `defer`) and before the app mounts, so Lucide icons are
    there on the first render. A file icon name (`fi-<icon>`) gets a class with its image. For a name missing from the
    mapping the function returns nothing — the Material icon stays."""
    table = json.dumps(ICONS, separators=(",", ":"), sort_keys=True)
    files_ = json.dumps(file_icons.all_icons(), separators=(",", ":"))
    return ('<script type="module">'
            f"window.awIcons={table};"
            f"window.awFileIcons=new Set({files_});"
            "if(window.Quasar&&Quasar.IconSet){Quasar.IconSet.iconMapFn=(name)=>{"
            f'const file=name.startsWith("{file_icons.PREFIX}")&&window.awFileIcons.has(name.slice('
            f'{len(file_icons.PREFIX)}))?name.slice({len(file_icons.PREFIX)}):null;'
            'if(file)return{cls:"aw-fi aw-fi-"+file,content:" "};'
            "const lucide=Object.hasOwn(window.awIcons,name)?window.awIcons[name]:null;"
            'if(lucide)return{cls:"aw-ic aw-ic-"+lucide,content:" "};'
            "};}"
            "</script>")
