"""Parallel tasks in the UI: the "Parallel task…" dialog in the centre's "+" menu, the task tab (a session in the task
folder), the task list in "+", "Terminal in task folder", the flow of closing a task's last tab."""
import asyncio
import re
import shutil
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session, select

from agenticworkspace import db, i18n, settings
from agenticworkspace.core import env as env_mod
from agenticworkspace.models import ParallelTask, Project
from agenticworkspace.projects import service, tasks
from agenticworkspace.terminal import agents, manager
from agenticworkspace.terminal.agents import Launch
from agenticworkspace.ui.components import task_dialog, terminal_dock
from conftest import git_cmd, wait_until
from test_ui_branch_menu import _hover_all
from test_ui_push_after_merge import _remote
from test_ui_terminal_view import EndedPty


@pytest.fixture(autouse=True)
def _ident(monkeypatch):
    for k, v in (("NAME", "Test"), ("EMAIL", "test@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", v)
        monkeypatch.setenv(f"GIT_COMMITTER_{k}", v)


@pytest.fixture(autouse=True)
def _pty():
    manager.get().use_factory(EndedPty)


def _el(user: User, marker: str):
    return next(iter(user.find(marker=marker).elements))


def _projects() -> int:
    with Session(db.init()) as s:
        return len(s.exec(select(Project)).all())


def _task_sessions(ctx, task_id: int) -> list:
    return [s for s in manager.get().for_project(ctx.id) if s.task_id == task_id]


def _claude(monkeypatch, tmp_path, *, exists: bool) -> None:
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"")
    real = env_mod.shutil.which
    monkeypatch.setattr(env_mod.shutil, "which", lambda name, *a, **k: (str(exe) if exists else None)
                        if name == "claude" else real(name, *a, **k))


async def _open_dialog(user: User, ctx) -> None:
    await user.open(f"/work?project={ctx.id}")
    user.find(marker="center-parallel").click()
    await user.should_see(marker="task-name")


async def _create(user: User, ctx, agent: str) -> tuple:
    await _open_dialog(user, ctx)
    user.find(marker="task-name").type("prijava")
    _el(user, "task-agent").set_value(agent)
    user.find(marker="task-create").click()
    await wait_until(lambda: tasks.tasks_of(ctx.id) and _task_sessions(ctx, tasks.tasks_of(ctx.id)[0].id))
    [t] = tasks.tasks_of(ctx.id)
    [s] = _task_sessions(ctx, t.id)
    # the session is in the manager already in the `run.io_bound` thread; `_started` adds the dock tab only once the
    # coroutine resumes
    await wait_until(lambda: f"s:{s.id}" in terminal_dock.ACTIVE[ctx.id].items)
    return t, s


async def test_list_refresh_error_still_opens_tab(user: User, git_project, monkeypatch, caplog) -> None:
    """The task is created; an error refreshing the task list (database) must not prevent opening its tab."""
    await _open_dialog(user, git_project)
    real = tasks.tasks_of

    def fail(_parent_id):
        raise OSError("baza zaklenjena")

    monkeypatch.setattr(tasks, "tasks_of", fail)
    user.find(marker="task-name").type("prijava")
    _el(user, "task-agent").set_value("")
    user.find(marker="task-create").click()
    await wait_until(lambda: real(git_project.id) and _task_sessions(git_project, real(git_project.id)[0].id))
    caplog.clear()                      # the expected error is logged; otherwise the `user` fixture would fail the test


# --- dialog and items -----------------------------------------------------------------------------------------------
async def test_item_only_in_centre_plus(user: User, git_project) -> None:
    await user.open(f"/work?project={git_project.id}")
    await user.should_see(marker="center-parallel")
    await user.should_not_see(marker="projekt-naloga")


async def test_no_git_no_item(user: User, tmp_path) -> None:
    settings.set("app.first_run_done", True)
    (tmp_path / "brez").mkdir()
    ctx = service.open_project(str(tmp_path / "brez"))
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="empty-center")
    await user.should_not_see(marker="center-parallel")


async def test_create_without_agent_opens_task_terminal(user: User, git_project) -> None:
    before = _projects()
    t, s = await _create(user, git_project, "")
    assert (t.branch, t.base, t.agent_id) == ("prijava", "main", "")
    assert (s.kind, s.title, s.place) == ("terminal", "prijava", "center")
    assert s.cwd == str(tasks.folder_for(git_project, "prijava"))
    assert _projects() == before and service.open_ids() == [git_project.id]
    item = terminal_dock.ACTIVE[git_project.id].items[f"s:{s.id}"]
    assert [i.props["name"] for i in item.tab.default_slot.children if isinstance(i, ui.icon)][0] == "call_split"
    assert "Vzporedna naloga »prijava« · veja prijava iz main" in item.tip.text


async def test_create_with_agent(user: User, git_project, tmp_path, monkeypatch) -> None:
    _claude(monkeypatch, tmp_path, exists=True)
    t, s = await _create(user, git_project, "claude")
    assert t.agent_id == "claude"
    assert (s.kind, s.agent_id, s.title) == ("agent", "claude", "prijava")
    assert s.cwd == str(tasks.folder_for(git_project, "prijava"))


async def test_missing_agent_opens_terminal(user: User, git_project, tmp_path, monkeypatch) -> None:
    _claude(monkeypatch, tmp_path, exists=False)
    t, s = await _create(user, git_project, "claude")
    assert s.kind == "terminal" and s.task_id == t.id
    await user.should_see("ni najden")


async def test_error_stays_in_dialog(user: User, git_project) -> None:
    await _open_dialog(user, git_project)
    user.find(marker="task-name").type("druga")
    user.find(marker="task-create").click()
    await user.should_see("že obstaja")
    await user.should_see(marker="task-name")
    assert tasks.tasks_of(git_project.id) == []


async def test_summary_shows_folder_and_copies(user: User, git_project) -> None:
    root = git_project.root
    (root / ".gitignore").write_text(".env\n")
    (root / ".worktreeinclude").write_text(".env\n")
    git_cmd(root, "add", "-A")
    git_cmd(root, "commit", "-qm", "ignore")
    (root / ".env").write_text("K=1\n")
    await _open_dialog(user, git_project)
    user.find(marker="task-name").type("prijava")
    await user.should_see(f"Mapa: {tasks.folder_for(git_project, 'prijava')}")
    assert "Kopira iz .worktreeinclude: .env" in _el(user, "task-summary").text


async def test_base_defaults_to_current_branch(user: User, git_project) -> None:
    await _open_dialog(user, git_project)
    # a developer knows at once what a "parallel task" is: Git's term in the note
    await user.should_see("Nova veja v ločeni mapi (git worktree). Glavna mapa in veja main ostaneta nedotaknjeni.")
    base = _el(user, "task-base")
    assert isinstance(base, ui.select)
    assert base.value == "main"
    assert set(base.options) >= {"main", "druga", "konflikt"}


# --- task list, tab and closing -------------------------------------------------------------------------------------
def _commit_v(path, name: str) -> None:
    (path / name).write_text(f"{name}\n")
    git_cmd(path, "add", "-A")
    git_cmd(path, "commit", "-qm", name)


def _branch_exists(ctx, name: str) -> bool:
    return bool(git_cmd(ctx.root, "branch", "--list", name).strip())


async def _with_task(user: User, ctx):
    """A task (without an agent) from the list in the centre's "+" menu; returns (task, session, dock)."""
    new, _ = tasks.create_task(ctx, "prijava", "main")
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker=f"center-task:{new.id}")
    user.find(marker=f"center-task:{new.id}").click()
    # the session appears in the manager in a thread, the dock tab only when the coroutine resumes — wait for both
    await wait_until(lambda: any(f"s:{x.id}" in terminal_dock.ACTIVE[ctx.id].items
                                 for x in _task_sessions(ctx, new.id)))
    [s] = _task_sessions(ctx, new.id)
    return new, s, terminal_dock.ACTIVE[ctx.id]


async def _close(user: User, dock, key: str) -> asyncio.Task:
    """✕ on the tab (the dialog waits for a click, so in the background)."""
    async def close() -> bool:
        with user.client.content:
            return await dock.close(key)
    task = asyncio.create_task(close())
    await asyncio.sleep(0.1)
    return task


async def test_plus_list_opens_or_selects_tab(user: User, git_project) -> None:
    new, s, dock = await _with_task(user, git_project)
    assert s.cwd == str(tasks.folder_for(git_project, "prijava")) and s.title == "prijava"
    user.find(marker=f"center-task:{new.id}").click()
    await asyncio.sleep(0.3)
    assert len(_task_sessions(git_project, new.id)) == 1


async def test_double_task_open_starts_one_session(user: User, git_project) -> None:
    """Two quick clicks (the "+" menu and the branch menu) before the first start: one session, not two agents in the
    same folder."""
    new, _ = tasks.create_task(git_project, "prijava", "main")
    await user.open(f"/work?project={git_project.id}")
    await user.should_see(marker=f"center-task:{new.id}")
    dock = terminal_dock.ACTIVE[git_project.id]
    with user.client.content:
        await asyncio.gather(dock.open_task(new.id), dock.open_task(new.id))
    await asyncio.sleep(0.3)
    assert len(_task_sessions(git_project, new.id)) == 1


async def test_missing_subfolder_opens_task_root(user: User, git_project) -> None:
    """The project is a repository subfolder that the task folder lacks (deleted or the base does not have it): the
    session opens in the task root with a warning — no "Forget" offer (the task folder exists, it could not be
    forgotten)."""
    (git_project.root / "app").mkdir()
    (git_project.root / "app" / "x.txt").write_text("x\n")
    git_cmd(git_project.root, "add", "-A")
    git_cmd(git_project.root, "commit", "-qm", "app")
    sub = service.open_project(str(git_project.root / "app"))
    new, _ = tasks.create_task(sub, "prijava", "main")
    shutil.rmtree(Path(new.folder) / "app")
    await user.open(f"/work?project={sub.id}")
    await user.should_see(marker=f"center-task:{new.id}")
    user.find(marker=f"center-task:{new.id}").click()
    await wait_until(lambda: _task_sessions(sub, new.id))
    [s] = _task_sessions(sub, new.id)
    assert Path(s.cwd) == Path(new.folder)
    await user.should_not_see("nima več mape")


async def test_unreadable_state_closes_as_usual(user: User, git_project, monkeypatch, caplog) -> None:
    """An unexpected error reading the state (not only Git) must not prevent closing the task tab."""
    new, s, dock = await _with_task(user, git_project)

    def fail(_task_id):
        raise OSError("dostop zavrnjen")

    monkeypatch.setattr(tasks, "task_state", fail)
    monkeypatch.setattr(settings, "get", lambda key, *a: "end" if key == "terminal.on_close" else None)
    with user.client.content:
        assert await asyncio.wait_for(dock.close(f"s:{s.id}"), 3) is True
    assert f"s:{s.id}" not in dock.items
    assert tasks.get_task(new.id) is not None
    # the expected error is logged (with a traceback); otherwise the `user` fixture would fail the test
    assert any("Could not read the state" in r.getMessage() for r in caplog.get_records("call")
               if r.levelname == "ERROR")
    caplog.clear()


async def test_branch_menu_opens_task(user: User, git_project) -> None:
    """The task branch in the branch menu: "Open task" opens the task tab; "Switch" has a reason."""
    user.javascript_rules.setdefault(re.compile(r".*getHtmlElement\(\d+\)\.focus\(\)"), lambda _: None)
    new, _ = tasks.create_task(git_project, "prijava", "main")
    await user.open(f"/work?project={git_project.id}")
    user.find(marker="titlebar-branch").click()
    await user.should_see(marker="branch-menu-branch:prijava")
    user.find(marker="branch-menu-branch:prijava").trigger("mouseenter")
    await user.should_see(marker="branch-menu-branch:prijava:open_task")
    switch = _el(user, "branch-menu-branch:prijava:switch")
    assert switch.props.get("disable") is True
    user.find(marker="branch-menu-branch:prijava:open_task").click()
    await wait_until(lambda: _task_sessions(git_project, new.id))
    [s] = _task_sessions(git_project, new.id)
    assert s.cwd == str(tasks.folder_for(git_project, "prijava"))


async def test_terminal_in_task_folder(user: User, git_project) -> None:
    new, s, dock = await _with_task(user, git_project)
    with user.client.content, ui.menu():
        assert dock.menu_extra(f"s:{s.id}")
    user.find(marker=f"tab-task-terminal:s:{s.id}").click()
    await wait_until(lambda: len(_task_sessions(git_project, new.id)) == 2)
    other = next(x for x in _task_sessions(git_project, new.id) if x.id != s.id)
    assert other.cwd == s.cwd and other.kind == "terminal"


async def test_close_non_last_without_dialog(user: User, git_project) -> None:
    new, s, dock = await _with_task(user, git_project)
    await dock.new_terminal("bottom", s.cwd, task_id=new.id)
    closing = await _close(user, dock, f"s:{s.id}")
    assert await asyncio.wait_for(closing, 3) is True
    await user.should_not_see(marker="task-state")
    assert tasks.get_task(new.id) is not None


async def test_close_merged_clean_up(user: User, git_project) -> None:
    new, s, dock = await _with_task(user, git_project)
    folder = tasks.folder_for(git_project, "prijava")
    closing = await _close(user, dock, f"s:{s.id}")
    await user.should_see("je združena v main")
    await user.should_see("V mapi ni necommitanih sprememb.")
    user.find(marker="task-clean-up").click()
    assert await asyncio.wait_for(closing, 15) is True
    await wait_until(lambda: tasks.get_task(new.id) is None, timeout=15.0)
    assert not folder.exists() and not _branch_exists(git_project, "prijava")
    assert f"s:{s.id}" not in dock.items
    await user.should_not_see(marker=f"center-task:{new.id}")


async def test_close_unmerged_delete_with_listing(user: User, git_project) -> None:
    new, s, dock = await _with_task(user, git_project)
    folder = tasks.folder_for(git_project, "prijava")
    _commit_v(folder, "n.txt")
    (folder / "x.txt").write_text("x\n")
    closing = await _close(user, dock, f"s:{s.id}")
    await user.should_see("ni združena v main")
    await user.should_not_see(marker="task-clean-up")
    user.find(marker="task-delete").click()
    await user.should_see("Izgubljenih commitov: 1")
    await user.should_see("x.txt")
    user.find(marker="confirm").click()
    assert await asyncio.wait_for(closing, 15) is True
    await wait_until(lambda: tasks.get_task(new.id) is None, timeout=15.0)
    assert not folder.exists() and not _branch_exists(git_project, "prijava")


async def test_double_close_opens_one_dialog(user: User, git_project) -> None:
    """A second ✕ (or Delete) while the task state is read does not open a second "Close task" dialog."""
    new, s, dock = await _with_task(user, git_project)
    first = await _close(user, dock, f"s:{s.id}")
    second = await _close(user, dock, f"s:{s.id}")
    await user.should_see(marker="task-close")
    await asyncio.sleep(0.5)
    assert len(user.find(marker="task-close").elements) == 1
    user.find(marker="task-close").click()
    assert await asyncio.wait_for(first, 3) is True
    assert await asyncio.wait_for(second, 3) is False
    assert tasks.get_task(new.id) is not None


async def test_close_only_keeps_folder(user: User, git_project) -> None:
    new, s, dock = await _with_task(user, git_project)
    closing = await _close(user, dock, f"s:{s.id}")
    await user.should_see(marker="task-close")
    user.find(marker="task-close").click()
    assert await asyncio.wait_for(closing, 3) is True
    assert f"s:{s.id}" not in dock.items
    assert tasks.folder_for(git_project, "prijava").is_dir() and _branch_exists(git_project, "prijava")
    assert tasks.get_task(new.id) is not None
    await user.should_see(marker=f"center-task:{new.id}")


async def test_cancel_does_not_close(user: User, git_project) -> None:
    new, s, dock = await _with_task(user, git_project)
    closing = await _close(user, dock, f"s:{s.id}")
    await user.should_see(marker="task-cancel")
    user.find(marker="task-cancel").click()
    assert await asyncio.wait_for(closing, 3) is False
    assert f"s:{s.id}" in dock.items and s.active


async def test_finish_only_in_task_menu(user: User, git_project) -> None:
    new, s, dock = await _with_task(user, git_project)
    calls: list[int] = []

    async def record(task_id: int) -> None:
        calls.append(task_id)

    dock.on_finish = record
    plain = await dock.new_terminal("center")
    with user.client.content, ui.menu():
        assert dock.menu_extra(f"s:{plain.id}")
        assert dock.menu_extra(f"s:{s.id}")
    await user.should_not_see(marker=f"tab-finish-task:s:{plain.id}")
    user.find(marker=f"tab-finish-task:s:{s.id}").click()
    await wait_until(lambda: calls == [new.id])


async def _close_task(user: User, dock, task_id: int) -> asyncio.Task:
    """The "Close task" dialog for all of the task's tabs (waits for a click, so in the background)."""
    async def close() -> bool:
        with user.client.content:
            return await dock.close_task(task_id)
    task = asyncio.create_task(close())
    await asyncio.sleep(0.1)
    return task


async def test_close_task_closes_all_tabs(user: User, git_project) -> None:
    """"Clean up" from "Finish task" ends ALL sessions in the task folder (Windows does not delete a process's current
    folder)."""
    new, s, dock = await _with_task(user, git_project)
    bottom = await dock.new_terminal("bottom", s.cwd, task_id=new.id)
    folder = tasks.folder_for(git_project, "prijava")
    closing = await _close_task(user, dock, new.id)
    await user.should_see("tečeta — zaprtje ju konča")             # two sessions: dual form
    user.find(marker="task-clean-up").click()
    assert await asyncio.wait_for(closing, 15) is True
    assert f"s:{s.id}" not in dock.items and f"s:{bottom.id}" not in dock.items
    await wait_until(lambda: tasks.get_task(new.id) is None, timeout=15.0)
    assert not folder.exists() and not _branch_exists(git_project, "prijava")


async def test_close_task_with_open_dialog_tells_why_not(user: User, git_project) -> None:
    """"Finish task" while the close dialog of the same task is already open (✕ on the tab): nothing happens
    silently."""
    new, s, dock = await _with_task(user, git_project)
    closing_task = await _close(user, dock, f"s:{s.id}")
    await user.should_see(marker="task-close")
    with user.client.content:
        assert await dock.close_task(new.id) is False
    await user.should_see("Okno za zaprtje naloge je že odprto.")
    user.find(marker="task-cancel").click()
    assert await asyncio.wait_for(closing_task, 3) is False


async def test_close_task_without_tabs(user: User, git_project) -> None:
    """"Finish task" without open tabs: no "Close tab only…" button (nothing to close), the note does not mention it."""
    new, _ = tasks.create_task(git_project, "prijava", "main")
    await user.open(f"/work?project={git_project.id}")
    closing = await _close_task(user, terminal_dock.ACTIVE[git_project.id], new.id)
    await user.should_see(marker="task-state")
    await user.should_not_see(marker="task-close")
    await user.should_see("»Pospravi« izbriše mapo naloge in vejo; »Prekliči« ju pusti.")
    user.find(marker="task-cancel").click()
    assert await asyncio.wait_for(closing, 3) is False


async def test_clean_up_also_ends_session_opened_during_dialog(user: User, git_project) -> None:
    """A task session opened while the "Close task" dialog is open (e.g. "Terminal in task folder") also ends before
    "Clean up" — otherwise Windows does not delete the task folder (a live process's current folder)."""
    new, s, dock = await _with_task(user, git_project)
    closing = await _close_task(user, dock, new.id)
    await user.should_see(marker="task-clean-up")
    late = await dock.new_terminal("bottom", s.cwd, task_id=new.id)
    user.find(marker="task-clean-up").click()
    assert await asyncio.wait_for(closing, 15) is True
    assert f"s:{late.id}" not in dock.items and not late.active
    await wait_until(lambda: tasks.get_task(new.id) is None, timeout=15.0)


async def test_close_only_keeps_session_opened_during_dialog(user: User, git_project) -> None:
    """"Close tab only" closes only the tabs the dialog listed; the new session stays (the task stays)."""
    new, s, dock = await _with_task(user, git_project)
    closing = await _close_task(user, dock, new.id)
    await user.should_see(marker="task-close")
    late = await dock.new_terminal("bottom", s.cwd, task_id=new.id)
    user.find(marker="task-close").click()
    assert await asyncio.wait_for(closing, 5) is True
    assert f"s:{s.id}" not in dock.items and f"s:{late.id}" in dock.items


async def test_close_task_with_several_tabs_in_plural(user: User, git_project) -> None:
    new, s, dock = await _with_task(user, git_project)
    bottom = await dock.new_terminal("bottom", s.cwd, task_id=new.id)
    closing = await _close_task(user, dock, new.id)
    await user.should_see("Samo zapri zavihke")
    await user.should_see("»Pospravi« izbriše mapo naloge in vejo; »Samo zapri zavihke« ju pusti.")
    user.find(marker="task-close").click()
    assert await asyncio.wait_for(closing, 5) is True
    assert f"s:{s.id}" not in dock.items and f"s:{bottom.id}" not in dock.items
    assert tasks.get_task(new.id) is not None


def _z_env(ctx) -> None:
    (ctx.root / ".gitignore").write_text(".env\n")
    (ctx.root / ".worktreeinclude").write_text(".env\n")
    git_cmd(ctx.root, "add", "-A")
    git_cmd(ctx.root, "commit", "-qm", "ignore")
    (ctx.root / ".env").write_text("A=1\n")


async def test_close_task_warns_about_changed_copy(user: User, git_project) -> None:
    """A changed `.env` (a copy from .worktreeinclude) is deleted by "Clean up": the dialog says so, but cleaning up is
    possible."""
    _z_env(git_project)
    new, s, dock = await _with_task(user, git_project)
    (tasks.folder_for(git_project, "prijava") / ".env").write_text("A=2\n")
    closing = await _close_task(user, dock, new.id)
    await user.should_see("Spremenjene kopije iz .worktreeinclude se izbrišejo z mapo naloge: .env")
    await user.should_see(marker="task-clean-up")
    user.find(marker="task-cancel").click()
    assert await asyncio.wait_for(closing, 3) is False


async def test_close_task_detached_head_is_loss(user: User, git_project) -> None:
    """A commit on a detached HEAD in the task folder is on no branch: no "Clean up", only "Delete…" with a listing."""
    new, s, dock = await _with_task(user, git_project)
    folder = tasks.folder_for(git_project, "prijava")
    git_cmd(folder, "switch", "-q", "--detach")
    _commit_v(folder, "d.txt")
    closing = await _close_task(user, dock, new.id)
    await user.should_see("Commiti na odklopljenem HEAD v mapi naloge (niso na nobeni veji): 1.")
    await user.should_not_see(marker="task-clean-up")
    user.find(marker="task-delete").click()
    await user.should_see("Commitov na odklopljenem HEAD: 1.")
    user.find(marker="confirm").click()
    assert await asyncio.wait_for(closing, 15) is True
    await wait_until(lambda: tasks.get_task(new.id) is None, timeout=15.0)


async def test_task_branch_rename_keeps_task(user: User, git_project) -> None:
    """Branch menu → "Rename…" on the task branch: the task record and the tab description get the new name ("Open task"
    stays)."""
    new, s, dock = await _with_task(user, git_project)
    user.javascript_rules.setdefault(re.compile(r".*getHtmlElement\(\d+\)\.focus\(\)"), lambda _: None)
    user.find(marker="titlebar-branch").click()
    await user.should_see(marker="branch-menu-branch:prijava")
    _hover_all(user, "branch-menu-branch:")
    user.find(marker="branch-menu-branch:prijava:rename").click()
    await user.should_see(marker="rename-branch-name")
    user.find(marker="rename-branch-name").clear().type("login").trigger("keydown.enter")
    await wait_until(lambda: tasks.get_task(new.id).branch == "login")
    await wait_until(lambda: "»login«" in dock.items[f"s:{s.id}"].tip.text)


async def test_failed_task_update_after_branch_rename_tells(user: User, git_project, monkeypatch, caplog) -> None:
    """The branch is renamed but the task record is not: the user learns it (the task stays listed under the old
    name)."""
    new, s, dock = await _with_task(user, git_project)

    def fail(*_a, **_k):
        raise RuntimeError("baza je zaklenjena")

    monkeypatch.setattr(tasks, "rename_branch", fail)
    user.javascript_rules.setdefault(re.compile(r".*getHtmlElement\(\d+\)\.focus\(\)"), lambda _: None)
    user.find(marker="titlebar-branch").click()
    await user.should_see(marker="branch-menu-branch:prijava")
    _hover_all(user, "branch-menu-branch:")
    user.find(marker="branch-menu-branch:prijava:rename").click()
    await user.should_see(marker="rename-branch-name")
    user.find(marker="rename-branch-name").clear().type("login").trigger("keydown.enter")
    await user.should_see("Veja je preimenovana, seznam nalog pa ni posodobljen: baza je zaklenjena")
    assert any("after renaming branch" in r.getMessage() for r in caplog.get_records("call") if r.levelname == "ERROR")
    caplog.clear()                      # the expected error is logged; otherwise the `user` fixture would fail the test


async def test_close_task_cancel(user: User, git_project) -> None:
    new, s, dock = await _with_task(user, git_project)
    closing = await _close_task(user, dock, new.id)
    await user.should_see("Seja »prijava« teče — zaprtje jo konča.")
    user.find(marker="task-cancel").click()
    assert await asyncio.wait_for(closing, 3) is False
    assert f"s:{s.id}" in dock.items and s.active


# --- "Finish task" in the workspace (phase B) ------------------------------------------------------------------------
def _finish_menu(user: User, dock, s) -> None:
    """Task tab menu → "Finish task…" (the flow runs in the background, dialogs wait for a click)."""
    with user.client.content, ui.menu():
        assert dock.menu_extra(f"s:{s.id}")
    user.find(marker=f"tab-finish-task:s:{s.id}").click()


def _main_branch(ctx) -> str:
    return git_cmd(ctx.root, "rev-parse", "--abbrev-ref", "HEAD").strip()


async def test_finish_merges_and_cleans_up(user: User, git_project) -> None:
    new, s, dock = await _with_task(user, git_project)
    folder = tasks.folder_for(git_project, "prijava")
    _commit_v(folder, "n.txt")
    _finish_menu(user, dock, s)
    await user.should_see("Merge »prijava« v »main«")
    user.find(marker="preview-merge").click()
    await user.should_see(marker="task-clean-up")
    await user.should_see("je združena v main")
    user.find(marker="task-clean-up").click()
    await wait_until(lambda: tasks.get_task(new.id) is None, timeout=15.0)
    assert (git_project.root / "n.txt").exists()
    assert not folder.exists() and not _branch_exists(git_project, "prijava")
    assert f"s:{s.id}" not in dock.items


async def test_finish_offers_push_after_dialog(user: User, git_project, tmp_path) -> None:
    """Push is not offered at the merge (a 10-second notice would expire during the "Close task" dialog) but after the
    dialog — and the button works (the single-action guard is released by then)."""
    _remote(tmp_path, git_project.root)
    new, s, dock = await _with_task(user, git_project)
    _commit_v(tasks.folder_for(git_project, "prijava"), "n.txt")
    _finish_menu(user, dock, s)
    await user.should_see("Merge »prijava« v »main«")
    user.find(marker="preview-merge").click()
    await user.should_see(marker="task-close")
    await user.should_not_see(marker="toast-action")
    user.find(marker="task-close").click()
    await user.should_see(marker="toast-action", retries=50)
    o = next(iter(user.find(marker="toast-action").elements)).props["options"]
    # does not repeat the merge notice (already shown), tells what is new
    assert (o["message"], o["caption"]) == ("Veja »main« je pripravljena za push.", "1 commit za push na origin/main")
    [a] = o["actions"]
    assert a["label"] == "Push"
    user.find(marker="toast-action").trigger("action")
    await user.should_see(marker="push-dialog", retries=40)


async def test_finish_switches_to_base(user: User, git_project) -> None:
    new, s, dock = await _with_task(user, git_project)
    _commit_v(tasks.folder_for(git_project, "prijava"), "n.txt")
    git_cmd(git_project.root, "switch", "-qc", "drugo")
    _finish_menu(user, dock, s)
    await user.should_see("Preklopi na main")
    user.find(marker="confirm").click()
    await user.should_see("Merge »prijava« v »main«")
    user.find(marker="preview-merge").click()
    await user.should_see(marker="task-state")
    assert _main_branch(git_project) == "main" and (git_project.root / "n.txt").exists()
    user.find(marker="task-close").click()
    await wait_until(lambda: f"s:{s.id}" not in dock.items)
    assert tasks.get_task(new.id) is not None          # "Close tab only": the task stays


async def test_finish_warns_about_local_changes(user: User, git_project) -> None:
    """The merge would overwrite an uncommitted change in the main folder: the preview warns, nothing is merged."""
    new, s, dock = await _with_task(user, git_project)
    folder = tasks.folder_for(git_project, "prijava")
    (folder / "a.txt").write_text("naloga\n")
    git_cmd(folder, "commit", "-qam", "naloga")
    (git_project.root / "a.txt").write_text("lokalno\n")
    _finish_menu(user, dock, s)
    await user.should_see(marker="preview-warning")
    user.find("Prekliči").click()
    await asyncio.sleep(0.3)
    await user.should_not_see(marker="task-state")
    assert tasks.get_task(new.id) is not None and not (git_project.root / ".git" / "MERGE_HEAD").exists()
    assert (git_project.root / "a.txt").read_text() == "lokalno\n"


async def test_finish_conflict_does_not_close(user: User, git_project) -> None:
    new, s, dock = await _with_task(user, git_project)
    folder = tasks.folder_for(git_project, "prijava")
    (folder / "a.txt").write_text("naloga\n")
    git_cmd(folder, "commit", "-qam", "naloga")
    (git_project.root / "a.txt").write_text("glavna\n")
    git_cmd(git_project.root, "commit", "-qam", "glavna")
    _finish_menu(user, dock, s)
    await user.should_see(marker="preview-files")
    user.find(marker="preview-merge").click()
    await wait_until(lambda: (git_project.root / ".git" / "MERGE_HEAD").exists())
    # the user learns why the task does not close
    await wait_until(lambda: any(m.startswith("Prišlo je do Git konflikta.") for m in user.notify.messages))
    await asyncio.sleep(0.5)
    await user.should_not_see(marker="task-state")
    assert tasks.get_task(new.id) is not None and f"s:{s.id}" in dock.items
    git_cmd(git_project.root, "merge", "--abort")


async def test_finish_twice_one_flow(user: User, git_project) -> None:
    """A double click on "Finish task…": one flow (one merge dialog), the second click gets a notice."""
    new, s, dock = await _with_task(user, git_project)
    _commit_v(tasks.folder_for(git_project, "prijava"), "n.txt")
    _finish_menu(user, dock, s)
    user.find(marker=f"tab-finish-task:s:{s.id}").click()
    await user.should_see("Prejšnje Git dejanje še teče.")
    await user.should_see("Merge »prijava« v »main«")
    assert len(user.find("Merge »prijava« v »main«").elements) == 1
    user.find("Prekliči").click()


async def test_finish_does_not_merge_into_switched_branch(user: User, git_project) -> None:
    """The main folder's branch is switched (terminal, agent) while the preview dialog is open: the merge does not
    run."""
    new, s, dock = await _with_task(user, git_project)
    _commit_v(tasks.folder_for(git_project, "prijava"), "n.txt")
    _finish_menu(user, dock, s)
    await user.should_see("Merge »prijava« v »main«")
    git_cmd(git_project.root, "switch", "-qc", "drugo")
    user.find(marker="preview-merge").click()
    await user.should_see("ni več na veji »main«")
    assert not (git_project.root / "n.txt").exists()
    assert tasks.get_task(new.id) is not None


async def test_close_task_during_open_x_opens_no_second_dialog(user: User, git_project) -> None:
    new, s, dock = await _with_task(user, git_project)
    first = await _close(user, dock, f"s:{s.id}")
    await user.should_see(marker="task-close")
    with user.client.content:
        assert await asyncio.wait_for(dock.close_task(new.id), 3) is False
    assert len(user.find(marker="task-close").elements) == 1
    user.find(marker="task-cancel").click()
    assert await asyncio.wait_for(first, 3) is False


async def test_close_task_without_tabs_cleans_up(user: User, git_project) -> None:
    new, _ = tasks.create_task(git_project, "prijava", "main")
    await user.open(f"/work?project={git_project.id}")
    await user.should_see(marker=f"center-task:{new.id}")
    closing = await _close_task(user, terminal_dock.ACTIVE[git_project.id], new.id)
    await user.should_see("je združena v main")
    user.find(marker="task-clean-up").click()
    assert await asyncio.wait_for(closing, 15) is True
    await wait_until(lambda: tasks.get_task(new.id) is None, timeout=15.0)
    assert not tasks.folder_for(git_project, "prijava").exists()


async def test_close_task_unreadable_state_keeps_tabs(user: User, git_project, monkeypatch) -> None:
    """The notice must not promise a close that "Close task" (from "Finish task") does not do."""
    new, s, dock = await _with_task(user, git_project)

    def fail(_task_id):
        raise tasks.TaskError("stanje ni berljivo")

    monkeypatch.setattr(tasks, "task_state", fail)
    with user.client.content:
        assert await asyncio.wait_for(dock.close_task(new.id), 3) is False
    await user.should_see("zavihki naloge ostanejo odprti")
    await user.should_not_see("zavihek se le zapre")
    assert f"s:{s.id}" in dock.items


async def test_task_without_folder_offers_forget(user: User, git_project) -> None:
    new, _ = tasks.create_task(git_project, "prijava", "main")
    _commit_v(tasks.folder_for(git_project, "prijava"), "n.txt")
    shutil.rmtree(tasks.folder_for(git_project, "prijava"))
    await user.open(f"/work?project={git_project.id}")
    user.find(marker=f"center-task:{new.id}").click()
    await user.should_see("Pozabi nalogo")
    user.find(marker="confirm").click()
    await wait_until(lambda: tasks.get_task(new.id) is None)
    assert _branch_exists(git_project, "prijava")
    assert _task_sessions(git_project, new.id) == []
    await user.should_not_see(marker=f"center-task:{new.id}")


# --- resuming the chat when an existing task opens --------------------------------------------------------------------
def _spy(monkeypatch) -> list[bool]:
    """Records `resume` of every agent start (the start itself stays real)."""
    calls: list[bool] = []
    real = agents.build_launch

    def spy(*a, resume: bool = False, **k):
        calls.append(resume)
        return real(*a, resume=resume, **k)

    monkeypatch.setattr(agents, "build_launch", spy)
    return calls


async def test_created_task_starts_new_chat(user: User, git_project, tmp_path, monkeypatch) -> None:
    _claude(monkeypatch, tmp_path, exists=True)
    calls = _spy(monkeypatch)
    await _create(user, git_project, "claude")
    assert calls == [False]


async def test_task_from_plus_resumes_chat(user: User, git_project, tmp_path, monkeypatch) -> None:
    _claude(monkeypatch, tmp_path, exists=True)
    calls = _spy(monkeypatch)
    new, _ = tasks.create_task(git_project, "prijava", "main", "claude")
    await user.open(f"/work?project={git_project.id}")
    await user.should_see(marker=f"center-task:{new.id}")
    user.find(marker=f"center-task:{new.id}").click()
    await wait_until(lambda: _task_sessions(git_project, new.id))
    [s] = _task_sessions(git_project, new.id)
    assert s.kind == "agent" and calls == [True]


async def test_open_task_in_dock_is_only_selected(user: User, git_project, tmp_path, monkeypatch) -> None:
    """The task tab already runs at the bottom (the centre is empty): a click selects it, no new agent starts."""
    _claude(monkeypatch, tmp_path, exists=True)
    calls = _spy(monkeypatch)
    new, _ = tasks.create_task(git_project, "prijava", "main", "claude")
    manager.get().start(git_project.id, "terminal", "prijava", "Windows", new.folder,
                        Launch(["lupina"], new.folder, {}), place="bottom", task_id=new.id)
    await user.open(f"/work?project={git_project.id}")
    await user.should_see(marker="empty-center")
    user.find(marker=f"center-task:{new.id}").click()
    await asyncio.sleep(0.3)
    assert len(_task_sessions(git_project, new.id)) == 1 and calls == []


async def test_missing_agent_on_resume_opens_terminal(user: User, git_project, tmp_path, monkeypatch) -> None:
    _claude(monkeypatch, tmp_path, exists=False)
    new, _ = tasks.create_task(git_project, "prijava", "main", "claude")
    await user.open(f"/work?project={git_project.id}")
    await user.should_see(marker=f"center-task:{new.id}")
    user.find(marker=f"center-task:{new.id}").click()
    await wait_until(lambda: _task_sessions(git_project, new.id))
    [s] = _task_sessions(git_project, new.id)
    assert s.kind == "terminal"
    await user.should_see("ni najden")


# --- tasks in the centre's empty state ------------------------------------------------------------------------------
async def test_empty_centre_without_tasks_has_no_section(user: User, git_project) -> None:
    await user.open(f"/work?project={git_project.id}")
    await user.should_see(marker="empty-center")
    await user.should_not_see(marker="empty-tasks")


async def test_empty_centre_lists_tasks(user: User, git_project) -> None:
    first_task, _ = tasks.create_task(git_project, "prijava", "main", "claude")
    other, _ = tasks.create_task(git_project, "stran", "main")
    await user.open(f"/work?project={git_project.id}")
    await user.should_see(marker="empty-tasks")
    await user.should_see(marker=f"empty-task:{first_task.id}")
    await user.should_see(marker=f"empty-task:{other.id}")
    await user.should_see("iz main · Claude Code")
    await user.should_see("iz main · terminal")


async def test_click_in_empty_centre_opens_task(user: User, git_project) -> None:
    new, _ = tasks.create_task(git_project, "prijava", "main")
    await user.open(f"/work?project={git_project.id}")
    user.find(marker=f"empty-task:{new.id}").click()
    await wait_until(lambda: _task_sessions(git_project, new.id))
    [s] = _task_sessions(git_project, new.id)
    assert s.place == "center"
    await user.should_not_see(marker="empty-center")


async def test_space_in_empty_centre_opens_task(user: User, git_project) -> None:
    """role=button: the space bar opens the task like a click."""
    new, _ = tasks.create_task(git_project, "prijava", "main")
    await user.open(f"/work?project={git_project.id}")
    user.find(marker=f"empty-task:{new.id}").trigger("keydown.space.prevent")
    await wait_until(lambda: _task_sessions(git_project, new.id))
    await user.should_not_see(marker="empty-center")


async def test_enter_in_empty_centre_opens_task(user: User, git_project) -> None:
    new, _ = tasks.create_task(git_project, "prijava", "main")
    await user.open(f"/work?project={git_project.id}")
    user.find(marker=f"empty-task:{new.id}").trigger("keydown.enter")
    await wait_until(lambda: _task_sessions(git_project, new.id))
    await user.should_not_see(marker="empty-center")


async def test_task_tooltip_does_not_promise_new_chat(user: User, git_project) -> None:
    """A click on a task with an open tab only selects it — the tooltip must not hide that."""
    first_task, _ = tasks.create_task(git_project, "prijava", "main", "claude")
    other, _ = tasks.create_task(git_project, "stran", "main")
    await user.open(f"/work?project={git_project.id}")
    await user.should_see(marker=f"empty-task:{first_task.id}")

    def tip(task_id: int) -> str:
        [t] = [c for c in _el(user, f"empty-task:{task_id}").default_slot.children if isinstance(c, ui.tooltip)]
        return t.text

    assert tip(first_task.id).endswith(" · klik izbere odprt zavihek ali nadaljuje zadnji pogovor (Claude Code)")
    assert tip(other.id).endswith(" · klik izbere odprt zavihek ali odpre terminal")


async def test_more_than_eight_tasks(user: User, git_project) -> None:
    ids = [tasks.create_task(git_project, f"n{i}", "main")[0].id for i in range(10)]
    await user.open(f"/work?project={git_project.id}")
    await user.should_see(marker=f"empty-task:{ids[7]}")
    await user.should_not_see(marker=f"empty-task:{ids[8]}")
    await user.should_see("in še 2 (meni +)")


async def test_list_refreshes_after_new_task(user: User, git_project) -> None:
    t, s = await _create(user, git_project, "")
    closing_task = await _close(user, terminal_dock.ACTIVE[git_project.id], f"s:{s.id}")
    await user.should_see(marker="task-close")
    user.find(marker="task-close").click()
    assert await asyncio.wait_for(closing_task, 3)
    await user.should_see(marker="empty-center")
    await user.should_see(marker=f"empty-task:{t.id}")


async def test_list_refreshes_after_forget(user: User, git_project) -> None:
    new, _ = tasks.create_task(git_project, "prijava", "main")
    shutil.rmtree(tasks.folder_for(git_project, "prijava"))
    await user.open(f"/work?project={git_project.id}")
    user.find(marker=f"empty-task:{new.id}").click()
    await user.should_see("Pozabi nalogo")
    await user.should_see(marker="confirm")
    user.find(marker="confirm").click()
    await wait_until(lambda: tasks.get_task(new.id) is None)
    await user.should_not_see(marker="empty-tasks")


async def test_name_with_quote_stays_in_mark(user: User, git_project) -> None:
    """Git allows `"` in a branch name (in WSL also in a folder name): the screen reader label stays whole."""
    new, _ = tasks.create_task(git_project, "prijava", "main")
    with Session(db.init()) as s:
        row = s.get(ParallelTask, new.id)
        row.branch = 'a"b c'
        s.add(row)
        s.commit()
    await user.open(f"/work?project={git_project.id}")
    await user.should_see(marker=f"empty-task:{new.id}")
    row_el = _el(user, f"empty-task:{new.id}")
    assert row_el.props["aria-label"] == 'Odpri nalogo a"b c'
    assert "b" not in row_el.props and "c" not in row_el.props


@pytest.mark.parametrize("language, expected_text, last", [
    ("sl", "Mapa naloge in veja bosta izbrisani. Izgubljenih commitov: 2 (samo na veji prijava). "
           "Necommitane datoteke: 12.", "… in še 2"),
    ("en", "The task folder and the branch will be deleted. Commits lost: 2 (only on branch prijava). "
           "Uncommitted files: 12.", "… and 2 more"),
])
def test_loss_in_ui_language(language: str, expected_text: str, last: str) -> None:
    """The "Delete task" confirmation: whole sentences from the catalogue, the file list limited to 10 ("… and N
    more")."""
    i18n.init(language)
    st = tasks.TaskState(merged=False, dirty=tuple(f"f{i}.txt" for i in range(12)), lost=2, missing=False)
    text, detail = task_dialog.loss_text("prijava", st)
    assert text == expected_text
    assert detail.splitlines()[-1] == last and len(detail.splitlines()) == 11
