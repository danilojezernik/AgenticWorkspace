"""App icon (assets/icon.ico): 10 sizes, each as PNG with alpha (DESIGN.md §11)."""
import struct

from agenticworkspace.ui.components import theme


def test_icon_has_all_sizes_as_png() -> None:
    data = (theme.static_dir() / "icon.ico").read_bytes()
    reserved, kind, n = struct.unpack("<HHH", data[:6])
    assert (reserved, kind, n) == (0, 1, 10)
    sizes, next_offset = [], 6 + 16 * n  # images follow right after the directory, no gaps or overlaps
    for i in range(n):
        w, h, _, _, _, bpp, length, offset = struct.unpack("<BBBBHHII", data[6 + 16 * i:22 + 16 * i])
        assert offset == next_offset
        next_offset = offset + length
        image = data[offset:next_offset]
        assert image[:8] == b"\x89PNG\r\n\x1a\n" and image[12:16] == b"IHDR"
        width, height, depth, colour_type = struct.unpack(">IIBB", image[16:26])
        assert (width, height) == (w or 256, h or 256)
        assert (bpp, depth, colour_type) == (32, 8, 6)  # 8-bit RGBA
        sizes.append(width)
    assert next_offset == len(data)
    assert sizes == [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]
