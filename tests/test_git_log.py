"""Git Log: graph from the actual parents, loading, branch filter, search, details and diffs (temporary repo)."""
import pytest

from agenticworkspace.git import log as gitlog
from agenticworkspace.git.errors import GitError
from agenticworkspace.projects import service
from conftest import git_cmd


def c(sha, *parents):
    return gitlog.LogCommit(sha, tuple(parents), "a", 0, (), sha)


def continuous(commits, rows):
    """Every edge ending at the bottom of a row continues at the top of the next one in the same column and vice versa;
    a node has an edge to every parent, and the row's edges do not leave columns that do not exist."""
    for i, (cm, r) in enumerate(zip(commits, rows, strict=True)):
        down = {e.x2 for e in r.edges if e.y2 == 2}
        mids = [e for e in r.edges if e.y1 == 1 and e.x1 == r.col]
        assert len(mids) == len(cm.parents), (cm.sha, mids)
        if i + 1 < len(rows):
            up = {e.x1 for e in rows[i + 1].edges if e.y1 == 0}
            assert down == up, (cm.sha, down, up)
        else:
            assert not down
        assert all(max(e.x1, e.x2) < r.width for e in r.edges)


def test_linear_history_one_column():
    commits = [c("c3", "c2"), c("c2", "c1"), c("c1")]
    rows = gitlog.layout(commits)
    assert [r.col for r in rows] == [0, 0, 0]
    assert all(r.width == 1 for r in rows)
    continuous(commits, rows)


def test_branch_and_merge_commit_edges_to_both_parents():
    # M = merge(A, B); A and B come from C
    commits = [c("M", "A", "B"), c("B", "C"), c("A", "C"), c("C")]
    rows = gitlog.layout(commits)
    m, b, a, root = rows
    assert m.col == 0 and {(e.x1, e.x2) for e in m.edges if e.y1 == 1} == {(0, 0), (0, 1)}
    assert b.col == 1                    # the other branch in its own column
    assert a.col == 0
    assert root.col == 0 and {(e.x1, e.y1, e.x2) for e in root.edges} == {(0, 0, 0), (1, 0, 0)}   # the merge
    assert m.color != b.color            # the other branch has its own colour
    continuous(commits, rows)


def test_two_heads_and_octopus():
    commits = [c("X", "P"), c("O", "P", "Q", "R"), c("R", "P"), c("Q", "P"), c("P")]
    rows = gitlog.layout(commits)
    continuous(commits, rows)
    assert rows[0].col != rows[1].col    # two independent heads


def test_parse_refs():
    refs = gitlog.parse_refs("HEAD -> refs/heads/main, refs/remotes/origin/main, refs/remotes/origin/HEAD, "
                             "tag: refs/tags/v1.0")
    assert refs == (gitlog.Ref("main", "local", True), gitlog.Ref("origin/main", "remote"),
                    gitlog.Ref("v1.0", "tag"))
    assert gitlog.parse_refs("HEAD") == (gitlog.Ref("HEAD", "head", True),)


@pytest.fixture
def repo(tmp_path, real_git):
    r = tmp_path / "repo log"
    r.mkdir()
    git_cmd(r, "init", "-q", "-b", "main")
    (r / "a.txt").write_text("a\n", encoding="utf-8")
    git_cmd(r, "add", "-A")
    git_cmd(r, "commit", "-q", "-m", "osnova")
    git_cmd(r, "checkout", "-q", "-b", "feature")
    (r / "f.txt").write_text("f1\nf2\n", encoding="utf-8")
    git_cmd(r, "add", "-A")
    git_cmd(r, "commit", "-q", "-m", "feature: nova datoteka")
    git_cmd(r, "checkout", "-q", "main")
    (r / "a.txt").write_text("a\nmain\n", encoding="utf-8")
    git_cmd(r, "add", "-A")
    git_cmd(r, "commit", "-q", "-m", "main: dopolnitev")
    git_cmd(r, "merge", "-q", "--no-ff", "-m", "Merge feature", "feature")
    git_cmd(r, "tag", "v1")
    return r


def test_load_all_branches_graph_and_head(repo):
    ctx = service.open_project(str(repo))
    page = gitlog.load(ctx)
    subjects = [x.subject for x in page.commits]
    assert subjects[0] == "Merge feature" and set(subjects) == {"Merge feature", "main: dopolnitev",
                                                                  "feature: nova datoteka", "osnova"}
    top = page.commits[0]
    assert top.is_merge and top.sha == page.head
    assert gitlog.Ref("main", "local", True) in top.refs and gitlog.Ref("v1", "tag") in top.refs
    assert page.rows is not None and len(page.rows) == 4 and not page.more
    continuous(page.commits, page.rows)


def test_load_one_branch_search_and_page(repo):
    ctx = service.open_project(str(repo))
    feat = gitlog.load(ctx, ref="feature")
    assert [x.subject for x in feat.commits] == ["feature: nova datoteka", "osnova"]
    hits = gitlog.load(ctx, query="FEATURE")             # message, case-insensitive
    assert hits.rows is None and {x.subject for x in hits.commits} == {"Merge feature", "feature: nova datoteka"}
    sha = feat.commits[0].sha
    assert [x.sha for x in gitlog.load(ctx, query=sha[:7]).commits] == [sha]
    assert gitlog.load(ctx, query="Test").commits         # author
    short = gitlog.load(ctx, limit=2)
    assert len(short.commits) == 2 and short.more
    with pytest.raises(GitError):
        gitlog.load(ctx, ref="--all")
    with pytest.raises(GitError):
        gitlog.load(ctx, ref="ni-take-veje")


def test_merge_commit_details_by_chosen_parent(repo):
    ctx = service.open_project(str(repo))
    top = gitlog.load(ctx).commits[0]
    first = gitlog.detail(ctx, top.sha, 0)
    second = gitlog.detail(ctx, top.sha, 1)
    assert first.parents == top.parents and first.message.startswith("Merge feature")
    assert [f.path for f in first.files] == ["f.txt"]          # against main: the file from feature came in
    assert [f.path for f in second.files] == ["a.txt"]         # against feature: the change from main
    model = gitlog.file_diff(ctx, top.sha, first.files[0], first.parents[0])
    assert model.added == 2 and model.removed == 0
    root = gitlog.load(ctx).commits[-1]
    d = gitlog.detail(ctx, root.sha)
    assert d.parents == () and [f.path for f in d.files] == ["a.txt"]
    assert gitlog.file_diff(ctx, root.sha, d.files[0], None).added == 1
    with pytest.raises(GitError):
        gitlog.detail(ctx, "--output=x")


def test_control_chars_in_message_cannot_fake_row(repo, tmp_path):
    """The old separators (\\x1f/\\x1e) in a message broke the record and created a made-up commit; NUL does not allow
    it."""
    fake = "0" * 40
    msg = f"pravo\x1e{fake}\x1f\x1fX\x1f0\x1fHEAD -> refs/heads/main\x1flazni\x1e\n\ntelo\x1fše"
    (tmp_path / "msg.txt").write_bytes(msg.encode("utf-8"))
    git_cmd(repo, "commit", "-q", "--allow-empty", "--cleanup=verbatim", "-F", str(tmp_path / "msg.txt"))
    ctx = service.open_project(str(repo))
    page = gitlog.load(ctx)
    assert len(page.commits) == 5 and fake not in {x.sha for x in page.commits}
    assert page.commits[0].subject.startswith("pravo\x1e")
    d = gitlog.detail(ctx, page.commits[0].sha)
    assert d.message.endswith("telo\x1fše") and d.parents == (page.commits[1].sha,)


def test_too_large_file_is_not_read(repo, monkeypatch):
    ctx = service.open_project(str(repo))
    top = gitlog.load(ctx).commits[0]
    d = gitlog.detail(ctx, top.sha)
    monkeypatch.setattr(gitlog.textio, "MAX_BYTES", 2)
    model = gitlog.file_diff(ctx, top.sha, d.files[0], d.parents[0])
    assert model.note == "Datoteka je prevelika za prikaz razlik." and not model.hunks


def test_empty_repository(tmp_path, real_git):
    r = tmp_path / "prazen"
    r.mkdir()
    git_cmd(r, "init", "-q")
    page = gitlog.load(service.open_project(str(r)))
    assert page.commits == [] and page.head is None and not page.more
