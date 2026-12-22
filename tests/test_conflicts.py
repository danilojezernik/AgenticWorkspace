"""Conflicts on real temporary repositories (SPEC criterion 7). Never real projects or remotes."""
import subprocess

import pytest
from sqlmodel import Session, select

from agenticworkspace import db
from agenticworkspace.core import textio
from agenticworkspace.git import conflicts, operation, resolve
from agenticworkspace.git.errors import GitError
from agenticworkspace.git.status import get_status
from agenticworkspace.merge.session import MergeSession
from agenticworkspace.models import ConflictSeen
from agenticworkspace.projects import service
from conftest import git_cmd

BASE = "".join(f"vrstica {i}\n" for i in range(1, 21))


@pytest.fixture(autouse=True)
def _ident(monkeypatch):
    for k, v in (("NAME", "Test"), ("EMAIL", "test@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", v)
        monkeypatch.setenv(f"GIT_COMMITTER_{k}", v)


def try_git(cwd, *args):
    """Git without an exception on code ≠ 0 (merge returns 1 on a conflict)."""
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                           "-c", "core.autocrlf=false", "-c", "core.editor=true", *args],
                          cwd=cwd, capture_output=True)


def write(path, text, newline=None):
    with open(path, "w", encoding="utf-8", newline=newline) as fh:
        fh.write(text)


def commit(path, msg):
    git_cmd(path, "add", "-A")
    git_cmd(path, "commit", "-q", "-m", msg)


def make_repo(tmp_path, files):
    """main and feature diverge in the files `files`: name → (base, main, feature)."""
    repo = tmp_path / "repo z presledki"
    repo.mkdir()
    git_cmd(repo, "init", "-q", "-b", "main")
    for name, (base, _m, _f) in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        write(repo / name, base)
    commit(repo, "osnova")
    git_cmd(repo, "checkout", "-q", "-b", "feature")
    for name, (_b, _m, f) in files.items():
        write(repo / name, f)
    commit(repo, "feature spremembe")
    git_cmd(repo, "checkout", "-q", "main")
    for name, (_b, m, _f) in files.items():
        write(repo / name, m)
    commit(repo, "main spremembe")
    return repo


def swap(text, **repl):
    for old, new in repl.items():
        text = text.replace(old.replace("_", " "), new)
    return text


MAIN = BASE.replace("vrstica 3\n", "main 3\n").replace("vrstica 15\n", "main 15\n").replace("vrstica 10\n", "main 10\n")
FEAT = BASE.replace("vrstica 3\n", "feat 3\n").replace("vrstica 15\n", "feat 15\n").replace("vrstica 18\n", "feat 18\n")


@pytest.fixture
def merge_ctx(tmp_path, real_git):
    repo = make_repo(tmp_path, {"src/a b.txt": (BASE, MAIN, FEAT), "ostalo.txt": ("x\n", "x\n", "x\n")})
    try_git(repo, "merge", "--no-edit", "feature")
    return service.open_project(str(repo))


def test_detects_merge_and_side_labels(merge_ctx):
    op, files = conflicts.list_conflicts(merge_ctx)
    assert op.kind == "merge"
    assert op.left.label == "Trenutna veja: main"
    assert op.right.label == "Spremembe iz: feature"
    assert op.right.subject == "feature spremembe"
    assert [(f.path, f.kind, f.state) for f in files] == [("src/a b.txt", "both_modified", "waiting")]


def test_conflict_block_count(merge_ctx):
    _, files = conflicts.list_conflicts(merge_ctx)
    assert files[0].blocks == 2 and files[0].blocks_text == "2 konflikta"
    resolve.resolve_with_side(merge_ctx, "src/a b.txt", "left")
    _, files = conflicts.list_conflicts(merge_ctx)
    assert files[0].state == "resolved" and files[0].blocks is None


@pytest.mark.parametrize(("n", "text"), [(1, "1 konflikt"), (2, "2 konflikta"), (3, "3 konflikti"),
                                             (4, "4 konflikti"), (5, "5 konfliktov"), (101, "101 konflikt")])
def test_conflict_count_text(n, text):
    assert conflicts.ConflictFile("a.txt", "both_modified", frozenset({1, 2, 3}), "waiting", n).blocks_text \
        == text


def test_no_blocks_shows_kind(merge_ctx):
    f = conflicts.ConflictFile("a.bin", "deleted_right", frozenset({1, 2}), "waiting")
    assert f.blocks is None and f.blocks_text == "Spremenjeno na levi, izbrisano na desni strani"


def test_several_parts_non_conflicting_changes_kept(merge_ctx):
    detail = conflicts.load_detail(merge_ctx, "src/a b.txt")
    assert detail.view == "text"
    s = MergeSession.from_text(detail.work.text)
    assert len(s.hunks()) == 2                         # lines 3 and 15; 10 (main) and 18 (feature) are clean
    s.resolve(0, "left")
    s.resolve(1, "right")
    out = s.text()
    assert "main 3\n" in out and "feat 15\n" in out
    assert "main 10\n" in out and "feat 18\n" in out
    assert "<<<<<<<" not in out


def test_save_is_not_resolved_mark_only_this_file(merge_ctx):
    root = merge_ctx.root
    write(root / "nepovezano.txt", "novo\n")                          # not in the staging area and must not get there
    detail = conflicts.load_detail(merge_ctx, "src/a b.txt")
    s = MergeSession.from_text(detail.work.text)
    s.resolve(0, "both_lr")
    s.resolve(1, "left")
    fp = resolve.save_result(merge_ctx, "src/a b.txt", s.text(), detail.work, detail.work.fingerprint)
    assert fp.sha1 != detail.work.fingerprint.sha1
    _, files = conflicts.list_conflicts(merge_ctx)
    assert files[0].state == "saved"                                  # saved
    assert [c.path for c in get_status(merge_ctx).conflicts] == ["src/a b.txt"]   # Git still sees a conflict
    resolve.mark_resolved(merge_ctx, "src/a b.txt")
    st = get_status(merge_ctx)
    assert not st.conflicts
    assert [c.path for c in st.staged] == ["src/a b.txt"]
    assert [c.path for c in st.untracked] == ["nepovezano.txt"]
    op, files = conflicts.list_conflicts(merge_ctx)
    assert [(f.path, f.state) for f in files] == [("src/a b.txt", "resolved")]
    assert "main 3\nfeat 3\n" in (root / "src" / "a b.txt").read_text()


def test_continue_merge_makes_commit_with_two_parents(merge_ctx):
    with pytest.raises(GitError) as err:
        resolve.continue_operation(merge_ctx, operation.detect(merge_ctx), "sporočilo")
    assert err.value.kind == "unresolved"
    for side in ("right",):
        resolve.resolve_with_side(merge_ctx, "src/a b.txt", side)
    op = operation.detect(merge_ctx)
    assert "feature" in resolve.default_message(merge_ctx)
    assert [c.path for c in resolve.included_changes(merge_ctx)] == ["src/a b.txt"]
    resolve.continue_operation(merge_ctx, op, resolve.default_message(merge_ctx))
    assert operation.detect(merge_ctx) is None
    parents = git_cmd(merge_ctx.root, "log", "-1", "--format=%P").split()
    assert len(parents) == 2
    assert conflicts.list_conflicts(merge_ctx) == (None, [])


def test_abort_merge(merge_ctx):
    resolve.abort_operation(merge_ctx, operation.detect(merge_ctx))
    assert operation.detect(merge_ctx) is None
    assert not get_status(merge_ctx).conflicts
    assert (merge_ctx.root / "src" / "a b.txt").read_text() == MAIN


def test_several_files(tmp_path, real_git):
    files = {f"d{i}.txt": ("a\n", "m\n", "f\n") for i in range(3)}
    repo = make_repo(tmp_path, files)
    try_git(repo, "merge", "--no-edit", "feature")
    ctx = service.open_project(str(repo))
    _, listed = conflicts.list_conflicts(ctx)
    assert len(listed) == 3 and all(f.state == "waiting" for f in listed)
    resolve.resolve_with_side(ctx, "d1.txt", "right")
    _, listed = conflicts.list_conflicts(ctx)
    assert {f.path: f.state for f in listed} == {"d0.txt": "waiting", "d1.txt": "resolved", "d2.txt": "waiting"}
    assert (repo / "d1.txt").read_text() == "f\n"


def test_crlf_and_encoding_kept(tmp_path, real_git):
    base = "a\r\nb\r\nc\r\n"
    repo = tmp_path / "crlf"
    repo.mkdir()
    git_cmd(repo, "init", "-q", "-b", "main")
    write(repo / "f.txt", base, newline="")
    commit(repo, "o")
    git_cmd(repo, "checkout", "-q", "-b", "x")
    write(repo / "f.txt", "a\r\nX č\r\nc\r\n", newline="")
    commit(repo, "x")
    git_cmd(repo, "checkout", "-q", "main")
    write(repo / "f.txt", "a\r\nY\r\nc\r\n", newline="")
    commit(repo, "y")
    try_git(repo, "merge", "--no-edit", "x")
    ctx = service.open_project(str(repo))
    d = conflicts.load_detail(ctx, "f.txt")
    assert d.work.eol == "\r\n"
    s = MergeSession.from_text(d.work.text)
    s.resolve(0, "both_rl")
    resolve.save_result(ctx, "f.txt", s.text(), d.work, d.work.fingerprint)
    assert (repo / "f.txt").read_bytes() == "a\r\nX č\r\nY\r\nc\r\n".encode()


def test_external_change_not_silently_overwritten(merge_ctx):
    d = conflicts.load_detail(merge_ctx, "src/a b.txt")
    write(merge_ctx.root / "src" / "a b.txt", "nekdo drug\n")
    with pytest.raises(textio.ExternalChange):
        resolve.save_result(merge_ctx, "src/a b.txt", "moje\n", d.work, d.work.fingerprint)
    assert (merge_ctx.root / "src" / "a b.txt").read_text() == "nekdo drug\n"


def test_reopen_during_conflict(merge_ctx):
    ctx2 = service.open_project(str(merge_ctx.root))
    op, files = conflicts.list_conflicts(ctx2)
    assert op.kind == "merge" and files[0].state == "waiting"


def test_modified_vs_deleted(tmp_path, real_git):
    repo = tmp_path / "md"
    repo.mkdir()
    git_cmd(repo, "init", "-q", "-b", "main")
    write(repo / "f.txt", "1\n2\n3\n")
    commit(repo, "o")
    git_cmd(repo, "checkout", "-q", "-b", "x")
    git_cmd(repo, "rm", "-q", "f.txt")
    git_cmd(repo, "commit", "-q", "-m", "izbris")
    git_cmd(repo, "checkout", "-q", "main")
    write(repo / "f.txt", "1\n2 spremenjeno\n3\n")
    commit(repo, "sprememba")
    try_git(repo, "merge", "--no-edit", "x")
    ctx = service.open_project(str(repo))
    _, files = conflicts.list_conflicts(ctx)
    assert files[0].kind == "deleted_right" and files[0].stages == {1, 2}
    d = conflicts.load_detail(ctx, "f.txt")
    assert d.view == "one_sided" and d.work_exists
    resolve.resolve_with_side(ctx, "f.txt", "right")                  # confirm the deletion
    assert not (repo / "f.txt").exists() and not get_status(ctx).conflicts


def test_modified_vs_deleted_keep(tmp_path, real_git):
    repo = tmp_path / "md2"
    repo.mkdir()
    git_cmd(repo, "init", "-q", "-b", "main")
    write(repo / "f.txt", "1\n2\n3\n")
    commit(repo, "o")
    git_cmd(repo, "checkout", "-q", "-b", "x")
    git_cmd(repo, "rm", "-q", "f.txt")
    git_cmd(repo, "commit", "-q", "-m", "izbris")
    git_cmd(repo, "checkout", "-q", "main")
    write(repo / "f.txt", "1\n2 spremenjeno\n3\n")
    commit(repo, "sprememba")
    try_git(repo, "merge", "--no-edit", "x")
    ctx = service.open_project(str(repo))
    resolve.resolve_with_side(ctx, "f.txt", "left")
    assert (repo / "f.txt").read_text() == "1\n2 spremenjeno\n3\n"
    assert [c.path for c in get_status(ctx).staged] == ["f.txt"] or not get_status(ctx).conflicts


def test_binary_file(tmp_path, real_git):
    repo = tmp_path / "bin"
    repo.mkdir()
    git_cmd(repo, "init", "-q", "-b", "main")
    (repo / "s.bin").write_bytes(b"\x00\x01base")
    commit(repo, "o")
    git_cmd(repo, "checkout", "-q", "-b", "x")
    (repo / "s.bin").write_bytes(b"\x00\x02desno")
    commit(repo, "x")
    git_cmd(repo, "checkout", "-q", "main")
    (repo / "s.bin").write_bytes(b"\x00\x03levo")
    commit(repo, "m")
    try_git(repo, "merge", "--no-edit", "x")
    ctx = service.open_project(str(repo))
    d = conflicts.load_detail(ctx, "s.bin")
    assert d.view == "binary" and d.blobs[2].size == 6 and d.blobs[3].text is None
    resolve.resolve_with_side(ctx, "s.bin", "right")
    assert (repo / "s.bin").read_bytes() == b"\x00\x02desno"
    assert not get_status(ctx).conflicts


def test_both_added_same_file(tmp_path, real_git):
    repo = tmp_path / "aa"
    repo.mkdir()
    git_cmd(repo, "init", "-q", "-b", "main")
    write(repo / "o.txt", "o\n")
    commit(repo, "o")
    git_cmd(repo, "checkout", "-q", "-b", "x")
    write(repo / "n.txt", "desno\n")
    commit(repo, "x")
    git_cmd(repo, "checkout", "-q", "main")
    write(repo / "n.txt", "levo\n")
    commit(repo, "m")
    try_git(repo, "merge", "--no-edit", "x")
    ctx = service.open_project(str(repo))
    _, files = conflicts.list_conflicts(ctx)
    assert files[0].kind == "both_added"
    d = conflicts.load_detail(ctx, "n.txt")
    assert d.view == "text" and 1 not in d.blobs


def test_rebase_markers_and_continue(tmp_path, real_git):
    repo = make_repo(tmp_path, {"f.txt": ("a\n", "m\n", "f\n")})
    git_cmd(repo, "checkout", "-q", "feature")
    try_git(repo, "rebase", "main")
    ctx = service.open_project(str(repo))
    op, files = conflicts.list_conflicts(ctx)
    assert op.kind == "rebase"
    assert op.left.name == "main" and "onto" in op.left.title
    assert op.right.name == "feature" and op.right.subject == "feature spremembe"
    assert op.branch == "feature"
    assert [f.state for f in files] == ["waiting"]
    d = conflicts.load_detail(ctx, "f.txt")
    assert d.blobs[2].text.text == "m\n" and d.blobs[3].text.text == "f\n"    # left = main, right = your change
    resolve.resolve_with_side(ctx, "f.txt", "right")
    resolve.continue_operation(ctx, op)
    assert operation.detect(ctx) is None
    assert git_cmd(repo, "log", "-1", "--format=%s").strip() == "feature spremembe"


def test_cherry_pick_markers_and_abort(tmp_path, real_git):
    repo = make_repo(tmp_path, {"f.txt": ("a\n", "m\n", "f\n")})
    sha = git_cmd(repo, "rev-parse", "feature").strip()
    try_git(repo, "cherry-pick", sha)
    ctx = service.open_project(str(repo))
    op = operation.detect(ctx)
    assert op.kind == "cherry-pick" and op.left.label == "Trenutna veja: main"
    assert op.right.sha == sha and op.right.subject == "feature spremembe"
    resolve.abort_operation(ctx, op)
    assert operation.detect(ctx) is None


def test_no_operation_no_conflicts(tmp_path, real_git):
    repo = tmp_path / "cist"
    repo.mkdir()
    git_cmd(repo, "init", "-q", "-b", "main")
    write(repo / "a.txt", "a\n")
    commit(repo, "o")
    ctx = service.open_project(str(repo))
    assert conflicts.list_conflicts(ctx) == (None, [])
    with pytest.raises(GitError):
        resolve.mark_resolved(ctx, "a.txt")
    with Session(db.init()) as s:
        assert list(s.exec(select(ConflictSeen))) == []


def test_safe_path():
    class C:
        git_root = None
        root = __import__("pathlib").Path(".").resolve()
    for bad in ("../x", "", "/etc/passwd", "-rf"):
        with pytest.raises(GitError):
            resolve.worktree_path(C, bad)


def test_base_per_conflict_for_middle_column(merge_ctx):
    """The default markers have no base: we get it from stages 2/1/3 and attach it to the session's parts by the pair
    of sides."""
    detail = conflicts.load_detail(merge_ctx, "src/a b.txt")
    found = conflicts.ancestors(merge_ctx, detail)
    assert [f for f in found if f[0] != f[1]] == [(("main 3",), ("feat 3",), ("vrstica 3",)),
                                                  (("main 15",), ("feat 15",), ("vrstica 15",))]
    s = MergeSession.from_text(detail.work.text)
    s.set_ancestors(found)
    shown = s.shown_text()
    assert "<<<<<<<" not in shown and "vrstica 3" in shown and "vrstica 15" in shown
    assert "main 10" in shown and "feat 18" in shown and "main 3" not in shown
    assert "<<<<<<<" in s.text() and "main 3" in s.text() and "feat 3" in s.text()   # the file stays with markers


def test_base_per_conflict_without_common_ancestor(tmp_path, real_git):
    repo = make_repo(tmp_path, {"x.txt": ("x\n", "x\n", "y\n"), "z.txt": ("z\n", "w\n", "z\n")})
    git_cmd(repo, "checkout", "-q", "feature")
    write(repo / "nova.txt", "feature\n")
    commit(repo, "f")
    git_cmd(repo, "checkout", "-q", "main")
    write(repo / "nova.txt", "main\n")
    commit(repo, "m")
    try_git(repo, "merge", "--no-edit", "feature")
    ctx = service.open_project(str(repo))
    assert conflicts.ancestors(ctx, conflicts.load_detail(ctx, "nova.txt")) == []


def test_base_for_nearby_conflicts_joined_in_one_block(tmp_path, real_git):
    """In the working file Git joins conflicts less than four lines apart into one block; the output with a base keeps
    them apart. The session glues the parts, so the middle gets the base of the whole block."""
    def text(n):
        return f"glava\na = {n}\nvmes 1\nvmes 2\nb = {n}\nkonec\n"
    repo = make_repo(tmp_path, {"x.txt": (text(1), text(2), text(3))})
    try_git(repo, "merge", "--no-edit", "feature")
    ctx = service.open_project(str(repo))
    detail = conflicts.load_detail(ctx, "x.txt")
    s = MergeSession.from_text(detail.work.text)
    assert len(s.hunks()) == 1 and s.hunks()[0].left == ("a = 2", "vmes 1", "vmes 2", "b = 2")
    s.set_ancestors(conflicts.ancestors(ctx, detail))
    assert s.hunks()[0].ancestor == ("a = 1", "vmes 1", "vmes 2", "b = 1")
    assert s.shown_text().rstrip("\n") == text(1).rstrip("\n")
