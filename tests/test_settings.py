import pytest

from agenticworkspace import db, settings


def test_setting_roundtrip():
    assert db.get_setting("interval", "30") == "30"
    db.set_setting("interval", "45")
    db.set_setting("interval", "50")
    assert db.get_setting("interval") == "50"


def test_concurrent_first_db_init_returns_same_engine_with_tables(monkeypatch) -> None:
    """A session's reader thread and the main thread may open the database for the first time at once: both get the
    same engine with the tables created."""
    import threading
    import time

    from sqlmodel import SQLModel

    from agenticworkspace import db

    db.reset()
    original = SQLModel.metadata.create_all
    done: list[object] = []

    def slow_create_all(engine, *a, **k):
        time.sleep(0.2)
        original(engine, *a, **k)
        done.append(engine)

    monkeypatch.setattr(SQLModel.metadata, "create_all", slow_create_all)
    got: list[object] = []
    threads = [threading.Thread(target=lambda: got.append(db.init())) for _ in range(2)]
    for n in threads:
        n.start()
    for n in threads:
        n.join()
    assert got[0] is got[1] and done == [got[0]]


def test_code_font_and_size_from_9() -> None:
    from agenticworkspace.ui.components import theme

    assert settings.get("ui.code_font") == "" and theme.code_font() == theme.JETBRAINS_FONT  # default theme Islands
    settings.set("ui.theme", "system")                                       # a theme without its own code font
    assert theme.code_font() == theme.TERMINAL_FONT
    settings.set("ui.code_font", '  "JetBrains Mono" ')
    assert settings.get("ui.code_font") == "JetBrains Mono"
    assert theme.code_font() == '"JetBrains Mono", ' + theme.TERMINAL_FONT       # user font before the default stack
    for bad in ("a;b", "x}body{color:red", 'a", url(x)', "ž" * 3, "a" * 61, "<b>"):
        with pytest.raises(ValueError):
            settings.set("ui.code_font", bad)
    assert settings.get("ui.code_font") == "JetBrains Mono"                   # a rejected value is not stored
    settings.set("ui.code_font", "")
    assert theme.code_font() == theme.TERMINAL_FONT
    # a theme with its own code font (Islands: JetBrains Mono); the user's font stays before it
    assert theme.code_font("islands") == theme.JETBRAINS_FONT and theme.code_font("graphite") == theme.TERMINAL_FONT
    settings.set("ui.theme", "islands")
    assert theme.code_font() == theme.JETBRAINS_FONT
    settings.set("ui.code_font", "Consolas")
    assert theme.code_font() == '"Consolas", ' + theme.JETBRAINS_FONT
    settings.set("ui.code_font", "")
    settings.set("ui.theme", "system")
    for key in ("ui.font_size", "terminal.font_size"):
        settings.set(key, 9)
        assert settings.get(key) == 9
        with pytest.raises(ValueError):
            settings.set(key, 8)


def test_unsafe_font_in_database_is_not_used() -> None:
    """A value that got into the database bypassing `settings.set` (an old version, a manual edit) must not reach
    CSS."""
    from agenticworkspace.ui.components import theme

    for bad in ("x</style><script>", 'a"; }body{display:none', "a;b"):
        db.set_setting("ui.code_font", bad)
        assert theme.code_font() == theme.JETBRAINS_FONT, bad            # default theme Islands, no inset
        assert theme.code_font("graphite") == theme.TERMINAL_FONT, bad
