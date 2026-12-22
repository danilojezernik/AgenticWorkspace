"""Git operations log: masking credentials, start/end, success and error, separate per project."""
import pytest

from agenticworkspace import events
from agenticworkspace.git import oplog
from agenticworkspace.git.actions import ActionResult
from agenticworkspace.git.errors import GitError


@pytest.fixture(autouse=True)
def _clean():
    oplog.reset()
    yield
    oplog.reset()


# Fake credentials are built from pieces: Studio's secret detector reads code lines on commit and push.
@pytest.mark.parametrize("given, secret", [
    ("push https://janez:" + "skrivnost123" + "@github.com/a/b.git", "skrivnost123"),
    ("remote: ghp_abcdefghijklmnopqrstuvwxyz0123", "ghp_abcdefghijklmnopqrstuvwxyz0123"),
    ("fatal: github_pat_" + "11AAAAAAA0123456789_abcdef", "github_pat_" + "11AAAAAAA0123456789_abcdef"),
    ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
    ("http.extraheader=Authorization: Bearer abcdefghijklmnop", "abcdefghijklmnop"),
    ("https://gitlab.com/x.git?private_token=tajno42&x=1", "tajno42"),
    ("glpat-AbCdEfGhIjKlMnOp", "glpat-AbCdEfGhIjKlMnOp"),
    # a password with `@`, a key with a separator before it, JSON, extra headers and tokens
    ("fatal: https://u:" + "p@ss" + "@github.com/a/b.git", "ss@"),
    ("git -c http.password=tajno1 fetch", "tajno1"),
    ("tool --password=tajno2", "tajno2"),
    ("GITHUB_TOKEN=tajno3 git push", "tajno3"),
    ('{"token": "tajno4", "x": 1}', "tajno4"),
    ('{"Authorization": "Bearer ab"}', "ab"),
    ("PRIVATE-TOKEN: tajno5", "tajno5"),
    ("X-Api-Key: tajno6", "tajno6"),
    ("Cookie: seja=tajno7; drugo=8", "tajno7"),
    ("sk-ant-" + "api03-AbCdEfGhIjKlMnOpQr", "AbCdEfGhIjKlMnOpQr"),
    ("AKIA" + "ABCDEFGHIJKLMNOP", "AKIA" + "ABCDEFGHIJKLMNOP"),
    ("npm_AbCdEfGhIjKlMnOpQrStUv", "npm_AbCdEfGhIjKlMnOpQrStUv"),
    ("gldt-AbCdEfGhIjKlMnOp", "gldt-AbCdEfGhIjKlMnOp"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.podpis_xyz", "eyJzdWIiOiIxMjMifQ"),
])
def test_redact_masks_credentials(given, secret):
    out = oplog.redact(given)
    assert secret not in out and "***" in out


def test_git_error_masks_on_creation():
    exc = GitError("failed", "fatal: https://u:geslo@host/x", detail="remote: ghp_abcdefghijklmnopqrstuvwxyz0123")
    assert "geslo" not in str(exc) and "ghp_" not in exc.detail


def test_redact_keeps_plain_text():
    text = "To https://github.com/a/b.git\n   abc123..def456  main -> main"
    assert oplog.redact(text) == text


def test_record_success_and_error_per_project():
    received = []
    unsub = events.subscribe("git.oplog", lambda project_id: received.append(project_id))
    try:
        res = oplog.record(1, "Push", "main → origin", lambda: ActionResult(
            "push", "Push uspel.", "To https://u:geslo@host/r.git\n main -> main"))
        assert res.summary == "Push uspel."
        with pytest.raises(GitError):
            oplog.record(1, "Pull", "", lambda: (_ for _ in ()).throw(
                GitError("auth", "Prijava ni uspela.", "Preverite poverilnice.", "token=abcd1234 zavrnjen")))
        oplog.record(2, "Fetch", "", lambda: ActionResult("fetch", "Fetch uspel."))
    finally:
        unsub()
    e1 = oplog.entries(1)
    assert [e.action for e in e1] == ["Pull", "Push"]            # newest first
    pull, push = e1
    assert push.ok and push.state_text == "Uspelo" and push.ended is not None and push.duration_s is not None
    assert "geslo" not in push.output and "***@host" in push.output
    assert pull.state == "error" and "Prijava ni uspela" in pull.message and "abcd1234" not in pull.output
    assert [e.action for e in oplog.entries(2)] == ["Fetch"]
    assert received.count(1) == 4 and received.count(2) == 2       # start and end of each
    oplog.clear(1)
    assert oplog.entries(1) == [] and oplog.entries(2)


def test_running_until_finished_and_length_limit():
    e = oplog.start(3, "Merge", "x")
    assert e.running and e.state_text == "Teče"
    oplog.finish(e, True, "ok", "x" * (oplog.MAX_OUTPUT + 50))
    assert not e.running and e.output.endswith("(izpis je skrajšan)")
    for i in range(oplog.MAX_ENTRIES + 5):
        oplog.finish(oplog.start(3, f"A{i}"), True)
    assert len(oplog.entries(3)) == oplog.MAX_ENTRIES
