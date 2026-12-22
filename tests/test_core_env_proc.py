import subprocess
import sys
import textwrap

import pytest

from agenticworkspace.core import proc
from agenticworkspace.core.env import WslEnv

_INVALID_STDIN = textwrap.dedent("""
    import ctypes, sys
    from pathlib import Path
    from agenticworkspace import paths
    from agenticworkspace.core import proc
    paths.use(Path(sys.argv[1]))
    ctypes.windll.kernel32.SetStdHandle(-10, ctypes.c_void_p(0x7FFC))   # kot po zaprtem terminalu ConPTY
    r = proc.SystemRunner()
    a = r.run([sys.executable, "-c", "pass"])
    b = r.stream([sys.executable, "-c", "print(1)"], on_line=lambda _l: None)
    c = r.run([sys.executable, "-c", "import sys; sys.exit(sys.stdin.read() != 'x')"], stdin=b"x")
    proc.close_log()
    print(a.code, b.code, c.code, (a.error_text() + b.text()).strip()[:120])
""")


@pytest.mark.skipif(sys.platform != "win32", reason="dedovanje ročajev standardnega vhoda je posebnost Windows")
def test_invalid_app_stdin_does_not_break_commands(tmp_path):
    """After a closed terminal (ConPTY) a windowed application keeps an invalid standard input handle. A child must not
    inherit it, or every command (git, gh) fails with "[WinError 6] The handle is invalid" until a restart."""
    result = subprocess.run([sys.executable, "-c", _INVALID_STDIN, str(tmp_path)], capture_output=True, text=True,
                          timeout=60)
    assert result.stdout.split()[:3] == ["0", "0", "0"], result.stdout + result.stderr


def test_missing_tool_gives_127():
    assert proc.SystemRunner().run(["ni-takega-programa-xyz"]).code == 127


def test_no_shell_input_is_one_argument():
    r = proc.SystemRunner().run([sys.executable, "-c", "import sys;print(sys.argv[1])", "a; echo b & c"])
    assert r.text().strip() == "a; echo b & c"


def test_redact_credentials():
    pred = "https://uporabnik:" + "tajno" + "@github.com/x.git"
    assert "tajno" not in proc.redact(pred)


def test_wsl_paths():
    env = WslEnv("Ubuntu")
    assert env.to_env_path("C:\\a b\\c") == "/mnt/c/a b/c"
    assert env.to_env_path("\\\\wsl.localhost\\Ubuntu\\home\\user") == "/home/user"
    assert env.to_win_path("/home/user").lower().startswith("\\\\wsl")


def test_wsl_wrap_keeps_user_string_out_of_script():
    env = WslEnv("Ubuntu")
    argv, _, environment = env.wrap(["git", "commit", "-m", "'; evil"], "C:\\a b")
    assert all("evil" not in a for a in argv)
    assert "AW_ARGV" in environment
    assert environment["AW_ENV"] == "" and environment["WSLENV"].endswith("AW_ARGV:AW_ENV:AW_CWD")
