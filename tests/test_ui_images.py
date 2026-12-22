"""Image preview in the centre (design 2026-11-29-predogled-slik): a mode of the editor tab. The browser does not decode
images here — the test fires the `load` (size) and `error` events on the element marked `image`."""
import asyncio
import os

import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.core import images
from agenticworkspace.i18n import t
from agenticworkspace.projects import service
from agenticworkspace.ui.components import editor_tab
from agenticworkspace.ui.components.editor_tab import MISSING_BANNER, EditorTab
from conftest import wait_until

IMAGE = b"\x89PNG\r\n\x1a\n" + b"\0" * 8          # 16 B
OTHER = b"\x89PNG\r\n\x1a\n" + b"\1" * 8


@pytest.fixture
def ctx(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Projekt"
    root.mkdir()
    (root / "ikona.png").write_bytes(IMAGE)
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    return service.open_project(str(root))


async def _tab(user: User, ctx, rel: str, path: str) -> EditorTab:
    created: list[EditorTab] = []

    @ui.page(path)
    async def page() -> None:
        tabs = ui.tabs()
        panels = ui.tab_panels(tabs)
        tab = EditorTab(ctx, rel, tabs, panels, "darcula", on_close=lambda _e: None, on_state=lambda: None)
        created.append(tab)
        await tab.load()

    await user.open(path)
    await wait_until(lambda: bool(created))
    return created[0]


def _with_mark(user: User, label: str) -> list[ui.element]:
    """Elements with the mark; `user.find` would fail with no match, here an empty list is the answer."""
    return [e for e in user.client.elements.values() if label in e._markers]


def _img(user: User) -> ui.element | None:
    return next(iter(_with_mark(user, "image")), None)


def _no_editor(user: User) -> bool:
    return not any(isinstance(e, ui.codemirror) for e in user.client.elements.values())


async def test_click_on_image_in_tree_opens_preview(user: User, ctx) -> None:
    await user.open("/work")
    user.find(marker="tree:ikona.png").click()
    await wait_until(lambda: _img(user) is not None)
    img = _img(user)
    assert img.props["src"].startswith("data:image/png;base64,")
    assert img.props["data-kind"] == "raster"
    assert img.props["alt"] == "ikona.png"
    assert _no_editor(user)
    await user.should_see("16 B")
    for label in ("image-zoom-in", "image-zoom-out", "image-fit", "image-actual", "image-percent"):
        assert user.find(marker=label).elements, label


async def test_size_after_loading(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "ikona.png", "/_t_image_size")
    assert not tab.dims.visible                         # no size until the browser loads it
    user.find(marker="image").trigger("load", [64, 32])
    assert tab.dims.text == "64 × 32 px" and tab.dims.visible
    assert tab.save_btn.visible is False
    assert tab.status_text == ""
    # the surface and controls are linked: the buttons call image.js on this surface, the percent is a label in the row
    surface = next(iter(user.find(marker="image-surface").elements))
    percent = next(iter(user.find(marker="image-percent").elements))
    assert surface.props["data-percent"] == percent.html_id
    assert surface.props["tabindex"] == "0"


async def test_broken_then_fixed_image(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "ikona.png", "/_t_image_broken")
    user.find(marker="image").trigger("error")
    await user.should_see("Slike ni mogoče prikazati (poškodovana ali nepodprta oblika).")
    assert _img(user) is None
    assert not _with_mark(user, "image-zoom-in")
    (ctx.root / "ikona.png").write_bytes(OTHER)
    await tab.check_external()
    await wait_until(lambda: _img(user) is not None)
    assert _img(user).props["src"] == images.read_image(ctx.root / "ikona.png").url


async def test_too_large_image_offers_default_program(user: User, ctx, monkeypatch) -> None:
    monkeypatch.setattr(images, "MAX_BYTES", 10)
    opened: list[str] = []
    monkeypatch.setattr(editor_tab.os, "startfile", opened.append, raising=False)
    await _tab(user, ctx, "ikona.png", "/_t_image_too_large")
    await user.should_see("Slika je prevelika za predogled (16 B; meja 10 B).")
    assert _img(user) is None
    user.find(marker="empty-action").click()
    await wait_until(lambda: opened == [str(ctx.root / "ikona.png")])

    def fails(_path: str) -> None:
        raise OSError("ni programa")

    monkeypatch.setattr(editor_tab.os, "startfile", fails, raising=False)
    user.find(marker="empty-action").click()
    await user.should_see("Datoteke ni mogoče odpreti")


async def test_external_image_change_without_banner(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "ikona.png", "/_t_image_external")
    surface = tab.view.surface.id
    (ctx.root / "ikona.png").write_bytes(OTHER)
    await tab.check_external()
    assert _img(user).props["src"] == images.read_image(ctx.root / "ikona.png").url
    assert tab.banner.visible is False
    assert tab.view.surface.id == surface             # the surface stays: the zoom in the browser stays
    (ctx.root / "ikona.png").write_bytes(IMAGE)
    await tab.reload()                                 # refresh from the tree (tree_reload)
    assert _img(user).props["src"] == images.read_image(ctx.root / "ikona.png").url
    assert tab.view.surface.id == surface


async def test_deleted_image_shows_banner_without_buttons(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "ikona.png", "/_t_image_deleted")
    (ctx.root / "ikona.png").unlink()
    await tab.check_external()
    assert tab.banner_text == t(MISSING_BANNER) and tab.banner.visible
    assert tab._banner_btns and not any(b.visible for b in tab._banner_btns)
    (ctx.root / "ikona.png").write_bytes(IMAGE)
    await tab.check_external()
    assert tab.banner_text is None and not tab.banner.visible


async def test_restored_image_with_same_time_hides_banner(user: User, ctx) -> None:
    """A restore from the Recycle Bin keeps mtime and size: the quick `stat` comparison matches, the "deleted" banner
    still disappears."""
    tab = await _tab(user, ctx, "ikona.png", "/_t_image_restored")
    path = ctx.root / "ikona.png"
    st = path.stat()
    path.unlink()
    await tab.check_external()
    assert tab.banner_text == t(MISSING_BANNER)
    path.write_bytes(IMAGE)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    await tab.check_external()
    assert tab.banner_text is None and not tab.banner.visible


async def test_check_during_concurrent_load_backs_off(user: User, ctx, monkeypatch) -> None:
    """While waiting for the fingerprint a concurrent load (too large, unreadable) clears `image`: the check must not
    fail."""
    tab = await _tab(user, ctx, "ikona.png", "/_t_image_concurrent")
    path = ctx.root / "ikona.png"
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))  # same bytes, other time: to the fingerprint
    real = editor_tab.textio.fingerprint

    def during_load(p):
        tab.image = None
        return real(p)

    monkeypatch.setattr(editor_tab.textio, "fingerprint", during_load)
    await tab.check_external()
    assert tab.image is None


async def test_too_large_image_follows_disk(user: User, ctx, monkeypatch) -> None:
    monkeypatch.setattr(images, "MAX_BYTES", 10)
    tab = await _tab(user, ctx, "ikona.png", "/_t_image_too_large_follows")
    await user.should_see("Slika je prevelika za predogled")
    calls: list[int] = []
    real_load = tab.load

    async def load() -> None:
        calls.append(1)
        await real_load()

    monkeypatch.setattr(tab, "load", load)
    await tab.check_external()
    assert calls == []                                   # the file has not changed: no reread
    (ctx.root / "ikona.png").write_bytes(IMAGE[:8])      # 8 B: now under the limit
    await tab.check_external()
    await wait_until(lambda: _img(user) is not None)
    assert _img(user).props["src"] == images.data_url(IMAGE[:8], "image/png")


async def test_too_large_image_written_while_reading(user: User, ctx, monkeypatch) -> None:
    """The file shrinks while reading is already running: the signature from disk must be from before reading, otherwise
    the change is not seen."""
    real_read = images.read_image
    first_time = [True]

    def read(path, **kw):
        if first_time.pop() if first_time else False:
            (ctx.root / "ikona.png").write_bytes(IMAGE[:8])
            raise images.TooLarge(len(IMAGE))
        return real_read(path, **kw)

    monkeypatch.setattr(images, "read_image", read)
    tab = await _tab(user, ctx, "ikona.png", "/_t_image_during_reading")
    await user.should_see("Slika je prevelika za predogled")
    await tab.check_external()
    await wait_until(lambda: _img(user) is not None)


async def test_unreadable_image_follows_disk(user: User, ctx, monkeypatch) -> None:
    real_read = images.read_image

    def locked(*_a, **_k):
        raise PermissionError(13, "Dostop zavrnjen")

    monkeypatch.setattr(images, "read_image", locked)
    tab = await _tab(user, ctx, "ikona.png", "/_t_image_unreadable_follows")
    await user.should_see("Datoteke ni mogoče prebrati: Dostop zavrnjen")
    monkeypatch.setattr(images, "read_image", real_read)
    (ctx.root / "ikona.png").write_bytes(OTHER)
    await tab.check_external()
    await wait_until(lambda: _img(user) is not None)
    assert _img(user).props["src"] == images.read_image(ctx.root / "ikona.png").url


async def test_unlocked_image_without_change_shows(user: User, ctx, monkeypatch) -> None:
    """Another program holds the file locked (PermissionError) and releases it without changing the time or size."""
    real_read = images.read_image

    def locked(*_a, **_k):
        raise PermissionError(13, "Dostop zavrnjen")

    monkeypatch.setattr(images, "read_image", locked)
    tab = await _tab(user, ctx, "ikona.png", "/_t_image_unlocked")
    await user.should_see("Datoteke ni mogoče prebrati: Dostop zavrnjen")
    calls: list[int] = []
    real_load = tab.load

    async def load() -> None:
        calls.append(1)
        await real_load()

    monkeypatch.setattr(tab, "load", load)
    await tab.check_external()
    assert calls == []                                   # still locked: the message is not redrawn
    monkeypatch.setattr(images, "read_image", real_read)
    await tab.check_external()
    await wait_until(lambda: _img(user) is not None)


async def test_save_and_close_after_rename_does_not_load_closed(user: User, ctx) -> None:
    """"Save" on closing: loading in the new kind runs in the background only after `save()` returns — it does not touch
    the closed tab."""
    tab = await _tab(user, ctx, "a.txt", "/_t_image_save_close")
    tab.editor.value = SVG
    (ctx.root / "a.txt").rename(ctx.root / "b.svg")
    with user:
        tab.retarget("b.svg")
        assert await tab.save()
        tab.dispose()
    await asyncio.sleep(0.3)
    assert tab.svg_box is None and _img(user) is None


async def test_rename_txt_to_png_switches_mode(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "a.txt", "/_t_image_rename")
    assert tab.editor is not None
    (ctx.root / "a.txt").rename(ctx.root / "b.png")
    (ctx.root / "b.png").write_bytes(IMAGE)
    with user:
        tab.retarget("b.png")
    await wait_until(lambda: _img(user) is not None)
    assert tab.editor is None and _no_editor(user)


async def test_rename_edited_text_stays_text(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "a.txt", "/_t_image_rename_edited")
    tab.editor.value = "moje"
    (ctx.root / "a.txt").rename(ctx.root / "b.png")
    (ctx.root / "b.png").write_bytes(IMAGE)
    with user:
        tab.retarget("b.png")
    await asyncio.sleep(0.2)                     # a possible background load (mode switch) would have happened already
    assert tab.editor is not None and tab.dirty
    assert _img(user) is None


async def test_rename_edited_after_save_switches_mode(user: User, ctx) -> None:
    """A rename with unsaved changes keeps the text; once saved, the tab switches to the new kind."""
    tab = await _tab(user, ctx, "a.txt", "/_t_image_rename_save")
    tab.editor.value = SVG
    (ctx.root / "a.txt").rename(ctx.root / "b.svg")
    with user:
        tab.retarget("b.svg")
    assert tab.svg_box is None
    with user:
        assert await tab.save()
    await wait_until(lambda: tab.svg_box is not None and _img(user) is not None)
    assert _img(user).props["src"] == images.svg_text_url((ctx.root / "b.svg").read_text(encoding="utf-8"))


async def test_alt_with_quote(user: User, ctx) -> None:
    (ctx.root / "ikona's & co.png").write_bytes(IMAGE)
    await _tab(user, ctx, "ikona's & co.png", "/_t_image_alt")
    assert _img(user).props["alt"] == "ikona's & co.png"


# --- SVG: code and image at once -------------------------------------------------------------------------------------
SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="16"></svg>'


def _svg(ctx, text: str = SVG, name: str = "risba.svg") -> None:
    (ctx.root / name).write_text(text, encoding="utf-8")


def _pressed(user: User) -> dict[str, str]:
    return {v: _with_mark(user, f"image-mode:{v}")[0].props["aria-pressed"] for v in ("code", "both", "image")}


async def test_svg_opens_code_and_image(user: User, ctx) -> None:
    _svg(ctx)
    tab = await _tab(user, ctx, "risba.svg", "/_t_svg_opens")
    assert tab.editor is not None and tab.editor.value == SVG
    img = _img(user)
    assert img.props["src"] == images.svg_text_url(SVG)
    assert (img.props["data-w"], img.props["data-h"], img.props["data-kind"]) == ("24", "16", "svg")
    assert "aw-svg--both" in tab.svg_box.classes
    assert _pressed(user) == {"code": "false", "both": "true", "image": "false"}
    assert tab.save_btn.visible and tab.status_text == "UTF-8 · LF"


async def test_svg_preview_follows_typing_with_delay(user: User, ctx, monkeypatch) -> None:
    monkeypatch.setattr(editor_tab, "_PREVIEW_DELAY", 0.05)
    _svg(ctx)
    tab = await _tab(user, ctx, "risba.svg", "/_t_svg_typing")
    calls: list[tuple] = []
    monkeypatch.setattr(tab.view, "set_source", lambda url, dims=None: calls.append((url, dims)))
    texts = [SVG.replace('width="24"', f'width="{w}"') for w in (30, 31, 32)]
    for text in texts:
        tab.editor.set_value(text)
    await wait_until(lambda: len(calls) == 1)
    await asyncio.sleep(0.15)
    assert calls == [(images.svg_text_url(texts[-1]), (32, 16))]       # unsaved text, one preview


async def test_svg_closed_while_waiting(user: User, ctx, monkeypatch) -> None:
    monkeypatch.setattr(editor_tab, "_PREVIEW_DELAY", 0.05)
    _svg(ctx)
    tab = await _tab(user, ctx, "risba.svg", "/_t_svg_closed")
    calls: list[str] = []
    monkeypatch.setattr(tab.view, "set_source", lambda url, dims=None: calls.append(url))
    tab.editor.set_value(SVG + " ")
    tab.dispose()
    await asyncio.sleep(0.15)
    assert calls == []


async def test_svg_invalid_keeps_image_and_note(user: User, ctx) -> None:
    _svg(ctx)
    tab = await _tab(user, ctx, "risba.svg", "/_t_svg_invalid")
    assert not tab.svg_note.visible
    user.find(marker="image").trigger("error")
    assert tab.svg_note.visible and tab.svg_note.text == "SVG trenutno ni veljaven"
    assert tab.editor is not None and _img(user) is not None     # image.js returned the last good image
    user.find(marker="image").trigger("load", [24, 16])
    assert not tab.svg_note.visible
    assert tab.dims.text == "24 × 16 px"


async def test_svg_without_size(user: User, ctx) -> None:
    _svg(ctx, '<svg xmlns="http://www.w3.org/2000/svg"></svg>')
    tab = await _tab(user, ctx, "risba.svg", "/_t_svg_without_size")
    assert (_img(user).props["data-w"], _img(user).props["data-h"]) == ("0", "0")
    user.find(marker="image").trigger("load", [0, 0])
    assert tab.dims.text == "—"


async def test_svg_switch_code_and_image(user: User, ctx) -> None:
    _svg(ctx)
    tab = await _tab(user, ctx, "risba.svg", "/_t_svg_toggle")
    user.find(marker="image-mode:code").click()
    assert "aw-svg--code" in tab.svg_box.classes and "aw-svg--both" not in tab.svg_box.classes
    assert _pressed(user) == {"code": "true", "both": "false", "image": "false"}
    assert tab.view.zoom.visible is False             # zoom makes no sense without an image
    user.find(marker="image-mode:image").click()
    assert "aw-svg--image" in tab.svg_box.classes and "aw-svg--code" not in tab.svg_box.classes
    assert tab.view.zoom.visible is True


async def test_svg_too_large_to_edit_preview_only(user: User, ctx) -> None:
    _svg(ctx, '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><!--' + "x" * 2_000_001 + "--></svg>")
    tab = await _tab(user, ctx, "risba.svg", "/_t_svg_too_large")
    assert _no_editor(user) and tab.editor is None
    img = _img(user)
    assert img.props["src"].startswith("data:image/svg+xml;base64,") and img.props["data-w"] == "10"
    await user.should_see("Prevelik za urejanje (2,0 MB; meja 2,0 MB) — le predogled")
    assert not _with_mark(user, "image-mode:code")
