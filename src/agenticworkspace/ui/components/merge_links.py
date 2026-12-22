"""Gutter between the side pane and the result of the Merge Tool: links, arrows next to changes and synchronized
scrolling.

Drawing and scrolling run in the browser (`merge_links.js`); `merge/view.py` computes the links and anchors."""
from __future__ import annotations

from collections.abc import Callable

from nicegui import ui

from agenticworkspace.i18n import t
from agenticworkspace.merge.view import Link, SideMap

_GLYPH = {"left": "»", "right": "«"}


def link_class(k: Link) -> str:
    if k.kind == "conflict":
        # a rejected side ("×") has the unused tone; the conflict is still unresolved (other side "conf")
        return {"unresolved": "conf", "ignored": "other", "used": "used", "other": "other",
                "manual": "manual"}[k.state]
    return f"{k.change}" + ("-ok" if k.state == "applied" else "")


def link_acts(k: Link, side: str) -> list[dict]:
    """Buttons next to a link: they apply only to this marked part, not to the whole file.

    The arrow always comes first (next to the side pane, at the same place in every state); "×" = reject this part, is
    next to it."""
    g = _GLYPH[side]
    if k.kind == "conflict":
        n = k.index + 1
        if k.state in ("unresolved", "manual"):
            acts = [{"act": "apply", "glyph": g, "label": t(f"merge.links.apply.{side}", n=n)}]
            if k.state == "unresolved":
                acts.append({"act": "ignore", "glyph": "×", "cls": "aw-mg-btn--x",
                             "label": t(f"merge.links.ignore.{side}", n=n)})
            return acts
        if k.state == "other":
            return [{"act": "apply", "glyph": g + "+", "cls": "aw-mg-btn--add",
                     "label": t(f"merge.links.add.{side}", n=n)}]
        return []
    if k.state == "missing":
        return [{"act": "apply", "glyph": g, "label": t(f"merge.links.take.{k.change}_{side}")},
                {"act": "ignore", "glyph": "×", "cls": "aw-mg-btn--x",
                 "label": t(f"merge.links.skip.{k.change}_{side}")}]
    return []


class MergeLinks(ui.element, component="merge_links.js"):
    def __init__(self, pane: ui.codemirror, result: ui.codemirror, side: str,
                 on_act: Callable[[str, str, str], object],
                 on_ready: Callable[[str], object] | None = None) -> None:
        super().__init__()
        self.side = side
        self._props.update({"pane": pane.id, "result": result.id, "side": side, "links": [], "anchors": [],
                            "current": ""})
        self.on("act", lambda e: on_act(side, str((e.args or {}).get("link", "")), str((e.args or {}).get("act", ""))))
        if on_ready is not None:
            self.on("ready", lambda _e: on_ready(side))

    def show(self, side_map: SideMap, current: str) -> None:
        self._props["links"] = [{"id": k.id, "side": list(k.side), "result": list(k.result), "cls": link_class(k),
                                 "acts": link_acts(k, self.side)} for k in side_map.links]
        self._props["anchors"] = [list(p) for p in side_map.anchors]
        self._props["current"] = current
        self.update()
