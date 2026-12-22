"""PTY sessions (real ConPTY on Windows), argv for WSL, a missing agent and session states."""
import re
import sys

import pytest

from agenticworkspace import i18n
from agenticworkspace.core import env as env_mod
from agenticworkspace.core import proc
from agenticworkspace.core.env import WindowsEnv, WslEnv
from agenticworkspace.terminal import agents, manager
from agenticworkspace.terminal.agents import AgentMissing, Launch
from conftest import wait_until_sync

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="ConPTY je samo v Windows")


@pytest.fixture(autouse=True)
def _manager():
    manager.reset()
    yield
    manager.reset()


_S = list(agents.AGENTS["claude"].status_args)          # state mark (--settings with hooks) right after the program
_SB = [a.encode() for a in agents.AGENTS["claude"].status_args_posix]    # the same in WSL (`printf` instead of `echo`)
_C = list(agents.AGENTS["codex"].status_args)            # Codex notifications (OSC 9) right after the program


def _output(session) -> str:
    return ANSI.sub("", session.read_from(0)[0])


def _start(tmp_path, argv, **kw):
    return manager.get().start(1, "terminal", "test", "Windows", str(tmp_path),
                               Launch(argv, str(tmp_path), {}), **kw)


@windows_only
def test_session_runs_command_in_folder_and_returns_output(tmp_path) -> None:
    s = _start(tmp_path, [sys.executable, "-c", "import os;print('izhod-ok');print(os.getcwd())"])
    wait_until_sync(lambda: not s.active, timeout=20)
    output = _output(s)
    assert "izhod-ok" in output
    assert tmp_path.name in output
    assert (s.state, s.exit_code, s.label) == ("exited", 0, "končana")


@windows_only
def test_resize_and_input_and_ctrl_c(tmp_path) -> None:
    code = ("import os,sys,time\n"
            "print('pripravljen',flush=True)\n"
            "print('vel',os.get_terminal_size().columns,flush=True)\n"
            "try:\n"
            "    print('vnos:'+sys.stdin.readline().strip(),flush=True)\n"
            "    time.sleep(60)\n"
            "except KeyboardInterrupt:\n"
            "    print('prekinjeno',flush=True)\n")
    s = _start(tmp_path, [sys.executable, "-c", code])
    wait_until_sync(lambda: "pripravljen" in _output(s), timeout=20)
    s.resize(40, 77)
    s.write("abc\r")
    wait_until_sync(lambda: "vnos:abc" in _output(s), timeout=20)
    s.interrupt()
    wait_until_sync(lambda: not s.active, timeout=20)
    assert "prekinjeno" in _output(s)
    assert s.pid


@windows_only
def test_nonzero_exit_is_error(tmp_path) -> None:
    s = _start(tmp_path, [sys.executable, "-c", "raise SystemExit(3)"])
    wait_until_sync(lambda: not s.active, timeout=20)
    assert (s.state, s.exit_code, s.label) == ("failed", 3, "napaka")


def test_starting_missing_program_is_error_without_exception(tmp_path) -> None:
    s = _start(tmp_path, ["ta-program-ne-obstaja-xyz"])
    assert s.state == "failed"
    assert s.message and "ni mogoče zagnati" in s.message
    assert "ni mogoče zagnati" in _output(s)


def test_states_are_only_allowed_ones() -> None:
    assert [manager.state_label(x) for x in ("running", "exited", "failed")] == ["teče", "končana", "napaka"]
    for unknown in ("interrupted", "unknown", "", "dela 80 %"):
        assert manager.state_label(unknown) == "seja odprta"


def test_states_in_english() -> None:
    i18n.init("en")
    assert [manager.state_label(x) for x in ("running", "exited", "failed", "interrupted")] == \
        ["running", "ended", "error", "session open"]


class FakePty:
    def __init__(self, argv, **kw) -> None:
        self.pid, self.kw, self.written = 1, kw, []
        self.ended = False

    def read(self):
        import time
        while not self.ended:
            time.sleep(0.01)
        raise EOFError

    def write(self, data):
        self.written.append(data)

    def resize(self, rows, cols):
        self.written.append(("resize", rows, cols))

    def alive(self):
        return not self.ended

    def exit_code(self):
        return None            # the code is unknown

    def terminate(self):
        self.ended = True


def test_unknown_code_is_neutral_session_open(tmp_path) -> None:
    manager.get().use_factory(FakePty)
    s = _start(tmp_path, ["x"])
    assert s.active and s.label == "teče"
    s._pty.ended = True
    wait_until_sync(lambda: not s.active)
    assert s.state == "interrupted" and s.label == "seja odprta"


def test_app_never_writes_to_session_itself(tmp_path) -> None:
    manager.get().use_factory(FakePty)
    s = _start(tmp_path, ["x"])
    s.resize(10, 20)
    assert s._pty.written == [("resize", 10, 20)]        # no automatic input
    s.terminate()


def test_output_offset_and_buffer_limit(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(manager, "MAX_BUFFER", 100)
    manager.get().use_factory(FakePty)
    s = _start(tmp_path, ["x"])
    s._append("a" * 80)
    text, offset = s.read_from(0)
    assert offset == 80 and text == "a" * 80
    s._append("b" * 80)
    new_text, offset2 = s.read_from(offset)
    assert new_text == "b" * 50 and offset2 == 160            # the oldest part is cut, offsets stay absolute
    s.terminate()


# --- WSL / agent -------------------------------------------------------------------------------------------------

def test_wsl_argv_via_wrap_without_mixing_paths() -> None:
    env = WslEnv("Ubuntu")
    cwd = r"\\wsl.localhost\Ubuntu\home\user\moj projekt"
    lp = agents.build_launch("claude", _ToolEnv(env, "/usr/bin/claude"), cwd,
                             'popravi "napako" & ne | brisi', proc.get_runner())
    assert lp.argv[:5] == ["wsl.exe", "-d", "Ubuntu", "--exec", "bash"]
    assert lp.cwd is None                               # the path does not go into the Windows cwd
    assert lp.env["AW_CWD"] == "/home/user/moj projekt"
    import base64
    parsed = base64.b64decode(lp.env["AW_ARGV"]).split(b"\0")[:-1]
    assert parsed == [b"/usr/bin/claude", *_SB, b'popravi "napako" & ne | brisi']
    assert "napako" not in " ".join(lp.argv)             # the task is not part of the shell text
    assert "\\" not in lp.env["AW_CWD"] and "C:" not in lp.env["AW_CWD"]


def test_wsl_shell_is_login_bash() -> None:
    lp = manager.shell_launch(WslEnv("Ubuntu"), r"\\wsl.localhost\Ubuntu\home\user")
    assert lp.argv[:4] == ["wsl.exe", "-d", "Ubuntu", "--exec"]
    import base64
    assert base64.b64decode(lp.env["AW_ARGV"]) == b"bash\0-l\0"
    assert lp.env["AW_CWD"] == "/home/user"


class _ToolEnv:
    """An environment with a known tool path (without running the real wsl.exe)."""

    def __init__(self, inner, path) -> None:
        self._inner, self._path = inner, path
        self.kind, self.label = inner.kind, inner.label

    def which(self, name, runner):
        return self._path

    def wrap(self, *a, **kw):
        return self._inner.wrap(*a, **kw)

    def to_env_path(self, win_path):
        return self._inner.to_env_path(win_path)


def test_missing_claude_gives_clear_message(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(env_mod.shutil, "which", lambda *a, **k: None)
    with pytest.raises(AgentMissing) as exc:
        agents.build_launch("claude", WindowsEnv(), str(tmp_path), "naloga", proc.get_runner())
    message = str(exc.value)
    assert "Claude Code" in message and "Windows" in message and "Namesti" in message


def test_task_is_positional_argument(tmp_path) -> None:
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"")
    env = _ToolEnv(WindowsEnv(), str(exe))
    lp = agents.build_launch("claude", env, str(tmp_path), "  naredi X  ", proc.get_runner())
    assert lp.argv == [str(exe), *_S, "naredi X"]
    assert agents.build_launch("claude", env, str(tmp_path), "  ", proc.get_runner()).argv == [str(exe), *_S]


def test_cmd_wrapper_without_resolution_is_rejected(tmp_path) -> None:
    shim = tmp_path / "claude.cmd"
    shim.write_text("@echo off\r\nnekaj\r\n")
    env = _ToolEnv(WindowsEnv(), str(shim))
    with pytest.raises(AgentMissing):
        agents.build_launch("claude", env, str(tmp_path), "a & b", proc.get_runner())


def test_npm_cmd_wrapper_resolves_to_node(tmp_path) -> None:
    js = tmp_path / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js"
    js.parent.mkdir(parents=True)
    js.write_text("//")
    (tmp_path / "node.exe").write_bytes(b"")
    shim = tmp_path / "claude.cmd"
    shim.write_text('@ECHO off\r\n"%_prog%"  "%dp0%\\node_modules\\@anthropic-ai\\claude-code\\cli.js" %*\r\n')
    lp = agents.build_launch("claude", _ToolEnv(WindowsEnv(), str(shim)), str(tmp_path), "a & b", proc.get_runner())
    assert lp.argv == [str(tmp_path / "node.exe"), str(js), *_S, "a & b"]


def test_codex_task_is_positional_argument(tmp_path) -> None:
    exe = tmp_path / "codex.exe"
    exe.write_bytes(b"")
    env = _ToolEnv(WindowsEnv(), str(exe))
    lp = agents.build_launch("codex", env, str(tmp_path), "  naredi X  ", proc.get_runner())
    assert lp.argv == [str(exe), *_C, "naredi X"]
    assert agents.build_launch("codex", env, str(tmp_path), "", proc.get_runner()).argv == [str(exe), *_C]


def test_missing_codex_gives_clear_message(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(env_mod.shutil, "which", lambda *a, **k: None)
    with pytest.raises(AgentMissing) as exc:
        agents.build_launch("codex", WindowsEnv(), str(tmp_path), "", proc.get_runner())
    message = str(exc.value)
    assert "Codex" in message and "Namesti" in message and "@openai/codex" in message


def test_codex_npm_wrapper_resolves_to_node(tmp_path) -> None:
    """The last line of the real npm wrapper `codex.cmd`: the task never goes through cmd.exe."""
    js = tmp_path / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
    js.parent.mkdir(parents=True)
    js.write_text("//")
    (tmp_path / "node.exe").write_bytes(b"")
    shim = tmp_path / "codex.cmd"
    shim.write_text('@ECHO off\r\nendLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  '
                    '"%dp0%\\node_modules\\@openai\\codex\\bin\\codex.js" %*\r\n')
    env = _ToolEnv(WindowsEnv(), str(shim))
    assert agents.build_launch("codex", env, str(tmp_path), "", proc.get_runner()).argv == \
        [str(tmp_path / "node.exe"), str(js), *_C]
    assert agents.build_launch("codex", env, str(tmp_path), "a & b", proc.get_runner()).argv == \
        [str(tmp_path / "node.exe"), str(js), *_C, "a & b"]


# --- agent state mark: Claude Code hooks at start (they only print the mark) ------------------------------------------

_MARKS = {"Notification": "waiting", "Stop": "finished", "UserPromptSubmit": "prompt"}


def _claude_exe(tmp_path):
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"")
    return exe, _ToolEnv(WindowsEnv(), str(exe))


def test_claude_start_with_hooks(tmp_path, monkeypatch) -> None:
    import json

    from agenticworkspace.terminal import agent_status
    exe, env = _claude_exe(tmp_path)
    argv = agents.build_launch("claude", env, str(tmp_path), "naloga", proc.get_runner()).argv
    assert argv[0] == str(exe) and argv[1] == "--settings" and argv[-1] == "naloga" and len(argv) == 4
    hooks = json.loads(argv[2])["hooks"]
    assert set(hooks) == set(_MARKS)
    assert hooks["Notification"][0]["matcher"] == \
        "permission_prompt|elicitation_dialog|elicitation_url_dialog|agent_needs_input"
    for event, mark in _MARKS.items():
        [group] = hooks[event]
        [hook] = group["hooks"]
        assert hook["type"] == "command"
        assert hook["command"] == r"""echo '{"terminalSequence":"\u001b]777;notify;aw;""" + mark + r"""\u0007"}'"""
        hook_output = json.loads(hook["command"][len("echo '"):-1])         # what echo prints is read by Claude Code
        assert agent_status.StatusParser("claude").feed(hook_output["terminalSequence"]) == \
            [mark]
    _claude_chat(monkeypatch, tmp_path, str(tmp_path))
    resume_argv = agents.build_launch("claude", env, str(tmp_path), "", proc.get_runner(), resume=True).argv
    assert resume_argv == [str(exe), "--settings", argv[2], "--continue"]


def test_hooks_do_not_decide(tmp_path) -> None:
    _, env = _claude_exe(tmp_path)
    settings_json = agents.build_launch("claude", env, str(tmp_path), "", proc.get_runner()).argv[2]
    for key in ("permissionDecision", "decision", "continue", "exit"):
        assert key not in settings_json


def test_wsl_passes_json() -> None:
    import base64
    lp = agents.build_launch("claude", _ToolEnv(WslEnv("Ubuntu"), "/usr/bin/claude"),
                             r"\\wsl.localhost\Ubuntu\home\user", "naloga", proc.get_runner())
    parsed = base64.b64decode(lp.env["AW_ARGV"]).split(b"\0")[:-1]
    assert parsed == [b"/usr/bin/claude", b"--settings", agents.CLAUDE_SETTINGS_JSON_POSIX.encode(), b"naloga"]


def test_hooks_in_wsl_without_escape_interpretation() -> None:
    """In WSL the Claude Code hook may run zsh, whose `echo` turns `\\u001b` into a character (invalid JSON);
    `printf '%s\\n'` does not interpret its argument in any POSIX shell. On Windows `echo` stays (verified live)."""
    import json
    for settings_json, command in ((agents.CLAUDE_SETTINGS_JSON_POSIX, "printf '%s\\n' '"),
                             (agents.CLAUDE_SETTINGS_JSON, "echo '")):
        hooks = [k for groups in json.loads(settings_json)["hooks"].values() for s in groups for k in s["hooks"]]
        assert len(hooks) == 3
        for k in hooks:
            assert k["command"].startswith(command) and k["command"].endswith("'")
            assert "'" not in k["command"][len(command):-1]
            assert json.loads(k["command"][len(command):-1])["terminalSequence"].startswith("\x1b]777;notify;aw;")


_CODEX_NOTICES = ["-c", 'tui.notifications=["agent-turn-complete","approval-requested","plan-mode-prompt",'
                          '"async-question"]',
                    "-c", 'tui.notification_method="osc9"', "-c", 'tui.notification_condition="always"']


def test_codex_start_with_notifications(tmp_path) -> None:
    """Codex prints notifications as OSC 9 (built-in TUI notifications, set only for this session with `-c`)."""
    exe = tmp_path / "codex.exe"
    exe.write_bytes(b"")
    env = _ToolEnv(WindowsEnv(), str(exe))
    assert agents.build_launch("codex", env, str(tmp_path), "naloga", proc.get_runner()).argv == \
        [str(exe), *_CODEX_NOTICES, "naloga"]
    assert agents.build_launch("codex", env, str(tmp_path), "", proc.get_runner(), resume=True).argv == \
        [str(exe), *_CODEX_NOTICES, "resume", "--last"]


def test_default_agent_and_codex_path_in_settings() -> None:
    from agenticworkspace import settings
    default_options = settings.SETTINGS["agent.default"].options
    assert [k for k, _ in default_options] == list(agents.AGENTS)          # the listed options = the agent registry
    assert dict(default_options)["codex"] == "Codex"
    path = settings.SETTINGS["env.codex.path"]
    assert (path.scope, path.area, path.default) == (settings.ENV, "agent", "")


# --- names, rename, safe resize, display place (ARCHITECTURE §18.3) ------------------------------------------------

def _session(tmp_path, kind="terminal", title=None, project=1, **kw):
    manager.get().use_factory(FakePty)
    return manager.get().start(project, kind, title, "Windows", str(tmp_path), Launch(["x"], str(tmp_path), {}), **kw)


def test_sequential_names_of_terminals_and_agents(tmp_path) -> None:
    t1, t2 = _session(tmp_path), _session(tmp_path)
    assert (t1.title, t2.title) == ("Terminal 1", "Terminal 2")
    assert t1.auto_title and t2.auto_title
    a1 = _session(tmp_path, "agent", agent_id="claude", shell_label="Claude Code")
    a2 = _session(tmp_path, "agent", agent_id="claude", shell_label="Claude Code")
    assert (a1.title, a2.title) == ("Claude Code", "Claude Code 2")
    assert _session(tmp_path, "agent", agent_id="claude").title == "Claude Code 3"
    assert _session(tmp_path, project=2).title == "Terminal 1"             # projects are separate
    manager.get().forget(t1.id)                                         # numbers of live sessions do not change
    assert t2.title == "Terminal 2" and _session(tmp_path).title == "Terminal 3"


def test_codex_sequential_names(tmp_path) -> None:
    assert [_session(tmp_path, "agent", agent_id="codex").title for _ in range(2)] == ["Codex", "Codex 2"]


def test_given_name_stays_and_does_not_count_in_sequence(tmp_path) -> None:
    login = _session(tmp_path, title="Prijava v GitHub")
    manual = _session(tmp_path, title="Terminal 7")                          # a caller's name is not automatic
    assert (login.title, login.auto_title, manual.auto_title) == ("Prijava v GitHub", False, False)
    assert _session(tmp_path).title == "Terminal 1"
    assert manager.get().next_title(1, "agent", "Claude Code") == "Claude Code"


def test_rename_saves_name_to_db_and_publishes_state(tmp_path) -> None:
    from sqlmodel import Session as DbSession

    from agenticworkspace import db, events
    from agenticworkspace.models import SessionRecord

    s = _session(tmp_path)
    published: list[str] = []
    unsubscribe = events.subscribe("session.state", lambda session_id: published.append(session_id))
    try:
        assert manager.get().rename(s.id, "  gradnja\x1b[31m\n ") == "gradnja [31m"
        assert published == [s.id]
    finally:
        unsubscribe()
    assert (s.title, s.auto_title) == ("gradnja [31m", False)
    with DbSession(db.init()) as dbs:
        assert dbs.get(SessionRecord, s.id).title == "gradnja [31m"
    assert len(manager.get().rename(s.id, "ž" * 90)) == 40
    assert manager.get().rename(s.id, "   ") == "Terminal 1"            # empty → automatic name
    assert s.auto_title
    with DbSession(db.init()) as dbs:
        assert dbs.get(SessionRecord, s.id).title == "Terminal 1"
    with pytest.raises(KeyError):
        manager.get().rename("ni-take-seje", "x")


def test_rename_empty_on_agent_restores_agent_name(tmp_path) -> None:
    a = _session(tmp_path, "agent", agent_id="claude")
    manager.get().rename(a.id, "moj agent")
    assert manager.get().rename(a.id, "") == "Claude Code"


def test_resize_rejects_too_small_and_repeated(tmp_path) -> None:
    s = _session(tmp_path)
    assert s.size is None
    assert not s.resize(0, 0) and not s.resize(1, 80) and not s.resize(24, 9)
    assert s._pty.written == [] and s.size is None
    assert s.resize(24, 80)
    assert not s.resize(24, 80)                                          # same as last time
    assert s.resize(30, 120)
    assert s._pty.written == [("resize", 24, 80), ("resize", 30, 120)]  # always (rows, cols)
    assert s.size == (30, 120) and s.resize_log == [(24, 80), (30, 120)]
    for cols in range(10, 80):
        s.resize(20, cols)
    assert len(s.resize_log) == 50 and s.resize_log[-1] == (20, 79)
    s.terminate()
    wait_until_sync(lambda: not s.active)
    assert not s.resize(40, 100) and s.size == (20, 79)                  # an ended session accepts no sizes


def test_initial_size_and_display_place(tmp_path) -> None:
    s = _session(tmp_path, shell_label="PowerShell", place="bottom", size=(40, 132))
    assert (s.shell_label, s.place, s.size) == ("PowerShell", "bottom", (40, 132))
    assert (s._pty.kw["rows"], s._pty.kw["cols"]) == (40, 132)
    assert not s.resize(40, 132) and s._pty.written == []
    default_size = _session(tmp_path, size=(0, 0))
    assert default_size.size is None and "rows" not in default_size._pty.kw and default_size.place == "center"


def test_buffer_cut_is_at_line_boundary(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(manager, "MAX_BUFFER", 100)
    s = _session(tmp_path)
    assert s.replay_from() == 0
    cel = "prva vrstica\r\n" * 5 + "\x1b[31mrdece\x1b[0m besedilo\r\n" * 3
    s._append(cel[:70])
    s._append(cel[70:])                                                 # 145 characters → cut
    kept, end = s.read_from(0)
    start = s.replay_from()
    assert start > 145 - 100 // 2 and end == 145
    assert cel[start - 1] == "\n" and kept == cel[start:]
    assert kept.startswith("\x1b[31mrdece")                         # not in the middle of an escape sequence
    assert s.read_from(start)[0] == kept


def _claude_chat(monkeypatch, tmp_path, cwd: str) -> None:
    """A saved Claude Code chat for folder `cwd` (`<CLAUDE_CONFIG_DIR>/projects/<path with "-">/<id>.jsonl`)."""
    config = tmp_path / "claude-config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    folder = config / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd)
    folder.mkdir(parents=True)
    (folder / "a1b2.jsonl").write_text("{}\n")


def test_resume_adds_agent_flag(tmp_path, monkeypatch) -> None:
    """Opening an existing parallel task: the agent continues the last chat in the folder; there is no initial task
    then."""
    _claude_chat(monkeypatch, tmp_path, str(tmp_path))
    for agent_id, flags in (("claude", ["--continue"]), ("codex", ["resume", "--last"])):
        exe = tmp_path / f"{agent_id}.exe"
        exe.write_bytes(b"")
        env = _ToolEnv(WindowsEnv(), str(exe))
        assert agents.build_launch(agent_id, env, str(tmp_path), "", proc.get_runner(), resume=True).argv == \
            [str(exe), *agents.AGENTS[agent_id].status_args, *flags]
        assert agents.build_launch(agent_id, env, str(tmp_path), "naredi X", proc.get_runner(), resume=True).argv == \
            [str(exe), *agents.AGENTS[agent_id].status_args, *flags]


def test_codex_resume_via_npm_wrapper(tmp_path) -> None:
    js = tmp_path / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
    js.parent.mkdir(parents=True)
    js.write_text("//")
    (tmp_path / "node.exe").write_bytes(b"")
    shim = tmp_path / "codex.cmd"
    shim.write_text('@ECHO off\r\n"%_prog%"  "%dp0%\\node_modules\\@openai\\codex\\bin\\codex.js" %*\r\n')
    env = _ToolEnv(WindowsEnv(), str(shim))
    assert agents.build_launch("codex", env, str(tmp_path), "", proc.get_runner(), resume=True).argv == \
        [str(tmp_path / "node.exe"), str(js), *_C, "resume", "--last"]


def test_claude_without_chat_in_folder_starts_new(tmp_path, monkeypatch) -> None:
    """An interactive `claude --continue` without a chat in the folder prints "No conversation found" and exits: so a
    new one."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"")
    env = _ToolEnv(WindowsEnv(), str(exe))
    assert agents.build_launch("claude", env, str(tmp_path), "", proc.get_runner(), resume=True).argv == [str(exe), *_S]
    _claude_chat(monkeypatch, tmp_path, str(tmp_path / "druga"))
    assert agents.build_launch("claude", env, str(tmp_path), "", proc.get_runner(), resume=True).argv == [str(exe), *_S]


class _WslRunner:
    """The reply of the chat check in WSL (code) and a record of the commands."""

    def __init__(self, code: int) -> None:
        self.code, self.calls = code, []

    def run(self, argv, *, cwd=None, env=None, stdin=None, timeout=60):
        self.calls.append(env)
        return proc.Result(argv, self.code)


def test_claude_in_wsl_checks_chat_in_wsl() -> None:
    import base64
    env = _ToolEnv(WslEnv("Ubuntu"), "/usr/bin/claude")
    cwd = r"\\wsl.localhost\Ubuntu\home\user\moj projekt.naloge\prijava"
    for code, expected in ((0, [b"/usr/bin/claude", *_SB, b"--continue"]), (1, [b"/usr/bin/claude", *_SB])):
        runner = _WslRunner(code)
        lp = agents.build_launch("claude", env, cwd, "", runner, resume=True)
        assert base64.b64decode(lp.env["AW_ARGV"]).split(b"\0")[:-1] == expected
        [check] = runner.calls
        argv = base64.b64decode(check["AW_ARGV"]).split(b"\0")[:-1]
        assert argv[-1] == b"-home-user-moj-projekt-naloge-prijava"     # the folder name as Claude writes it in WSL


def test_all_permissions_flag_before_task_and_resume(tmp_path, monkeypatch) -> None:
    _claude_chat(monkeypatch, tmp_path, str(tmp_path))
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"")
    env = _ToolEnv(WindowsEnv(), str(exe))
    flag = "--dangerously-skip-permissions"

    def argv(task: str, **kw) -> list[str]:
        return agents.build_launch("claude", env, str(tmp_path), task, proc.get_runner(), **kw).argv

    assert argv("naredi X", all_permissions=True) == [str(exe), *_S, flag, "naredi X"]
    assert argv("", all_permissions=True, resume=True) == [str(exe), *_S, flag, "--continue"]
    assert flag not in argv("naredi X")


def test_all_permissions_unsupported_agent_does_not_start(tmp_path) -> None:
    """An agent without the option must not quietly start as if it had it."""
    exe = tmp_path / "codex.exe"
    exe.write_bytes(b"")
    with pytest.raises(ValueError):
        agents.build_launch("codex", _ToolEnv(WindowsEnv(), str(exe)), str(tmp_path), "", proc.get_runner(),
                            all_permissions=True)


def test_all_permissions_session_name(tmp_path) -> None:
    """The name says it, also the automatic one after the user clears their own; numbering is separate."""
    kw = {"agent_id": "claude", "all_permissions": True}
    a, b = _session(tmp_path, "agent", **kw), _session(tmp_path, "agent", **kw)
    plain = _session(tmp_path, "agent", agent_id="claude")
    assert (a.title, b.title) == ("Claude Code – vsa dovoljenja", "Claude Code – vsa dovoljenja 2")
    assert (plain.title, plain.all_permissions, a.all_permissions) == ("Claude Code", False, True)
    manager.get().rename(a.id, "moja")
    assert manager.get().rename(a.id, "") == "Claude Code – vsa dovoljenja 3"
