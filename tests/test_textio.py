import codecs

import pytest

from agenticworkspace.core import textio


@pytest.mark.parametrize("raw,enc", [
    ("čšž\n".encode(), "utf-8"),
    (codecs.BOM_UTF8 + "čšž\n".encode(), "utf-8-sig"),
    (codecs.BOM_UTF16_LE + "čšž\n".encode("utf-16-le"), "utf-16-le"),
    ("čšž\n".encode("latin-1", errors="ignore") + b"\xe9\n", "latin-1"),
])
def test_encoding_roundtrip(tmp_path, raw, enc):
    f = tmp_path / "a.txt"
    f.write_bytes(raw)
    tf = textio.read_text(f)
    assert tf.encoding == enc
    textio.write_text(f, tf.text, tf, expect=tf.fingerprint)
    assert f.read_bytes() == raw


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_eol_preserved_after_edit(tmp_path, eol):
    f = tmp_path / "a.txt"
    f.write_bytes(f"a{eol}b{eol}".encode())
    tf = textio.read_text(f)
    assert tf.eol == eol and "\r" not in tf.text
    textio.write_text(f, tf.text + "c\n", tf, expect=tf.fingerprint)
    assert f.read_bytes() == f"a{eol}b{eol}c{eol}".encode()


def test_mixed_eol_flag(tmp_path):
    f = tmp_path / "a.txt"
    f.write_bytes(b"a\r\nb\r\nc\n")
    tf = textio.read_text(f)
    assert tf.mixed_eol and tf.eol == "\r\n"


def test_binary_and_too_large(tmp_path):
    b = tmp_path / "b.bin"
    b.write_bytes(b"ab\0cd")
    with pytest.raises(textio.NotText) as e:
        textio.read_text(b)
    assert e.value.reason == "binary"
    t = tmp_path / "big.txt"
    t.write_text("x" * 100)
    with pytest.raises(textio.NotText) as e2:
        textio.read_text(t, max_bytes=50)
    assert e2.value.reason == "too_large" and e2.value.size == 100


def test_external_change_does_not_overwrite(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("original\n")
    tf = textio.read_text(f)
    f.write_text("zunanja sprememba\n")
    with pytest.raises(textio.ExternalChange):
        textio.write_text(f, "moje\n", tf, expect=tf.fingerprint)
    assert f.read_text() == "zunanja sprememba\n"
    textio.write_text(f, "moje\n", tf, expect=None)      # explicit overwrite
    assert f.read_text() == "moje\n"


def test_deleted_file_is_external_change(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x\n")
    tf = textio.read_text(f)
    f.unlink()
    with pytest.raises(textio.ExternalChange):
        textio.write_text(f, "y\n", tf, expect=tf.fingerprint)
    assert not f.exists()


def test_atomic_leaves_no_tmp(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x\n")
    tf = textio.read_text(f)
    textio.write_text(f, "y\n", tf, expect=tf.fingerprint)
    assert [p.name for p in tmp_path.iterdir()] == ["a.txt"]


def test_is_text_matches_what_read_text_opens(tmp_path):
    """The probe reads only the start of the file: text within the size limit, also UTF-16 with a BOM; not binary data,
    a file over the limit or one that is gone."""
    text, wide, binary = tmp_path / "a.txt", tmp_path / "w.txt", tmp_path / "b.bin"
    text.write_text("čšž\n" * 10, encoding="utf-8")
    wide.write_bytes(codecs.BOM_UTF16_LE + "čšž\n".encode("utf-16-le"))
    binary.write_bytes(b"MZ\0\0" + b"x" * 100)
    assert textio.is_text(text) and textio.is_text(wide)
    assert not textio.is_text(binary)
    assert not textio.is_text(text, max_bytes=10)
    assert not textio.is_text(tmp_path / "ni.txt")
    for path in (text, wide, binary):
        try:
            textio.read_text(path)
            opens = True
        except textio.NotText:
            opens = False
        assert textio.is_text(path) is opens
