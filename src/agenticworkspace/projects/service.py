"""Projects: opening a folder, recent ones, ProjectContext (folder + environment). Git is NEVER initialized (only
the explicit choice in the New project dialog does that, projects/new_project.init_git)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlmodel import Session, select

from agenticworkspace import db, settings
from agenticworkspace.core.env import Environment, environment_for
from agenticworkspace.i18n import t
from agenticworkspace.models import Project

_WSL_UNC = re.compile(r"^\\\\(?:wsl\.localhost|wsl\$)\\([^\\]+)", re.IGNORECASE)


@dataclass(frozen=True)
class ProjectContext:
    """An open project for screens and Git: root, environment (Windows/WSL) and the repository root, if there is one."""
    id: int
    name: str
    root: Path
    env: Environment
    is_git: bool
    git_root: Path | None


def suggest_env(path: str) -> tuple[str, str | None]:
    """A path with `\\\\wsl.localhost\\…` suggests the WSL environment (the user can change it in project settings)."""
    match = _WSL_UNC.match(path)
    return ("wsl", match.group(1)) if match else ("windows", None)


def normalize(path: str) -> str:
    return os.path.normpath(os.path.abspath(path))


def find_git_root(root: Path) -> Path | None:
    """The folder with `.git` (a folder, or a file for a worktree/submodule) from `root` upward. Reads disk only, does
    not run Git."""
    for candidate in (root, *root.parents):
        try:
            if (candidate / ".git").exists():
                return candidate
        except OSError:
            return None
    return None


def _context(row: Project) -> ProjectContext:
    root = Path(row.path)
    git_root = find_git_root(root)
    assert row.id is not None
    return ProjectContext(row.id, row.name, root, environment_for(row), git_root is not None, git_root)


def open_project(path: str, *, env_kind: str | None = None, wsl_distro: str | None = None) -> ProjectContext:
    """Adds or updates a project (by path), puts it on top of the recent ones and remembers it as the last one.
    `ValueError` if the folder does not exist."""
    norm = normalize(path.strip().strip('"'))
    if not os.path.isdir(norm):
        raise ValueError(t("project.error.folder_missing", path=norm))
    if env_kind is None:
        env_kind, wsl_distro = suggest_env(norm)
    if env_kind == "wsl" and not wsl_distro:
        raise ValueError(t("project.error.wsl_distro"))
    name = Path(norm).name or norm
    with Session(db.init()) as session:
        row = next((p for p in session.exec(select(Project)).all()
                    if os.path.normcase(p.path) == os.path.normcase(norm)), None)
        if row is None:
            row = Project(name=name, path=norm)
        row.env_kind = env_kind
        row.wsl_distro = wsl_distro if env_kind == "wsl" else None
        row.last_opened = datetime.now(UTC)
        row.in_recent = True
        session.add(row)
        session.commit()
        session.refresh(row)
        ctx = _context(row)
    settings.set("project.last", str(ctx.id))
    return ctx


def get(project_id: int) -> Project | None:
    with Session(db.init()) as session:
        return session.get(Project, project_id)


def context(project_id: int) -> ProjectContext:
    """ProjectContext of project `project_id`; an unknown project → KeyError."""
    row = get(project_id)
    if row is None:
        raise KeyError(f"Project {project_id} does not exist.")
    return _context(row)


def last_project_id() -> int | None:
    raw = settings.get("project.last")
    return int(raw) if str(raw).isdigit() else None


def open_ids() -> list[int]:
    """Open projects (tabs in the top bar) in opening order; ones that no longer exist are left out."""
    raw = str(settings.get("projects.open") or "")
    ids = [int(x) for x in raw.split(",") if x.strip().isdigit()]
    with Session(db.init()) as session:
        known = {p.id for p in session.exec(select(Project)).all()}
    seen: list[int] = []
    for i in ids:
        if i in known and i not in seen:
            seen.append(i)
    return seen


def _save_open(ids: list[int]) -> None:
    settings.set("projects.open", ",".join(str(i) for i in ids))


def add_open(project_id: int) -> list[int]:
    """Adds a project to the open ones (project tabs) and returns the new list."""
    ids = open_ids()
    if project_id not in ids:
        ids.append(project_id)
        _save_open(ids)
    return ids


def remove_open(project_id: int) -> list[int]:
    """Removes a project from the open ones; if it was the last opened, the last remaining open one becomes it."""
    ids = [i for i in open_ids() if i != project_id]
    _save_open(ids)
    if last_project_id() == project_id:
        settings.set("project.last", str(ids[-1]) if ids else "")
    return ids


def open_projects() -> list[Project]:
    """Open projects as database rows (for the tabs and the "Projects" view)."""
    ids = open_ids()
    with Session(db.init()) as session:
        rows = {p.id: p for p in session.exec(select(Project)).all() if p.id in ids}
    return [rows[i] for i in ids if i in rows]


def remember_last(project_id: int) -> None:
    settings.set("project.last", str(project_id))


def recent() -> list[Project]:
    """Recent projects, newest first."""
    with Session(db.init()) as session:
        stmt = select(Project).where(Project.in_recent == True).order_by(Project.last_opened.desc())  # noqa: E712
        return list(session.exec(stmt).all())


def remove_from_recent(project_id: int) -> None:
    """Removes from the recent list. Does NOT delete the project's files."""
    with Session(db.init()) as session:
        row = session.get(Project, project_id)
        if row is not None:
            row.in_recent = False
            session.add(row)
            session.commit()


def excluded_dirs(ctx: ProjectContext) -> frozenset[str]:
    raw = str(settings.get("project.excluded_folders", project_id=ctx.id))
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def current_branch(ctx: ProjectContext) -> str | None:
    """Branch name from `.git/HEAD` (only reads the file); `None` without Git; a short id with a detached HEAD."""
    if ctx.git_root is None:
        return None
    git_entry = ctx.git_root / ".git"
    try:
        if git_entry.is_file():                        # worktree/submodule: "gitdir: path"
            target = git_entry.read_text(encoding="utf-8", errors="replace").strip().removeprefix("gitdir:").strip()
            git_entry = (ctx.git_root / target).resolve()
        head = (git_entry / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if head.startswith("ref:"):
        return head.removeprefix("ref:").strip().removeprefix("refs/heads/")
    return head[:8] or None
