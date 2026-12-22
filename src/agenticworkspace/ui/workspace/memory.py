"""Main window memory per project id (process memory): survives a project switch, forgotten when the project closes."""
from __future__ import annotations

from agenticworkspace.projects import service
from agenticworkspace.projects import tree as project_tree
from agenticworkspace.ui.components import changes_panel

OPEN_FILES: dict[int, list[str]] = {}          # open files per project (they reopen when switching back to the project)
# layout of the split centre per project (GroupTree.snapshot): the groups are rebuilt on return to the project
LAYOUT: dict[int, dict] = {}
# conflict already shown per project ({"notified": op_id, "done": bool}): on return to the project the conflict is
# not new and the "Conflicts" window does not reopen; forgotten when the project closes (a reopened project shows it)
CONFLICT_SEEN: dict[int, dict] = {}
# session to show on the next opening of the project (a click on another project's session in the "Projects" view)
FOCUS_SESSION: dict[int, str] = {}


def existing_files(ctx: service.ProjectContext, rels: list[str]) -> list[str]:
    """Files from the list that still exist in the project (in the same order): a deleted one is skipped on restore."""
    out: list[str] = []
    for rel in rels:
        try:
            if project_tree.safe_join(ctx, rel).is_file():
                out.append(rel)
        except (ValueError, OSError):
            continue
    return out


def forget(project_id: int) -> None:
    """A closed project: open files, the centre layout, the shown conflict, the requested session and the commit
    selection are forgotten."""
    OPEN_FILES.pop(project_id, None)
    LAYOUT.pop(project_id, None)
    CONFLICT_SEEN.pop(project_id, None)
    FOCUS_SESSION.pop(project_id, None)
    changes_panel.forget_project(project_id)
