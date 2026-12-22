""""Finish task" (parallel tasks, phase B): the flow of steps with fake switch/merge/close on a real repository —
uncommitted → a notice and the end; main folder on another branch → confirm the switch; already merged → "Close
task" at once; a failed step stops the flow."""
import asyncio
import shutil

import pytest
from nicegui.testing import User

from agenticworkspace.projects import tasks
from agenticworkspace.terminal import manager
from agenticworkspace.ui.components import task_finish
from conftest import git_cmd
from test_ui_terminal_view import EndedPty

MISSING = "Mapa naloge ne obstaja več — necommitanih sprememb ni mogoče preveriti."


@pytest.fixture(autouse=True)
def _ident(monkeypatch):
    for k, v in (("NAME", "Test"), ("EMAIL", "test@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", v)
        monkeypatch.setenv(f"GIT_COMMITTER_{k}", v)


@pytest.fixture(autouse=True)
def _pty():
    manager.get().use_factory(EndedPty)


class Calls:
    """Fake switch/merge/close/offer_push: record the calls and return the configured value."""

    def __init__(self, switch: bool = True, merge: bool = True, close: bool = True) -> None:
        self.log: list[tuple[str, object]] = []
        self.into: str | None = None                # the branch the merge should go into (checked by `preview_merge`)
        self._switch, self._merge, self._close = switch, merge, close

    async def switch(self, branch: str) -> bool:
        self.log.append(("switch", branch))
        return self._switch

    async def merge(self, branch: str, into: str) -> bool:
        self.log.append(("merge", branch))
        self.into = into
        return self._merge

    async def close(self, task_id: int) -> bool:
        self.log.append(("close", task_id))
        return self._close

    async def offer_push(self) -> None:
        self.log.append(("push", None))


def _commit_v(path, name: str) -> None:
    (path / name).write_text(f"{name}\n")
    git_cmd(path, "add", "-A")
    git_cmd(path, "commit", "-qm", name)


async def _task(user: User, ctx):
    new, _ = tasks.create_task(ctx, "prijava", "main")
    await user.open(f"/work?project={ctx.id}")
    return new, tasks.folder_for(ctx, "prijava")


async def _finish(user: User, task_id: int, k: Calls) -> asyncio.Task:
    """The flow in the background (dialogs wait for a click)."""
    async def run() -> str:
        with user.client.content:
            return await task_finish.finish_task(task_id, switch=k.switch, merge=k.merge, close=k.close,
                                                   offer_push=k.offer_push)
    t = asyncio.create_task(run())
    await asyncio.sleep(0.1)
    return t


async def test_uncommitted_tells_and_ends(user: User, git_project) -> None:
    new, folder = await _task(user, git_project)
    (folder / "x.txt").write_text("x\n")
    k = Calls()
    t = await _finish(user, new.id, k)
    await user.should_see("ima necommitane spremembe")
    await user.should_see("x.txt")
    user.find(marker="dialog-ok").click()
    assert await asyncio.wait_for(t, 5) == "dirty"
    assert k.log == []


async def test_uncommitted_at_most_ten(user: User, git_project) -> None:
    new, folder = await _task(user, git_project)
    for i in range(12):
        (folder / f"f{i:02}.txt").write_text("x\n")
    t = await _finish(user, new.id, Calls())
    await user.should_see("… in še 2")
    await user.should_not_see("f11.txt")
    # at most 11 rows: the list without its own scrollbar, so "… and M more" is visible (visual review: 140 px hides it)
    assert "aw-filelist--all" in next(iter(user.find(marker="dialog-files").elements)).classes
    user.find(marker="dialog-ok").click()
    assert await asyncio.wait_for(t, 5) == "dirty"


async def test_already_merged_closes_at_once(user: User, git_project) -> None:
    new, _ = await _task(user, git_project)
    k = Calls()
    t = await _finish(user, new.id, k)
    assert await asyncio.wait_for(t, 5) == "closed"
    assert k.log == [("close", new.id)]                # no merge in this flow → no push offer


async def test_other_branch_cancel(user: User, git_project) -> None:
    """The main folder's branch is switched outside the app AFTER the page opened: the flow reads it fresh."""
    new, folder = await _task(user, git_project)
    _commit_v(folder, "n.txt")
    git_cmd(git_project.root, "switch", "-qc", "drugo")
    k = Calls()
    t = await _finish(user, new.id, k)
    await user.should_see("Glavna mapa je na veji »drugo«")
    await user.should_see("Preklopi na main")
    user.find("Prekliči").click()
    assert await asyncio.wait_for(t, 5) == "cancel"
    assert k.log == []


async def test_other_branch_switch_and_merge(user: User, git_project) -> None:
    new, folder = await _task(user, git_project)
    _commit_v(folder, "n.txt")
    git_cmd(git_project.root, "switch", "-qc", "drugo")
    k = Calls()
    t = await _finish(user, new.id, k)
    await user.should_see("Preklopi na main")
    user.find(marker="confirm").click()
    assert await asyncio.wait_for(t, 5) == "closed"
    # Push only after the "Close task" dialog: a notice at the merge would expire during the dialog
    assert k.log == [("switch", "main"), ("merge", "prijava"), ("close", new.id), ("push", None)]
    assert k.into == "main"


async def test_close_dialog_error_still_offers_push(user: User, git_project) -> None:
    """The merge is already done: an error in the "Close task" dialog must not swallow the push offer."""
    new, folder = await _task(user, git_project)
    _commit_v(folder, "n.txt")
    k = Calls()

    async def fail(task_id: int) -> bool:
        k.log.append(("close", task_id))
        raise RuntimeError("okno je padlo")

    k.close = fail
    t = await _finish(user, new.id, k)
    with pytest.raises(RuntimeError):
        await asyncio.wait_for(t, 5)
    assert k.log == [("merge", "prijava"), ("close", new.id), ("push", None)]


async def test_cancelled_flow_offers_no_push(user: User, git_project) -> None:
    """Cancelling the coroutine (e.g. the client disconnects) during the "Close task" dialog: no new dialog for push."""
    new, folder = await _task(user, git_project)
    _commit_v(folder, "n.txt")
    k = Calls()

    async def cancel(task_id: int) -> bool:
        k.log.append(("close", task_id))
        raise asyncio.CancelledError

    k.close = cancel
    t = await _finish(user, new.id, k)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(t, 5)
    assert k.log == [("merge", "prijava"), ("close", new.id)]


async def test_cancelled_close_keeps_task(user: User, git_project) -> None:
    """"Close task" dialog cancelled: result "kept" (not "closed"); there was a merge, so push is offered anyway."""
    new, folder = await _task(user, git_project)
    _commit_v(folder, "n.txt")
    k = Calls(close=False)
    t = await _finish(user, new.id, k)
    assert await asyncio.wait_for(t, 5) == "kept"
    assert k.log == [("merge", "prijava"), ("close", new.id), ("push", None)]


async def test_missing_folder_tells_and_continues(user: User, git_project) -> None:
    """The task folder is gone (deleted outside the app): uncommitted changes cannot be checked — a notice, but the
    branch is still merged (the commits are in the repository)."""
    new, folder = await _task(user, git_project)
    _commit_v(folder, "n.txt")
    shutil.rmtree(folder)
    k = Calls()
    t = await _finish(user, new.id, k)
    assert await asyncio.wait_for(t, 5) == "closed"
    assert k.log == [("merge", "prijava"), ("close", new.id), ("push", None)]
    assert MISSING in user.notify.messages


async def test_detached_head_offers_switch(user: User, git_project) -> None:
    new, folder = await _task(user, git_project)
    _commit_v(folder, "n.txt")
    git_cmd(git_project.root, "switch", "-q", "--detach")
    t = await _finish(user, new.id, Calls())
    await user.should_see("odklopljenem HEAD")
    user.find("Prekliči").click()
    assert await asyncio.wait_for(t, 5) == "cancel"


async def test_switch_fails(user: User, git_project) -> None:
    new, folder = await _task(user, git_project)
    _commit_v(folder, "n.txt")
    git_cmd(git_project.root, "switch", "-qc", "drugo")
    k = Calls(switch=False)
    t = await _finish(user, new.id, k)
    await user.should_see("Preklopi na main")
    user.find(marker="confirm").click()
    assert await asyncio.wait_for(t, 5) == "not_switched"
    assert k.log == [("switch", "main")]


async def test_failed_merge_does_not_close(user: User, git_project) -> None:
    new, folder = await _task(user, git_project)
    _commit_v(folder, "n.txt")
    k = Calls(merge=False)
    t = await _finish(user, new.id, k)
    assert await asyncio.wait_for(t, 5) == "not_merged"
    assert k.log == [("merge", "prijava")]


async def test_task_gone(user: User, git_project) -> None:
    await user.open(f"/work?project={git_project.id}")
    k = Calls()
    t = await _finish(user, 99999, k)
    assert await asyncio.wait_for(t, 5) == "error"
    await user.should_see("Naloga ne obstaja več.")
    assert k.log == []


async def test_unreadable_task_tells(user: User, git_project, monkeypatch, caplog) -> None:
    """An error reading the task (database) must not leave the "Finish task…" click without a response."""
    await user.open(f"/work?project={git_project.id}")

    def fail(_task_id):
        raise OSError("baza zaklenjena")

    monkeypatch.setattr(tasks, "get_task", fail)
    t = await _finish(user, 1, Calls())
    assert await asyncio.wait_for(t, 5) == "error"
    await user.should_see("Naloge ni mogoče prebrati")
    caplog.clear()                      # the expected error is logged; otherwise the `user` fixture would fail the test
