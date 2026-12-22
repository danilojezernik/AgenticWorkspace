"""Image preview in an editor tab: a surface with `<img>` and zoom controls in the file bar.

The image comes as a `data:` URL (`core.images`); zoom, fit and the pointer anchor run in the browser
(`assets/image.js`), with no round trip to the server. The server learns only the size on load and an error (design
2026-11-29-predogled-slik).
"""
from __future__ import annotations

from collections.abc import Callable

from nicegui import ui

from agenticworkspace.core import images
from agenticworkspace.i18n import t
from agenticworkspace.ui.components import theme

# `loaded` returns null when the last good image reloads after an error — not a new image, the server learns nothing
_LOAD_JS = "(e) => { const m = window.awImage.loaded(e.target); if (m) emit(m[0], m[1]); }"
_ERROR_JS = "(e) => { window.awImage.error(e.target); emit(); }"


class ImageView:
    def __init__(self, name: str, kind: images.Kind, controls: ui.element, *,
                 on_loaded: Callable[[float, float], None], on_failed: Callable[[], None]) -> None:
        self.kind = kind
        self.surface = ui.element("div").classes("aw-image").props("tabindex=0").mark("image-surface")
        with self.surface:
            self.img = theme.attrs(ui.element("img"), {"alt": name, "draggable": "false", "data-kind": kind})
            self.img.mark("image")
        # args=None (default): with `args=[]` NiceGUI would drop the size from `emit`
        self.img.on("load", lambda e: on_loaded(*e.args), js_handler=_LOAD_JS)
        self.img.on("error", lambda _e: on_failed(), js_handler=_ERROR_JS)
        target = f"getHtmlElement({self.surface.id})"
        with controls:
            with ui.row().classes("aw-image-tools") as self.zoom:
                self._button("zoom_out", t("image.zoom_out"), f"window.awImage.step({target}, -1)",
                             "image-zoom-out")
                self.percent = ui.element("span").classes("aw-note aw-mono aw-image-percent") \
                    .props('aria-live=polite').mark("image-percent")
                self._button("zoom_in", t("image.zoom_in"), f"window.awImage.step({target}, 1)", "image-zoom-in")
                self._button("fit_screen", t("image.fit"), f"window.awImage.fit({target})", "image-fit")
                btn = ui.button("1:1", color=None).classes("aw-btn aw-btn--sm aw-btn--ghost aw-mono") \
                    .props("no-caps").mark("image-actual")
                self._wire(btn, t("image.actual_size"), f"window.awImage.actual({target})")
        theme.attrs(self.surface, {"data-percent": self.percent.html_id})

    def _button(self, icon: str, label: str, js: str, mark: str) -> None:
        btn = ui.button(icon=icon, color=None).classes("aw-btn aw-btn--sm aw-btn--ghost").props("no-caps").mark(mark)
        self._wire(btn, label, js)

    @staticmethod
    def _wire(btn: ui.button, label: str, js: str) -> None:
        theme.attrs(btn, {"aria-label": label})
        btn.tooltip(label)
        btn.on("click", js_handler=f"() => {js}")          # only in the browser: zooming does not wait for the server

    def set_name(self, name: str) -> None:
        theme.attrs(self.img, {"alt": name})
        self.img.update()

    def set_source(self, url: str, dims: tuple[float, float] | None = None) -> None:
        values = {"src": url}
        if self.kind == "svg":
            w, h = dims or (0, 0)
            values |= {"data-w": f"{w:g}", "data-h": f"{h:g}"}
        theme.attrs(self.img, values)
        self.img.update()
