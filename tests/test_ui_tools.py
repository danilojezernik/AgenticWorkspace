from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.core import env, proc, tools


class FakeRunner:
    def run(self, argv, **kw):
        if argv and argv[0].endswith("git.exe"):
            return proc.Result(argv, 0, b"git version 2.45.1.windows.1\n")
        return proc.Result(argv, 127)

    def stream(self, argv, **kw):
        return self.run(argv)


def _setup(monkeypatch, found: bool) -> None:
    monkeypatch.setattr(env.shutil, "which", lambda n: "C:\\Git\\git.exe" if found and n == "git" else None)
    monkeypatch.setattr(tools, "list_wsl_distros", lambda r: [])
    proc.use(FakeRunner())


async def test_tools_found_and_missing(user: User, monkeypatch) -> None:
    _setup(monkeypatch, True)
    await user.open("/tools")
    await user.should_see("Dosegljivo")
    await user.should_see("2.45.1")
    await user.should_see("Ni dosegljivo")
    await user.should_see("uradnih navodilih", retries=100)


def test_codex_is_an_optional_tool(monkeypatch) -> None:
    """Codex is in the agent registry: detection shows it in both environments (nothing is missing without it —
    optional)."""
    monkeypatch.setattr(env.shutil, "which", lambda n: "C:\\orodja\\codex.exe" if n == "codex" else None)

    class Runner(FakeRunner):
        def run(self, argv, **kw):
            return proc.Result(argv, 0, b"codex-cli 0.159.0\n") if "codex" in argv[0] else proc.Result(argv, 127)

    found = {t.id: t for t in tools.detect(env.WindowsEnv(), Runner())}
    assert (found["codex"].found, found["codex"].version, found["codex"].optional) == (True, "0.159.0", True)
    assert "Codex" in found["claude"].problem                  # without Claude Code the agent can still run
    v_wsl = {t.id: t for t in tools.detect(env.WslEnv("Ubuntu"), FakeRunner())}
    assert not v_wsl["codex"].found and v_wsl["codex"].optional and "@openai/codex" in v_wsl["codex"].hint


async def test_continue_sets_first_run(user: User, monkeypatch) -> None:
    _setup(monkeypatch, False)
    await user.open("/tools")
    await user.should_see("Nadaljuj na začetni zaslon")
    user.find("Nadaljuj na začetni zaslon").click()
    assert settings.get("app.first_run_done") is True
