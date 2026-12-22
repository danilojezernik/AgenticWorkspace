"""Shared state of the main window; `slots=True`: a typo when writing a field raises instead of creating a new one."""
from __future__ import annotations

from dataclasses import dataclass, field

from agenticworkspace.git.conflicts import ConflictFile
from agenticworkspace.git.operation import Operation
from agenticworkspace.git.status import RepoStatus
from agenticworkspace.models import Project


@dataclass(slots=True)
class WorkspaceState:
    view: str = "project"  # the selected view of the left panel
    branch: str = ""                                # name of the current branch, as displayed
    status: RepoStatus | None = None                # last state from Git
    open_projects: list[Project] = field(default_factory=list)     # project tabs
    recent: list[Project] = field(default_factory=list)            # the projects "+" menu
    counts: dict[int, int] | None = None            # running sessions per project, as drawn
    restoring: bool = False                         # restoring files on project open is running
    sync_due: bool = True                           # refresh the tree, Git and editors on the next tick
    syncing: bool = False
    last_sync: float = 0.0                          # `time.monotonic()` of the last refresh
    busy: bool = False                              # a Git action is running (the `guarded` guard)
    acting: bool = False                            # the `branch_action` entry is running (one action at a time)
    offline: bool = False                           # the connection to the browser is lost
    torn: bool = False                              # the page is cleaned up (`teardown`)
    op: Operation | None = None                     # a Git operation in progress (merge, rebase …)
    conflict_files: tuple[ConflictFile, ...] = ()
    shown_tasks: tuple | None = None                # states of task agents, as drawn
    shown_agents: dict | None = None                # agent states per project, as drawn
    shown_view: tuple | None = None                 # sessions and badges of the "Projects" view, as drawn
    dark: bool = True                               # the current theme is dark
    cm_theme: str = ""                              # CodeMirror theme for the current theme
