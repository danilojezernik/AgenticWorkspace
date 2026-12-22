"""The session output buffer: `read_from` reads only new chunks, order and every character stay, offsets are
absolute."""
import random

from agenticworkspace.terminal import manager


def _session() -> manager.Session:
    return manager.Session(1, "terminal", "test", "Windows", ".")


def _read_all(s: manager.Session, offset: int, chunks: list[str]) -> int:
    text, offset = s.read_from(offset)
    chunks.append(text)
    return offset


def test_sequential_reads_neither_duplicate_nor_skip() -> None:
    s = _session()
    rng = random.Random(7)
    sent: list[str] = []
    got: list[str] = []
    offset = 0
    for i in range(500):
        chunk = f"\x1b[3{i % 8}mvrstica {i} čšž 🙂\x1b[0m" + "x" * rng.randint(0, 40) + ("\r\n" if i % 3 else "")
        s._append(chunk)
        sent.append(chunk)
        if rng.random() < 0.4:                       # the view does not poll after every chunk
            offset = _read_all(s, offset, got)
    offset = _read_all(s, offset, got)
    assert "".join(got) == "".join(sent)
    assert offset == len("".join(sent))
    assert s.read_from(offset) == ("", offset)          # nothing new → empty, the offset stays


def test_read_from_middle_of_chunk_and_from_start() -> None:
    s = _session()
    for chunk in ("abc", "defgh", "ij"):
        s._append(chunk)
    assert s.read_from(4) == ("efghij", 10)          # offset in the middle of the second chunk
    assert s.read_from(3) == ("defghij", 10)         # offset exactly at a chunk boundary
    assert s.read_from(0) == ("abcdefghij", 10)
    assert s.read_from(99) == ("", 10)


def test_empty_chunk_changes_nothing() -> None:
    s = _session()
    s._append("")
    assert s.read_from(0) == ("", 0)
    s._append("a")
    s._append("")
    assert s.read_from(0) == ("a", 1)


def test_cut_keeps_absolute_offsets_and_continuation(monkeypatch) -> None:
    monkeypatch.setattr(manager, "MAX_BUFFER", 100)
    s = _session()
    everything = "".join(f"vrstica {i:03d}\r\n" for i in range(40))      # 520 characters → several cuts
    got, offset = [], 0
    for i in range(0, len(everything), 13):
        s._append(everything[i:i + 13])
        offset = _read_all(s, offset, got)
    assert "".join(got) == everything                  # a view that reads regularly loses nothing
    start = s.replay_from()
    assert start > 0 and everything[start - 1] == "\n"  # the kept part starts at a line boundary
    assert s.read_from(0) == (everything[start:], len(everything))   # an old offset → from the start of the kept part
    s._append("konec")
    assert s.read_from(len(everything)) == ("konec", len(everything) + 5)


def test_cut_right_after_newline_leaves_empty_buffer(monkeypatch) -> None:
    monkeypatch.setattr(manager, "MAX_BUFFER", 10)
    s = _session()
    s._append("a" * 10 + "\n")                       # 11 > 10: a cut after the only new line → nothing remains
    assert s.replay_from() == 11
    assert s.read_from(0) == ("", 11)
    s._append("b")
    assert s.read_from(0) == ("b", 12)


def test_many_small_chunks_merge(monkeypatch) -> None:
    monkeypatch.setattr(manager, "MAX_CHUNKS", 16)
    s = _session()
    for i in range(100):
        s._append(chr(ord("a") + i % 26))
    assert len(s._chunks) <= 17
    expected = "".join(chr(ord("a") + i % 26) for i in range(100))
    assert s.read_from(0) == (expected, 100)
    assert s.read_from(95) == (expected[95:], 100)
