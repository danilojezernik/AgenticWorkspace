"""Reading images for the preview in the center (design 2026-11-29-predogled-slik): kind by extension, `data:` URL,
SVG size, size limit and fingerprint for detecting changes."""
import base64
import hashlib
import time

import pytest

from agenticworkspace.core import images
from agenticworkspace.projects import tree


@pytest.mark.parametrize("name,kind", [
    ("a.PNG", "raster"), ("b.jpeg", "raster"), ("c.avif", "raster"), ("d.bmp", "raster"), ("e.ico", "raster"),
    ("f.jpg", "raster"), ("g.gif", "raster"), ("h.webp", "raster"), ("risba.SVG", "svg"),
    ("a.txt", None), ("a.tiff", None), ("png", None),
])
def test_kind_by_extension(name, kind) -> None:
    assert images.kind_for(name) == kind


def test_mime_for_all_images() -> None:
    assert set(images.MIME) == images.RASTER | {".svg"}
    assert images.MIME[".jpg"] == images.MIME[".jpeg"] == "image/jpeg"
    assert images.MIME[".ico"] == "image/x-icon"
    assert images.MIME[".svg"] == "image/svg+xml"


def test_data_url() -> None:
    assert images.data_url(b"\x89PNG", "image/png") == "data:image/png;base64,iVBORw=="


def test_svg_text_url_utf8() -> None:
    url = images.svg_text_url("<svg>č</svg>")
    head, b64 = url.split(",", 1)
    assert head == "data:image/svg+xml;charset=utf-8;base64"
    assert base64.b64decode(b64).decode("utf-8") == "<svg>č</svg>"


@pytest.mark.parametrize("text,size", [
    ('<svg width="24" height="16">', (24, 16)),
    ('<svg width="24px" height="16.5px">', (24, 16.5)),
    ("<svg width='12' height='8'>", (12, 8)),
    ('<svg width="100%" height="100%" viewBox="0 0 48 32">', (48, 32)),
    ('<svg width="2em" height="1em" viewBox="0,0,10.5,7">', (10.5, 7)),
    ('<svg stroke-width="3" viewBox="0 0 4 2">', (4, 2)),            # "stroke-width" is not "width"
    ('<?xml version="1.0"?><!-- <svg width="1" height="1"> -->\n<svg\n width="5" height="6">', (5, 6)),
    ('<svg xmlns="http://www.w3.org/2000/svg">', None),
    ('<svg width="0" height="10" viewBox="0 0 0 0">', None),
    ("ni svg", None),
])
def test_svg_size(text, size) -> None:
    assert images.svg_size(text) == size


def test_svg_size_linear_with_unclosed_comments() -> None:
    """A broken or malicious SVG with many unclosed `<!--` must not freeze the main thread (preview while typing)."""
    text = "<!--" * 30_000 + '<svg width="1" height="1">'
    start = time.perf_counter()
    assert images.svg_size(text) is None                  # everything after the first unclosed `<!--` is a comment
    assert time.perf_counter() - start < 0.5
    assert images.svg_size("<!-- a --><!-- <svg width='9' height='9'> -->" + "<svg width='2' height='3'>") == (2, 3)
    assert images.svg_size("<svg width='2' height='3'" + " x" * 50_000) is None      # no `>`


def test_read_image_png_and_fingerprint(tmp_path) -> None:
    p = tmp_path / "a.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 8)
    image = images.read_image(p)
    assert image.url.startswith("data:image/png;base64,")
    assert image.size == 16 and image.dims is None
    assert image.fingerprint.size == 16
    assert image.fingerprint.sha1 == hashlib.sha1(p.read_bytes()).hexdigest()


def test_read_image_svg_has_size(tmp_path) -> None:
    p = tmp_path / "r.svg"
    p.write_text('<svg width="3" height="2"></svg>', encoding="utf-8")
    image = images.read_image(p)
    assert image.url.startswith("data:image/svg+xml;base64,")
    assert image.dims == (3, 2)


def test_read_image_too_large(tmp_path) -> None:
    p = tmp_path / "a.png"
    p.write_bytes(b"x" * 10)
    with pytest.raises(images.TooLarge) as exc:
        images.read_image(p, max_bytes=5)
    assert exc.value.size == 10


def test_tree_icon_for_images() -> None:
    assert tree.icon_for("a.bmp") == tree.icon_for("a.avif") == tree.icon_for("a.png") == "fi-image"
