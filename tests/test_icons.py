"""Lucide icons (DESIGN.md §2.9): every icon name in the code has a mapping and a local SVG file."""
from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path

from agenticworkspace.ui.components import icons

SRC = Path(str(files("agenticworkspace")))
ASSETS = SRC / "assets"
ICON = re.compile(r'(?:ui\.icon\(|icon=|icon=\\?["\'])\s*["\']([a-z][a-z0-9_]+)["\']')
NAME = re.compile(r"[a-z][a-z0-9_]+")
ICON_ARGUMENT = {"icon": 0, "empty": 0, "_line": 0, "_btn": 1, "_group": 3}   # call → position of the icon name
MAPPINGS = {"_ICON": None, "_ICONS": None, "AREA_LABELS": 1, "RAIL": 1}  # name → tuple position (None = value)


def _strings(node: ast.AST | None) -> Iterator[str]:
    """Strings an expression can return: a constant or both branches of a conditional expression."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    elif isinstance(node, ast.IfExp):
        yield from _strings(node.body)
        yield from _strings(node.orelse)


def _at(node: ast.AST, i: int | None) -> ast.AST | None:
    if i is None:
        return node
    return node.elts[i] if isinstance(node, ast.Tuple) and len(node.elts) > i else None


def _call_name(call: ast.Call) -> str:
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""


def _icon_position(target: ast.AST) -> int | None:
    """Position of the `icon` variable in a target tuple (`for key, icon, label in …`, `icon, cls, text = …`)."""
    if isinstance(target, ast.Tuple):
        for i, el in enumerate(target.elts):
            if isinstance(el, ast.Name) and el.id == "icon":
                return i
    return None


def _from_tree(tree: ast.AST) -> Iterator[str]:
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            for kw in n.keywords:
                if kw.arg == "icon":
                    yield from _strings(kw.value)
            i = ICON_ARGUMENT.get(_call_name(n))
            if i is not None and len(n.args) > i:
                yield from _strings(n.args[i])
        elif isinstance(n, ast.Assign | ast.AnnAssign) and n.value is not None:
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            for t in targets:
                if isinstance(t, ast.Name) and t.id == "icon":
                    yield from _strings(n.value)
                elif isinstance(t, ast.Name) and t.id in MAPPINGS:
                    values = n.value.values if isinstance(n.value, ast.Dict) else getattr(n.value, "elts", [])
                    for v in values:
                        yield from _strings(_at(v, MAPPINGS[t.id]))
                elif (i := _icon_position(t)) is not None:
                    yield from _strings(_at(n.value, i))
        elif isinstance(n, ast.For) and (i := _icon_position(n.target)) is not None:
            for v in getattr(n.iter, "elts", []):
                yield from _strings(_at(v, i))
        elif isinstance(n, ast.JoinedStr):                       # props(f"icon={'a' if x else 'b'} …")
            for prev, cur in zip(n.values, n.values[1:], strict=False):
                if (isinstance(prev, ast.Constant) and str(prev.value).endswith("icon=")
                        and isinstance(cur, ast.FormattedValue)):
                    yield from _strings(cur.value)


def _names_in_code() -> set[str]:
    names: set[str] = set()
    for p in SRC.rglob("*.py"):
        if "_studio" in p.parts or p.name == "icons.py":
            continue
        text = p.read_text("utf-8")
        names.update(ICON.findall(text))
        names.update(s for s in _from_tree(ast.parse(text)) if NAME.fullmatch(s))
    return names


def test_every_icon_in_code_has_mapping_and_file() -> None:
    names = _names_in_code()
    assert names, "no icons found"
    for dynamic in ("sync_alt", "hub", "edit", "pending", "close_fullscreen", "cloud_off", "build", "storage",
                    "radio_button_unchecked", "move_down", "remove", "commit", "folder_off", "arrow_upward"):
        assert dynamic in names, f"collection misses {dynamic}"
    assert not names - set(icons.ICONS), sorted(names - set(icons.ICONS))
    for lucide in set(icons.ICONS.values()):
        svg = (ASSETS / "icons" / f"{lucide}.svg").read_text("utf-8")
        assert "<svg" in svg and "currentColor" in svg and "<script" not in svg, lucide
        assert 'stroke-width="1.5"' in svg, lucide


def test_folder_holds_only_used_icons_and_licence() -> None:
    names = {p.name for p in (ASSETS / "icons").iterdir()}
    assert names == {f"{n}.svg" for n in icons.ICONS.values()} | {"LICENSE-lucide.txt"}


def test_quasar_builtin_icons_are_mapped() -> None:
    for name in ("arrow_drop_down", "cancel", "clear", "done", "chevron_left", "chevron_right", "keyboard_arrow_down",
                 "keyboard_arrow_up", "arrow_back", "priority_high", "info", "warning", "error", "check_circle"):
        assert name in icons.ICONS, name


def test_unknown_name_stays_material() -> None:
    assert "no_such_icon" not in icons.ICONS
    script = icons.body_html()
    # mapFn returns a class only for a name from the table (own key, not inherited); for an unknown one nothing →
    # a Material icon
    assert "Quasar.IconSet.iconMapFn=(name)=>{" in script
    assert "Object.hasOwn(window.awIcons,name)?window.awIcons[name]:null" in script
    assert script.count("return") == 2 and 'if(lucide)return{cls:"aw-ic aw-ic-"+lucide' in script
    # a file icon name (fi-<icon>) gets the image class only if the icon is in the set (DESIGN §2.9)
    assert 'name.startsWith("fi-")&&window.awFileIcons.has(name.slice(3))' in script
    assert 'if(file)return{cls:"aw-fi aw-fi-"+file' in script
    assert "else" not in script
    assert '"no_such_icon"' not in script


def test_icon_style_local_with_mask() -> None:
    head = icons.head_html()
    assert "://" not in head and "://" not in icons.body_html()       # local paths only (the `http` icon is for .http)
    for lucide in set(icons.ICONS.values()):
        assert f".aw-ic-{lucide}{{" in head, lucide
    assert head.count("/assets/icons/") == len(set(icons.ICONS.values()))
    css = (ASSETS / "style.css").read_text("utf-8")
    assert re.search(r"\.q-icon\.aw-ic\{[^}]*mask:var\(--aw-ic-src\)[^}]*\}", css)
    assert "--aw-ic:16px;--aw-ic-rail:18px;--aw-ic-empty:22px" in css
