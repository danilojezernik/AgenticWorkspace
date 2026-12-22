"""The interface in English: every screen shows English texts — no Slovenian text and no catalog key in place of a
text. Test data (paths, project and file names, commit messages) is English."""
import json
import re
from importlib import resources

import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import i18n, settings
from agenticworkspace.chat import backend
from agenticworkspace.chat import session as chats
from agenticworkspace.projects import service
from agenticworkspace.ui import settings as settings_ui
from agenticworkspace.ui.components.chat_tab import tab_key
from chat_fakes import FakeBackend, PermissionAsk, fake_factory, init, result
from chat_fakes import text as reply_text
from conftest import git_cmd, wait_until
from language_check import has_slovene_marker

DOTTED = re.compile(r"\b[a-z_][a-z0-9_]*(?:\.[a-z0-9_]+)+\b")       # key-shaped token
TAG = re.compile(r"<[^>]*>")
FILE_NAME = re.compile(r"\.(?:json|txt|md|py|js|css|html|toml|ya?ml|exe|log|sqlite|png|svg|com|org|dev|ai)$")


def _paths(node: object, prefix: str = "") -> set[str]:
    if not isinstance(node, dict):
        return set()
    out: set[str] = set()
    for k, v in node.items():
        out |= {f"{prefix}{k}"} | _paths(v, f"{prefix}{k}.")
    return out


KEYS = _paths(json.loads((resources.files("agenticworkspace") / "locales" / "en.json").read_text(encoding="utf-8")))
EXTRA_PROPS = ("aria-label", "title", "hint", "caption", "prefix", "suffix")


@pytest.fixture(autouse=True)
def _english(monkeypatch):
    """The simulated app start (`app.main`) picks the language itself: the `AW_LANG` override wins."""
    monkeypatch.setenv(i18n.ENV_VAR, "en")
    i18n.init("en")
    settings.set("app.first_run_done", True)


def _texts(user: User) -> list[str]:
    """Every text the page holds, shown or not yet shown: displayed contents, labels for assistive technology,
    HTML/Markdown content, every option of a closed select, table headers and cells."""
    out: list[str] = []
    for el in list(user.client.elements.values()):
        out += [str(c) for c in el._displayed_contents(only_visible=False) if c not in (None, "")]
        out += [str(el.props[p]) for p in EXTRA_PROPS if el.props.get(p)]
        content = getattr(el, "content", None)
        if isinstance(content, str):
            out.append(content)
        if isinstance(el, ui.select):
            out += [str(o) for o in (el.options.values() if isinstance(el.options, dict) else el.options)]
        if isinstance(el, ui.table):
            out += [str(c.get("label", "")) for c in el.columns]
            out += [str(v) for row in el.rows for v in row.values() if isinstance(v, str)]
    return out


def _problem(text: str) -> str | None:
    """Why `text` must not be shown in English, or None."""
    text = TAG.sub(" ", text)                                            # HTML: the visible text, not class names
    text = text.replace(i18n.t("setting.ui.language.option.sl"), "")     # a language is offered by its own name
    if has_slovene_marker(text):
        return "Slovenian"
    for token in (m.group(0) for m in DOTTED.finditer(text)):
        if token in KEYS or (token.count(".") >= 2 and not FILE_NAME.search(token)):
            return "key"                                    # a catalog key shown instead of its text
    return None


def _check(user: User, where: str) -> None:
    for text in _texts(user):
        assert _problem(text) is None, f"{where}: {_problem(text)}: {text!r}"


def test_problem_detector() -> None:
    for bad in ("Odpri projekt", "Nova naloga", "tools.continue", "git.changes_panel.commit_push", "Missing: a.b.c2"):
        assert _problem(bad), bad
    for good in ("notes.txt", ".claude/settings.local.json", "test@example.com", "UTF-8 · LF", "Open project",
                 i18n.t("setting.ui.language.option.sl"), "C:\\Temp\\Git project", "git version 2.45.2.windows.1"):
        assert _problem(good) is None, good


@pytest.fixture
def git_project(tmp_path, real_git):
    root = tmp_path / "Git project"
    root.mkdir()
    git_cmd(root, "init", "-q", "-b", "main")
    git_cmd(root, "config", "user.name", "Test")
    git_cmd(root, "config", "user.email", "test@example.com")
    (root / "notes.txt").write_text("one\n", encoding="utf-8")
    git_cmd(root, "add", "-A")
    git_cmd(root, "commit", "-qm", "First commit")
    (root / "notes.txt").write_text("one\ntwo\n", encoding="utf-8")
    (root / "new.txt").write_text("n\n", encoding="utf-8")
    return service.open_project(str(root))


@pytest.fixture
def chat_project(tmp_path, fake_claude):
    root = tmp_path / "Chat project"
    root.mkdir()
    return service.open_project(str(root))


async def test_tools_screen_on_first_run(user: User) -> None:
    settings.set("app.first_run_done", False)
    await user.open("/tools")
    await user.should_see(i18n.t("tools.continue"))
    await user.should_see(i18n.t("tools.environment"), retries=100)      # after the tool detection
    _check(user, "tools")


async def test_start_screen(user: User) -> None:
    await user.open("/")
    await user.should_see(marker="start-recent")
    _check(user, "start")


async def test_settings_every_area_with_a_project(user: User, git_project) -> None:
    await user.open("/work")
    user.find(marker="rail-settings").click()
    await user.should_see(marker="settings-window")
    for area in settings_ui.AREA_LABELS:
        user.find(marker=f"settings-area:{area}").click()
        await user.should_see(marker=f"settings-area:{area}")
        _check(user, f"settings/{area}")


async def test_settings_every_area_on_the_start_screen(user: User) -> None:
    await user.open("/")
    user.find(marker="frame-settings").click()
    await user.should_see(marker="settings-window")
    for area in settings_ui.AREA_LABELS:
        user.find(marker=f"settings-area:{area}").click()
        _check(user, f"settings/{area}")


async def test_workspace_changes_editor_and_git_log(user: User, git_project) -> None:
    await user.open("/work")
    await user.should_see(marker="change:unstaged:notes.txt")
    _check(user, "workspace + changes")
    user.find(marker="tree:notes.txt").click()
    await wait_until(lambda: any(isinstance(e, ui.codemirror) for e in user.client.elements.values()))
    await user.should_see("UTF-8")
    _check(user, "editor")
    user.find(marker="change:unstaged:notes.txt").click()
    await user.should_see("notes.txt")
    _check(user, "diff")
    user.find(marker="rail-git").click()
    await user.should_see(marker="gitlog-table")
    _check(user, "git log")


async def test_chat_with_a_permission_card(user: User, chat_project) -> None:
    ask = PermissionAsk("Bash", {"command": "pip install x"})
    backend.set_factory(fake_factory(FakeBackend([[init(), ask, reply_text("Installed."), result()]])))
    await user.open("/work")
    _check(user, "empty workspace")
    user.find(marker="empty-new-task").click()
    await wait_until(lambda: len(chats.get().for_project(chat_project.id)) == 1)
    chat = chats.get().for_project(chat_project.id)[0]
    await wait_until(lambda: any(isinstance(e, ui.tab) and e.props.get("name") == tab_key(chat.id)
                              for e in user.client.elements.values()))
    _check(user, "new chat")
    user.find(marker="chat-input").type("install it").trigger("keydown.enter")
    await user.should_see("pip install x")
    _check(user, "permission card")
    (card,) = [i for i in chat.conv.items if i.kind == "permission"]
    user.find(marker=f"chat-allow:{card.id}").click()
    await user.should_see("Installed.")
    _check(user, "after the answer")
