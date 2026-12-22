"""Branch menu: actions and reasons for disabling (pure functions), rendering, search, click."""
import asyncio
import re
import threading
from dataclasses import replace

import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace.git import actions as gitactions
from agenticworkspace.git.branches import Branch
from agenticworkspace.git.operation import Operation, Side
from agenticworkspace.git.status import FileChange, RepoStatus
from agenticworkspace.ui.components import branch_menu
from agenticworkspace.ui.components.branch_menu import SHORTCUTS, BranchMenu, MenuState
from agenticworkspace.ui.components.git_panel import GitData, GitPanel
from conftest import git_cmd, wait_until

MAIN = Branch("main", False, True, "aaaaaaa", "origin/main", 1, 0)
OTHER = Branch("druga", False, False, "bbbbbbb")
ORIGIN = Branch("origin/main", True, False, "aaaaaaa")
BRANCHES = (MAIN, OTHER, ORIGIN)
MERGE_OP = Operation("merge", "c" * 40, Side("Trenutna veja", "main", "a" * 40),
                     Side("Spremembe iz", "druga", "b" * 40), "main")


def _keys(actions) -> list[str]:
    return [a.key for a in actions]


def _reasons(actions) -> dict[str, str]:
    return {a.key: a.reason for a in actions}


# --- pure functions ---

def test_actions_local_and_remote() -> None:
    s = MenuState(BRANCHES, "main", staged=1)
    assert _keys(branch_menu.branch_actions(MAIN, s)) == ["new_from", "rename"]
    assert _keys(branch_menu.branch_actions(OTHER, s)) == ["switch", "new_from", "preview", "merge", "rebase", "rename",
                                                            "delete"]
    remote = branch_menu.branch_actions(Branch("origin/x", True, False, "d"), s)
    assert _keys(remote) == ["switch", "new_from", "preview", "merge", "rebase"]
    labels = {a.key: a.label for a in remote}
    assert labels["merge"] == "Merge »origin/x« v »main«…"
    assert labels["rebase"] == "Rebase »main« na »origin/x«…"
    assert labels["preview"] == "Preveri konflikte z »main«"
    assert labels["new_from"] == "Nova veja iz »origin/x«…"
    assert all(not a.reason for a in remote)
    assert _keys(branch_menu.general_actions(s)) == ["fetch", "pull", "commit", "push", "new", "revision"]
    assert {a.key: a.label for a in branch_menu.general_actions(s)}["revision"] == "Preklopi na oznako ali commit…"


def test_actions_detached_head() -> None:
    s = MenuState((OTHER,), None, staged=1)
    acts = branch_menu.branch_actions(OTHER, s)
    r = _reasons(acts)
    assert r["merge"] == r["preview"] == r["rebase"] == "HEAD je odklopljen."
    for key in ("cherry_pick", "revert"):          # Git Log: commits on a detached HEAD would be lost
        assert branch_menu.reason(key, s) == "HEAD je odklopljen."
    assert r["switch"] == ""
    assert "»HEAD«" in {a.key: a.label for a in acts}["merge"]


def test_actions_during_operation_and_busy() -> None:
    s = MenuState(BRANCHES, "main", operation=MERGE_OP, unresolved=2, staged=1)
    r = {**_reasons(branch_menu.branch_actions(OTHER, s)), **_reasons(branch_menu.general_actions(s))}
    # rename: during a rebase HEAD is detached, the branch being rebased is not "current" — renaming breaks --continue
    for key in ("switch", "merge", "delete", "revision", "rename", "rebase"):
        assert "Merge v teku" in r[key], key
    for key in ("cherry_pick", "revert"):
        assert "Merge v teku" in branch_menu.reason(key, s), key
    # a new branch during an operation is allowed: the dialog creates it without switching (`git branch`)
    assert r["preview"] == r["new"] == r["new_from"] == ""
    assert _keys(branch_menu.operation_actions(s)) == ["op_open", "op_continue", "op_abort"]
    assert branch_menu.operation_actions(MenuState(BRANCHES, "main")) == []
    busy = MenuState(BRANCHES, "main", busy=True, staged=1)
    for a in [*branch_menu.general_actions(busy), *branch_menu.branch_actions(OTHER, busy)]:
        assert a.reason == "Prejšnje Git dejanje še teče.", a.key
    assert _reasons(branch_menu.general_actions(MenuState(BRANCHES, "main")))["commit"] == "Ni staged sprememb"


def test_task_branch_has_reason_and_open() -> None:
    task_branch = Branch("prijava", False, False, "abc", worktree="C:/x")
    s = MenuState((MAIN, task_branch), "main", tasks=(("prijava", 7, "prijava"),))
    acts = branch_menu.branch_actions(task_branch, s)
    r = _reasons(acts)
    assert _keys(acts)[0] == "open_task"
    assert r["open_task"] == ""
    assert {a.key: a.label for a in acts}["open_task"] == "Odpri nalogo"
    for key in ("switch", "delete"):
        assert r[key] == "Odprta v vzporedni nalogi »prijava«", key
    assert r["merge"] == r["preview"] == r["new_from"] == ""
    # busy does not hide a reason that stays after the Git action ends; "Open task" is not a Git action
    r_busy = _reasons(branch_menu.branch_actions(task_branch, replace(s, busy=True)))
    assert r_busy["switch"] == "Odprta v vzporedni nalogi »prijava«"
    assert r_busy["open_task"] == ""


def test_foreign_folder_has_reason() -> None:
    foreign = Branch("tuja", False, False, "abc", worktree="C:/x")
    acts = branch_menu.branch_actions(foreign, MenuState((MAIN, foreign), "main"))
    r = _reasons(acts)
    assert "open_task" not in r
    assert r["switch"] == r["delete"] == "Odprta v drugi mapi: C:/x"
    assert r["rename"] == ""


def test_search_ignores_case() -> None:
    assert branch_menu.matches("funkcija/ČŠŽ", "čšž")
    assert branch_menu.matches("Nova veja…", "VEJA")
    assert not branch_menu.matches("main", "x")
    assert branch_menu.matches("main", "")


def test_without_search_only_recent_branches() -> None:
    """Current branch and the latest by commit time, five in all; the search also finds old ones."""
    branches = [Branch(f"veja-{i:03d}", False, i == 7, "a", date=1000 + i) for i in range(421)]
    shown, hidden = branch_menu.visible_branches(branches, "")
    assert [b.name for b in shown] == ["veja-007", "veja-420", "veja-419", "veja-418", "veja-417"]
    assert hidden == 416
    shown, hidden = branch_menu.visible_branches(branches, "veja-00")
    assert [b.name for b in shown] == [f"veja-00{i}" for i in range(10)] and hidden == 0
    shown, hidden = branch_menu.visible_branches(branches, "veja")
    assert len(shown) == branch_menu.MATCH_LIMIT and hidden == 421 - branch_menu.MATCH_LIMIT
    assert branch_menu.visible_branches(branches[:3], "") == (sorted(branches[:3], key=lambda b: -b.date), 0)
    assert branch_menu.visible_branches([], "") == ([], 0)


def test_general_actions_have_icons_and_two_groups() -> None:
    actions = branch_menu.general_actions(MenuState(BRANCHES, "main"))
    assert {a.key: a.icon for a in actions} == {"fetch": "sync_alt", "pull": "download", "commit": "commit",
                                                "push": "upload", "new": "add", "revision": ""}
    assert [a.key for a in actions if branch_menu.branch_group(a)] == ["new", "revision"]


async def test_menu_shows_recent_and_search_finds_rest(user: User) -> None:
    branches = tuple(Branch(f"veja-{i:03d}", False, i == 0, "a", date=1000 + i) for i in range(40))
    await _open(user, "/_test_branch_menu_recent", MenuState(branches, "veja-000"), hover=False)
    rows = lambda: sorted(m for e in user.client.elements.values() for m in e._markers  # noqa: E731
                             if m.startswith("branch-menu-branch:") and m.count(":") == 1)
    assert rows() == ["branch-menu-branch:veja-000", "branch-menu-branch:veja-036", "branch-menu-branch:veja-037",
                      "branch-menu-branch:veja-038", "branch-menu-branch:veja-039"]
    await user.should_see("Prikazanih je 5 od 40 (trenutna in nedavne). Druge poiščite zgoraj.")
    assert user.find(marker="branch-menu-branch:veja-000").elements.pop().props.get("aria-current") == "true"
    user.find(marker="branch-menu-search").type(" ")                    # a lone space is not a search
    await user.should_see(marker="branch-menu-more:local")
    assert len(rows()) == 5
    user.find(marker="branch-menu-search").clear()
    user.find(marker="branch-menu-search").type("veja-01")
    await user.should_see(marker="branch-menu-branch:veja-012")
    assert len(rows()) == 10
    await user.should_not_see(marker="branch-menu-more:local")


# --- rendering ---

def _hover_all(user: User, prefix: str) -> None:
    """The mouse passes over all branch rows — submenus are built only on approach (`branch_menu.on_approach`)."""
    marks = {m for e in list(user.client.elements.values()) for m in e._markers
              if m.startswith(prefix) and m.count(":") == 1}
    for m in sorted(marks):
        user.find(marker=m).trigger("mouseenter")


async def _open(user: User, path: str, state: MenuState, *, hover: bool = True) -> list:
    calls: list = []

    async def record(key: str, name: str | None) -> None:
        calls.append((key, name))

    @ui.page(path)
    def page() -> None:
        with ui.button("Odpri") as button:
            menu = BranchMenu(record)
        button.on_click(lambda: menu.show(state))

    await user.open(path)
    user.find("Odpri").click()
    await user.should_see(marker="branch-menu-search")
    if hover:
        _hover_all(user, "branch-menu-branch:")
    return calls


async def test_menu_render_and_click(user: User) -> None:
    calls = await _open(user, "/_test_branch_menu", MenuState(BRANCHES, "main", staged=1))
    for m in ("branch-menu:fetch", "branch-menu-branch:main", "branch-menu-group:local", "branch-menu-group:remote"):
        await user.should_see(marker=m)
    await user.should_not_see(marker="branch-menu-branch:origin/main")  # remote stay collapsed until opened
    user.find(marker="branch-menu-group:remote").click()
    await user.should_see(marker="branch-menu-branch:origin/main")
    await user.should_see("origin/main")                               # tracked branch to the right of the local one
    _hover_all(user, "branch-menu-branch:")
    await user.should_see("↑1 ↓0")
    user.find(marker="branch-menu-branch:druga:merge").click()
    await wait_until(lambda: calls == [("merge", "druga")])


async def test_submenu_action_returns_focus_to_trigger_first(user: User) -> None:
    """When the top menu closes, Quasar returns focus to the trigger, but a still open submenu grabs it back and
    vanishes with it (focus → body); the action's dialog would remember body for Esc. So: close both, focus the trigger,
    only then run the action."""
    events: list = []
    user.javascript_rules[re.compile(r".*getHtmlElement\((\d+)\)\.focus\(\)")] = \
        lambda m: events.append(("focus", int(m.group(1))))
    buttons: list[ui.button] = []

    async def record(key: str, name: str | None) -> None:
        events.append((key, name))

    @ui.page("/_test_branch_menu_focus")
    def page() -> None:
        with ui.button("Odpri") as button:
            menu = BranchMenu(record, trigger=button)
        buttons.append(button)
        button.on_click(lambda: menu.show(MenuState(BRANCHES, "main", staged=1)))

    await user.open("/_test_branch_menu_focus")
    user.find("Odpri").click()
    await user.should_see(marker="branch-menu-branch:druga")
    user.find(marker="branch-menu-branch:druga").trigger("mouseenter")
    row = next(iter(user.find(marker="branch-menu-branch:druga").elements))
    pod = next(e for e in row.descendants() if isinstance(e, ui.menu))
    pod.open()
    user.find(marker="branch-menu-branch:druga:preview").click()
    await wait_until(lambda: len(events) == 2)
    assert events == [("focus", buttons[0].id), ("preview", "druga")]
    assert _menu(user).value is False and pod.value is False


async def test_search_filters(user: User) -> None:
    await _open(user, "/_test_branch_menu_search", MenuState(BRANCHES, "main", staged=1))
    user.find(marker="branch-menu-search").type("DRU")
    await user.should_see(marker="branch-menu-branch:druga")
    await user.should_not_see(marker="branch-menu-branch:main")
    await user.should_not_see(marker="branch-menu:fetch")
    user.find(marker="branch-menu-search").clear().type("zzz")
    await user.should_see(marker="branch-menu-empty")


async def test_disabled_does_not_trigger(user: User) -> None:
    calls = await _open(user, "/_test_branch_menu_busy", MenuState(BRANCHES, "main", busy=True))
    for m in ("branch-menu:fetch", "branch-menu-branch:druga:switch"):
        assert not next(iter(user.find(marker=m).elements)).enabled, m
    assert calls == []


async def test_operation_on_top(user: User) -> None:
    calls = await _open(user, "/_test_branch_menu_operation", MenuState(BRANCHES, "main", operation=MERGE_OP,
                                                                     unresolved=2))
    await user.should_see("Merge v teku · nerešenih: 2")
    user.find(marker="branch-menu:op_open").click()
    await wait_until(lambda: calls == [("op_open", None)])


async def test_empty_branch_list(user: User) -> None:
    await _open(user, "/_test_branch_menu_empty", MenuState((), "main"))
    await user.should_see(marker="branch-menu:new")
    await user.should_not_see(marker="branch-menu-group:local")


# --- workspace (real Git) ---

@pytest.fixture
def project(git_project):
    return git_project


def _menu(user: User) -> ui.menu:
    return next(iter(user.find(marker="branch-menu").elements))


async def _open_menu(user: User) -> None:
    # badge focus after a submenu action waits for the browser's answer (otherwise 1 s until timeout)
    user.javascript_rules.setdefault(re.compile(r".*getHtmlElement\(\d+\)\.focus\(\)"), lambda _: None)
    await user.open("/work")
    await user.should_see(marker="titlebar-branch")
    user.find(marker="titlebar-branch").click()
    await user.should_see(marker="branch-menu-branch:druga")
    assert _menu(user).value is True
    _hover_all(user, "branch-menu-branch:")


async def test_badge_opens_branch_menu(user: User, project) -> None:
    await _open_menu(user)
    badge = next(iter(user.find(marker="titlebar-branch").elements))
    assert "aw-btn--ghost" in badge.classes
    await user.should_see(marker="branch-menu-branch:konflikt")


async def test_preview_from_menu_changes_nothing(user: User, project) -> None:
    before = git_cmd(project.root, "status", "--porcelain")
    await _open_menu(user)
    user.find(marker="branch-menu-branch:konflikt:preview").click()
    await user.should_see(marker="preview-outcome")
    assert "Konflikti · datotek: 1" in next(iter(user.find(marker="preview-outcome").elements)).text
    await user.should_not_see(marker="preview-merge")
    assert git_cmd(project.root, "status", "--porcelain") == before
    assert not (project.root / ".git" / "MERGE_HEAD").exists()


async def test_merge_from_menu_with_preview(user: User, project) -> None:
    await _open_menu(user)
    user.find(marker="branch-menu-branch:druga:merge").click()
    await user.should_see(marker="preview-outcome")
    assert "Brez konfliktov · commitov: 1" in next(iter(user.find(marker="preview-outcome").elements)).text
    assert "na drugi" not in git_cmd(project.root, "log", "--format=%s")
    user.find(marker="preview-merge").click()
    await wait_until(lambda: "na drugi" in git_cmd(project.root, "log", "--format=%s"))


async def test_new_branch_from_selected(user: User, project) -> None:
    await _open_menu(user)
    user.find(marker="branch-menu-branch:druga:new_from").click()
    await user.should_see("Izhodišče: »druga«.")
    user.find(marker="new-branch-name").type("iz-druge").trigger("keydown.enter")
    await wait_until(lambda: git_cmd(project.root, "branch", "--show-current").strip() == "iz-druge")
    assert git_cmd(project.root, "rev-parse", "iz-druge") == git_cmd(project.root, "rev-parse", "druga")


async def test_delete_unmerged_confirm_anyway(user: User, project) -> None:
    await _open_menu(user)
    user.find(marker="branch-menu-branch:druga:delete").click()
    await user.should_see("izgubljenih commitov: 1")
    await user.should_see("Izbriši vseeno")
    user.find(marker="confirm").click()
    await wait_until(lambda: "druga" not in git_cmd(project.root, "branch", "--format=%(refname:short)").split())


async def test_merge_unrelated_histories_is_error(user: User, project) -> None:
    """A real merge would refuse the same way — not the "preview not available, merge is still possible" dialog."""
    git_cmd(project.root, "switch", "-q", "--orphan", "tuja")
    (project.root / "t.txt").write_text("t\n")
    git_cmd(project.root, "add", "t.txt")
    git_cmd(project.root, "commit", "-qm", "tuja")
    git_cmd(project.root, "switch", "-q", "main")
    await _open_menu(user)
    user.find(marker="branch-menu-branch:tuja:merge").click()
    await wait_until(lambda: any("Veji nimata skupne zgodovine." in m for m in user.notify.messages))
    await user.should_not_see(marker="preview-outcome")


async def test_ctrl_shift_b_opens_menu(user: User, project) -> None:
    user.javascript_rules.setdefault(re.compile(r".*getHtmlElement\(\d+\)\.focus\(\)"), lambda _: None)
    await user.open("/work")
    await user.should_see(marker="titlebar-branch")
    assert _menu(user).value is False
    user.find(kind=ui.keyboard).trigger("key", {"action": "keydown", "repeat": False, "altKey": False,
                                                "ctrlKey": True, "metaKey": False, "shiftKey": True,
                                                "key": "B", "code": "KeyB", "location": 0})
    await user.should_see(marker="branch-menu-branch:druga")
    await wait_until(lambda: _menu(user).value is True)


async def test_ctrl_shift_b_focuses_badge_before_opening(user: User, project) -> None:
    """On open Quasar remembers the focused element and gives focus back to it on Esc — the badge must have focus
    first."""
    menu_open_at_focus: list[bool] = []
    user.javascript_rules[re.compile(r".*getHtmlElement\(\d+\)\.focus\(\)")] = \
        lambda _: menu_open_at_focus.append(_menu(user).value)
    await user.open("/work")
    await user.should_see(marker="titlebar-branch")
    user.find(kind=ui.keyboard).trigger("key", {"action": "keydown", "repeat": False, "altKey": False,
                                                "ctrlKey": True, "metaKey": False, "shiftKey": True,
                                                "key": "B", "code": "KeyB", "location": 0})
    await wait_until(lambda: _menu(user).value is True and menu_open_at_focus)
    assert menu_open_at_focus == [False]


async def test_opening_menu_hides_badge_tooltip(user: User, project, monkeypatch) -> None:
    """The badge tooltip (the mouse stays on it) would otherwise cover the menu's search field."""
    calls: list[tuple[str, str]] = []
    original = ui.tooltip.run_method
    monkeypatch.setattr(ui.tooltip, "run_method",
                        lambda self, name, *a, **k: (calls.append((self.text, name)), original(self, name, *a, **k))[1])
    await _open_menu(user)
    await wait_until(lambda: _menu(user).value is True)
    assert any(text.startswith("Veja: main") and name == "hide" for text, name in calls)


async def test_badge_detached_head(user: User, project) -> None:
    git_cmd(project.root, "switch", "-q", "--detach", "HEAD")
    short = git_cmd(project.root, "rev-parse", "--short=7", "HEAD").strip()
    await user.open("/work")
    await user.should_see(marker="titlebar-branch-name")
    name = next(iter(user.find(marker="titlebar-branch-name").elements))
    await wait_until(lambda: name.text == f"odklopljen HEAD · {short}")


# --- panel Git ---

async def _git_view(user: User, *, hover: bool = True) -> None:
    await user.open("/work")
    await user.should_see(marker="rail-git")
    user.find(marker="rail-git").click()
    await user.should_see(marker="panel-branch:druga")
    if hover:
        _hover_all(user, "branch:")


async def test_branch_panel_has_actions_button(user: User, project) -> None:
    await _git_view(user)
    button = next(iter(user.find(marker="panel-branch:druga").elements))
    assert button.props.get("aria-label") == "Dejanja za vejo druga"
    await user.should_not_see(marker="preklop:druga")
    await user.should_not_see(marker="merge:druga")
    user.find(marker="panel-branch:druga:switch").click()
    await wait_until(lambda: git_cmd(project.root, "branch", "--show-current").strip() == "druga")


async def test_panel_not_rebuilt_on_file_change(user: User) -> None:
    """An agent writes files → the status changes all the time; a rebuild would close an open ⋯/context menu."""
    panels: list[GitPanel] = []

    async def noop(*_a) -> None:
        return None

    @ui.page("/_test_panel_git")
    def page() -> None:
        panels.append(GitPanel(noop, noop, noop, noop))

    await user.open("/_test_panel_git")
    p = panels[0]
    base = RepoStatus(branch="main", upstream="origin/main", ahead=1, behind=0)
    p.show(GitData(base, [MAIN, OTHER]))
    row = next(iter(user.find(marker="branch:druga").elements))
    p.show(GitData(replace(base, unstaged=[FileChange("a.txt", "M", "unstaged")],
                           untracked=[FileChange("n.txt", "?", "untracked")]), [MAIN, OTHER]))
    assert next(iter(user.find(marker="branch:druga").elements)) is row
    p.show(GitData(replace(base, ahead=2), [MAIN, OTHER]))       # shown data changes → rebuild
    assert next(iter(user.find(marker="branch:druga").elements)) is not row


def _open_dialogs(user: User) -> list[ui.dialog]:
    return [d for d in user.find(kind=ui.dialog).elements if d.value]


async def test_double_click_action_opens_one_dialog(user: User, project) -> None:
    await _git_view(user)
    user.find(marker="panel-branch-ctx:druga:delete").click()
    user.find(marker="panel-branch-ctx:druga:delete").click()
    await user.should_see("Izbriši vejo")
    await wait_until(lambda: len(_open_dialogs(user)) >= 1)
    for _ in range(10):                         # the second click has time to open its own dialog
        await asyncio.sleep(0.02)
    assert len(_open_dialogs(user)) == 1


async def test_branch_action_during_git_action_rejected(user: User, project, monkeypatch) -> None:
    """The Git panel does not know about a running pull/fetch — the workspace must reject a branch action."""
    release = threading.Event()

    def fetch(ctx):                             # the name counts: set_busy marks the button by fn.__name__
        release.wait(10)
        return gitactions.ActionResult("fetch", "Fetch končan.")

    monkeypatch.setattr(gitactions, "fetch", fetch)
    try:
        await _git_view(user)
        user.find(marker="git-fetch").click()
        await wait_until(lambda: "aw-btn--busy" in next(iter(user.find(marker="git-fetch").elements)).classes)
        user.find(marker="panel-branch-ctx:druga:delete").click()
        await wait_until(lambda: "Prejšnje Git dejanje še teče." in user.notify.messages)
        assert _open_dialogs(user) == []
    finally:
        release.set()


async def test_panel_menus_with_arrows(user: User, project) -> None:
    """The row's ⋯ and context menu are "the same submenu as the branch menu" — also ↑ ↓ between rows."""
    await _git_view(user)
    button = next(iter(user.find(marker="panel-branch:druga").elements))
    row = next(iter(user.find(marker="branch:druga").elements))
    menus = [e for e in button.descendants() if isinstance(e, ui.menu)] \
        + [e for e in row.descendants() if isinstance(e, ui.context_menu)]
    assert len(menus) == 2
    for m in menus:
        assert any(lst.type == "keydown" and lst.js_handler == branch_menu._NAV_JS
                   for lst in m._event_listeners.values())


async def test_panel_context_menu(user: User, project) -> None:
    await _git_view(user)
    row = next(iter(user.find(marker="branch:druga").elements))
    assert row.props.get("tabindex") == "0"                 # Shift+F10 (contextmenu) from the keyboard
    # the column aligns left (flex-start): without full width a long name is not truncated and ⋯ falls out of the panel
    assert "w-full" in row.classes
    user.find(marker="panel-branch-ctx:druga:preview").click()
    await user.should_see(marker="preview-outcome")
    assert "Konflikti" not in next(iter(user.find(marker="preview-outcome").elements)).text


# --- deferred findings of the branch menu ---

def _press(user: User, key: str, *, shift: bool) -> None:
    user.find(kind=ui.keyboard).trigger("key", {"action": "keydown", "repeat": False, "altKey": False,
                                                "ctrlKey": True, "metaKey": False, "shiftKey": shift,
                                                "key": key, "code": f"Key{key.upper()}", "location": 0})


async def test_switch_to_remote_notifies_actual_branch(user: User, project, tmp_path) -> None:
    """`origin/main` with an existing local `main` switches to `main` — the notice should name that branch."""
    bare = tmp_path / "remote.git"
    git_cmd(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    git_cmd(project.root, "remote", "add", "origin", str(bare))
    git_cmd(project.root, "push", "-q", "origin", "main")
    git_cmd(project.root, "switch", "-q", "druga")
    await _open_menu(user)
    user.find(marker="branch-menu-group:remote").click()
    await user.should_see(marker="branch-menu-branch:origin/main")
    _hover_all(user, "branch-menu-branch:")
    user.find(marker="branch-menu-branch:origin/main:switch").click()
    await wait_until(lambda: git_cmd(project.root, "branch", "--show-current").strip() == "main")
    await wait_until(lambda: "Preklopljeno na »main«." in user.notify.messages)
    assert "Preklopljeno na »origin/main«." not in user.notify.messages


async def test_new_branch_on_detached_head(user: User, project) -> None:
    git_cmd(project.root, "switch", "-q", "--detach", "HEAD")
    short = git_cmd(project.root, "rev-parse", "--short=7", "HEAD").strip()
    await user.open("/work")
    await user.should_see(marker="titlebar-branch-name")
    name = next(iter(user.find(marker="titlebar-branch-name").elements))
    await wait_until(lambda: name.text == f"odklopljen HEAD · {short}")
    await _open_menu(user)
    user.find(marker="branch-menu:new").click()
    await user.should_see(f"Izhodišče: »{short}« (odklopljen HEAD).")


async def test_shortcuts_blocked_behind_modal_dialog(user: User, project) -> None:
    """Ctrl+Shift+B and Ctrl+J behind an open confirmation dialog neither open the menu nor switch the panel."""
    from agenticworkspace.ui.components import terminal_dock
    await _open_menu(user)
    user.find(marker="branch-menu-branch:druga:delete").click()
    await user.should_see("Izbriši vseeno")
    await wait_until(lambda: _menu(user).value is False)
    dock = terminal_dock.ACTIVE[project.id]
    bottom = dock.layout.visible["bottom"]
    _press(user, "B", shift=True)
    _press(user, "j", shift=False)
    await asyncio.sleep(0.5)
    assert _menu(user).value is False
    assert dock.layout.visible["bottom"] == bottom


async def test_name_tooltip_only_when_truncated(user: User, project) -> None:
    """The browser opens the full-name tooltip on hover only when the name is truncated ("…"), not on every row."""
    await _open_menu(user)
    row = next(iter(user.find(marker="branch-menu-branch:druga").elements))
    name = next(e for e in row.descendants() if "aw-bm-name" in e.classes)
    tip = next(e for e in name.descendants() if isinstance(e, ui.tooltip))
    assert tip.text == "druga" and "no-parent-event" in tip.props
    openers = [lst.js_handler for lst in name._event_listeners.values() if lst.type == "mouseenter"]
    close = [lst.js_handler for lst in name._event_listeners.values() if lst.type == "mouseleave"]
    assert openers and "scrollWidth" in openers[0] and f"getElement({tip.id})" in openers[0]
    assert close and f"getElement({tip.id})" in close[0]


def _submenus(row: ui.element) -> list[ui.menu]:
    return [e for e in row.descendants() if isinstance(e, ui.menu)]


async def test_branch_submenu_built_only_on_hover(user: User) -> None:
    """Hundreds of branches: submenus are not built in advance, but when the mouse or focus reaches a row (once)."""
    await _open(user, "/_test_branch_menu_lazy", MenuState(BRANCHES, "main", staged=1), hover=False)
    other = next(iter(user.find(marker="branch-menu-branch:druga").elements))
    main = next(iter(user.find(marker="branch-menu-branch:main").elements))
    assert _submenus(other) == [] and _submenus(main) == []
    hover = [lst.js_handler for lst in other._event_listeners.values() if lst.type == "mouseenter"]
    assert hover and "emit" in hover[0]                  # the browser sends the event only once
    user.find(marker="branch-menu-branch:druga").trigger("mouseenter")
    user.find(marker="branch-menu-branch:druga").trigger("mouseenter")
    user.find(marker="branch-menu-branch:main").trigger("focusin")
    assert len(_submenus(other)) == 1 and len(_submenus(main)) == 1
    await user.should_see(marker="branch-menu-branch:druga:switch")


async def test_row_click_before_hover_builds_and_opens(user: User) -> None:
    """The mouse rested on a row during a search (the row is new, "mouseenter" never came) — a click opens the
    submenu."""
    await _open(user, "/_test_branch_menu_click", MenuState(BRANCHES, "main", staged=1), hover=False)
    user.find(marker="branch-menu-branch:druga").click()
    other = next(iter(user.find(marker="branch-menu-branch:druga").elements))
    assert [m.value for m in _submenus(other)] == [True]


def _js(el: ui.element, tip: str) -> list[str]:
    return [lst.js_handler or "" for lst in el._event_listeners.values() if lst.type == tip]


async def test_quick_click_while_building_opens_submenu(user: User) -> None:
    """"mouseenter" and a click arrive almost together: "mouseenter" started the build, but Quasar's native click came
    before the submenu was in the browser. The browser sends such a click (row without `data-aw-ready`) to the server,
    which opens it."""
    await _open(user, "/_test_branch_menu_quick", MenuState(BRANCHES, "main", staged=1), hover=False)
    other = next(iter(user.find(marker="branch-menu-branch:druga").elements))
    assert all("data-aw-ready" in js for js in _js(other, "click")) and _js(other, "click")
    user.find(marker="branch-menu-branch:druga").trigger("mouseenter")
    assert "data-aw-ready" in other.props  # building marks the row: Quasar opens it from now on
    user.find(marker="branch-menu-branch:druga").click()
    assert [m.value for m in _submenus(other)] == [True]


async def test_panel_quick_click_and_right_click_while_building_open(user: User, project, monkeypatch) -> None:
    opened: list[ui.context_menu] = []
    monkeypatch.setattr(ui.context_menu, "open", lambda self: opened.append(self) or self)
    await _git_view(user, hover=False)
    row = next(iter(user.find(marker="branch:druga").elements))
    button = next(iter(user.find(marker="panel-branch:druga").elements))
    js = _js(button, "click") + _js(row, "contextmenu")
    assert len(js) == 2 and all("data-aw-ready" in j for j in js)
    user.find(marker="branch:druga").trigger("mouseenter")
    assert "data-aw-ready" in button.props and "data-aw-ready" in row.props
    user.find(marker="panel-branch:druga").click()
    assert [m.value for m in _submenus(button)] == [True]
    user.find(marker="branch:druga").trigger("contextmenu")
    assert opened == [e for e in row.descendants() if isinstance(e, ui.context_menu)] and len(opened) == 1


async def test_panel_row_menus_built_on_hover(user: User, project) -> None:
    await _git_view(user, hover=False)
    row = next(iter(user.find(marker="branch:druga").elements))
    assert not [e for e in row.descendants() if isinstance(e, (ui.menu, ui.context_menu))]
    user.find(marker="branch:druga").trigger("mouseenter")
    button = next(iter(user.find(marker="panel-branch:druga").elements))
    assert len(_submenus(button)) == 1
    assert len([e for e in row.descendants() if isinstance(e, ui.context_menu)]) == 1


async def test_git_shortcuts_follow_jetbrains(user: User, project) -> None:
    """Ctrl+Shift+K = Push dialog, Ctrl+K = Commit (Changes panel), Ctrl+T = Pull; in the editor Ctrl+Shift+K stays line
    deletion (CodeMirror), so push does not open there."""
    from agenticworkspace.ui.components import terminal_dock
    in_editor = [False]
    user.javascript_rules[re.compile(r".*cm-editor.*")] = lambda _: in_editor[0]
    await user.open("/work")
    await user.should_see(marker="titlebar-branch")
    layout = terminal_dock.ACTIVE[project.id].layout
    if layout.visible["right"]:
        layout.toggle("right")
    _press(user, "k", shift=False)
    await wait_until(lambda: layout.visible["right"])
    _press(user, "K", shift=True)  # no remote: no dialog, a notice says why
    await wait_until(lambda: any("Remote ni nastavljen." in m for m in user.notify.messages))
    pred = len(user.notify.messages)
    in_editor[0] = True
    _press(user, "K", shift=True)
    await asyncio.sleep(0.3)
    assert len(user.notify.messages) == pred
    _press(user, "t", shift=False)
    await wait_until(lambda: any("Pull z načinom" in m for m in user.notify.messages))
    tips = [e.text for e in user.client.elements.values() if isinstance(e, ui.tooltip)]
    assert any("(Ctrl+T)" in t for t in tips) and any("(Ctrl+K)" in t for t in tips)
    assert any("(Ctrl+Shift+K)" in t for t in tips)
    s = MenuState(BRANCHES, "main")
    assert {a.key: a.shortcut for a in branch_menu.general_actions(s)} == {
        "fetch": "", "pull": "Ctrl+T", "commit": "Ctrl+K", "push": "Ctrl+Shift+K", "new": "", "revision": ""}


async def test_ahead_behind_badges_trigger_push_and_pull(user: User) -> None:
    calls: list[tuple[str, str | None]] = []

    async def action(key: str, name: str | None) -> None:
        calls.append((key, name))

    async def noop(*_a) -> None:
        return None

    panels: list[GitPanel] = []

    @ui.page("/_test_badges")
    def page() -> None:
        panels.append(GitPanel(action, noop, noop, noop))

    await user.open("/_test_badges")
    panels[0].show(GitData(RepoStatus(branch="main", upstream="origin/main", ahead=2, behind=3), list(BRANCHES),
                           remotes={"origin": "https://github.com/a/b.git"}))
    await user.should_see(marker="git-ahead")
    user.find(marker="git-ahead").click()
    user.find(marker="git-behind").click()
    await wait_until(lambda: calls == [("push", None), ("pull", None)])
    button = next(iter(user.find(marker="git-ahead").elements))
    assert isinstance(button, ui.button) and "aria-label" in button.props
    panels[0].show(GitData(RepoStatus(branch="main", upstream="origin/main", ahead=0, behind=0), list(BRANCHES),
                           remotes={"origin": "https://github.com/a/b.git"}))
    await user.should_see("↑0")
    await user.should_not_see(marker="git-ahead")         # nothing to push: only a label, not a button


async def test_status_bar_push_badge_opens_dialog(user: User, project, tmp_path) -> None:
    bare = tmp_path / "status-remote.git"
    git_cmd(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    git_cmd(project.root, "remote", "add", "origin", str(bare))
    git_cmd(project.root, "push", "-q", "-u", "origin", "main")
    (project.root / "n.txt").write_text("n\n")
    git_cmd(project.root, "add", "n.txt")
    git_cmd(project.root, "commit", "-qm", "nov")
    short = git_cmd(project.root, "rev-parse", "--short", "HEAD").strip()
    await user.open("/work")
    await user.should_see(marker="status-push", retries=40)
    badge = next(iter(user.find(marker="status-push").elements))
    assert badge.text == "↑1" and "origin/main" in badge.props["aria-label"]
    await user.should_not_see(marker="status-pull")
    user.find(marker="status-push").click()
    await user.should_see(marker=f"push-commit:{short}", retries=40)


async def test_disabled_push_tooltip_names_shortcut(user: User, project, tmp_path) -> None:
    """With no commits to push the button is disabled, but Ctrl+Shift+K still opens the dialog (another target) — the
    tooltip says so."""
    bare = tmp_path / "enak-remote.git"
    git_cmd(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    git_cmd(project.root, "remote", "add", "origin", str(bare))
    git_cmd(project.root, "push", "-q", "-u", "origin", "main")
    await user.open("/work")
    await user.should_see(marker="git-push")
    button = next(iter(user.find(marker="git-push").elements))
    await wait_until(lambda: not button.enabled)
    tip = next(e for e in button.descendants() if isinstance(e, ui.tooltip))
    assert tip.text.startswith("Ni commitov za push") and f"drugo vejo ali remote: {SHORTCUTS['push']}" in tip.text


def _push_dialogs(user: User) -> int:
    return sum(1 for e in user.client.elements.values() if "push-dialog" in e._markers)


async def test_repeated_key_and_double_trigger_open_one_dialog(user: User, project, tmp_path) -> None:
    """A held key (keydown repeat) does not trigger an action; two quick triggers (key, badge) open only one Push dialog
    — all inputs go through the same guard as the branch menu and the Git panel."""
    bare = tmp_path / "dvojni-remote.git"
    git_cmd(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    git_cmd(project.root, "remote", "add", "origin", str(bare))
    git_cmd(project.root, "push", "-q", "-u", "origin", "main")
    (project.root / "d.txt").write_text("d\n")
    git_cmd(project.root, "add", "d.txt")
    git_cmd(project.root, "commit", "-qm", "dvojni")
    user.javascript_rules[re.compile(r".*cm-editor.*")] = lambda _: False
    await user.open("/work")
    await user.should_see(marker="status-push", retries=40)
    user.find(kind=ui.keyboard).trigger("key", {"action": "keydown", "repeat": True, "altKey": False,
                                                "ctrlKey": True, "metaKey": False, "shiftKey": False,
                                                "key": "t", "code": "KeyT", "location": 0})
    await asyncio.sleep(0.3)
    assert not any("Pull z načinom" in m for m in user.notify.messages)
    _press(user, "K", shift=True)
    _press(user, "K", shift=True)
    await wait_until(lambda: _push_dialogs(user) >= 1)
    await asyncio.sleep(0.3)
    assert _push_dialogs(user) == 1
    user.find(marker="push-cancel").click()
    await wait_until(lambda: _push_dialogs(user) == 0)
    user.find(marker="status-push").click()
    user.find(marker="status-push").click()
    await wait_until(lambda: _push_dialogs(user) >= 1)
    await asyncio.sleep(0.3)
    assert _push_dialogs(user) == 1
