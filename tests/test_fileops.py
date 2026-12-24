"""File operations of a project (tree menu): names, `.git` protection, creating, renaming, copying, moving, deleting.
All on temporary folders; WSL commands are only recorded."""
from __future__ import annotations

import base64
import dataclasses
import os
import pathlib
import stat
import sys
import types

import pytest

from agenticworkspace.core import proc
from agenticworkspace.core.env import WslEnv
from agenticworkspace.projects import fileops, service
from agenticworkspace.projects.fileops import NEW_KINDS, Clip, FileOpError, NameConflict, SourceMissing

BAD_CHARS = 'Ime ne sme vsebovati znakov < > : " \\ | ? *'
BAD_END = "Ime se ne sme končati s piko ali presledkom."
KINDS = {k.key: k for k in NEW_KINDS}


@pytest.fixture
def ctx(tmp_path):
    root = tmp_path / "P"
    (root / "mapa").mkdir(parents=True)
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    return service.open_project(str(root))


@pytest.mark.parametrize(("name", "error"), [
    ("", "Vnesite ime."), ("   ", "Vnesite ime."), ("a:b", BAD_CHARS), ('a"b', BAD_CHARS), ("a\x01b", BAD_CHARS),
    ("a/b", "Ime ne sme vsebovati »/«."), ("Nul.txt", "»Nul.txt« je rezervirano ime v Windows."),
    ("COM9", "»COM9« je rezervirano ime v Windows."), ("lpt1.log", "»lpt1.log« je rezervirano ime v Windows."),
    ("a.", BAD_END), ("a ", BAD_END), ("..", "Neveljavno ime."), (".", "Neveljavno ime."),
    (".git", "Mapa .git je zaščitena."), ("readme.md", None), ("čšž mapa", None), ("COM10", None),
    (".gitignore", None),
    ("CONIN$", "»CONIN$« je rezervirano ime v Windows."),
    ("conout$.txt", "»conout$.txt« je rezervirano ime v Windows."),
    ("COM¹", "»COM¹« je rezervirano ime v Windows."), ("LPT³.log", "»LPT³.log« je rezervirano ime v Windows."),
    ("CON .txt", "»CON .txt« je rezervirano ime v Windows."), ("COM⁴", None),
])
def test_validate_name(name, error) -> None:
    assert fileops.validate_name(name) == error


@pytest.mark.parametrize(("name", "error"), [
    ("a/b/c.py", None), ("a//b", "Neveljavno ime."), ("/a", "Neveljavno ime."), ("a/../b", "Neveljavno ime."),
    (".git/x", "Mapa .git je zaščitena."), ("a/con", "»con« je rezervirano ime v Windows."), ("a/b.", BAD_END),
])
def test_validate_name_with_slash(name, error) -> None:
    assert fileops.validate_name(name, allow_slash=True) == error


def test_is_protected_under_remap() -> None:
    assert fileops.is_protected(".git") and fileops.is_protected(".git/hooks") and fileops.is_protected(".GIT")
    assert fileops.is_protected("sub/.git/config")
    assert not fileops.is_protected("a/.gitignore") and not fileops.is_protected("")
    assert fileops.under("a/b", "a") and fileops.under("a", "a") and fileops.under("x", "")
    assert not fileops.under("ab", "a")
    assert fileops.remap("a/b/c.txt", "a/b", "x") == "x/c.txt"
    assert fileops.remap("a/b", "a/b", "x") == "x"
    assert fileops.remap("ab/c", "a", "x") == "ab/c"


def test_target_dir_and_paths(ctx) -> None:
    assert fileops.target_dir("a/b.txt", False) == "a"
    assert fileops.target_dir("b.txt", False) == ""
    assert fileops.target_dir("a", True) == "a"
    assert fileops.project_path("") == "." and fileops.project_path("a/b.txt") == "a/b.txt"
    assert fileops.abs_path(ctx, "a/b.txt") == str(ctx.root / "a" / "b.txt")
    assert fileops.abs_path(ctx, "") == str(ctx.root)
    assert fileops.split_name("a.tar.gz", False) == ("a.tar", ".gz")
    assert fileops.split_name("m.d", True) == ("m.d", "")
    assert fileops.split_name(".env", False) == (".env", "")
    assert fileops.exists_message("x.py") == "»x.py« že obstaja."


def test_new_kinds_order_and_titles() -> None:
    assert [k.key for k in NEW_KINDS] == ["file", "dir", "py", "pkg", "js", "ts", "vue", "html", "css", "md"]
    assert KINDS["py"].label == "Python datoteka" and KINDS["py"].title == "Nova Python datoteka"
    assert KINDS["pkg"].title == "Nov Python paket" and KINDS["pkg"].is_dir and KINDS["pkg"].ext == ""
    assert KINDS["vue"].ext == ".vue" and KINDS["dir"].is_dir


def test_create_all_kinds(ctx) -> None:
    for kind in NEW_KINDS:
        rel = fileops.create(ctx, "mapa", f"x{kind.key}", kind)
        assert rel == f"mapa/x{kind.key}{kind.ext}"
        path = ctx.root / rel
        assert path.is_dir() if kind.is_dir else path.is_file()
    assert (ctx.root / "mapa" / "xpkg" / "__init__.py").stat().st_size == 0
    assert (ctx.root / "mapa" / "xpy.py").read_bytes() == b""
    vue = (ctx.root / "mapa" / "xvue.vue").read_text(encoding="utf-8")
    assert vue == '<script setup lang="ts">\n</script>\n\n<template>\n</template>\n'
    html = (ctx.root / "mapa" / "xhtml.html").read_text(encoding="utf-8")
    assert html.startswith("<!doctype html>\n") and '<html lang="sl">' in html and "<title>xhtml</title>" in html


def test_create_html_escapes_title(ctx) -> None:
    fileops.create(ctx, "", "a&b", KINDS["html"])
    assert "<title>a&amp;b</title>" in (ctx.root / "a&b.html").read_text(encoding="utf-8")


def test_create_with_intermediate_folders_and_diacritics(ctx) -> None:
    rel = fileops.create(ctx, "", "Nova mapa/čšž", KINDS["py"])
    assert rel == "Nova mapa/čšž.py" and (ctx.root / "Nova mapa" / "čšž.py").is_file()


def test_create_already_exists_and_protection(ctx) -> None:
    fileops.create(ctx, "", "x", KINDS["py"])
    with pytest.raises(FileOpError, match="^»x.py« že obstaja.$"):
        fileops.create(ctx, "", "x", KINDS["py"])
    with pytest.raises(FileOpError, match="^»mapa« že obstaja.$"):
        fileops.create(ctx, "", "mapa", KINDS["dir"])
    with pytest.raises(FileOpError, match="^Mapa .git je zaščitena.$"):
        fileops.create(ctx, ".git", "x", KINDS["file"])
    with pytest.raises(FileOpError, match="^Neveljavno ime.$"):
        fileops.create(ctx, "", "a//b", KINDS["file"])
    assert fileops.create(ctx, "", "Y.PY", KINDS["py"]) == "Y.PY"


def test_create_outside_project(ctx) -> None:
    with pytest.raises(ValueError):
        fileops.create(ctx, "..", "x", KINDS["file"])


def test_create_reserved_name_with_extension(ctx) -> None:
    # a name without extension is checked by the part before the first dot,
    # so `aux` → `aux.py` is rejected before the extension is added
    with pytest.raises(FileOpError, match=r"^»aux« je rezervirano ime v Windows\.$"):
        fileops.create(ctx, "", "aux", KINDS["py"])
    assert not (ctx.root / "aux.py").exists()


def _target_appears_meanwhile(monkeypatch, target) -> None:
    """The "name is free" check passes, but the target appears as a folder meanwhile (TOCTOU)."""
    target.mkdir()
    real = fileops._exists
    monkeypatch.setattr(fileops, "_exists", lambda p: False if p == target else real(p))


@pytest.mark.parametrize("mode", ["copy", "cut"])
def test_paste_target_appearing_meanwhile_is_not_entered(ctx, monkeypatch, mode) -> None:
    _target_appears_meanwhile(monkeypatch, ctx.root / "mapa" / "a.txt")
    with pytest.raises(NameConflict):
        fileops.paste(ctx, Clip("a.txt", False, mode), "mapa")
    assert not (ctx.root / "mapa" / "a.txt" / "a.txt").exists()
    assert (ctx.root / "a.txt").read_text(encoding="utf-8") == "a\n"


def test_paste_folder_target_appears_meanwhile(ctx, monkeypatch) -> None:
    (ctx.root / "izvor").mkdir()
    (ctx.root / "izvor" / "x.txt").write_text("x", encoding="utf-8")
    _target_appears_meanwhile(monkeypatch, ctx.root / "mapa" / "izvor")
    for mode in ("copy", "cut"):
        with pytest.raises(NameConflict):
            fileops.paste(ctx, Clip("izvor", True, mode), "mapa")
    assert not (ctx.root / "mapa" / "izvor" / "izvor").exists()
    assert (ctx.root / "izvor" / "x.txt").is_file()


def test_create_line_endings_from_editorconfig(ctx) -> None:
    fileops.create(ctx, "", "lf", KINDS["html"])
    assert b"\r" not in (ctx.root / "lf.html").read_bytes()
    (ctx.root / ".editorconfig").write_text("root = true\n[*]\nend_of_line = crlf\n", encoding="utf-8")
    fileops.create(ctx, "", "crlf", KINDS["html"])
    data = (ctx.root / "crlf.html").read_bytes()
    assert b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")


# --- Task 2: rename, clipboard, copy and move -----------------------------------------------------------------------
class Recorder:
    """A Runner that only records commands (WSL environment) and returns a preset result."""

    def __init__(self, code: int = 0, stderr: bytes = b"") -> None:
        self.calls: list[tuple[list[str], dict]] = []
        self.code, self.stderr = code, stderr

    def run(self, argv, *, env=None, **_kw):
        self.calls.append((list(argv), dict(env or {})))
        return proc.Result(argv, self.code, b"", self.stderr)

    def argv(self, i: int = -1) -> list[bytes]:
        return base64.b64decode(self.calls[i][1]["AW_ARGV"]).split(b"\0")[:-1]


def _wsl(ctx):
    return dataclasses.replace(ctx, env=WslEnv("Ubuntu"))


def _env_path(ctx, rel: str) -> bytes:
    return WslEnv("Ubuntu").to_env_path(str(ctx.root.joinpath(*rel.split("/")))).encode("utf-8")


def test_rename_files_folders_and_letter_case(ctx) -> None:
    assert fileops.rename(ctx, "a.txt", "b.txt") == "b.txt"
    assert (ctx.root / "b.txt").read_text(encoding="utf-8") == "a\n" and not (ctx.root / "a.txt").exists()
    (ctx.root / "mapa" / "x.txt").write_text("x", encoding="utf-8")
    assert fileops.rename(ctx, "mapa", "nova") == "nova"
    assert (ctx.root / "nova" / "x.txt").is_file()
    (ctx.root / "readme.md").write_text("r", encoding="utf-8")
    assert fileops.rename(ctx, "readme.md", "README.md") == "README.md"
    assert "README.md" in os.listdir(ctx.root) and "readme.md" not in os.listdir(ctx.root)
    assert not any(n.endswith(".aw-rename") for n in os.listdir(ctx.root))
    assert fileops.rename(ctx, "nova/x.txt", "x.txt") == "nova/x.txt"


def test_rename_problems(ctx) -> None:
    (ctx.root / "b.txt").write_text("b", encoding="utf-8")
    assert fileops.rename_problem(ctx, "", "x") == "Korena projekta ni mogoče preimenovati."
    assert fileops.rename_problem(ctx, ".git", "x") == "Mapa .git je zaščitena."
    assert fileops.rename_problem(ctx, "a.txt", "b.txt") == "»b.txt« že obstaja."
    assert fileops.rename_problem(ctx, "a.txt", "x/y") == "Ime ne sme vsebovati »/«."
    assert fileops.rename_problem(ctx, "z.txt", "y.txt") == "»z.txt« ne obstaja več."
    assert fileops.rename_problem(ctx, "a.txt", "A.TXT") is None
    with pytest.raises(FileOpError, match="že obstaja"):
        fileops.rename(ctx, "a.txt", "b.txt")


def test_paste_copy_and_name_suggestion(ctx) -> None:
    copy = Clip("a.txt", False, "copy")
    with pytest.raises(NameConflict) as error:
        fileops.paste(ctx, copy, "")
    assert error.value.suggestion == "a-kopija.txt" and str(error.value) == "»a.txt« že obstaja."
    (ctx.root / "a-kopija.txt").write_text("", encoding="utf-8")
    assert fileops.suggest_copy_name(ctx, "", "a.txt", False) == "a-kopija-2.txt"
    assert fileops.paste(ctx, copy, "", name="a-kopija-2.txt") == "a-kopija-2.txt"
    assert (ctx.root / "a-kopija-2.txt").read_text(encoding="utf-8") == "a\n"
    assert (ctx.root / "a.txt").exists()
    (ctx.root / "m" / "pod").mkdir(parents=True)
    (ctx.root / "m" / "pod" / "x.txt").write_text("x", encoding="utf-8")
    assert fileops.suggest_copy_name(ctx, "", "m", True) == "m-kopija"
    assert fileops.paste(ctx, Clip("m", True, "copy"), "mapa") == "mapa/m"
    assert (ctx.root / "mapa" / "m" / "pod" / "x.txt").read_text(encoding="utf-8") == "x"
    with pytest.raises(FileOpError, match="^Ime ne sme vsebovati »/«.$"):
        fileops.paste(ctx, copy, "", name="x/y.txt")


def test_paste_cut_moves_and_same_folder_is_unchanged(ctx) -> None:
    assert fileops.paste(ctx, Clip("a.txt", False, "cut"), "mapa") == "mapa/a.txt"
    assert (ctx.root / "mapa" / "a.txt").is_file() and not (ctx.root / "a.txt").exists()
    assert fileops.paste(ctx, Clip("mapa/a.txt", False, "cut"), "mapa") is None
    assert (ctx.root / "mapa" / "a.txt").is_file()


def test_paste_into_itself_rejected_and_missing_source(ctx) -> None:
    (ctx.root / "mapa" / "pod").mkdir()
    with pytest.raises(FileOpError, match="^Mape ni mogoče premakniti vase.$"):
        fileops.paste(ctx, Clip("mapa", True, "cut"), "mapa/pod")
    with pytest.raises(FileOpError, match="^Mape ni mogoče kopirati vase.$"):
        fileops.paste(ctx, Clip("mapa", True, "copy"), "mapa")
    with pytest.raises(SourceMissing, match="^»z.txt« ne obstaja več.$"):
        fileops.paste(ctx, Clip("z.txt", False, "copy"), "mapa")
    with pytest.raises(FileOpError, match="^Mapa .git je zaščitena.$"):
        fileops.paste(ctx, Clip("a.txt", False, "copy"), ".git")
    with pytest.raises(FileOpError, match="^Mapa »ni« ne obstaja več.$"):
        fileops.paste(ctx, Clip("a.txt", False, "copy"), "ni")


def test_wsl_copy_and_move_with_commands(ctx) -> None:
    (ctx.root / "Nova mapa").mkdir()
    (ctx.root / "čšž").mkdir()
    snem = Recorder()
    proc.use(snem)
    wsl = _wsl(ctx)
    assert fileops.paste(wsl, Clip("Nova mapa", True, "copy"), "čšž") == "čšž/Nova mapa"
    # -T: a target that appeared as a folder meanwhile is not a folder to insert into;
    # -n: does not overwrite an item that appeared meanwhile
    assert snem.argv() == [b"cp", b"-a", b"-T", b"-n", b"--", _env_path(ctx, "Nova mapa"),
                           _env_path(ctx, "čšž/Nova mapa")]
    assert _env_path(ctx, "čšž/Nova mapa").startswith(b"/mnt/")
    assert snem.calls[-1][0][:4] == ["wsl.exe", "-d", "Ubuntu", "--exec"]
    fileops.paste(wsl, Clip("a.txt", False, "cut"), "mapa")
    assert snem.argv() == [b"mv", b"-T", b"-n", b"--", _env_path(ctx, "a.txt"), _env_path(ctx, "mapa/a.txt")]
    proc.use(Recorder(code=1, stderr=b"ne gre\n"))
    with pytest.raises(OSError, match="^ne gre$"):
        fileops.paste(wsl, Clip("a.txt", False, "copy"), "mapa")


# --- Task 3: delete ---------------------------------------------------------------------------------------------------
def test_delete_permanently_and_root(ctx) -> None:
    (ctx.root / "mapa" / "pod").mkdir()
    (ctx.root / "mapa" / "pod" / "x.txt").write_text("x", encoding="utf-8")
    fileops.delete(ctx, "mapa", permanent=True)
    assert not (ctx.root / "mapa").exists()
    fileops.delete(ctx, "a.txt", permanent=True)
    assert not (ctx.root / "a.txt").exists()
    with pytest.raises(FileOpError, match="^Korena projekta ni mogoče izbrisati.$"):
        fileops.delete(ctx, "", permanent=True)
    with pytest.raises(FileOpError, match="^Mapa .git je zaščitena.$"):
        fileops.delete(ctx, ".git", permanent=True)
    with pytest.raises(SourceMissing, match="^»z.txt« ne obstaja več.$"):
        fileops.delete(ctx, "z.txt", permanent=True)


def test_delete_permanently_read_only_file(ctx) -> None:
    (ctx.root / "mapa" / "ro.txt").write_text("x", encoding="utf-8")
    os.chmod(ctx.root / "mapa" / "ro.txt", stat.S_IREAD)
    (ctx.root / "ro.txt").write_text("x", encoding="utf-8")
    os.chmod(ctx.root / "ro.txt", stat.S_IREAD)
    fileops.delete(ctx, "mapa", permanent=True)
    fileops.delete(ctx, "ro.txt", permanent=True)
    assert not (ctx.root / "mapa").exists() and not (ctx.root / "ro.txt").exists()


def _junction(target, link) -> None:
    import _winapi
    _winapi.CreateJunction(str(target), str(link))


@pytest.mark.skipif(sys.platform != "win32", reason="stičišče NTFS")
def test_delete_junction_without_path_is_junction(ctx, monkeypatch) -> None:
    (ctx.root / "mapa" / "x.txt").write_text("x", encoding="utf-8")
    _junction(ctx.root / "mapa", ctx.root / "spoj")
    monkeypatch.delattr(pathlib.Path, "is_junction", raising=False)        # Python 3.11
    fileops.delete(ctx, "spoj", permanent=True)
    assert not os.path.lexists(ctx.root / "spoj")
    assert (ctx.root / "mapa" / "x.txt").is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="stičišče NTFS")
def test_link_out_of_project_rename_and_delete(ctx, tmp_path, monkeypatch) -> None:
    outside = tmp_path / "zunaj"
    outside.mkdir()
    (outside / "x.txt").write_text("x", encoding="utf-8")
    _junction(outside, ctx.root / "spoj")
    with pytest.raises(ValueError):                  # through a link to the outside stays rejected
        fileops.rename(ctx, "spoj/x.txt", "y.txt")
    assert fileops.count_files(ctx, "spoj") == 0
    assert fileops.abs_path(ctx, "spoj") == str(ctx.root / "spoj")
    assert fileops.rename(ctx, "spoj", "povezava") == "povezava"
    monkeypatch.setattr(fileops.win_trash, "send", lambda _p: pytest.fail("povezava ne gre v Koš"))
    fileops.delete(ctx, "povezava", permanent=False)
    assert not os.path.lexists(ctx.root / "povezava")
    assert (outside / "x.txt").read_text(encoding="utf-8") == "x"


def test_delete_to_recycle_bin_calls_send(ctx, monkeypatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(fileops.win_trash, "send", sent.append)
    fileops.delete(ctx, "a.txt", permanent=False)
    assert sent == [str(ctx.root / "a.txt")]
    assert (ctx.root / "a.txt").exists()          # the fake Recycle Bin moves nothing


def test_trash_available(ctx, monkeypatch) -> None:
    monkeypatch.setattr(fileops.win_trash, "available", lambda path: path == str(ctx.root / "a.txt"))
    assert fileops.trash_available(ctx, "a.txt") is True
    assert fileops.trash_available(ctx, "mapa") is False
    wsl = dataclasses.replace(ctx, root=fileops.Path("\\\\wsl.localhost\\Ubuntu\\home\\x"))
    assert fileops.is_wsl_path(wsl) is True and fileops.is_wsl_path(ctx) is False
    assert fileops.trash_available(wsl, "a.txt") is False


def test_count_files_limit(ctx) -> None:
    for i in range(5):
        pod = ctx.root / "mapa" / f"p{i % 2}"
        pod.mkdir(exist_ok=True)
        (pod / f"{i}.txt").write_text("", encoding="utf-8")
    assert fileops.count_files(ctx, "mapa") == 5
    assert fileops.count_files(ctx, "mapa", limit=3) == 4


def test_wsl_delete_with_rm(ctx) -> None:
    snem = Recorder()
    proc.use(snem)
    fileops.delete(_wsl(ctx), "mapa", permanent=True)
    assert snem.argv() == [b"rm", b"-rf", b"--", _env_path(ctx, "mapa")]
    assert (ctx.root / "mapa").exists()           # recorded, not run


def test_reveal_opens_explorer_with_item_selected(ctx, monkeypatch) -> None:
    """"Show in Explorer": `explorer.exe /select,"path"` (path in quotes: spaces and commas in the name; `"` is not
    allowed in a Windows path). The project root is selected in its parent folder."""
    commands: list[object] = []
    # only `subprocess` in fileops (not the global `subprocess.Popen`, which other threads use too)
    monkeypatch.setattr(fileops, "subprocess", types.SimpleNamespace(Popen=lambda cmd, **_: commands.append(cmd)))
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    exe = r'"C:\Windows\explorer.exe"'
    (ctx.root / "mapa" / "z presledkom, vejica.txt").write_text("", encoding="utf-8")
    fileops.reveal(ctx, "mapa/z presledkom, vejica.txt")
    fileops.reveal(ctx, "mapa")
    fileops.reveal(ctx, "")
    assert commands == [f'{exe} /select,"{ctx.root / "mapa" / "z presledkom, vejica.txt"}"',
                     f'{exe} /select,"{ctx.root / "mapa"}"',
                     f'{exe} /select,"{ctx.root}"']


def test_reveal_missing_or_outside_project(ctx, monkeypatch) -> None:
    commands: list[object] = []
    monkeypatch.setattr(fileops, "subprocess", types.SimpleNamespace(Popen=lambda cmd, **_: commands.append(cmd)))
    with pytest.raises(SourceMissing, match="»ni.txt« ne obstaja več."):
        fileops.reveal(ctx, "ni.txt")
    with pytest.raises(ValueError):
        fileops.reveal(ctx, "../zunaj.txt")
    assert commands == []


def test_reveal_path_selects_any_local_item(monkeypatch) -> None:
    """An item outside a project (a link in a chat reply): the same Explorer command — the item is shown, never opened
    or run."""
    commands: list[object] = []
    monkeypatch.setattr(fileops, "subprocess", types.SimpleNamespace(Popen=lambda cmd, **_: commands.append(cmd)))
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    exe = r'"C:\Windows\explorer.exe"'
    fileops.reveal_path(r"C:\Users\ana\poročilo, v2.pdf")
    fileops.reveal_path("D:\\")
    assert commands == [rf'{exe} /select,"C:\Users\ana\poročilo, v2.pdf"', f'{exe} /select,"D:"']
    with pytest.raises(fileops.FileOpError):
        fileops.reveal_path('C:\\a"b')
    assert len(commands) == 2
