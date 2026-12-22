"""Settings → Permissions (C1): lists of "allow" rules for Claude Code (this project, all projects), removal,
adding with a warning for a broad rule, cleaning up exact rules and states (locked, error, not trusted, WSL).
Files are in `tmp_path` (`conftest._data_dir` redirects `CLAUDE_CONFIG_DIR`)."""
import json
from pathlib import Path

import pytest
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.chat import permissions as perms
from agenticworkspace.chat import trust
from agenticworkspace.i18n import t
from agenticworkspace.projects import service
from agenticworkspace.ui.components import permissions_area
from conftest import wait_until


def _write(path: Path, allow=(), **other) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"permissions": {"allow": list(allow), **other}}), encoding="utf-8")
    return path


@pytest.fixture
def project(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "projekt"
    root.mkdir()
    return service.open_project(str(root))


@pytest.fixture
def wsl_project(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "WSL projekt"
    root.mkdir()
    return service.open_project(str(root), env_kind="wsl", wsl_distro="Ubuntu")


async def _open(user: User) -> None:
    """Settings on the start screen (no project), the Permissions area."""
    settings.set("app.first_run_done", True)
    await user.open("/")
    user.find(marker="frame-settings").click()
    await user.should_see(marker="settings-window")
    user.find(marker="settings-area:permissions").click()
    await user.should_see(marker="permissions-section:user")


async def _open_in_project(user: User) -> None:
    await user.open("/work")
    user.find(marker="rail-settings").click()
    await user.should_see(marker="settings-window")
    user.find(marker="settings-area:permissions").click()
    await user.should_see(marker="permissions-section:local")


def _count(user: User, marker: str) -> int:
    return len([e for e in user.client.elements.values() if marker in e._markers])


# --- area, list, marks ---------------------------------------------------------------------------------------------

async def test_without_project_locked(user: User) -> None:
    await _open(user)
    await user.should_see(t(permissions_area.LOCKED))
    await user.should_see("Vsi projekti")
    await user.should_see(t(permissions_area.APPLIES))
    assert _count(user, "permissions-add:local") == 0
    assert _count(user, "permissions-add:user") == 1


async def test_list_and_marks(user: User, project) -> None:
    _write(perms.local_path(project.root), ["PowerShell(git status *)", "PowerShell(git status --short)"])
    _write(perms.user_path(), ["Bash"])
    await _open_in_project(user)
    for text in ("PowerShell(git status *)", "PowerShell(git status --short)", "Bash",
                     ".claude/settings.local.json", str(perms.user_path()),
                     "1 točno pravilo pokrije le povsem enak ukaz."):
        await user.should_see(text)
    assert _count(user, "permission-exact") == 1
    assert _count(user, "permission-broad") == 1
    assert _count(user, "permissions-clear:local") == 1
    assert _count(user, "permissions-clear:user") == 0


async def test_remove_rule(user: User, project) -> None:
    local = _write(perms.local_path(project.root), ["PowerShell(git status *)", "PowerShell(git status --short)"])
    await _open_in_project(user)
    button = user.find(marker="permission-remove:local:0")
    button.click()
    await wait_until(lambda: perms.read(local).allow == ("PowerShell(git status --short)",))
    await user.should_see("Odstranjeno: PowerShell(git status *)")
    button.click()        # an old button (the rule is gone): no error, nothing changes
    await user.should_see("PowerShell(git status --short)")
    assert perms.read(local).allow == ("PowerShell(git status --short)",)


async def test_empty_list(user: User, project) -> None:
    await _open_in_project(user)
    await user.should_see("Ni pravil. Claude Code bo vprašal za vsako dejanje, ki ga način dovoljenj ne dovoli.")


async def test_invalid_file(user: User, project) -> None:
    local = perms.local_path(project.root)
    local.parent.mkdir(parents=True)
    local.write_text("{", encoding="utf-8")
    await _open_in_project(user)
    await user.should_see(marker="permissions-error:local")
    await user.should_see("neveljaven JSON")
    assert _count(user, "permissions-add:local") == 0
    assert local.read_text(encoding="utf-8") == "{"


async def test_not_trusted(user: User, project) -> None:
    await _open_in_project(user)
    await user.should_see("Claude Code teh pravil ne naloži, dokler mapi ne zaupaš (Pogovor vpraša ob prvem "
                          "sporočilu).")


async def test_trusted_without_note(user: User, project) -> None:
    settings.set(trust.SETTING, True, project_id=project.id)
    await _open_in_project(user)
    await user.should_not_see("Claude Code teh pravil ne naloži")


async def test_read_only(user: User, project) -> None:
    _write(perms.shared_path(project.root), ["Bash(make:*)"])
    _write(perms.user_path(), [], deny=["Bash(rm:*)"])
    await _open_in_project(user)
    await user.should_see("Iz skupnih nastavitev projekta (.claude/settings.json, v gitu) — le za branje")
    await user.should_see("Bash(make:*)")
    await user.should_see("Zavrni (1)")
    await user.should_see("Bash(rm:*)")
    assert _count(user, "permission-remove:shared:0") == 0


async def test_wsl_project(user: User, wsl_project) -> None:
    await user.open("/work")
    user.find(marker="rail-settings").click()
    user.find(marker="settings-area:permissions").click()
    await user.should_see("Projekt je v WSL; njegova dovoljenja ureja Claude Code v WSL.")
    assert _count(user, "permissions-add:local") == 0


async def test_search_finds_rule(user: User, project) -> None:
    _write(perms.user_path(), ["Bash(npm test:*)"])
    await user.open("/work")
    user.find(marker="rail-settings").click()
    await user.should_see(marker="settings-window")
    user.find(marker="settings-search").type("npm")
    await user.should_see(marker="permissions-open")
    await user.should_see("Bash(npm test:*)")
    user.find(marker="permissions-open").click()
    await user.should_see(marker="permissions-section:local")


def test_search_hits(project) -> None:
    _write(perms.user_path(), ["Bash(npm test:*)", "Edit"])
    assert permissions_area.search_hits("npm", project.id) == ["Bash(npm test:*)"]
    assert permissions_area.search_hits("dovoljenj", None) == ["Bash(npm test:*)", "Edit"]
    assert permissions_area.search_hits("nič takega", project.id) == []


async def test_agent_note(user: User) -> None:
    settings.set("app.first_run_done", True)
    await user.open("/")
    user.find(marker="frame-settings").click()
    user.find(marker="settings-area:agent").click()
    await user.should_see("Dovoljenja za Claude Code: Nastavitve → Dovoljenja.")


# --- add a rule ----------------------------------------------------------------------------------------------------

def _element(user: User, marker: str):
    return next(e for e in user.client.elements.values() if marker in e._markers)


async def test_add_rule(user: User, project) -> None:
    await _open_in_project(user)
    user.find(marker="permissions-add:local").click()
    await user.should_see(marker="permission-field")
    field = _element(user, "permission-field")
    # a rule is code: mono font, no spell check or autocomplete (screenshot 2026-12-17: "Bash(cargo"
    # underlined as an error)
    assert "aw-input--mono" in field.classes
    assert str(field.props.get("spellcheck")).lower() == "false"
    assert field.props.get("autocomplete") == "off"
    user.find(marker="permission-field").type("Bash(npm test:*)")
    await user.should_see("Dovoli ukaze Bash, ki se začnejo z »npm test«.")
    button = _element(user, "permission-add-confirm")
    assert button.text == "Dodaj" and "aw-btn--danger" not in button.classes
    user.find(marker="permission-add-confirm").click()
    await wait_until(lambda: perms.read(perms.local_path(project.root)).allow == ("Bash(npm test:*)",))
    await user.should_see("Shranjeno: Bash(npm test:*)")
    await user.should_see(marker="permission:local:0")


async def test_add_broad(user: User) -> None:
    await _open(user)
    user.find(marker="permissions-add:user").click()
    user.find(marker="permission-field").type("Bash(git push:*)")
    await user.should_see("Široko pravilo:")
    button = _element(user, "permission-add-confirm")
    assert button.text == "Dodaj široko pravilo"
    assert "aw-btn--danger" in button.classes and "aw-btn--pri" not in button.classes
    user.find(marker="permission-add-confirm").click()
    await wait_until(lambda: perms.read(perms.user_path()).allow == ("Bash(git push:*)",))


async def test_add_invalid(user: User, project) -> None:
    await _open_in_project(user)
    user.find(marker="permissions-add:local").click()
    user.find(marker="permission-field").type("Bash(")
    await user.should_see("Orodje ali Orodje(vsebina)")
    assert not _element(user, "permission-add-confirm").enabled
    assert not perms.local_path(project.root).exists()


async def test_add_duplicate(user: User, project) -> None:
    _write(perms.local_path(project.root), ["Bash(npm test:*)"])
    await _open_in_project(user)
    user.find(marker="permissions-add:local").click()
    user.find(marker="permission-field").type("Bash(npm test:*)")
    user.find(marker="permission-add-confirm").click()
    await user.should_see("Pravilo že obstaja.")
    await user.should_see(marker="permission-field")
    assert perms.read(perms.local_path(project.root)).allow == ("Bash(npm test:*)",)


async def test_add_creates_and_excludes(user: User, git_project, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))      # without the user's global exclude file
    await _open_in_project(user)
    user.find(marker="permissions-add:local").click()
    user.find(marker="permission-field").type("Bash(npm test:*)")
    user.find(marker="permission-add-confirm").click()
    exclude = Path(git_project.root) / ".git" / "info" / "exclude"
    await wait_until(lambda: ".claude/settings.local.json" in exclude.read_text(encoding="utf-8").splitlines())


async def test_add_exclude_fails(user: User, project, monkeypatch) -> None:
    """An error excluding from Git does not stop the dialog: the rule is written, the dialog closes, the footer
    says "Saved"."""
    def fail(*_a, **_k):
        raise RuntimeError("git")

    monkeypatch.setattr(perms, "exclude_local", fail)
    await _open_in_project(user)
    user.find(marker="permissions-add:local").click()
    user.find(marker="permission-field").type("Bash(npm test:*)")
    user.find(marker="permission-add-confirm").click()
    await wait_until(lambda: perms.read(perms.local_path(project.root)).allow == ("Bash(npm test:*)",))
    await user.should_see("Shranjeno: Bash(npm test:*)")
    await user.should_not_see(marker="permission-field")


async def test_add_exclude_warning(user: User, project, monkeypatch) -> None:
    monkeypatch.setattr(perms, "exclude_local", lambda *_a, **_k: t(perms.TRACKED))
    await _open_in_project(user)
    user.find(marker="permissions-add:local").click()
    user.find(marker="permission-field").type("Bash(npm test:*)")
    user.find(marker="permission-add-confirm").click()
    await user.should_see(t(perms.TRACKED))
    await user.should_see("Shranjeno: Bash(npm test:*)")


async def test_add_without_seen_warning(user: User, project) -> None:
    """Clicking "Add" before the dialog showed that the rule is now broad: nothing is written, the dialog shows
    the warning."""
    await _open_in_project(user)
    user.find(marker="permissions-add:local").click()
    user.find(marker="permission-field").type("Bash(npm test:*)")
    await user.should_see("Dovoli ukaze Bash, ki se začnejo z »npm test«.")
    field = _element(user, "permission-field")
    handlers, field._change_handlers = field._change_handlers, []      # the change is not handled yet
    field.set_value("Bash")
    field._change_handlers = handlers
    user.find(marker="permission-add-confirm").click()
    await user.should_see("Široko pravilo:")
    assert _element(user, "permission-add-confirm").text == "Dodaj široko pravilo"
    assert not perms.local_path(project.root).exists()
    user.find(marker="permission-add-confirm").click()
    await wait_until(lambda: perms.read(perms.local_path(project.root)).allow == ("Bash",))


async def test_all_projects_stricter(user: User, project) -> None:
    """A command that runs the project's code is broad in "All projects" (badge, Add dialog, cleanup), not in
    "This project"."""
    _write(perms.local_path(project.root), ["Bash(npm test:*)"])
    _write(perms.user_path(), ["Bash(npm test:*)", "Bash(pytest)"])
    await _open_in_project(user)
    await user.should_see(marker="permission:user:1")
    assert _count(user, "permission-broad") == 1
    user.find(marker="permissions-clear:user").click()
    await user.should_see(marker="permissions-clear-dialog")
    await user.should_see("odstrani (ni varne predpone)")
    user.find(marker="permissions-add:user").click()
    user.find(marker="permission-field").type("Bash(cargo test:*)")
    await user.should_see("V vsakem projektu zažene kodo tega projekta.")
    assert _element(user, "permission-add-confirm").text == "Dodaj široko pravilo"


# --- clean up exact rules ------------------------------------------------------------------------------------------

async def test_clean_exact(user: User, project) -> None:
    local = _write(perms.local_path(project.root), [
        "PowerShell(git status --short)", "PowerShell(git status *)", "PowerShell(Remove-Item x)",
        "PowerShell(Get-ChildItem src | Select-Object Name)"])
    await _open_in_project(user)
    user.find(marker="permissions-clear:local").click()
    await user.should_see(marker="permissions-clear-dialog")
    for text in ("odstrani (že pokrito)", "odstrani (ni varne predpone)",
                     "→ PowerShell(Get-ChildItem *), PowerShell(Select-Object *)", "Počisti (3)"):
        await user.should_see(text)
    user.find(marker="permissions-clear-row:1").click()        # Remove-Item stays
    await user.should_see("Počisti (2)")
    user.find(marker="permissions-clear-confirm").click()
    await wait_until(lambda: perms.read(local).allow == (
        "PowerShell(git status *)", "PowerShell(Remove-Item x)",
        "PowerShell(Get-ChildItem *)", "PowerShell(Select-Object *)"))
    await user.should_see("Počiščeno pravil: 2")


def test_card_note() -> None:
    from agenticworkspace.ui.components.chat_tab import project_hint
    assert "Nastavitve → Dovoljenja" in project_hint(["Bash(npm test:*)"], None)
