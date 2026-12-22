"""Main window memory per project (`ui/workspace/memory.py`): survives a project switch, a closed project loses it."""
from agenticworkspace.ui.components import changes_panel
from agenticworkspace.ui.workspace import memory


def test_forget_drops_only_the_closed_project() -> None:
    for pid in (1, 2):
        memory.OPEN_FILES[pid] = ["a.py"]
        memory.LAYOUT[pid] = {"k": pid}
        memory.CONFLICT_SEEN[pid] = {"notified": None, "done": False}
        changes_panel._SELECTION[pid] = {"a.py": True}
    memory.forget(1)
    assert all(1 not in d for d in (memory.OPEN_FILES, memory.LAYOUT, memory.CONFLICT_SEEN, changes_panel._SELECTION))
    assert all(2 in d for d in (memory.OPEN_FILES, memory.LAYOUT, memory.CONFLICT_SEEN, changes_panel._SELECTION))
