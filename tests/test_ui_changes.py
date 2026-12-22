import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.git import status as gitstatus
from agenticworkspace.projects import service
from conftest import git_cmd, wait_until

PNG_1X1 = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                        "1f15c4890000000d49444154789c6360f8cf00000301010018dd8db00000000049454e44ae426082")


@pytest.fixture
def project(tmp_path, real_git):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Git projekt"
    root.mkdir()
    git_cmd(root, "init", "-q", "-b", "main")
    # An app commit does not get `-c user.*`; CI has no global identity.
    git_cmd(root, "config", "user.name", "Test")
    git_cmd(root, "config", "user.email", "test@example.com")
    (root / "a b.txt").write_text("ena\n")
    git_cmd(root, "add", "-A")
    git_cmd(root, "commit", "-qm", "x")
    (root / "a b.txt").write_text("ena\ndva\n")
    (root / "nova.txt").write_text("n\n")
    return service.open_project(str(root))


async def test_panel_shows_changes_and_click_opens_diff(user: User, project) -> None:
    await user.open("/work")
    await user.should_see("Unstaged")
    await user.should_see("Nesledene")
    user.find(marker="change:unstaged:a b.txt").click()
    await user.should_see("a b.txt (razlike)")
    await wait_until(lambda: any(isinstance(e, ui.html) and "aw-dl--add" in e.content
                              for e in user.client.elements.values()))


async def test_click_on_untracked_opens_diff(user: User, project) -> None:
    await user.open("/work")
    await user.should_see("Nesledene")
    user.find(marker="change:untracked:nova.txt").click()
    await user.should_see("nova.txt (razlike)")


async def test_click_on_code_opens_highlighted_diff(user: User, project) -> None:
    (project.root / "skripta.py").write_text("if True:\n    x = 'a'\n", encoding="utf-8")
    await user.open("/work")
    await user.should_see(marker="change:untracked:skripta.py")
    user.find(marker="change:untracked:skripta.py").click()
    await user.should_see("skripta.py (razlike)")
    await wait_until(lambda: any(isinstance(e, ui.html) and '<span class="aw-hl-kc">if</span>' in e.content
                              for e in user.client.elements.values()))


def _image_sides(user: User) -> list[tuple[str, str]]:
    """Image comparison sides in the diff tab in render order: (caption, start of the image `src`). `find` returns a set
    — without sorting by `id` the "Before | After" order would be random."""
    out = []
    for side in sorted(user.find(marker="image-diff-side").elements, key=lambda e: e.id):
        caption = next(e.text for e in side.descendants() if isinstance(e, ui.label))
        image = next(e for e in side.descendants() if e.tag == "img")
        out.append((caption, str(image.props.get("src", ""))[:22]))
    return out


async def test_click_on_image_opens_image_comparison(user: User, project) -> None:
    """As in JetBrains: an image opens in the diff tab as an image — a new one as one side, a changed one as before |
    after."""
    (project.root / "slika.png").write_bytes(PNG_1X1)
    await user.open("/work")
    await user.should_see(marker="change:untracked:slika.png")
    user.find(marker="change:untracked:slika.png").click()
    await user.should_see("slika.png (razlike)")
    await wait_until(lambda: _image_sides(user) == [("Potem", "data:image/png;base64,")])
    git_cmd(project.root, "add", "slika.png")
    git_cmd(project.root, "commit", "-qm", "image")
    (project.root / "slika.png").write_bytes(PNG_1X1 + b"\0")
    await user.open("/work")
    await user.should_see(marker="change:unstaged:slika.png")
    user.find(marker="change:unstaged:slika.png").click()
    await wait_until(lambda: [n for n, _ in _image_sides(user)] == ["Prej", "Potem"])


async def test_git_view_and_staging(user: User, project) -> None:
    """Staging all → the "commit" button in the top bar shows the message in the panel; staged ones are selected by
    default."""
    await user.open("/work")
    await user.should_see("Unstaged")
    user.find(marker="all:unstaged").click()
    await user.should_see(marker="group:staged")
    user.find(marker="git-commit").click()
    await user.should_see("V commit gre 1 datoteka (1 iz stagea).")
    user.find(marker="commit-subject").type("test")
    user.find(marker="commit-button").click()
    await wait_until(lambda: "test" in git_cmd(project.root, "log", "-1", "--format=%s"))
    assert git_cmd(project.root, "status", "--porcelain").strip() == "?? nova.txt"     # the unselected one stays


async def test_commit_only_selected(user: User, project) -> None:
    """Only the untracked file is selected: only it goes into the commit, the other change stays in the working tree."""
    await user.open("/work")
    await user.should_see(marker="select:untracked:nova.txt")
    user.find(marker="select:untracked:nova.txt").click()
    await user.should_see("V commit gre 1 datoteka (1 iz delovne mape).")
    user.find(marker="commit-subject").type("Dodaj novo")
    user.find(marker="commit-description").type("Samo nova datoteka.")
    user.find(marker="commit-button").click()
    await wait_until(lambda: git_cmd(project.root, "log", "-1", "--format=%s").strip() == "Dodaj novo")
    # the commit is finished only once the real index is updated as well and the field is emptied
    await wait_until(lambda: next(iter(user.find(marker="commit-subject").elements)).value == "")
    assert git_cmd(project.root, "log", "-1", "--format=%b").strip() == "Samo nova datoteka."
    assert git_cmd(project.root, "show", "--name-only", "--format=", "HEAD").split() == ["nova.txt"]
    st = gitstatus.get_status(project)                 # the app's Git (its core.autocrlf), not the test one
    assert ([c.path for c in st.unstaged], st.staged, st.untracked) == (["a b.txt"], [], [])


async def test_commit_without_subject_warns(user: User, project) -> None:
    await user.open("/work")
    await user.should_see(marker="select:untracked:nova.txt")
    user.find(marker="select:untracked:nova.txt").click()
    await user.should_see("V commit gre 1 datoteka (1 iz delovne mape).")
    user.find(marker="commit-button").click()
    await user.should_see("Vnesite naslov commita")
    assert git_cmd(project.root, "log", "--format=%s").split() == ["x"]            # no new commit


async def test_commit_error_keeps_message(user: User, project) -> None:
    hook = project.root / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho zavrnjeno >&2\nexit 1\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    await user.open("/work")
    await user.should_see(marker="select:untracked:nova.txt")
    user.find(marker="select:untracked:nova.txt").click()
    await user.should_see("V commit gre 1 datoteka (1 iz delovne mape).")
    user.find(marker="commit-subject").type("Ne bo šlo")
    user.find(marker="commit-button").click()
    await user.should_see(marker="commit-error")
    assert next(iter(user.find(marker="commit-subject").elements)).value == "Ne bo šlo"
    assert git_cmd(project.root, "log", "--format=%s").split() == ["x"]
    assert "?? nova.txt" in git_cmd(project.root, "status", "--porcelain")


async def test_commit_without_index_sync_does_not_select_reverse_change(user: User, project, monkeypatch) -> None:
    """The commit is made but the real index is out of sync: the message is cleared, the reverse "staged" row is not
    selected (the next Commit would otherwise undo the file just committed)."""
    from agenticworkspace.git import commit as gitcommit
    from agenticworkspace.git.errors import GitError

    def failing(*_a, **_k):
        raise GitError("index_sync", "Commit je narejen, staging pa ni bil posodobljen.")

    monkeypatch.setattr(gitcommit, "_sync_real_index", failing)
    await user.open("/work")
    await user.should_see(marker="select:untracked:nova.txt")
    user.find(marker="select:untracked:nova.txt").click()
    user.find(marker="commit-subject").type("Dodaj novo")
    user.find(marker="commit-button").click()
    await wait_until(lambda: git_cmd(project.root, "log", "-1", "--format=%s").strip() == "Dodaj novo")
    await wait_until(lambda: next(iter(user.find(marker="commit-subject").elements)).value == "")
    await user.should_see(marker="select:staged:nova.txt")           # reverse change (deletion in the stage)
    assert next(iter(user.find(marker="select:staged:nova.txt").elements)).value is False


def _with_remote(project, tmp_path) -> None:
    bare = tmp_path / "remote.git"
    git_cmd(tmp_path, "init", "-q", "--bare", str(bare))
    git_cmd(project.root, "remote", "add", "origin", str(bare))
    git_cmd(project.root, "push", "-q", "-u", "origin", "main")


async def test_commit_and_push_opens_push_dialog(user: User, project, tmp_path) -> None:
    """"Commit & Push…": commit the selected ones, then the Push dialog with the new commit; Cancel sends nothing."""
    _with_remote(project, tmp_path)
    await user.open("/work")
    await user.should_see(marker="select:untracked:nova.txt")
    user.find(marker="select:untracked:nova.txt").click()
    user.find(marker="commit-subject").type("Dodaj novo")
    user.find(marker="commit-push-button").click()
    await wait_until(lambda: git_cmd(project.root, "log", "-1", "--format=%s").strip() == "Dodaj novo")
    await user.should_see("1 commit → origin/main", retries=60)
    user.find(marker="push-cancel").click()
    await user.should_not_see(marker="push-dialog")
    assert git_cmd(project.root, "rev-parse", "origin/main") != git_cmd(project.root, "rev-parse", "HEAD")


async def test_commit_and_push_without_commit_does_not_open_dialog(user: User, project, tmp_path) -> None:
    _with_remote(project, tmp_path)
    hook = project.root / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho zavrnjeno >&2\nexit 1\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    await user.open("/work")
    await user.should_see(marker="select:untracked:nova.txt")
    user.find(marker="select:untracked:nova.txt").click()
    user.find(marker="commit-subject").type("Ne bo šlo")
    user.find(marker="commit-push-button").click()
    await user.should_see(marker="commit-error")
    await user.should_not_see(marker="push-dialog")


async def test_commit_and_push_disabled_on_detached_head(user: User, project) -> None:
    git_cmd(project.root, "checkout", "-q", "--detach")
    await user.open("/work")
    await user.should_see(marker="select:untracked:nova.txt")
    user.find(marker="select:untracked:nova.txt").click()
    await user.should_see("V commit gre 1 datoteka (1 iz delovne mape).")
    assert next(iter(user.find(marker="commit-button").elements)).enabled                 # a plain commit goes through
    assert not next(iter(user.find(marker="commit-push-button").elements)).enabled


async def test_transient_read_error_keeps_selection(user: User, project, monkeypatch) -> None:
    """A refresh error (e.g. a locked index) does not clear the commit selection."""
    from agenticworkspace.git.errors import GitError
    await user.open("/work")
    await user.should_see(marker="select:untracked:nova.txt")
    user.find(marker="select:untracked:nova.txt").click()
    await user.should_see("V commit gre 1 datoteka (1 iz delovne mape).")
    real = gitstatus.get_status

    def failing(*_a, **_k):
        raise GitError("locked", "Indeks je zaklenjen.")

    monkeypatch.setattr(gitstatus, "get_status", failing)
    user.find(marker="refresh").click()
    await user.should_see("Indeks je zaklenjen.")
    monkeypatch.setattr(gitstatus, "get_status", real)
    user.find(marker="refresh").click()
    await user.should_see(marker="select:untracked:nova.txt")
    assert next(iter(user.find(marker="select:untracked:nova.txt").elements)).value is True
    await user.should_see("V commit gre 1 datoteka (1 iz delovne mape).")
