"""Assembling the main window (`Workspace`, controllers): the constructors leave no trace, a controller is valid at
once.

ARCHITECTURE §18.2: a constructor sets only `ws` and its own initial state — no elements, no `await` and no writes to
the cross-page memory (`Workspace.build` does that in its place from the first render)."""
from types import SimpleNamespace

from agenticworkspace.ui.workspace import memory, page, parallel


def _ws() -> page.Workspace:
    return page.Workspace(SimpleNamespace(id="odjemalec"), SimpleNamespace(id=9187, is_git=True))


def test_construction_does_not_write_cross_page_memory() -> None:
    memory.CONFLICT_SEEN.pop(9187, None)
    _ws()
    assert 9187 not in memory.CONFLICT_SEEN


def test_lifecycle_before_start_has_no_subscriptions_or_watcher() -> None:
    life = _ws().life
    assert life.unsubscribers == []
    assert life.watcher is None


async def test_tasks_stay_while_app_closes(monkeypatch) -> None:
    """While the app closes `run.io_bound` returns `None`: the task list stays, nothing refreshes."""
    async def closing(*_a, **_k):
        return None

    refreshed: list[str] = []

    async def refresh_changes() -> None:
        refreshed.append("git")

    ws = SimpleNamespace(ctx=SimpleNamespace(id=9187),
                         chrome=SimpleNamespace(groups=SimpleNamespace(refresh_parallel=lambda: refreshed.append("+"))),
                         git_status=SimpleNamespace(refresh_changes=refresh_changes))
    tasks = parallel.ParallelTasks(ws)
    before = [SimpleNamespace(id=1, branch="naloga-1")]
    tasks.rows = before
    monkeypatch.setattr(parallel.run, "io_bound", closing)
    await tasks.tasks_changed()
    assert tasks.rows is before
    assert refreshed == []
