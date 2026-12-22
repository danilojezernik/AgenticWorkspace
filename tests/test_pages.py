from nicegui.testing import User

from agenticworkspace import DISPLAY_NAME, settings


async def test_first_run_redirects_to_tools(user: User) -> None:
    await user.open("/")
    await user.should_see("Pregled orodij")


async def test_start_page(user: User) -> None:
    settings.set("app.first_run_done", True)
    await user.open("/")
    await user.should_see(DISPLAY_NAME)
    await user.should_see("Odpri projekt")
    await user.should_see("Nedavni projekti")


async def test_long_recent_project_path_has_tooltip_when_shortened(user: User, tmp_path) -> None:
    """The path is shortened at the end ("…", the project name is printed separately); the full one is in a tooltip the
    browser shows only when the path is actually shortened (`branch_menu.truncated_tooltip`)."""
    from nicegui import ui

    from agenticworkspace.projects import service

    settings.set("app.first_run_done", True)
    root = tmp_path / "zelo-dolga-mapa" / "projekt"
    root.mkdir(parents=True)
    service.open_project(str(root))
    await user.open("/")
    await user.should_see(str(root))
    path_label = next(e for e in user.find(str(root)).elements if "aw-path" in e.classes)
    tips = [e for e in path_label.descendants() if isinstance(e, ui.tooltip)]
    assert [t.text for t in tips] == [str(root)] and "no-parent-event" in tips[0].props


async def test_detection_error_shows_error_state(user: User, monkeypatch) -> None:
    """An exception in the tool or GitHub sign-in detection does not leave the card on the skeleton: it shows the error,
    ⟳ stays."""
    from agenticworkspace.core import tools
    from agenticworkspace.github.gh import GhClient
    from agenticworkspace.ui import start

    def fail(*_a, **_k):
        raise OSError("ni dostopa")

    start._cache.clear()
    monkeypatch.setattr(tools, "detect", fail)
    monkeypatch.setattr(GhClient, "status", fail)
    settings.set("app.first_run_done", True)
    await user.open("/")
    await user.should_see(marker="start-env-error")
    await user.should_see(marker="start-github-error")
    await user.should_see(marker="start-github-refresh")


async def test_github_panel_sign_in_refreshes_start_screen(user: User, monkeypatch) -> None:
    """The start screen cache takes a fresh sign-in from the GitHub panel; a change of the tool paths empties it."""
    from agenticworkspace import events
    from agenticworkspace.github.gh import GhClient, GhStatus
    from agenticworkspace.ui import start

    calls: list[int] = []

    def status(_self) -> GhStatus:
        calls.append(1)
        return GhStatus(True, False, None)

    start._cache.clear()
    monkeypatch.setattr(GhClient, "status", status)
    settings.set("app.first_run_done", True)
    await user.open("/")
    await user.should_see("Ni povezano")
    events.publish("github.changed", status=GhStatus(True, True, "ana"))
    await user.open("/")
    await user.should_see("Povezan račun ana")
    assert len(calls) == 1
    events.publish("settings.changed", key="env.git.path")
    assert start._cache == {}


async def test_hidden_search_no_longer_filters(user: User, tmp_path) -> None:
    """When one project is left on the list, the search hides and its query is cleared (otherwise an invisible
    filter)."""
    from agenticworkspace.projects import service

    settings.set("app.first_run_done", True)
    for name in ("alfa", "beta"):
        (tmp_path / name).mkdir()
        service.open_project(str(tmp_path / name))
    await user.open("/")
    user.find(marker="start-search").type("beta")
    await user.should_not_see(marker="recent:alfa")
    user.find(marker="remove:beta").click()
    await user.should_see(marker="recent:alfa")
    await user.should_not_see(marker="start-search")
