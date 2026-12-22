"""“Push commits” dialog, push disabled without commits, notices bottom right, Git panel (branch tree, short times)."""
from __future__ import annotations

import asyncio
from datetime import datetime

from nicegui import ui
from nicegui.testing import User

from agenticworkspace.git import actions as gitactions
from agenticworkspace.git.actions import OutgoingCommit, PushPlan
from agenticworkspace.git.branches import Branch
from agenticworkspace.git.log import ChangedFile
from agenticworkspace.git.status import RepoStatus
from agenticworkspace.ui.components import branch_menu, push_dialog, toast
from agenticworkspace.ui.components.branch_menu import MenuState
from agenticworkspace.ui.components.git_log import fmt_short
from agenticworkspace.ui.components.git_panel import GitData, GitPanel, short_url, split_remote
from conftest import wait_until

PLAN = PushPlan("dev", "origin/dev", ["origin", "kopija"], needs_upstream=False, ahead=1,
                remote_branches=("origin/dev", "origin/main", "kopija/dev"))
COMMIT = OutgoingCommit("a" * 40, "aaaaaaa", "Ana", 0, "test")


def test_push_blocked_from_state() -> None:
    assert gitactions.push_blocked(RepoStatus(branch="dev", upstream="origin/dev", ahead=0)).startswith(
        "Ni commitov za push")
    assert gitactions.push_blocked(RepoStatus(branch="dev", upstream="origin/dev", ahead=2)) == ""
    assert gitactions.push_blocked(RepoStatus(branch="dev")) == ""             # no upstream: first push
    assert "Odklopljen" in gitactions.push_blocked(RepoStatus(branch=None, head="abc"))
    s = MenuState((), "dev", push="Ni commitov za push.")
    assert dict((a.key, a.reason) for a in branch_menu.general_actions(s))["push"] == "Ni commitov za push."


def test_push_offered_after_merge() -> None:
    assert gitactions.push_offered(RepoStatus(branch="test", upstream="origin/test", ahead=2), True)
    assert gitactions.push_offered(RepoStatus(branch="nova"), True)                  # no upstream: first push
    assert not gitactions.push_offered(RepoStatus(branch="test", upstream="origin/test", ahead=0), True)
    assert not gitactions.push_offered(RepoStatus(branch="test", upstream="origin/test", ahead=2), False)
    assert not gitactions.push_offered(RepoStatus(branch=None, head="abc"), True)    # detached HEAD
    assert not gitactions.push_offered(RepoStatus(is_repo=False), True)
    assert not gitactions.push_offered(None, True)


def test_push_plan() -> None:
    assert (PLAN.upstream_remote, PLAN.default_remote, PLAN.target_branch) == ("origin", "origin", "dev")
    nov = PushPlan("x", None, ["a", "origin"], needs_upstream=True)
    assert (nov.upstream_remote, nov.default_remote, nov.target_branch) == (None, "origin", "x")
    special = PushPlan("dev", "moj/remote/glavna", ["moj", "moj/remote"], needs_upstream=False)
    assert (special.upstream_remote, special.target_branch) == ("moj/remote", "glavna")


def test_panel_helper_functions() -> None:
    assert short_url("https://github.com/a/b.git") == "github.com/a/b"
    assert short_url("git@github.com:a/b.git") == "github.com/a/b"
    assert short_url("ssh://git@host:2222/a/b") == "host:2222/a/b"
    assert short_url("https://ana:" + "p@ss" + "@github.com/a/b.git") == "github.com/a/b"     # password with `@`
    assert "SKRIVNO" not in short_url("https://github.com/a/b.git?token=SKRIVNO")
    assert split_remote("origin/feature/x", ["origin"]) == ("origin", "feature/x")
    assert split_remote("moj/remote/dev", ["moj", "moj/remote"]) == ("moj/remote", "dev")
    now = datetime(2026, 11, 23, 20, 0)
    ts = lambda *a: int(datetime(*a).timestamp())       # noqa: E731
    assert fmt_short(ts(2026, 11, 23, 19, 51), now) == "pred 9 min"
    assert fmt_short(ts(2026, 11, 23, 8, 5), now) == "08:05"
    assert fmt_short(ts(2026, 11, 22, 8, 5), now) == "včeraj"
    assert fmt_short(ts(2026, 3, 2, 8, 5), now) == "2. 3."
    assert fmt_short(ts(2025, 3, 2, 8, 5), now) == "2. 3. 2025"
    assert toast.split("Ni commitov.\nVeja je enaka.", None) == ("Ni commitov.", "Veja je enaka.")
    assert toast.split("Commit narejen: 1 datoteka", "abc · test") == ("Commit narejen: 1 datoteka", "abc · test")
    groups = push_dialog.by_folder([ChangedFile("M", "src/b.py"), ChangedFile("A", "a.txt"),
                                    ChangedFile("D", "src/a.py")])
    assert [(d, [f.path for f in fs]) for d, fs in groups] == [("", ["a.txt"]), ("src", ["src/a.py", "src/b.py"])]


async def test_push_dialog_shows_commits_and_returns_choice(user: User) -> None:
    result: list = []
    calls: list[str] = []

    async def commits(remote: str, _target: str) -> list[OutgoingCommit]:
        calls.append(remote)
        return [COMMIT] if remote == "origin" else []

    async def files(_sha: str) -> list[ChangedFile]:
        return [ChangedFile("M", "src/app.py"), ChangedFile("A", "README.md")]

    async def open_dialog() -> None:
        result.append(await push_dialog.push_dialog("repo", PLAN, commits, files))

    @ui.page("/_test_push")
    def page() -> None:
        ui.button("open", on_click=open_dialog).mark("open")

    await user.open("/_test_push")
    user.find(marker="open").click()
    await user.should_see(marker="push-commit:aaaaaaa", retries=40)
    await user.should_see("app.py")
    await user.should_see("1 commit → origin/dev")
    row = next(iter(user.find(marker="push-commit:aaaaaaa").elements))
    assert row.props["title"] == f"aaaaaaa · Ana · {fmt_short(0)}"
    user.find(marker="push-remote").elements.pop().set_value("kopija")      # remote drop-down
    await user.should_see(marker="push-empty", retries=40)
    assert not next(iter(user.find(marker="push-confirm").elements)).enabled   # nothing to send
    user.find(marker="push-remote").elements.pop().set_value("origin")
    await user.should_see(marker="push-commit:aaaaaaa", retries=40)
    user.find(marker="push-tags").click()                                  # Push ▾ → with tags
    await wait_until(lambda: bool(result))
    assert result == [push_dialog.PushChoice("origin", "dev", set_upstream=False, tags=True)]
    assert calls == ["origin", "kopija", "origin"]


async def test_push_dialog_cancel(user: User) -> None:
    result: list = []

    async def commits(_remote: str, _target: str) -> list[OutgoingCommit]:
        await asyncio.sleep(0.05)
        return [COMMIT]

    async def files(_sha: str) -> list[ChangedFile]:
        return []

    async def open_dialog() -> None:
        result.append(await push_dialog.push_dialog("repo", PLAN, commits, files))

    @ui.page("/_test_push_cancel")
    def page() -> None:
        ui.button("open", on_click=open_dialog).mark("open")

    await user.open("/_test_push_cancel")
    user.find(marker="open").click()
    await user.should_see(marker="push-cancel")
    user.find(marker="push-cancel").click()           # also while commits are loading
    await wait_until(lambda: bool(result))
    assert result == [None]


async def test_push_dialog_does_not_send_while_loading(user: User) -> None:
    """After a remote switch the old commits no longer apply: Ctrl+Enter while loading does not send; after the dialog
    closes, nothing is left."""
    result: list = []
    release = asyncio.Event()

    async def commits(remote: str, _target: str) -> list[OutgoingCommit]:
        if remote == "kopija":
            await release.wait()
        return [COMMIT]

    async def files(_sha: str) -> list[ChangedFile]:
        return []

    async def open_dialog() -> None:
        result.append(await push_dialog.push_dialog("repo", PLAN, commits, files))

    @ui.page("/_test_push_loading")
    def page() -> None:
        with ui.menu() as menu:         # like "Push…" in the ▾ menu: the dialog must not be created in the menu's slot
            ui.menu_item("open", on_click=open_dialog).mark("open")
        menu.open()

    await user.open("/_test_push_loading")
    user.find(marker="open").click()
    await user.should_see(marker="push-commit:aaaaaaa", retries=40)
    card = next(iter(user.find(marker="push-dialog").elements))
    assert card.parent_slot.parent.parent_slot.parent is user.client.layout        # card → dialog → page root
    user.find(marker="push-remote").elements.pop().set_value("kopija")
    await user.should_see("Nalagam commite")
    user.find(marker="push-dialog").trigger("keydown.ctrl.enter")
    await asyncio.sleep(0.05)
    assert result == []
    release.set()
    await user.should_see(marker="push-commit:aaaaaaa", retries=40)
    user.find(marker="push-dialog").trigger("keydown.ctrl.enter")
    await wait_until(lambda: bool(result))
    assert result == [push_dialog.PushChoice("kopija", "dev", set_upstream=False, tags=False)]
    await wait_until(lambda: not any(m == "push-dialog" for e in user.client.elements.values() for m in e._markers))


async def test_git_panel_branch_tree_and_collapsing(user: User) -> None:
    panels: list[GitPanel] = []

    async def noop(*_a) -> None:
        return None

    @ui.page("/_test_panel_tree")
    def page() -> None:
        panels.append(GitPanel(noop, noop, noop, noop))

    await user.open("/_test_panel_tree")
    branches = [Branch("dev", False, True, "1"), Branch("main", False, False, "2"),
            Branch("origin/dev", True, False, "1"), Branch("origin/main", True, False, "2")]
    panels[0].show(GitData(RepoStatus(branch="dev", upstream="origin/dev", ahead=2, behind=1), branches,
                           remotes={"origin": "https://github.com/a/b.git"}))
    await user.should_see(marker="git-group:remote:origin")
    await user.should_see("github.com/a/b")          # remote row: name (origin) and short URL
    await user.should_see("↑2")
    await user.should_see(marker="branch:origin/main")
    user.find(marker="git-group:remote").click()                  # collapses the remote group
    await user.should_not_see(marker="branch:origin/main")
    await user.should_see(marker="branch:main")


async def test_git_panel_hides_credentials_in_url(user: User) -> None:
    """`git remote -v` returns the URL as configured — even with a token; it must reach neither the text nor the
    tooltip."""
    panels: list[GitPanel] = []

    async def noop(*_a) -> None:
        return None

    @ui.page("/_test_panel_url")
    def page() -> None:
        panels.append(GitPanel(noop, noop, noop, noop))

    await user.open("/_test_panel_url")
    panels[0].show(GitData(RepoStatus(branch="dev", upstream="origin/dev"), [Branch("dev", False, True, "1")],
                           remotes={"origin": "https://ana:" + "ghp_SKRIVNOST1234" + "@github.com/a/b.git"}))
    await user.should_see("github.com/a/b")          # remote row: name (origin) and short URL
    visible = [str(v) for el in panels[0].body.descendants() for v in (*el.props.values(), getattr(el, "text", ""))]
    assert not [v for v in visible if "SKRIVNOST" in v or "ana:" in v]


C1 = OutgoingCommit("1" * 40, "1111111", "Ana", 0, "prvi")
C2 = OutgoingCommit("2" * 40, "2222222", "Ana", 0, "drugi", parents=(C1.sha,))
C3 = OutgoingCommit("3" * 40, "3333333", "Ana", 0, "tretji", parents=(C2.sha,))


def test_commit_count_up_to_selected() -> None:
    assert push_dialog.upto_count([C3, C2, C1], C2.sha) == 2
    assert push_dialog.upto_count([C3, C2, C1], C3.sha) == 3
    merge_commit = OutgoingCommit("4" * 40, "4444444", "Ana", 0, "merge", parents=(C3.sha, C1.sha))
    side_commit = OutgoingCommit("5" * 40, "5555555", "Ana", 0, "stranska", parents=(C1.sha,))
    # log order is not necessarily topological: the side commit comes after C2 but is not its ancestor
    assert push_dialog.upto_count([merge_commit, C3, C2, side_commit, C1], C2.sha) == 2
    assert push_dialog.upto_count([C3, C2, C1], "x") == 0


async def test_push_dialog_target_new_branch_and_push_up_to_commit(user: User) -> None:
    result: list = []
    calls: list[tuple[str, str]] = []

    async def commits(remote: str, target: str) -> list[OutgoingCommit]:
        calls.append((remote, target))
        return [C3, C2, C1]

    async def files(_sha: str) -> list[ChangedFile]:
        return []

    async def open_dialog() -> None:
        result.append(await push_dialog.push_dialog("repo", PLAN, commits, files))

    @ui.page("/_test_push_target")
    def page() -> None:
        ui.button("open", on_click=open_dialog).mark("open")

    await user.open("/_test_push_target")
    user.find(marker="open").click()
    await user.should_see(marker="push-commit:3333333", retries=40)
    field = next(iter(user.find(marker="push-target-branch").elements))
    assert field.value == "dev" and field.props["_autocomplete"] == ["dev", "main"]
    await user.should_not_see(marker="push-new")
    do = next(iter(user.find(marker="push-upto").elements))
    assert not do.enabled                                    # the newest is selected: "up to this one" = plain push
    field.set_value("objava")
    await user.should_see(marker="push-new", retries=40)
    await user.should_see("3 commiti → origin/objava", retries=40)
    await user.should_see(marker="push-other-target")           # upstream stays origin/dev
    assert calls[-1] == ("origin", "objava")
    field.set_value("a..b")
    await user.should_see(marker="push-target-error", retries=40)
    await user.should_see("»..«")
    assert next(iter(user.find(marker="push-target-error").elements)).props.get("aria-live") == "polite"
    assert not next(iter(user.find(marker="push-confirm").elements)).enabled
    user.find(marker="push-dialog").trigger("keydown.ctrl.enter")
    await asyncio.sleep(0.05)
    assert result == []
    field.set_value("main")
    await user.should_not_see(marker="push-target-error", retries=40)
    await user.should_see("3 commiti → origin/main", retries=40)
    await user.should_not_see(marker="push-new")
    user.find(marker="push-commit:2222222").click()
    await wait_until(lambda: do.enabled)
    assert user.find(marker="push-upto").elements.pop().default_slot.children[0].text == \
        "Push le do »2222222« (2 commita)"
    user.find(marker="push-upto").click()
    await wait_until(lambda: bool(result))
    assert result == [push_dialog.PushChoice("origin", "main", set_upstream=False, upto=C2.sha)]


async def test_push_dialog_target_from_list_and_first_push(user: User) -> None:
    result: list = []
    plan = PushPlan("nova", None, ["origin"], needs_upstream=True, remote_branches=("origin/main",))

    async def commits(_remote: str, _target: str) -> list[OutgoingCommit]:
        return [C1]

    async def files(_sha: str) -> list[ChangedFile]:
        return []

    async def open_dialog() -> None:
        result.append(await push_dialog.push_dialog("repo", plan, commits, files))

    @ui.page("/_test_push_list")
    def page() -> None:
        ui.button("open", on_click=open_dialog).mark("open")

    await user.open("/_test_push_list")
    user.find(marker="open").click()
    await user.should_see(marker="push-commit:1111111", retries=40)
    await user.should_see(marker="push-new")
    await user.should_see("nastavi sledenje na origin/nova")
    user.find(marker="push-target:main").click()               # ▾ next to the field: known branches of the remote
    await user.should_see("nastavi sledenje na origin/main", retries=40)
    await user.should_not_see(marker="push-new")
    await user.should_see("1 commit → origin/main", retries=40)
    user.find(marker="push-confirm").click()
    await wait_until(lambda: bool(result))
    assert result == [push_dialog.PushChoice("origin", "main", set_upstream=True)]


async def test_push_dialog_typing_and_stale_loading(user: User) -> None:
    """Fast typing loads only the last name (after a pause, Push disabled meanwhile); slow loading for the previous
    target does not overwrite the list of the current target."""
    result: list = []
    calls: list[str] = []
    hold = asyncio.Event()

    async def commits(_remote: str, target: str) -> list[OutgoingCommit]:
        calls.append(target)
        if target == "pocasna":
            await hold.wait()
            return [C1]
        return [C3, C2, C1] if target == "dev" else [C2]

    async def files(_sha: str) -> list[ChangedFile]:
        return []

    async def open_dialog() -> None:
        result.append(await push_dialog.push_dialog("repo", PLAN, commits, files))

    @ui.page("/_test_push_race")
    def page() -> None:
        ui.button("open", on_click=open_dialog).mark("open")

    await user.open("/_test_push_race")
    user.find(marker="open").click()
    await user.should_see(marker="push-commit:3333333", retries=40)
    field = next(iter(user.find(marker="push-target-branch").elements))
    confirm = next(iter(user.find(marker="push-confirm").elements))
    for name in ("o", "ob", "objava"):
        field.set_value(name)
    await wait_until(lambda: not confirm.enabled)
    await asyncio.sleep(push_dialog.TYPING_PAUSE / 2)
    assert calls == ["dev"] and not confirm.enabled          # nothing loads during the pause and it is not ready
    await wait_until(lambda: confirm.enabled)
    assert calls == ["dev", "objava"]                         # the intermediate names were not loaded
    await user.should_see("1 commit → origin/objava")
    field.set_value("pocasna")
    await wait_until(lambda: calls[-1] == "pocasna")
    field.set_value("main")
    await wait_until(lambda: calls[-1] == "main" and confirm.enabled)
    hold.set()                                              # the stale answer for the slow branch arrives last
    await asyncio.sleep(0.1)
    await user.should_see("1 commit → origin/main")
    await user.should_see(marker="push-commit:2222222")
    await user.should_not_see(marker="push-commit:1111111")
    user.find(marker="push-confirm").click()
    await wait_until(lambda: bool(result))
    assert result == [push_dialog.PushChoice("origin", "main", set_upstream=False)]


async def test_push_dialog_target_follows_remote_until_changed(user: User) -> None:
    calls: list[tuple[str, str]] = []
    plan = PushPlan("dev", "origin/glavna", ["origin", "kopija"], needs_upstream=False, ahead=1,
                    remote_branches=("origin/glavna", "kopija/dev"))

    async def commits(remote: str, target: str) -> list[OutgoingCommit]:
        calls.append((remote, target))
        return [C1]

    async def files(_sha: str) -> list[ChangedFile]:
        return []

    @ui.page("/_test_push_tracks")
    def page() -> None:
        ui.button("open", on_click=lambda: push_dialog.push_dialog("repo", plan, commits, files)).mark("open")

    await user.open("/_test_push_tracks")
    user.find(marker="open").click()
    await user.should_see(marker="push-commit:1111111", retries=40)
    field = next(iter(user.find(marker="push-target-branch").elements))
    remote = next(iter(user.find(marker="push-remote").elements))
    assert field.value == "glavna"
    remote.set_value("kopija")                                # target not changed: the new remote's default target
    await wait_until(lambda: calls[-1] == ("kopija", "dev"))
    assert field.value == "dev"
    remote.set_value("origin")
    await wait_until(lambda: calls[-1] == ("origin", "glavna"))
    assert field.value == "glavna"
    field.set_value("moja")                                   # a hand-picked target stays when the remote changes
    await wait_until(lambda: calls[-1] == ("origin", "moja"))
    remote.set_value("kopija")
    await wait_until(lambda: calls[-1] == ("kopija", "moja"))
    assert field.value == "moja"


async def test_push_dialog_new_branch_without_new_commits(user: User) -> None:
    result: list = []

    async def commits(_remote: str, _target: str) -> list[OutgoingCommit]:
        return []

    async def files(_sha: str) -> list[ChangedFile]:
        return []

    async def open_dialog() -> None:
        result.append(await push_dialog.push_dialog("repo", PLAN, commits, files))

    @ui.page("/_test_push_new_empty")
    def page() -> None:
        ui.button("open", on_click=open_dialog).mark("open")

    await user.open("/_test_push_new_empty")
    user.find(marker="open").click()
    await user.should_see(marker="push-empty", retries=40)                 # origin/dev exists: nothing to push
    assert not next(iter(user.find(marker="push-confirm").elements)).enabled
    next(iter(user.find(marker="push-target-branch").elements)).set_value("izdaja/1.0")
    await user.should_see(marker="push-new-empty", retries=40)
    await user.should_see("nova veja → origin/izdaja/1.0")
    await wait_until(lambda: next(iter(user.find(marker="push-confirm").elements)).enabled)
    user.find(marker="push-confirm").click()
    await wait_until(lambda: bool(result))
    assert result == [push_dialog.PushChoice("origin", "izdaja/1.0", set_upstream=False)]
