"""A new empty project: name and location checks, creating the folder, git init, the dialog on the start screen."""
from __future__ import annotations

from pathlib import Path

import pytest
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.projects import new_project, service


@pytest.mark.parametrize(("name", "error_part"), [
    ("", "Vnesite ime"), ("a/b", "»/«"), ("con", "rezervirano"), ("ime.", "piko"), ("a:b", "ne sme vsebovati"),
])
def test_invalid_name(tmp_path: Path, name: str, error_part: str) -> None:
    with pytest.raises(new_project.NewProjectError, match=error_part):
        new_project.target_path(str(tmp_path), name)


def test_location_must_be_full_path() -> None:
    with pytest.raises(new_project.NewProjectError, match="Izberite lokacijo"):
        new_project.target_path("  ", "projekt")
    with pytest.raises(new_project.NewProjectError, match="celotno pot"):
        new_project.target_path("projekti", "projekt")


def test_creates_folder_with_missing_parent(tmp_path: Path) -> None:
    target, created = new_project.create(str(tmp_path / "nova" / "lokacija"), "moj-projekt")
    assert created and target == tmp_path / "nova" / "lokacija" / "moj-projekt" and target.is_dir()
    assert not any(target.iterdir())


def test_empty_existing_folder_accepted_non_empty_not(tmp_path: Path) -> None:
    (tmp_path / "prazna").mkdir()
    assert new_project.create(str(tmp_path), "prazna") == (tmp_path / "prazna", False)
    (tmp_path / "polna").mkdir()
    (tmp_path / "polna" / "a.txt").write_text("x", encoding="utf-8")
    with pytest.raises(new_project.NewProjectError, match="ni prazna"):
        new_project.create(str(tmp_path), "polna")
    (tmp_path / "datoteka").write_text("x", encoding="utf-8")
    with pytest.raises(new_project.NewProjectError, match="je datoteka"):
        new_project.create(str(tmp_path), "datoteka")
    assert (tmp_path / "polna" / "a.txt").read_text(encoding="utf-8") == "x"


def test_discard_removes_only_empty_folder(tmp_path: Path) -> None:
    target, _ = new_project.create(str(tmp_path), "p")
    (target / "a.txt").write_text("x", encoding="utf-8")
    new_project.discard(target)
    assert (target / "a.txt").exists()
    (target / "a.txt").unlink()
    new_project.discard(target)
    assert not target.exists()


def test_git_init_in_project_folder(tmp_path: Path, real_git) -> None:
    target, _ = new_project.create(str(tmp_path), "z-gitom")
    ctx = service.open_project(str(target))
    assert new_project.init_git(ctx) is None
    assert (target / ".git").is_dir()


def test_git_unavailable_is_a_warning(tmp_path: Path) -> None:
    target, _ = new_project.create(str(tmp_path), "brez-gita")     # the default EmptyRunner: no tool
    ctx = service.open_project(str(target))
    assert "Git v okolju Windows ni dosegljiv" in (new_project.init_git(ctx) or "")
    assert not (target / ".git").exists()


async def test_dialog_on_start_screen_creates_and_opens(user: User, tmp_path: Path) -> None:
    settings.set("app.first_run_done", True)
    await user.open("/")
    user.find(marker="start-new").click()
    await user.should_see(marker="new-name")
    user.find(marker="new-location").clear().type(str(tmp_path / "projekti"))
    user.find(marker="new-git").click()                     # no git init (there is none in tests)
    user.find(marker="new-name").type("moj/projekt")
    await user.should_see("Ime ne sme vsebovati »/«.")
    user.find(marker="new-name").clear().type("moj-projekt")
    await user.should_see(f"Mapa: {tmp_path / 'projekti' / 'moj-projekt'}")
    user.find(marker="new-create").click()
    await user.should_see(marker="projects-tabs")
    assert (tmp_path / "projekti" / "moj-projekt").is_dir()
    assert [p.path for p in service.recent()] == [str(tmp_path / "projekti" / "moj-projekt")]


async def _open_dialog(user: User, location: Path) -> None:
    settings.set("app.first_run_done", True)
    await user.open("/")
    user.find(marker="start-new").click()
    await user.should_see(marker="new-name")
    user.find(marker="new-location").clear().type(str(location))


async def test_non_empty_folder_error_stays_in_dialog(user: User, tmp_path: Path) -> None:
    (tmp_path / "obstaja").mkdir()
    (tmp_path / "obstaja" / "a.txt").write_text("x", encoding="utf-8")
    await _open_dialog(user, tmp_path)
    user.find(marker="new-name").type("obstaja")
    user.find(marker="new-create").click()
    await user.should_see("že obstaja in ni prazna")
    user.find(marker="new-name").clear().type("drugo")      # the button works again (busy is reset)
    user.find(marker="new-git").click()
    user.find(marker="new-create").click()
    await user.should_see(marker="projects-tabs")
    assert (tmp_path / "drugo").is_dir() and (tmp_path / "obstaja" / "a.txt").exists()


async def test_failed_git_init_warning_stays_and_button_opens_project(user: User, tmp_path: Path) -> None:
    await _open_dialog(user, tmp_path)                       # the default EmptyRunner: no Git, the checkbox is on
    user.find(marker="new-name").type("brez-gita")
    user.find(marker="new-create").click()
    await user.should_see("Git v okolju Windows ni dosegljiv")
    await user.should_see("Odpri projekt")
    assert (tmp_path / "brez-gita").is_dir() and not (tmp_path / "brez-gita" / ".git").exists()
    user.find(marker="new-create").click()
    await user.should_see(marker="projects-tabs")
