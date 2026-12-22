"""Pasting into the terminal (`terminal/paste.py`): path text for pasting and saving a pasted image."""
import os
import time
from datetime import datetime

import pytest

from agenticworkspace import paths
from agenticworkspace.terminal import paste

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
GIF = b"GIF89a" + b"\x00" * 16
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 8


def _folder():
    return paths.data_dir() / "pasted-images"


def test_path_without_spaces_stays_unquoted() -> None:
    assert paste.paste_text([r"C:\projekt\slika.png"]) == r"C:\projekt\slika.png"


def test_path_with_space_or_special_char_gets_quoted() -> None:
    assert paste.paste_text([r"C:\Moji dokumenti\a.png"]) == r'"C:\Moji dokumenti\a.png"'
    assert paste.paste_text([r"C:\a&b\c.txt"]) == r'"C:\a&b\c.txt"'
    assert paste.paste_text([r"C:\x(1)\c.txt"]) == r'"C:\x(1)\c.txt"'


@pytest.mark.parametrize("path", [r"C:\x\$(calc).txt", r"C:\x\a$env:X.txt", r"C:\x\%PATH%.txt", r"C:\x\a`b.txt"])
def test_path_with_shell_interpreted_char_is_not_pasted(path: str) -> None:
    # $(…), $variable (PowerShell, bash) and %VARIABLE% (cmd) expand even inside double quotes: a foreign file's
    # name would run a command on Enter; ` is PowerShell's escape character (the path would silently break)
    with pytest.raises(ValueError, match="lupina"):
        paste.paste_text([r"C:\ok.txt", path])


def test_several_paths_space_separated_empty_skipped() -> None:
    assert paste.paste_text([r"C:\a.txt", "", r"D:\b c.txt"]) == r'C:\a.txt "D:\b c.txt"'
    assert paste.paste_text([]) == ""


def test_saves_png_in_data_folder() -> None:
    path = paste.save_image(PNG, now=datetime(2026, 11, 30, 12, 45, 1))
    assert path.parent == _folder()
    assert path.name.startswith("image-20261130-124501-") and path.suffix == ".png"
    assert path.read_bytes() == PNG


@pytest.mark.parametrize(("data", "suffix"), [(JPEG, ".jpg"), (GIF, ".gif"), (WEBP, ".webp")])
def test_suffix_by_content_not_name(data: bytes, suffix: str) -> None:
    assert paste.save_image(data).suffix == suffix


@pytest.mark.parametrize("data", [b"", b"navadno besedilo", b'<svg xmlns="http://www.w3.org/2000/svg"/>',
                                  b"RIFF\x10\x00\x00\x00WAVEfmt "])
def test_non_image_rejected_without_file(data: bytes) -> None:
    with pytest.raises(ValueError, match="PNG, JPEG, GIF ali WebP"):
        paste.save_image(data)
    assert not _folder().exists() or not any(_folder().iterdir())


def test_too_large_image_rejected(monkeypatch) -> None:
    monkeypatch.setattr(paste, "MAX_IMAGE_BYTES", 32)
    with pytest.raises(ValueError, match="prevelika"):
        paste.save_image(PNG + b"\x00" * 32)


def test_two_images_in_same_second_do_not_overwrite() -> None:
    t = datetime(2026, 11, 30, 12, 45, 1)
    a, b = paste.save_image(PNG, now=t), paste.save_image(GIF, now=t)
    assert a != b and a.read_bytes() == PNG and b.read_bytes() == GIF


def test_old_images_deleted_on_start_no_error_without_folder() -> None:
    paste.prune_old()                                  # no folder yet: nothing, no exception, the folder is not created
    assert not _folder().exists()
    _folder().mkdir(parents=True)
    old, new = _folder() / "image-20261101-000000-abcdef.png", _folder() / "image-20261130-000000-abcdef.png"
    legacy = _folder() / "slika-20261101-000000-abcdef.png"         # sl-ok: name from before the English prefix
    for f in (old, new, legacy):
        f.write_bytes(PNG)
    eight_days_ago = time.time() - 8 * 86400
    for f in (old, legacy):
        os.utime(f, (eight_days_ago, eight_days_ago))
    paste.prune_old()
    assert not old.exists() and not legacy.exists() and new.exists()


def test_app_start_deletes_old_images() -> None:
    from pathlib import Path

    from agenticworkspace import app

    main = Path(app.__file__).read_text(encoding="utf-8").split("\ndef main(", 1)[1]
    assert "paste.prune_old()" in main.split("ui.run(", 1)[0]     # before the window starts, even without pasting


def test_old_pasted_images_deleted_other_files_kept() -> None:
    _folder().mkdir(parents=True)
    old, foreign = _folder() / "image-20261101-000000-abcdef.png", _folder() / "zapisek.txt"
    old.write_bytes(PNG)
    foreign.write_text("ostane", encoding="utf-8")
    eight_days_ago = time.time() - 8 * 86400
    for f in (old, foreign):
        os.utime(f, (eight_days_ago, eight_days_ago))
    new = paste.save_image(PNG)
    assert new.exists() and not old.exists() and foreign.exists()
