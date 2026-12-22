"""A project folder on the command line (`AgenticWorkspace.exe <folder>`, e.g. "Open in …" in AI Studio): the first
launch opens it in its own window, a second launch hands it to the running instance."""
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import app as application
from agenticworkspace import launch, paths, settings, single_instance
from agenticworkspace.projects import service
from conftest import wait_until


@pytest.fixture(autouse=True)
def _no_pending():
    launch.take_pending()
    yield
    launch.take_pending()


@pytest.fixture
def folder(tmp_path) -> Path:
    settings.set("app.first_run_done", True)
    root = tmp_path / "Project folder"
    root.mkdir()
    return root


def test_folder_argument_is_optional():
    assert application._args([]).folder is None
    assert application._args(["C:\\code\\project"]).folder == "C:\\code\\project"
    args = application._args(["--data-dir", "D:\\data", "C:\\code"])
    assert args.folder == "C:\\code" and args.data_dir == Path("D:\\data")


def test_folder_argument_becomes_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert launch.absolute("project") == str(tmp_path / "project")       # the second launch has its own cwd
    assert launch.absolute(f'{tmp_path}\\project"') == str(tmp_path / "project")   # cmd: `"C:\x\"` → `C:\x"`
    assert launch.absolute(None) is None
    assert launch.absolute("  ") is None


def test_missing_folder_starts_as_usual(tmp_path):
    assert launch.open_folder(str(tmp_path / "missing")) is None
    assert service.recent() == []


def test_open_folder_adds_the_project(folder):
    project_id = launch.open_folder(str(folder))
    assert project_id is not None and service.last_project_id() == project_id
    assert [p.path for p in service.recent()] == [str(folder)]


def test_second_launch_hands_the_folder_to_the_running_instance(monkeypatch):
    monkeypatch.setattr(single_instance, "acquire", lambda app_id: False)
    assert application._defer_to_running("C:\\code") is True
    assert single_instance.take_show_request(paths.data_dir()) == "C:\\code"


def test_second_launch_without_folder_only_shows_the_window(monkeypatch):
    monkeypatch.setattr(single_instance, "acquire", lambda app_id: False)
    assert application._defer_to_running(None) is True
    assert single_instance.take_show_request(paths.data_dir()) == ""


def test_first_launch_keeps_running(monkeypatch):
    monkeypatch.setattr(single_instance, "acquire", lambda app_id: True)
    assert application._defer_to_running("C:\\code") is False
    assert single_instance.take_show_request(paths.data_dir()) is None


def test_first_launch_drops_a_request_left_by_a_crashed_instance(monkeypatch):
    single_instance.request_show(paths.data_dir(), "C:\\old")              # never read: the instance ended first
    monkeypatch.setattr(single_instance, "acquire", lambda app_id: True)
    assert application._defer_to_running(None) is False
    assert single_instance.take_show_request(paths.data_dir()) is None


def test_open_folder_never_stops_the_startup(folder, monkeypatch):
    def broken(*_a, **_kw):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(service, "open_project", broken)
    assert launch.open_folder(str(folder)) is None


def test_claim_takes_only_the_requested_project():
    launch.remember(7)
    assert launch.claim(8) is False                                     # an older request: not this one
    assert launch.claim(7) is True
    assert launch.claim(7) is False                                     # only one page acts on it


async def test_start_screen_opens_the_folder_from_the_command_line(user: User, folder) -> None:
    project_id = launch.open_folder(str(folder))
    launch.remember(project_id)
    await user.open("/")
    await user.should_see(marker=f"project-tab:{project_id}")
    await user.open("/")                                              # only once: later the start screen as usual
    await user.should_see(marker="start-open")


async def test_first_run_shows_the_tools_first_and_keeps_the_folder(user: User, folder) -> None:
    project_id = launch.open_folder(str(folder))
    launch.remember(project_id)
    settings.set("app.first_run_done", False)
    await user.open("/")
    await user.should_not_see(marker="start-open")
    assert launch.take_pending() == project_id


async def test_request_while_no_page_can_switch_waits_for_the_start_screen(user: User, folder) -> None:
    settings.set("app.first_run_done", False)
    await user.open("/")                                              # first run: the tools overview
    single_instance.request_show(paths.data_dir(), str(folder))
    await application._show_if_requested()
    settings.set("app.first_run_done", True)
    await user.open("/")                                              # "Continue" on the tools overview
    await user.should_see(marker=f"project-tab:{service.last_project_id()}")


async def test_running_instance_opens_the_requested_folder_on_the_start_screen(user: User, folder) -> None:
    await user.open("/")
    await user.should_see(marker="start-open")
    single_instance.request_show(paths.data_dir(), str(folder))
    await application._show_if_requested()
    await user.should_see(marker=f"project-tab:{service.last_project_id()}")
    assert [p.path for p in service.recent()] == [str(folder)]


async def test_running_instance_switches_the_open_project(user: User, folder, tmp_path) -> None:
    other = service.open_project(str(folder))
    first = tmp_path / "First"
    first.mkdir()
    a = service.open_project(str(first))
    await user.open(f"/work?project={a.id}")
    await user.should_see(marker=f"project-tab:{a.id}")
    launch.request_open(other.id)
    await wait_until(lambda: any(e.props.get("aria-selected") == "true"
                                 for e in user.find(marker=f"project-tab:{other.id}").elements))
    assert service.last_project_id() == other.id


async def test_running_instance_asks_about_unsaved_files_first(user: User, folder, tmp_path) -> None:
    other = service.open_project(str(folder))
    first = tmp_path / "First"
    first.mkdir()
    (first / "x.py").write_text("# x\n", encoding="utf-8")
    a = service.open_project(str(first))
    await user.open(f"/work?project={a.id}")
    user.find(marker="tree:x.py").click()
    await wait_until(lambda: _editor(user) is not None)
    _editor(user).set_value("changed\n")
    launch.request_open(other.id)
    await user.should_see(marker="unsaved-window")
    assert service.last_project_id() == a.id                         # nothing is lost before the user decides
    user.find(marker="unsaved-discard").click()
    await wait_until(lambda: service.last_project_id() == other.id)


def _editor(user: User) -> ui.codemirror | None:
    return next((e for e in user.client.elements.values() if isinstance(e, ui.codemirror)), None)
