"""Claude Code permissions in Settings (C1): "allow" rules in the Claude Code settings files.

Here the app makes an exception and writes outside its data folder (user decision 2026-12-08): to the project's
personal settings `<project>/.claude/settings.local.json` and to the settings of all projects
`~/.claude/settings.json` (`$CLAUDE_CONFIG_DIR/settings.json`). It changes only `permissions.allow`; other keys, their
order, `deny` and `ask` stay. Every change is made on the file freshly read just before writing (atomic replace), so a
rule Claude Code wrote in the meantime ("Always in this project") stays. The app does not change a file it cannot
read. Projects in WSL are not supported: Chat does not run there, and Claude Code in WSL has its own files.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from claude_agent_sdk.types import PermissionRuleValue

from agenticworkspace.chat.session import _INTERPRETERS, SHELL_TOOLS, _narrow_rule, _split_parts, shell_rules
from agenticworkspace.core import proc
from agenticworkspace.git.runner import GitError, GitRunner
from agenticworkspace.i18n import t
from agenticworkspace.projects.service import ProjectContext

log = logging.getLogger(__name__)

_RULE = re.compile(r"([A-Za-z][A-Za-z0-9_-]*)(?:\((.*)\))?")
# text keys (translated when used)
FORM_ERROR = "permissions.error.form"
NOT_UTF8 = "permissions.error.not_utf8"
TRACKED = "permissions.warning.tracked"
NOT_EXCLUDED = "permissions.warning.not_excluded"
_REPLACE_PAUSE_S = 0.05     # Windows: another program (antivirus, indexing) holds the target file open for a moment
_REPLACE_RETRIES = 3

Scope = Literal["local", "user"]    # the project's personal settings · settings of all projects


@dataclass(frozen=True)
class Rule:
    """A parsed rule: the tool and optional content in parentheses (without surrounding spaces)."""
    tool: str
    content: str | None

    @property
    def text(self) -> str:
        return f"{self.tool}({self.content})" if self.content is not None else self.tool


@dataclass(frozen=True)
class RuleFile:
    """The rules of one settings file; `error` is not None → the file cannot be read, editing is disabled."""
    path: Path
    exists: bool
    allow: tuple[str, ...] = ()
    deny: tuple[str, ...] = ()
    ask: tuple[str, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class Cleanup:
    """A cleanup proposal for an exact shell rule: new prefix rules (not there yet) or removal."""
    rule: str
    new: tuple[str, ...]
    covered: bool           # all prefixes are already among the rules → the exact rule is redundant


class RulesError(Exception):
    """An error reading or writing a settings file (message for the user)."""


# --- paths ---------------------------------------------------------------------------------------------------------

def user_path() -> Path:
    """Claude Code settings for all projects (like `chat.trust.config_path`, but `settings.json`)."""
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(base) / "settings.json" if base else Path.home() / ".claude" / "settings.json"


def local_path(root: str | Path) -> Path:
    """The project's personal settings (not in git)."""
    return Path(root) / ".claude" / "settings.local.json"


def shared_path(root: str | Path) -> Path:
    """The project's shared settings (in git) — the app only reads them."""
    return Path(root) / ".claude" / "settings.json"


# --- reading -------------------------------------------------------------------------------------------------------

def _load(path: Path) -> tuple[dict | None, str | None]:
    """The file content (None = does not exist) or an error message. Shape: root object, `permissions` object,
    `allow`/`deny`/`ask` lists of strings."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None, None
    except OSError as e:
        return None, t("permissions.error.read_failed", reason=e.strerror or e)
    except UnicodeDecodeError:
        return None, t(NOT_UTF8)
    try:
        data = json.loads(text)
    except ValueError as e:
        return None, t("permissions.error.invalid_json", line=getattr(e, "lineno", "?"))
    perms = data.get("permissions", {}) if isinstance(data, dict) else None
    if not isinstance(perms, dict) or not all(
            isinstance(perms.get(k, []), list) and all(isinstance(r, str) for r in perms.get(k, []))
            for k in ("allow", "deny", "ask")):
        return None, t("permissions.error.bad_shape")
    return data, None


def read(path: Path) -> RuleFile:
    data, error = _load(path)
    if error is not None:
        return RuleFile(path, exists=True, error=error)
    if data is None:
        return RuleFile(path, exists=False)
    p = data.get("permissions", {})
    return RuleFile(path, exists=True, allow=tuple(p.get("allow", [])), deny=tuple(p.get("deny", [])),
                    ask=tuple(p.get("ask", [])))


# --- parsing and classifying ---------------------------------------------------------------------------------------

def parse(text: str) -> Rule:
    """`Tool` or `Tool(content)`; ValueError with a message for the user."""
    text = text.strip()
    if not text:
        raise ValueError(t("permissions.error.empty"))
    if "\n" in text or "\r" in text:
        raise ValueError(t("permissions.error.one_line"))
    m = _RULE.fullmatch(text)
    if m is None:
        raise ValueError(t(FORM_ERROR))
    tool, content = m.group(1), m.group(2)
    if content is None:
        return Rule(tool, None)
    if not content.strip():
        raise ValueError(t("permissions.error.empty_content"))
    depth = 0
    for ch in content:
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if depth < 0:
            raise ValueError(t(FORM_ERROR))
    if depth:
        raise ValueError(t("permissions.error.unbalanced"))
    return Rule(tool, content.strip())


def is_exact(rule: Rule) -> bool:
    """An exact shell rule: covers only the very same command (no `*` in the content — `:*`, ` *` and `*` inside the
    rule, e.g. `Bash(* --force)`, are patterns)."""
    return rule.tool in SHELL_TOOLS and bool(rule.content) and "*" not in (rule.content or "")


def _mcp_server(tool: str) -> bool:
    """`mcp__<server>` without a tool: the rule applies to all tools of the server (the full name is
    `mcp__server__tool`)."""
    return tool.startswith("mcp__") and len([p for p in tool.split("__") if p]) < 3


# a path outside the project: absolute (`//`), home folder, root pattern, Windows path (`\\server`, `C:`)
_WIDE_PATH = re.compile(r"(//|~|\*|\\|[A-Za-z]:)")


def _broad_content(content: str) -> bool:
    """Content of a file or web tool that reaches beyond the project folder: an empty pattern, a path outside the
    project (`//`, `~`, `\\`, `C:`, a leading `*`, a `..` segment), Claude Code settings (`.claude`) or all domains
    (`domain:*`). `/src/**` is relative to the settings file, `src/**` to the project — narrow."""
    if not content.strip("*:/ ") or content.endswith(":*") or _WIDE_PATH.match(content):
        return True
    return any(p in ("..", ".claude") for p in re.split(r"[/\\]", content.casefold()))


# Commands that run a project's code in every project (tests, build, scripts, hooks on `git add/commit`): in the
# settings of all projects they are broad, though "Always in this project" may remember them for one project.
# Command → subcommands (None: all).
_PROJECT_CODE: dict[str, frozenset[str] | None] = {
    **dict.fromkeys(_INTERPRETERS),
    **dict.fromkeys(("pytest", "mypy", "pyright", "black", "isort", "flake8", "pylint", "eslint", "prettier", "tsc",
                     "vitest", "jest", "mvn", "gradle", "gradlew")),
    **dict.fromkeys(("npm", "pnpm", "yarn", "bun"), frozenset({"test"})),
    "cargo": frozenset({"build", "check", "test", "clippy", "bench", "doc"}),
    "go": frozenset({"build", "test", "vet"}),
    "dotnet": frozenset({"build", "test"}),
    **dict.fromkeys(("flutter", "dart"), frozenset({"test"})),
    "terraform": frozenset({"plan"}),
    "git": frozenset({"add", "commit"}),
}


def _runs_project_code(rule: Rule) -> bool:
    """A shell command (exact or a prefix before `:*`/` *`) any part of which runs the project's code."""
    content = rule.content or ""
    if content.endswith((":*", " *")):
        content = content[:-2]
    for part, _block in _split_parts(content.strip(), rule.tool):
        words = re.findall(r"\"[^\"]*\"|'[^']*'|\S+", part)
        if rule.tool == "PowerShell" and len(words) > 1 and words[0] in ("&", "."):     # call operator
            words = words[1:]
        name = re.split(r"[/\\]", words[0].strip("\"'"))[-1].lower()
        for ext in (".exe", ".cmd", ".bat", ".com"):
            name = name.removesuffix(ext)
        if name not in _PROJECT_CODE:
            continue
        subs = _PROJECT_CODE[name]
        if subs is None or (len(words) > 1 and words[1] in subs):
            return True
    return False


def is_broad(rule: Rule, *, scope: Scope = "local") -> bool:
    """A broad rule: allows more than "Always in this project" would ever write (all shell commands, a prefix outside
    the allow list, `*` inside the rule, all tools of an MCP server, a file or web tool outside the project). In the
    settings of all projects (`scope="user"`) also a shell command that runs the project's code (`_PROJECT_CODE`)."""
    if rule.tool in SHELL_TOOLS:
        if not rule.content:
            return True
        if scope == "user" and _runs_project_code(rule):
            return True
        if is_exact(rule):
            return False
        return not _narrow_rule(PermissionRuleValue(rule.tool, rule.content), rule.tool)
    if rule.content is None:
        return not rule.tool.startswith("mcp__") or _mcp_server(rule.tool)
    return _broad_content(rule.content)


def explain(rule: Rule, *, scope: Scope = "local") -> str:
    tool, content = rule.tool, rule.content
    if tool in SHELL_TOOLS:
        if not content:
            return t("permissions.explain.shell_all", tool=tool)
        if is_exact(rule):
            text = t("permissions.explain.shell_exact", tool=tool)
        else:
            prefix = content[:-2].strip() if content.endswith((":*", " *")) else ""
            text = (t("permissions.explain.shell_prefix", tool=tool, prefix=prefix) if prefix and "*" not in prefix
                    else t("permissions.explain.shell_pattern", tool=tool, pattern=content))
        if scope == "user" and _runs_project_code(rule):
            text += " " + t("permissions.explain.runs_project_code")
        return text
    if content is None:
        if _mcp_server(tool):
            return t("permissions.explain.mcp_server", server=tool.removeprefix("mcp__").strip("_"))
        return (t("permissions.explain.mcp_tool", tool=tool) if tool.startswith("mcp__")
                else t("permissions.explain.tool_all", tool=tool))
    return t("permissions.explain.tool_content", tool=tool, content=content)


def cleanup_plan(allow: Sequence[str], *, scope: Scope = "local") -> list[Cleanup]:
    """For every exact shell rule, the prefixes of its parts (`shell_rules`, the same allow list as "Always in this
    project") as `Tool(<prefix> *)`; prefixes already among the rules or proposed for an earlier one count as covered.
    In the settings of all projects only prefixes that are not broad there. No prefix → remove. Inexact and invalid
    rules are skipped."""
    seen = set(allow)
    out: list[Cleanup] = []
    for text in allow:
        try:
            rule = parse(text)
        except ValueError:
            continue
        if not is_exact(rule):
            continue
        prefixes = [f"{rule.tool}({p} *)" for p in shell_rules(rule.content or "", rule.tool).prefixes
                    if not is_broad(Rule(rule.tool, f"{p} *"), scope=scope)]
        new = tuple(p for p in dict.fromkeys(prefixes) if p not in seen)
        seen.update(new)
        out.append(Cleanup(text, new, bool(prefixes) and not new))
    return out


# --- writing -------------------------------------------------------------------------------------------------------

def _dump(data: dict) -> str:
    """As Claude Code writes it: indent 2, UTF-8, a newline at the end."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _mtime(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return None
    except OSError as e:
        raise RulesError(t("permissions.error.read_failed", reason=e.strerror or e)) from e


def _replace(src: str, dst: Path) -> None:
    """`os.replace`; on Windows access is denied when another program holds the target file open for a moment →
    retry."""
    for attempt in range(_REPLACE_RETRIES + 1):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == _REPLACE_RETRIES:
                raise
            time.sleep(_REPLACE_PAUSE_S)


def _update(path: Path, change: Callable[[list[str]], list[str] | None]) -> bool:
    """Changes `permissions.allow` on the freshly read file (`change` returns None = no change) and replaces it
    atomically. If the file changed between reading and replacing (Claude Code), one more try from the read on. A
    symbolic link (e.g. dotfiles) stays a link: the write goes to the target file."""
    path = Path(os.path.realpath(path))
    for _attempt in range(2):
        mtime = _mtime(path)
        data, error = _load(path)
        if error is not None:
            raise RulesError(error)
        data = {} if data is None else data
        allow = change(list(data.get("permissions", {}).get("allow", [])))
        if allow is None:
            return False
        data.setdefault("permissions", {})["allow"] = allow
        text = _dump(data)
        tmp: str | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("wb", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp",
                                             delete=False) as f:
                tmp = f.name
                f.write(text.encode("utf-8"))
            if _mtime(path) == mtime:
                _replace(tmp, path)
                return True
            os.unlink(tmp)
        except (OSError, RulesError) as e:
            if tmp is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
            if isinstance(e, RulesError):
                raise
            raise RulesError(t("permissions.error.write_failed", reason=e.strerror or e)) from e
    raise RulesError(t("permissions.error.concurrent"))


def add(path: Path, rule: str) -> bool:
    """Adds a rule at the end of `allow` (creates the folder and the file); False = it already exists."""
    return _update(path, lambda allow: None if rule in allow else [*allow, rule])


def remove(path: Path, rule: str) -> bool:
    """Removes a rule; False = it is not there (nothing is written)."""
    return _update(path, lambda allow: [r for r in allow if r != rule] if rule in allow else None)


def replace(path: Path, changes: Mapping[str, Sequence[str]]) -> None:
    """Cleanup: every rule in `changes` is replaced by its replacements in its place (no duplicates); rules that are
    no longer there are ignored."""
    def change(allow: list[str]) -> list[str] | None:
        if not any(r in changes for r in allow):
            return None
        out: list[str] = []
        for r in allow:
            out += [n for n in changes.get(r, (r,)) if n not in out]
        return out
    _update(path, change)


def exclude_local(ctx: ProjectContext, runner: proc.Runner | None = None) -> str | None:
    """The project's personal settings must not go into a commit: if Git does not ignore them yet, a line in
    `.git/info/exclude` (local, as Claude Code does). Returns a warning for the user — the file is already in the
    repository (`TRACKED`; the exclusion does not help here) or the exclusion failed (`NOT_EXCLUDED`) — otherwise None
    (also without a repository)."""
    if ctx.git_root is None:
        return None
    try:
        rel = local_path(ctx.root).relative_to(ctx.git_root).as_posix()
    except ValueError:
        log.warning("Permissions: project %s is not under the repository root %s.", ctx.root, ctx.git_root)
        return t(NOT_EXCLUDED)
    git = GitRunner(ctx, runner)
    try:
        tracked = git.run(["ls-files", "--error-unmatch", "--", rel], check=False).code
        if tracked == 0:
            return t(TRACKED)
        ignored = git.run(["check-ignore", "-q", "--", rel], check=False).code
        if tracked != 1 or ignored not in (0, 1):       # 128: Git does not work, 127: no Git
            log.warning("Permissions: Git did not check %s (ls-files %s, check-ignore %s).", rel, tracked, ignored)
            return t(NOT_EXCLUDED)
        if ignored == 0:
            return None
        exclude = Path(git.run(["rev-parse", "--git-path", "info/exclude"]).text().strip())
        exclude = exclude if exclude.is_absolute() else Path(ctx.git_root) / exclude
        text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text(text + ("" if not text or text.endswith("\n") else "\n") + rel + "\n", encoding="utf-8")
    except (GitError, OSError):
        log.warning("Permissions: %s could not be added to .git/info/exclude.", rel, exc_info=True)
        return t(NOT_EXCLUDED)
    return None
