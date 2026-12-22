"""Settings register (key, scope, type, default) and typed get/set/reset. Everything is stored in SQLite.

Scope: `app` (table Setting), `project` (ProjectSetting, needs `project_id`), `env` (Setting with the key
`env.<env_key>.<name>`; `env_key` = `windows` or `wsl:<distro>`). Environment definitions are written in the register
as `env.<name>` (e.g. `env.git.path`)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from sqlmodel import Session, delete

from agenticworkspace import db, migrations
from agenticworkspace.i18n import has, t
from agenticworkspace.models import ProjectSetting, Setting

APP, PROJECT, ENV = "app", "project", "env"
FONT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}")       # font family name (setting `ui.code_font`)
SCOPE_LABELS = {APP: "settings.scope.app", PROJECT: "settings.scope.project", ENV: "settings.scope.env"}   # keys
AREAS = ("general", "projects", "git", "github", "agent", "terminal", "advanced")
Options = tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class SettingDef:
    """A setting's definition; its texts live in the catalogs under `setting.<key>.label|help|option.<value>`."""
    key: str
    scope: str
    type: str                       # bool | int | str | choice
    default: Any
    area: str = "general"
    choices: tuple[str, ...] = ()   # stored values of a `choice` setting
    min: int | None = None
    max: int | None = None
    hidden: bool = False            # not in the Settings screen (internal state)
    project_override: bool = False  # application setting a project can override

    @property
    def label(self) -> str:
        return t(f"setting.{self.key}.label")

    @property
    def help(self) -> str:
        key = f"setting.{self.key}.help"
        return t(key) if has(key) else ""

    @property
    def options(self) -> Options:
        """(value, label) pairs of a `choice` setting, in the active language."""
        return tuple((value, t(f"setting.{self.key}.option.{value}")) for value in self.choices)

    def label_for(self, value: Any) -> str:
        """The value as the user sees it (choice → its label, bool → On/Off)."""
        if self.type == "bool":
            return t("common.on") if value else t("common.off")
        return dict(self.options).get(str(value), str(value)) if self.choices else str(value)


def _d(*args: Any, **kwargs: Any) -> SettingDef:
    return SettingDef(*args, **kwargs)


# Stored values of removed options → today's option (otherwise they would fall back to the default).
_LEGACY_CHOICES: dict[str, dict[str, str]] = {}
_PANEL_SIZE = dict(min=100, max=1200)
SETTINGS: dict[str, SettingDef] = {s.key: s for s in (
    _d("ui.theme", APP, "choice", "islands", "general",
       choices=("system", "light", "dark", "islands", "graphite", "midnight", "contrast", "sand")),
    _d("ui.language", APP, "choice", "system", "general", choices=("system", "sl", "en")),
    _d("ui.font_size", APP, "int", 14, "general", min=9, max=20),
    _d("ui.code_font", APP, "str", "", "general"),
    _d("ui.density", APP, "choice", "compact", "general", choices=("compact", "comfortable")),
    _d("startup.behavior", APP, "choice", "start_screen", "general", choices=("start_screen", "last_project")),
    _d("startup.at_login", APP, "bool", False, "general"),
    _d("ui.show_recent", APP, "bool", True, "general"),
    _d("ui.panel.left.visible", APP, "bool", True, "general"),
    _d("ui.panel.left.width", APP, "int", 248, "general", **_PANEL_SIZE),
    _d("ui.panel.right.visible", APP, "bool", True, "general"),
    _d("ui.panel.right.width", APP, "int", 264, "general", **_PANEL_SIZE),
    _d("ui.panel.bottom.visible", APP, "bool", False, "general"),
    _d("ui.panel.bottom.height", APP, "int", 240, "general", **_PANEL_SIZE),
    _d("ui.panel.bottom.view", APP, "choice", "terminal", "general", hidden=True, choices=("terminal", "git")),
    _d("ui.left_view", APP, "choice", "project", "general", hidden=True, choices=("project", "github")),
    _d("projects.clone_folder", APP, "str", "~\\Projects", "projects"),
    _d("project.excluded_folders", PROJECT, "str", "node_modules,.git,.venv,__pycache__,dist,build,.idea", "projects"),
    _d("env.git.path", ENV, "str", "", "git"),
    _d("git.refresh_s", APP, "int", 5, "git", min=0, max=300),
    _d("github.clone_protocol", APP, "choice", "https", "github", choices=("https", "ssh")),
    _d("github.oauth_client_id", APP, "str", "", "github"),
    _d("env.claude.path", ENV, "str", "", "agent"),
    _d("env.codex.path", ENV, "str", "", "agent"),
    # listed here (not from `terminal.agents`: circular import via `core.env`); a test keeps them in step with `AGENTS`
    _d("agent.default", APP, "choice", "claude", "agent", choices=("claude", "codex")),
    _d("agent.terminal_on_start", APP, "choice", "center", "agent", choices=("center", "bottom")),
    _d("chat.width", APP, "choice", "wide", "agent", choices=("narrow", "medium", "wide", "full")),
    _d("chat.activity", APP, "bool", True, "agent"),
    _d("chat.trust_project", PROJECT, "bool", False, "agent"),
    # choices = `chat.session.SESSION_MODES` (a test keeps them in step); "All permissions" (`ALL_MODE`) is
    # left out on purpose
    _d("chat.mode", PROJECT, "choice", "default", "agent", choices=("default", "acceptEdits", "plan")),
    _d("terminal.shell", APP, "str", "powershell", "terminal", project_override=True),
    _d("terminal.font_size", APP, "int", 14, "terminal", min=9, max=20),
    _d("terminal.scrollback", APP, "int", 5000, "terminal", min=1000, max=50000),
    _d("terminal.folder", APP, "choice", "project", "terminal", choices=("project", "home")),
    _d("terminal.on_close", APP, "choice", "ask", "terminal", choices=("ask", "end")),
    _d("project.last", APP, "str", "", hidden=True),
    _d("projects.open", APP, "str", "", hidden=True),
    _d("git.commit_title", PROJECT, "str", "", "git", hidden=True),
    _d("git.commit_body", PROJECT, "str", "", "git", hidden=True),
    _d("app.first_run_done", APP, "bool", False, hidden=True),
)}


def _storage_key(defn: SettingDef, env_key: str | None) -> str:
    if defn.scope == ENV:
        if not env_key:
            raise ValueError(f"Setting {defn.key} needs an environment (env_key).")
        return f"env.{env_key}.{defn.key.removeprefix('env.')}"
    return defn.key


def _parse(defn: SettingDef, raw: str | None) -> Any:
    if raw is None:
        return defn.default
    try:
        if defn.type == "bool":
            if raw not in ("true", "false"):
                return defn.default
            return raw == "true"
        if defn.type == "int":
            value = int(raw)
            if (defn.min is not None and value < defn.min) or (defn.max is not None and value > defn.max):
                return defn.default
            return value
        if defn.type == "choice" and raw not in defn.choices:
            return _LEGACY_CHOICES.get(defn.key, {}).get(raw, defn.default)
    except ValueError:
        return defn.default
    return raw


def _serialize(defn: SettingDef, value: Any) -> str:
    if defn.type == "bool":
        return "true" if value else "false"
    if defn.type == "int":
        number = int(value)
        if (defn.min is not None and number < defn.min) or (defn.max is not None and number > defn.max):
            raise ValueError(t("settings.error.range", label=defn.label, min=defn.min, max=defn.max))
        return str(number)
    text = str(value)
    if defn.key == "ui.code_font":
        text = text.strip().strip("\"'").strip()
        if text and not FONT_NAME.fullmatch(text):      # the name goes into CSS and xterm: no punctuation or quotes
            raise ValueError(t("settings.error.font_name", label=defn.label))
    if defn.type == "choice" and text not in defn.choices:
        raise ValueError(t("settings.error.unknown_option", label=defn.label, value=text))
    return text


def definition(key: str) -> SettingDef:
    try:
        return SETTINGS[key]
    except KeyError:
        raise KeyError(f"Unknown setting: {key}") from None


def _project_row(session: Session, project_id: int, key: str) -> ProjectSetting | None:
    return session.get(ProjectSetting, (project_id, key))


def get(key: str, *, project_id: int | None = None, env_key: str | None = None) -> Any:
    defn = definition(key)
    with Session(db.init()) as session:
        if defn.scope == PROJECT or (defn.project_override and project_id is not None):
            if project_id is not None:
                row = _project_row(session, project_id, defn.key)
                if row is not None:
                    return _parse(defn, row.value)
            elif defn.scope == PROJECT:
                raise ValueError(f"Setting {key} needs a project (project_id).")
            if defn.scope == PROJECT:
                return defn.default
        row = session.get(Setting, _storage_key(defn, env_key))
        return _parse(defn, row.value if row is not None else None)


def is_default(key: str, *, project_id: int | None = None, env_key: str | None = None) -> bool:
    return get(key, project_id=project_id, env_key=env_key) == definition(key).default


def set(key: str, value: Any, *, project_id: int | None = None, env_key: str | None = None) -> None:  # noqa: A001
    """Save a value. For settings with scope `project`, `project_id` is required; for `project_override` pass it
    if the value should apply to the project only."""
    defn = definition(key)
    raw = _serialize(defn, value)
    with Session(db.init()) as session:
        if defn.scope == PROJECT or (defn.project_override and project_id is not None):
            if project_id is None:
                raise ValueError(f"Setting {key} needs a project (project_id).")
            row = _project_row(session, project_id, defn.key) or ProjectSetting(
                project_id=project_id, key=defn.key, value=raw)
        else:
            storage = _storage_key(defn, env_key)
            row = session.get(Setting, storage) or Setting(key=storage, value=raw)
        row.value = raw
        session.add(row)
        session.commit()


def reset(key: str, *, project_id: int | None = None, env_key: str | None = None) -> None:
    """Restore the default value of one setting (deletes the row)."""
    defn = definition(key)
    with Session(db.init()) as session:
        if defn.scope == PROJECT or (defn.project_override and project_id is not None):
            row = _project_row(session, project_id, defn.key) if project_id is not None else None
        else:
            row = session.get(Setting, _storage_key(defn, env_key))
        if row is not None:
            session.delete(row)
            session.commit()


def reset_app() -> None:
    """Resets the *app* and *env* scopes. Project, ProjectSetting and Git stay; so does the data version (without
    it the next start would migrate again)."""
    with Session(db.init()) as session:
        session.exec(delete(Setting).where(Setting.key != migrations.VERSION_KEY))
        session.commit()


def visible(area: str) -> list[SettingDef]:
    return [d for d in SETTINGS.values() if d.area == area and not d.hidden]
