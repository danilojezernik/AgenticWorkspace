""""Finish task" (parallel tasks, phase B): uncommitted changes in the task folder → a notice and the end; the main
folder is not on the base → confirm the switch; preview and merge the task branch into the base; then the "Close
task" dialog.

Steps that change the repository (switch, merge) and closing are injected workspace calls (`switch_branch`,
`preview_merge`, `TerminalDock.close_task`) — each has its own confirmation; the app itself commits nothing. The
push offer (`offer_push`) comes only after the "Close task" dialog: a notice at the merge would expire during the
dialog."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Literal

from agenticworkspace.i18n import t
from agenticworkspace.ui.components import git_dialogs, task_dialog, toast

Outcome = Literal["error", "dirty", "cancel", "not_switched", "not_merged", "closed", "kept"]
MISSING = "task.finish.missing"


async def finish_task(task_id: int, *, switch: Callable[[str], Awaitable[bool]],
                      merge: Callable[[str, str], Awaitable[bool]],
                      close: Callable[[int], Awaitable[bool]],
                      offer_push: Callable[[], Awaitable[None]] | None = None) -> Outcome:
    """Guides through finishing a task; returns where the flow ended. `switch(branch)` and `merge(branch, into)` return
    True only on success (cancel in their dialog = False); right before merging `merge` checks that the main folder is
    still on `into` (an agent or terminal may switch it meanwhile). `close(task_id)` shows the "Close task" dialog
    (True = tabs closed → "closed", otherwise "kept"). `offer_push()` after the dialog, only if this flow merged."""
    got = await task_dialog.read_state(task_id, missing="task.gone")
    if got is None:
        return "error"
    task, st = got
    branch, base = task.branch, task.base
    if st.dirty:
        await git_dialogs.files_notice(t("task.finish.dirty_title", branch=branch), t("task.finish.dirty_text"),
                                       st.dirty)
        return "dirty"
    if st.missing:                  # the merge is still correct; "Clean up" only forgets the missing folder
        toast.notify(t(MISSING), type="warning")
    merged_now = False
    if not st.merged:               # already merged (e.g. by the agent): nothing to switch or merge
        if st.head != base:         # the branch read now — the UI may be stale
            text = (t("task.finish.switch_text", head=st.head, base=base) if st.head
                    else t("task.finish.switch_text_detached", base=base))
            if not await git_dialogs.confirm(t("task.finish.title", branch=branch), text,
                                             t("task.finish.switch", base=base)):
                return "cancel"
            if not await switch(base):
                return "not_switched"
        if not await merge(branch, base):
            return "not_merged"
        merged_now = True
    async def push() -> None:
        if merged_now and offer_push is not None:
            await offer_push()

    try:
        closed = await close(task.id)
    except Exception:               # merged: offer the push also when the "Close task" dialog fails (not on cancel)
        await push()
        raise
    await push()
    return "closed" if closed else "kept"
