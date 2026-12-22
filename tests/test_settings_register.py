import pytest
from sqlmodel import Session, select

from agenticworkspace import db, settings
from agenticworkspace.models import Project, ProjectSetting


def test_default_values():
    assert settings.get("ui.theme") == "islands"          # default theme (user's decision 2026-11-28)
    assert settings.get("ui.font_size") == 14
    assert settings.get("startup.at_login") is False
    assert settings.get("env.git.path", env_key="windows") == ""


def test_restore_after_reopening_database():
    settings.set("ui.theme", "dark")
    settings.set("env.git.path", "C:\\x\\git.exe", env_key="windows")
    db.reset()      # reopening the database
    assert settings.get("ui.theme") == "dark"
    assert settings.get("env.git.path", env_key="windows") == "C:\\x\\git.exe"
    assert settings.get("env.git.path", env_key="wsl:Ubuntu") == ""


def test_validation():
    with pytest.raises(ValueError):
        settings.set("ui.theme", "roza")
    with pytest.raises(ValueError):
        settings.set("ui.font_size", 99)


def test_reset_does_not_delete_projects():
    with Session(db.init()) as s:
        p = Project(name="p", path="C:\\p")
        s.add(p)
        s.commit()
        s.add(ProjectSetting(project_id=p.id, key="project.excluded_folders", value="x"))
        s.commit()
    settings.set("ui.theme", "dark")
    settings.reset_app()
    assert settings.get("ui.theme") == "islands"
    with Session(db.init()) as s:
        assert len(s.exec(select(Project)).all()) == 1
        assert len(s.exec(select(ProjectSetting)).all()) == 1


def test_terminal_scrollback():
    assert settings.get("terminal.scrollback") == 5000
    assert settings.definition("terminal.scrollback").area == "terminal"
    settings.set("terminal.scrollback", 20000)
    db.reset()      # reopening the database
    assert settings.get("terminal.scrollback") == 20000
    for outside in (999, 50001):
        with pytest.raises(ValueError):
            settings.set("terminal.scrollback", outside)
