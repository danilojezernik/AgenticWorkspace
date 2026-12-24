"""Paths a chat reply mentions (`chat.links`): the form that is accepted, the check on disk, and what never touches the
disk or the network."""
import os
import stat
import types

import pytest

from agenticworkspace.chat import links
from agenticworkspace.chat.links import Target

CWD = r"C:\P"


@pytest.mark.parametrize(("raw", "path", "line"), [
    ("src/app.py", r"C:\P\src\app.py", None),
    (r"src\app.py:12", r"C:\P\src\app.py", 12),
    ("src/app.py:12:3", r"C:\P\src\app.py", 12),
    ("src/app.py#L12", r"C:\P\src\app.py", 12),
    ("src/app.py#L12-L20", r"C:\P\src\app.py", 12),
    ("src/app.py:12-20", r"C:\P\src\app.py", 12),
    ("  README.md  ", r"C:\P\README.md", None),
    ("mapa z presledkom/a, b.txt", r"C:\P\mapa z presledkom\a, b.txt", None),
    ("../sosed/a.txt", r"C:\sosed\a.txt", None),
    (r"C:\Users\x\a.txt", r"C:\Users\x\a.txt", None),
    ("c:/Users/x/a.txt:7", r"c:\Users\x\a.txt", 7),
    ("/c/Users/x/a.txt", r"C:\Users\x\a.txt", None),
    ("file:///C:/x/y%20z.txt", r"C:\x\y z.txt", None),
    ("file://localhost/C:/x/a.py#L4", r"C:\x\a.py", 4),
    ("src/app.py:0", r"C:\P\src\app.py", None),             # a line starts at 1
    ("D:\\", "D:\\", None),
])
def test_local_path_accepts(raw, path, line):
    assert links.local_path(raw, CWD) == (path, line)


def test_local_path_expands_home_and_environment(monkeypatch):
    monkeypatch.setenv("USERPROFILE", r"C:\Users\ana")
    monkeypatch.setenv("APPDATA", r"C:\Users\ana\AppData\Roaming")
    assert links.local_path("~/.claude/settings.json", CWD) == (r"C:\Users\ana\.claude\settings.json", None)
    assert links.local_path(r"%APPDATA%\agentic-workspace\app.log", CWD) == (
        r"C:\Users\ana\AppData\Roaming\agentic-workspace\app.log", None)


@pytest.mark.parametrize("raw", [
    "", "   ",
    r"\\server\share\a.txt", "//server/share/a.txt", r"\/server/share", r"\\?\C:\x\a.txt", r"\\.\pipe\x",
    r"\\wsl.localhost\Ubuntu\home\a.txt", "file://server/share/a.txt", "file:////server/share/a.txt",
    "C:a.txt", r"\Windows\win.ini", "/etc/passwd", "/tmp/a.txt",
    "https://example.com/a.txt", "mailto:ana@example.com", "javascript:alert(1)", "search-ms:query=x",
    "a.txt:stream", r"C:\x\a.txt:tok",
    'a"b.txt', "a<b", "a>b", "a|b", "a?b", "a*b",
    "a\x00b", "a\nb", "a\tb", "a\u200bb", "a\u202eb", "a\u00a0b",
    "NUL", "con.txt", "src/COM1", r"C:\x\aux", "src/lpt9.log", "src/COM\u00b9", "lpt\u00b2.txt",
    "src./a.txt", "a.txt.", "mapa /a.txt",
    "x" * 1025,
])
def test_local_path_refuses(raw):
    assert links.local_path(raw, CWD) is None


def test_local_path_refuses_network_path_from_environment_or_folder(monkeypatch):
    """A folder variable may be redirected to a network path, and a WSL project's folder is one."""
    monkeypatch.setenv("APPDATA", r"\\server\share")
    assert links.local_path(r"%APPDATA%\a.txt", CWD) is None
    assert links.local_path("a.txt", r"\\wsl.localhost\Ubuntu\home\ana") is None


def test_local_path_expands_only_the_folders_windows_names(monkeypatch):
    """Any other variable stays as written: a reply must not be able to put a secret from the environment (a token)
    into a name that is then looked up on disk."""
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_skrivnost")
    assert links.local_path(r"docs\%GITHUB_TOKEN%", CWD) == (r"C:\P\docs\%GITHUB_TOKEN%", None)
    assert links.local_path("docs/$GITHUB_TOKEN", CWD) == (r"C:\P\docs\$GITHUB_TOKEN", None)
    assert links.local_path("docs/${GITHUB_TOKEN}", CWD) == (r"C:\P\docs\${GITHUB_TOKEN}", None)


def test_resolve_keeps_only_what_exists(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    outside = tmp_path.parent / f"{tmp_path.name}-zunaj.txt"
    outside.write_text("", encoding="utf-8")
    found = links.resolve(["src/app.py:3", "src", "ni.txt", str(outside), r"\\server\share\a.txt", "src:5"],
                          str(tmp_path))
    assert found == {
        "src/app.py:3": Target(str(tmp_path / "src" / "app.py"), False, 3),
        "src": Target(str(tmp_path / "src"), True),
        "ni.txt": None,
        str(outside): Target(str(outside), False),
        r"\\server\share\a.txt": None,
        "src:5": Target(str(tmp_path / "src"), True),       # a folder has no line
    }


def test_resolve_never_asks_windows_about_a_refused_path(tmp_path, monkeypatch):
    """Asking whether `\\\\host\\share\\x` exists would already connect to that host with the user's credentials."""
    asked: list[str] = []

    def record(path, *a, **k):
        asked.append(str(path))
        raise FileNotFoundError(path)

    monkeypatch.setattr(links, "os", types.SimpleNamespace(stat=record, lstat=os.lstat, readlink=os.readlink,
                                                           environ=os.environ))
    links.resolve([r"\\server\share\a.txt", "//server/share/a.txt", "file://server/share/a.txt", "NUL", "a.txt"],
                  str(tmp_path))
    assert asked == [str(tmp_path / "a.txt")]


@pytest.mark.parametrize("mode", [stat.S_IFCHR | 0o666, stat.S_IFIFO | 0o666])
def test_resolve_refuses_what_is_neither_file_nor_folder(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(links, "os", types.SimpleNamespace(stat=lambda *_a, **_k: types.SimpleNamespace(st_mode=mode),
                                                           lstat=os.lstat, readlink=os.readlink, environ=os.environ))
    assert links.resolve(["a.txt"], str(tmp_path)) == {"a.txt": None}


def test_recheck_sees_what_changed_since(tmp_path):
    file = tmp_path / "a.txt"
    file.write_text("", encoding="utf-8")
    target = links.resolve(["a.txt:4"], str(tmp_path))["a.txt:4"]
    assert links.recheck(target) == target
    file.unlink()
    assert links.recheck(target) is None
    file.mkdir()
    assert links.recheck(target) == Target(str(file), True)
    assert links.recheck(Target(r"\\server\share\a.txt", False)) is None
    assert links.recheck(Target("a.txt", False)) is None            # only a full local path


def test_recheck_does_not_read_the_path_as_a_reference(tmp_path):
    """The stored path is a path, not text from a reply: `#L3` and `%VAR%` in a name stay part of the name."""
    odd = tmp_path / "zapiski#L3"
    odd.write_text("", encoding="utf-8")
    assert links.recheck(Target(str(odd), False)) == Target(str(odd), False)
    assert os.path.exists(odd)


@pytest.mark.parametrize(("path", "rel"), [
    (r"C:\P\src\app.py", "src/app.py"),
    (r"c:\p\SRC\App.py", "SRC/App.py"),          # Windows: the letter case of the folder may differ
    (r"C:\P", None),
    (r"C:\P2\a.txt", None),                      # a sibling with the same beginning
    (r"C:\a.txt", None),
    (r"D:\P\a.txt", None),
])
def test_inside(path, rel):
    assert links.inside(r"C:\P", path) == rel


def _linked_folder(monkeypatch, link: str, target: str, leads_to: str | None = None) -> list[str]:
    """`link` is a symbolic link with the stored target `target` for `chat.links` (no privilege needed to make one).
    Returns the paths that were looked up THROUGH the link — each of them went where the link leads: to the local
    folder `leads_to`, or (None) off the local drives, which must never happen."""
    real_lstat, real_stat = os.lstat, os.stat
    through: list[str] = []

    def lstat(path, *a, **k):
        if str(path) == link:
            return types.SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_reparse_tag=stat.IO_REPARSE_TAG_SYMLINK,
                                         st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        if str(path).startswith(link + "\\"):
            through.append(str(path))
            raise FileNotFoundError(path)       # the links are walked one by one, never through one
        return real_lstat(path, *a, **k)

    def stat_(path, *a, **k):
        if str(path) == link or str(path).startswith(link + "\\"):
            through.append(str(path))
            if leads_to is None:
                raise FileNotFoundError(path)
            return real_stat(leads_to + str(path)[len(link):], *a, **k)
        return real_stat(path, *a, **k)

    def readlink(path, *a, **k):
        assert str(path) == link
        return target

    monkeypatch.setattr(links, "os", types.SimpleNamespace(stat=stat_, lstat=lstat, readlink=readlink,
                                                           environ=os.environ))
    return through


@pytest.mark.parametrize("target", [r"\\?\UNC\host\share\docs", r"\\host\share\docs", r"\\?\Volume{0b1c}\docs",
                                    r"\\.\pipe\x", "//host/share/docs"])
def test_resolve_does_not_follow_a_link_that_leaves_the_local_drives(tmp_path, monkeypatch, target):
    """`os.stat` follows links. A link in the chat's folder that leads to `\\\\host\\share` (a repository checked out
    with its symlinks) would send the check — and the user's credentials — to that host as soon as a reply naming a
    path under it is drawn, without any click."""
    (tmp_path / "docs").mkdir()
    through = _linked_folder(monkeypatch, str(tmp_path / "docs" / "net"), target)
    assert links.resolve(["docs/net/a.md", "docs/net", "docs"], str(tmp_path)) == {
        "docs/net/a.md": None, "docs/net": None, "docs": Target(str(tmp_path / "docs"), True)}
    assert through == []
    assert links.recheck(Target(str(tmp_path / "docs" / "net" / "a.md"), False)) is None and through == []


def test_resolve_gives_up_on_links_that_go_in_a_circle(tmp_path, monkeypatch):
    link = str(tmp_path / "krog")
    through = _linked_folder(monkeypatch, link, "\\\\?\\" + link)
    assert links.resolve(["krog/a.md"], str(tmp_path)) == {"krog/a.md": None} and through == []


@pytest.mark.parametrize("stored", ["\\\\?\\{real}", "{real}", "pravi", "..\\{name}\\pravi"])
def test_resolve_follows_a_link_to_a_local_folder(tmp_path, monkeypatch, stored):
    """A link (or a junction) to another folder on a local drive is an ordinary folder for a reply; the target keeps
    the path as the reply spelled it."""
    real = tmp_path / "pravi"
    real.mkdir()
    (real / "a.txt").write_text("", encoding="utf-8")
    link = str(tmp_path / "bliznjica")
    through = _linked_folder(monkeypatch, link, stored.format(real=real, name=tmp_path.name), leads_to=str(real))
    assert links.resolve(["bliznjica/a.txt", "bliznjica", "bliznjica/ni.txt"], str(tmp_path)) == {
        "bliznjica/a.txt": Target(link + "\\a.txt", False), "bliznjica": Target(link, True), "bliznjica/ni.txt": None}
    assert sorted(through) == sorted([link + "\\a.txt", link, link + "\\ni.txt"])     # the final look only


def test_resolve_follows_a_real_junction(tmp_path):
    import _winapi

    real = tmp_path / "pravi"
    real.mkdir()
    (real / "a.txt").write_text("", encoding="utf-8")
    junction = tmp_path / "bliznjica"
    _winapi.CreateJunction(str(real), str(junction))
    try:
        os.stat(junction)
    except OSError:
        pytest.skip("this Windows does not traverse a junction made without administrator rights (WinError 448)")
    assert links.resolve(["bliznjica/a.txt", "bliznjica"], str(tmp_path)) == {
        "bliznjica/a.txt": Target(str(junction / "a.txt"), False), "bliznjica": Target(str(junction), True)}
