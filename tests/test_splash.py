"""Splash: a system window before the imports (`splash.py`) and an overlay in the window (`theme.splash_html`)."""
import struct
import sys

import pytest

from agenticworkspace import splash
from agenticworkspace.ui.components import theme


@pytest.fixture(autouse=True)
def _no_thread(monkeypatch):
    monkeypatch.setattr(splash, "_thread", None)
    yield
    splash.close()


def test_missing_image_does_not_stop_startup(tmp_path) -> None:
    assert splash.show(tmp_path / "ni.png") is False
    splash.close()                                   # without a shown image it does not raise


def test_other_system_no_image(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert splash.show() is False


def test_broken_image_is_silenced(tmp_path) -> None:
    bad = tmp_path / "slaba.png"
    bad.write_bytes(b"to ni slika")
    splash._run(str(bad))                          # a GDI+ error must not get out


@pytest.mark.skipif(sys.platform != "win32", reason="okno je sistemsko (Windows)")
def test_image_shows_and_closes() -> None:
    assert splash.show() is True
    assert splash.show() is False                    # already shown
    nit = splash._thread
    splash.close()
    nit.join(5)
    assert not nit.is_alive()


@pytest.mark.parametrize(("name", "size"), [("splash.png", (560, 320)), ("splash@2x.png", (1120, 640))])
def test_images_are_in_package_with_right_size(name, size) -> None:
    head = (theme.static_dir() / name).read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", head[16:24]) == size


def test_overlay_in_window() -> None:
    html = theme.splash_html()
    assert 'id="aw-splash"' in html and "/assets/splash@2x.png?v=" in html
    assert splash.BACKGROUND in html
    assert "sessionStorage" in html                  # only on the first page in the window
    assert "prefers-reduced-motion" in html
    assert "setTimeout(done,10000)" in html          # a safeguard if the server does not answer


def test_main_shows_image_before_importing_app(monkeypatch) -> None:
    import agenticworkspace.__main__ as entry
    import agenticworkspace.app as app
    calls: list[str] = []
    monkeypatch.setattr(splash, "show", lambda: calls.append("image"))
    monkeypatch.setattr(app, "main", lambda argv=None: calls.append("app") or 0)
    from agenticworkspace import single_instance
    monkeypatch.setattr(single_instance, "is_running", lambda _id: True)     # e.g. the installed application is running
    monkeypatch.setattr(entry, "_already_running", lambda: False)            # the test does not depend on it
    assert entry.main([]) == 0
    assert calls == ["image", "app"]
    calls.clear()
    assert entry.main(["--smoke"]) == 0              # the smoke run (no window) shows no image
    assert calls == ["app"]


def test_main_no_image_when_app_already_running(monkeypatch) -> None:
    import agenticworkspace.__main__ as entry
    import agenticworkspace.app as app
    calls: list[str] = []
    monkeypatch.setattr(splash, "show", lambda: calls.append("image"))
    monkeypatch.setattr(app, "main", lambda argv=None: calls.append("app") or 0)
    monkeypatch.setattr(entry, "_already_running", lambda: True)
    assert entry.main([]) == 0
    assert calls == ["app"]
