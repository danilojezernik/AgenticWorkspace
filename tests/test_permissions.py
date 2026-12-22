"""Permissions in Settings (C1): reading, classifying and writing "allow" rules in the Claude Code files
(`chat/permissions.py`). Tests write only to `tmp_path`; `conftest._data_dir` redirects `CLAUDE_CONFIG_DIR`."""
import json
import os
from pathlib import Path

import pytest

from agenticworkspace.chat import permissions as perms
from agenticworkspace.chat.permissions import Cleanup, Rule, RuleFile
from agenticworkspace.i18n import t
from conftest import EmptyRunner, git_cmd


def _write(path: Path, data, encoding: str = "utf-8") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding=encoding)
    return path


# --- paths ---------------------------------------------------------------------------------------------------------

def test_paths(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    assert perms.user_path() == tmp_path / "cfg" / "settings.json"
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    assert perms.user_path() == Path.home() / ".claude" / "settings.json"
    root = tmp_path / "proj"
    assert perms.local_path(root) == root / ".claude" / "settings.local.json"
    assert perms.shared_path(str(root)) == root / ".claude" / "settings.json"


# --- reading -------------------------------------------------------------------------------------------------------

def test_read_missing(tmp_path) -> None:
    path = tmp_path / "x.json"
    assert perms.read(path) == RuleFile(path, exists=False)


def test_read_valid(tmp_path) -> None:
    path = _write(tmp_path / "s.json", {"permissions": {"allow": ["A"], "deny": ["B"], "ask": ["C"]}})
    got = perms.read(path)
    assert (got.allow, got.deny, got.ask, got.error, got.exists) == (("A",), ("B",), ("C",), None, True)
    empty = perms.read(_write(tmp_path / "t.json", {"model": "x"}))
    assert (empty.allow, empty.deny, empty.ask, empty.error) == ((), (), (), None)


def test_read_bom(tmp_path) -> None:
    path = _write(tmp_path / "s.json", '{"permissions": {"allow": ["A"]}}', encoding="utf-8-sig")
    assert perms.read(path).allow == ("A",)


@pytest.mark.parametrize("content", ["{", "[]", '{"permissions": []}', '{"permissions": {"allow": "A"}}',
                                     '{"permissions": {"allow": ["A", 3]}}'])
def test_read_wrong_shape(tmp_path, content) -> None:
    got = perms.read(_write(tmp_path / "s.json", content))
    assert got.exists is True
    assert got.error is not None
    if content == "{":
        assert "vrstica 1" in got.error


# --- parsing and classification ------------------------------------------------------------------------------------

@pytest.mark.parametrize(("text", "tool", "content", "expected"), [
    ("Bash", "Bash", None, "Bash"),
    (" Bash(npm test:*) ", "Bash", "npm test:*", "Bash(npm test:*)"),
    ("Bash( npm test:* )", "Bash", "npm test:*", "Bash(npm test:*)"),
    ("mcp__claude-artifacts__guide", "mcp__claude-artifacts__guide", None, "mcp__claude-artifacts__guide"),
    (r"PowerShell(.\.venv\Scripts\python.exe -m ruff check .)", "PowerShell",
     r".\.venv\Scripts\python.exe -m ruff check .", r"PowerShell(.\.venv\Scripts\python.exe -m ruff check .)"),
    ("Bash(echo (a))", "Bash", "echo (a)", "Bash(echo (a))"),
])
def test_parse(text, tool, content, expected) -> None:
    rule = perms.parse(text)
    assert rule == Rule(tool, content)
    assert rule.text == expected


@pytest.mark.parametrize(("text", "message"), [
    ("", "Vnesite pravilo"), ("   ", "Vnesite pravilo"),
    ("Bash(", "Orodje ali Orodje\\(vsebina\\)"), ("Bash(a))", "Orodje ali Orodje\\(vsebina\\)"),
    ("1Bash", "Orodje ali Orodje\\(vsebina\\)"), ("Bash x", "Orodje ali Orodje\\(vsebina\\)"),
    ("Bash()", "prazna"), ("Bash(  )", "prazna"),
    ("Bash(a\nb)", "eni vrstici"),
    ("Bash(a(b)", "uravnoteženi"),
])
def test_parse_errors(text, message) -> None:
    with pytest.raises(ValueError, match=message):
        perms.parse(text)


@pytest.mark.parametrize(("text", "exact", "broad"), [
    ("Bash", False, True), ("Bash(*)", False, True), ("Bash(git s*)", False, True),
    ("Bash(git push:*)", False, True), ("Bash(python:*)", False, True),
    ("Bash(npm test:*)", False, False), ("PowerShell(git status *)", False, False),
    ("PowerShell(git status --short)", True, False), ("Bash(rm -rf build)", True, False),
    ("Edit", False, True), ("Read", False, True), ("WebFetch", False, True), ("Read(**)", False, True),
    ("WebFetch(domain:example.com)", False, False), ("mcp__srv__orodje", False, False),
    ("Read(src/**)", False, False),
    # `*` inside a rule is a pattern, not an exact command (security review)
    ("Bash(* --force)", False, True), ("PowerShell(* -Force)", False, True), ("Bash(git * main)", False, True),
    ("PowerShell(Get-ChildItem *.py)", False, True),
    # file and web tools: a path outside the project, home, root, Claude Code settings, all domains
    ("Edit(~/**)", False, True), ("Edit(//c/**)", False, True), ("Write(**/.claude/**)", False, True),
    ("Edit(.claude/**)", False, True), ("Edit(src/.Claude/x.json)", False, True), ("WebFetch(domain:*)", False, True),
    ("Read(../x/**)", False, True), (r"Read(src\..\..\x)", False, True), ("Read(C:/Users/" + "**)", False, True),
    (r"Edit(\\srv\share\**)", False, True), ("Edit(/src/**)", False, False),
    # MCP: the full tool name is one tool, the server name all its tools
    ("mcp__srv", False, True),
])
def test_exact_and_broad(text, exact, broad) -> None:
    rule = perms.parse(text)
    assert perms.is_exact(rule) is exact
    assert perms.is_broad(rule) is broad


@pytest.mark.parametrize(("text", "project", "all_projects"), [
    ("Bash(npm test:*)", False, True), ("Bash(pytest *)", False, True), ("Bash(git log:*)", False, False),
    ("Bash(git commit:*)", False, True), ("PowerShell(git status *)", False, False), ("Bash(cat *)", False, False),
    ("Bash(python -m pytest *)", False, True), ("Bash(npm test)", False, True),
    ("Bash(git status --short)", False, False), ("Bash(cargo clippy:*)", False, True),
    ("Bash(mvn compile *)", False, True),
    (r"PowerShell(.\.venv\Scripts\python.exe -m ruff check .)", False, True),
    ("Bash(ls && npm test)", False, True), ("Bash(git push:*)", True, True), ("Edit(src/**)", False, False),
])
def test_broad_by_scope(text, project, all_projects) -> None:
    """In the settings of all projects a rule that runs each project's code (tests, build, interpreter, hooks on
    `git commit`) is broad too."""
    rule = perms.parse(text)
    assert perms.is_broad(rule) is project
    assert perms.is_broad(rule, scope="local") is project
    assert perms.is_broad(rule, scope="user") is all_projects


@pytest.mark.parametrize(("text", "explanation"), [
    ("Bash(npm test:*)", "Dovoli ukaze Bash, ki se začnejo z »npm test«."),
    ("PowerShell(git status *)", "Dovoli ukaze PowerShell, ki se začnejo z »git status«."),
    ("Bash", "Dovoli vse ukaze Bash."),
    ("Bash(rm -rf build)", "Dovoli le povsem enak ukaz Bash."),
    ("Bash(git s*)", "Dovoli ukaze Bash, ki ustrezajo vzorcu »git s*«."),
    ("Edit", "Dovoli vsa dejanja orodja Edit."),
    ("WebFetch(domain:example.com)", "Dovoli orodje WebFetch za »domain:example.com«."),
    ("mcp__srv__orodje", "Dovoli orodje mcp__srv__orodje."),
    ("mcp__srv", "Dovoli vsa orodja strežnika MCP srv."),
    ("Bash(* --force)", "Dovoli ukaze Bash, ki ustrezajo vzorcu »* --force«."),
])
def test_explain(text, explanation) -> None:
    assert perms.explain(perms.parse(text)) == explanation


def test_explain_all_projects() -> None:
    rule = perms.parse("Bash(npm test:*)")
    assert perms.explain(rule, scope="user") == ("Dovoli ukaze Bash, ki se začnejo z »npm test«. V vsakem projektu "
                                                 "zažene kodo tega projekta.")
    assert perms.explain(perms.parse("Bash(git log:*)"), scope="user") == perms.explain(perms.parse("Bash(git log:*)"))


# --- cleaning up exact rules ---------------------------------------------------------------------------------------

def test_cleanup_plan() -> None:
    ruff = r"PowerShell(.\.venv\Scripts\python.exe -m ruff check .)"
    allow = ["PowerShell(git status --short)", "PowerShell(git status *)", "PowerShell(Remove-Item x)",
             "Bash(npm test:*)", ruff, "PowerShell(Get-ChildItem src | Select-Object Name)", "Bash(git s*)",
             "Bash(", "Edit"]
    assert perms.cleanup_plan(allow) == [
        Cleanup("PowerShell(git status --short)", (), True),
        Cleanup("PowerShell(Remove-Item x)", (), False),
        Cleanup(ruff, (r"PowerShell(.\.venv\Scripts\python.exe -m ruff *)",), False),
        Cleanup("PowerShell(Get-ChildItem src | Select-Object Name)",
                ("PowerShell(Get-ChildItem *)", "PowerShell(Select-Object *)"), False),
    ]


def test_cleanup_plan_without_duplicates() -> None:
    assert perms.cleanup_plan(["Bash(npm test)", "Bash(npm test --watch)"]) == [
        Cleanup("Bash(npm test)", ("Bash(npm test *)",), False),
        Cleanup("Bash(npm test --watch)", (), True),
    ]


def test_cleanup_plan_all_projects() -> None:
    """In the settings of all projects the cleanup does not suggest a prefix that would be broad there."""
    allow = ["Bash(npm test)", "Bash(git status --short)", "Bash(ls src && npm test)", "Bash(* --force)"]
    assert perms.cleanup_plan(allow, scope="user") == [
        Cleanup("Bash(npm test)", (), False),
        Cleanup("Bash(git status --short)", ("Bash(git status *)",), False),
        Cleanup("Bash(ls src && npm test)", ("Bash(ls *)",), False),
    ]


# --- writing -------------------------------------------------------------------------------------------------------

def test_add_keeps_other_keys(tmp_path) -> None:
    rule = r"PowerShell(.\x.exe -m ruff *)"
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"env": {"A": "1"}, "permissions": {"allow": ["X"], "deny": ["Y"],
                                                                   "defaultMode": "auto"}, "model": "m"}, indent=4),
                    encoding="utf-8")
    assert perms.add(path, rule) is True
    text = path.read_text(encoding="utf-8")
    data = json.loads(text)
    assert list(data) == ["env", "permissions", "model"]
    assert list(data["permissions"]) == ["allow", "deny", "defaultMode"]
    assert data["permissions"]["allow"] == ["X", rule]
    assert data["permissions"]["deny"] == ["Y"]
    assert text.startswith('{\n  "env"') and text.endswith("\n")
    assert list(tmp_path.iterdir()) == [path]


def test_add_creates_folder(tmp_path) -> None:
    path = tmp_path / "proj" / ".claude" / "settings.local.json"
    assert perms.add(path, "Bash(npm test:*)") is True
    assert json.loads(path.read_text(encoding="utf-8")) == {"permissions": {"allow": ["Bash(npm test:*)"]}}


def test_add_duplicate(tmp_path) -> None:
    path = tmp_path / "s.json"
    perms.add(path, "Bash(npm test:*)")
    assert perms.add(path, "Bash(npm test:*)") is False
    assert perms.read(path).allow == ("Bash(npm test:*)",)


def test_remove(tmp_path) -> None:
    path = _write(tmp_path / "s.json", {"model": "m", "permissions": {"allow": ["A", "B"], "ask": ["C"]}})
    assert perms.remove(path, "A") is True
    assert json.loads(path.read_text(encoding="utf-8")) == {"model": "m", "permissions": {"allow": ["B"],
                                                                                         "ask": ["C"]}}


def test_remove_missing(tmp_path) -> None:
    path = _write(tmp_path / "s.json", {"permissions": {"allow": ["A"]}})
    before = path.stat().st_mtime_ns
    assert perms.remove(path, "Z") is False
    assert path.stat().st_mtime_ns == before
    assert perms.remove(tmp_path / "ni.json", "Z") is False
    assert not (tmp_path / "ni.json").exists()


def test_write_to_invalid_refuses(tmp_path) -> None:
    path = _write(tmp_path / "s.json", "{")
    with pytest.raises(perms.RulesError, match="neveljaven JSON"):
        perms.add(path, "Bash(npm test:*)")
    assert path.read_text(encoding="utf-8") == "{"


@pytest.mark.parametrize("encoding", ["cp1250", "utf-16"])
def test_encoding_not_utf8(tmp_path, encoding) -> None:
    path = _write(tmp_path / "s.json", '{"permissions": {"allow": ["Bash(echo č)"]}}', encoding=encoding)
    before = path.read_bytes()
    assert perms.read(path).error == "Datoteka ni v kodiranju UTF-8."
    with pytest.raises(perms.RulesError, match="UTF-8"):
        perms.add(path, "Bash(npm test:*)")
    assert path.read_bytes() == before


def test_file_stat_denied(tmp_path, monkeypatch) -> None:
    """`stat` denies access (e.g. an antivirus) → an error for the user, not an OSError exception."""
    path = _write(tmp_path / "s.json", {"permissions": {"allow": []}})
    real = Path.stat

    def stat(self, *args, **kwargs):
        if self == path:
            raise PermissionError(13, "Dostop zavrnjen")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    with pytest.raises(perms.RulesError, match="Dostop zavrnjen"):
        perms.add(path, "Bash(npm test:*)")


def test_symlink_stays(tmp_path) -> None:
    """Settings as a link (dotfiles): the write goes to the target file, the link stays a link."""
    target = _write(tmp_path / "dotfiles" / "settings.json", {"permissions": {"allow": ["A"]}})
    link = tmp_path / "claude" / "settings.json"
    link.parent.mkdir()
    try:
        os.symlink(target, link)
    except OSError:
        pytest.skip("Symbolic links are not available (Windows without the privilege).")
    assert perms.add(link, "Bash(npm test:*)") is True
    assert link.is_symlink()
    assert perms.read(target).allow == ("A", "Bash(npm test:*)")


def test_replace_retries_on_lock(tmp_path, monkeypatch) -> None:
    """Windows: another program holds the target file open for a moment → `os.replace` retries."""
    path = _write(tmp_path / "s.json", {"permissions": {"allow": []}})
    real = os.replace
    calls = []

    def replace(src, dst):
        calls.append(1)
        if len(calls) == 1:
            raise PermissionError(13, "Datoteka je odprta")
        real(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    assert perms.add(path, "Bash(npm test:*)") is True
    assert len(calls) == 2
    assert perms.read(path).allow == ("Bash(npm test:*)",)
    assert list(tmp_path.iterdir()) == [path]


def test_replace_gives_up(tmp_path, monkeypatch) -> None:
    path = _write(tmp_path / "s.json", {"permissions": {"allow": []}})

    def replace(src, dst):
        raise PermissionError(13, "Datoteka je odprta")

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(perms, "_REPLACE_PAUSE_S", 0)
    with pytest.raises(perms.RulesError, match="Datoteka je odprta"):
        perms.add(path, "Bash(npm test:*)")
    assert list(tmp_path.iterdir()) == [path]


def test_replace(tmp_path) -> None:
    path = _write(tmp_path / "s.json", {"permissions": {"allow": ["A", "Bash(npm test)", "B", "Bash(git status)"]}})
    perms.replace(path, {"Bash(npm test)": ["Bash(npm test *)"], "Bash(git status)": ["Bash(npm test *)"],
                         "Z": ["Q"]})
    assert perms.read(path).allow == ("A", "Bash(npm test *)", "B")


def _foreign_write(monkeypatch, path: Path, every_time: bool) -> None:
    """During the write (`_dump`) "Claude Code" changes the file too: adds its rule and moves the modified time."""
    real = perms._dump
    calls = []

    def wrapper(data) -> str:
        if every_time or not calls:
            foreign = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            foreign.setdefault("permissions", {}).setdefault("allow", []).append("Bash(foreign:*)")
            path.write_text(json.dumps(foreign), encoding="utf-8")
            t = path.stat().st_mtime_ns + 10 ** 9 * (len(calls) + 1)
            os.utime(path, ns=(t, t))
        calls.append(1)
        return real(data)

    monkeypatch.setattr(perms, "_dump", wrapper)


def test_concurrent_write_keeps_foreign_rule(tmp_path, monkeypatch) -> None:
    path = _write(tmp_path / "s.json", {"permissions": {"allow": ["A"]}})
    _foreign_write(monkeypatch, path, every_time=False)
    assert perms.add(path, "Bash(npm test:*)") is True
    assert perms.read(path).allow == ("A", "Bash(foreign:*)", "Bash(npm test:*)")


def test_concurrent_write_twice_gives_up(tmp_path, monkeypatch) -> None:
    path = _write(tmp_path / "s.json", {"permissions": {"allow": []}})
    _foreign_write(monkeypatch, path, every_time=True)
    with pytest.raises(perms.RulesError, match="drug program"):
        perms.add(path, "Bash(npm test:*)")
    assert "Bash(npm test:*)" not in perms.read(path).allow
    assert list(tmp_path.iterdir()) == [path]


# --- excluding from Git --------------------------------------------------------------------------------------------

@pytest.fixture
def no_global_excludes(tmp_path, monkeypatch):
    """Git does not read the user's global exclude file (`~/.config/git/ignore`; Claude Code writes
    `**/.claude/settings.local.json` into it) — otherwise the path is already ignored and exclude stays empty."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


def _exclude(ctx) -> str:
    return (Path(ctx.git_root) / ".git" / "info" / "exclude").read_text(encoding="utf-8")


def test_exclude_local_settings(git_project, no_global_excludes) -> None:
    assert perms.exclude_local(git_project) is None
    assert ".claude/settings.local.json" in _exclude(git_project).splitlines()
    assert perms.exclude_local(git_project) is None
    assert _exclude(git_project).splitlines().count(".claude/settings.local.json") == 1


def test_exclude_tracked_warns(git_project, no_global_excludes) -> None:
    """The file is already in the repository: an exclude entry does not help — a warning for the user."""
    root = Path(git_project.root)
    _write(perms.local_path(root), {"permissions": {"allow": []}})
    git_cmd(root, "add", "-f", ".claude/settings.local.json")
    git_cmd(root, "commit", "-qm", "nastavitve")
    before = _exclude(git_project)
    assert perms.exclude_local(git_project) == t(perms.TRACKED)
    assert _exclude(git_project) == before


def test_exclude_project_outside_repository(git_project, tmp_path) -> None:
    """The repository root is not above the project (e.g. a path written differently) → a warning, not an exception."""
    import dataclasses
    ctx = dataclasses.replace(git_project, git_root=str(tmp_path / "drugje"))
    assert perms.exclude_local(ctx) == t(perms.NOT_EXCLUDED)


def test_exclude_git_not_working(git_project) -> None:
    """Git is unreachable (code 127) → a warning; not "already ignored"."""
    before = _exclude(git_project)
    assert perms.exclude_local(git_project, EmptyRunner()) == t(perms.NOT_EXCLUDED)
    assert _exclude(git_project) == before


def test_exclude_does_not_duplicate_gitignore(git_project, no_global_excludes) -> None:
    before = _exclude(git_project)
    (Path(git_project.root) / ".gitignore").write_text(".claude/settings.local.json\n", encoding="utf-8")
    perms.exclude_local(git_project)
    assert _exclude(git_project) == before


def test_exclude_repository_subfolder(tmp_path, real_git, no_global_excludes) -> None:
    from agenticworkspace.projects import service
    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    git_cmd(repo, "init", "-q", "-b", "main")
    ctx = service.open_project(str(repo / "app"))
    assert Path(ctx.git_root) == repo
    perms.exclude_local(ctx)
    assert "app/.claude/settings.local.json" in _exclude(ctx).splitlines()


def test_exclude_without_repository(tmp_path, real_git) -> None:
    from agenticworkspace.projects import service
    (tmp_path / "p").mkdir()
    ctx = service.open_project(str(tmp_path / "p"))
    assert perms.exclude_local(ctx) is None
    assert not (tmp_path / "p" / ".git").exists()
