"""Chat prompt history (`chat/history.py`, table `PromptHistory`)."""
import pytest

from agenticworkspace import events
from agenticworkspace.chat import backend, history
from agenticworkspace.chat import session as chats
from agenticworkspace.projects import service
from chat_fakes import FakeBackend, fake_factory, init, result, text
from conftest import wait_until


@pytest.fixture
def ctx(tmp_path, fake_claude):
    root = tmp_path / "P"
    root.mkdir()
    return service.open_project(str(root))


@pytest.fixture
def other(tmp_path):
    root = tmp_path / "Q"
    root.mkdir()
    return service.open_project(str(root))


def _texts(rows):
    return [r.text for r in rows]


def test_newest_first_with_fields(ctx):
    history.add(ctx.id, "prvo")
    history.add(ctx.id, "drugo [Slika 1]", images=1, chat_record_id=7)
    rows = history.recent(ctx.id)
    assert _texts(rows) == ["drugo [Slika 1]", "prvo"]
    assert (rows[0].images, rows[0].chat_record_id, rows[1].chat_record_id) == (1, 7, None)
    assert rows[0].at is not None


def test_projects_are_separate(ctx, other):
    history.add(ctx.id, "a")
    history.add(other.id, "b")
    assert _texts(history.recent(ctx.id)) == ["a"]
    assert _texts(history.recent(other.id)) == ["b"]


def test_search_ignores_case_also_for_diacritics(ctx):
    history.add(ctx.id, "Popravi ČRKE v naslovu")
    history.add(ctx.id, "drugo")
    assert _texts(history.recent(ctx.id, query="črke")) == ["Popravi ČRKE v naslovu"]
    assert history.count(ctx.id, query="ČRKE") == 1
    assert history.count(ctx.id) == 2


def test_display_limit(ctx):
    for i in range(5):
        history.add(ctx.id, f"v{i}")
    assert _texts(history.recent(ctx.id, limit=2)) == ["v4", "v3"]
    assert history.count(ctx.id) == 5


def test_oldest_drop_out_above_limit(ctx, other, monkeypatch):
    monkeypatch.setattr(history, "MAX_PER_PROJECT", 3)
    history.add(other.id, "tuj")
    for i in range(5):
        history.add(ctx.id, f"v{i}")
    assert _texts(history.recent(ctx.id)) == ["v4", "v3", "v2"]
    assert _texts(history.recent(other.id)) == ["tuj"]


def test_clear_only_project(ctx, other):
    history.add(ctx.id, "a")
    history.add(ctx.id, "b")
    history.add(other.id, "c")
    assert history.clear(ctx.id) == 2
    assert history.recent(ctx.id) == []
    assert _texts(history.recent(other.id)) == ["c"]


def test_find_returns_page_and_counts(ctx):
    for t in ["a1", "b", "a2", "a3"]:
        history.add(ctx.id, t)
    rows, hits, total = history.find(ctx.id, "a", limit=2)
    assert (_texts(rows), hits, total) == (["a3", "a2"], 3, 4)


def test_time_with_zone_is_stored_in_utc(ctx):
    from datetime import UTC, datetime, timedelta, timezone

    summer = datetime(2026, 7, 1, 14, 0, tzinfo=timezone(timedelta(hours=2)))
    history.add(ctx.id, "x", at=summer)
    at = history.recent(ctx.id)[0].at
    assert at.replace(tzinfo=at.tzinfo or UTC) == summer


def test_deleting_chat_clears_link(ctx):
    from agenticworkspace.chat import store

    chat = chats.get().new(ctx)
    rid = store.save(chat)
    history.add(ctx.id, "iz pogovora", chat_record_id=rid)
    store.delete(rid)
    assert history.recent(ctx.id)[0].chat_record_id is None
    nov = store.save(chats.get().new(ctx))         # SQLite may reuse the same id
    assert nov == rid or history.recent(ctx.id)[0].chat_record_id is None
    assert history.recent(ctx.id)[0].chat_record_id is None


def test_recall_skips_consecutive_duplicates(ctx):
    for t in ["a", "b", "b", "c", "b"]:
        history.add(ctx.id, t)
    assert history.recall(ctx.id) == ["b", "c", "b", "a"]


def test_recall_skips_empty_texts(ctx):
    history.add(ctx.id, "a")
    history.add(ctx.id, "", images=1)
    assert history.recall(ctx.id) == ["a"]


# --- storing on send ----------------------------------------------------------------------------------------------

def _backend(*replies) -> FakeBackend:
    z = FakeBackend(list(replies))
    backend.set_factory(fake_factory(z))
    return z


async def test_sent_message_is_stored(ctx, tmp_path):
    _backend([init(), text("ok"), result()])
    image = tmp_path / "s.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    published = []
    events.subscribe("chat.history", lambda **kw: published.append(kw))
    chat = chats.get().new(ctx)
    await chat.send("Poglej [Slika 1]", [str(image)])
    await wait_until(lambda: not chat.active)
    rows = history.recent(ctx.id)
    assert _texts(rows) == ["Poglej [Slika 1]"]
    assert (rows[0].images, rows[0].chat_record_id) == (1, chat.record_id)
    assert chat.record_id is not None
    assert published == [{"project_id": ctx.id}]


async def test_history_error_does_not_stop_sending(ctx, monkeypatch):
    _backend([init(), text("ok"), result()])

    def fail(*a, **kw):
        raise OSError("disk")

    monkeypatch.setattr(history, "add", fail)
    chat = chats.get().new(ctx)
    await chat.send("Živjo")
    await wait_until(lambda: not chat.active)
    assert [(i.kind, i.text) for i in chat.conv.items] == [("user", "Živjo"), ("text", "ok")]
