"""Git Log display as in JetBrains: date (today/yesterday), short time, dimmed commits outside the current branch."""
from datetime import datetime

from agenticworkspace import i18n
from agenticworkspace.git.log import LogCommit, LogPage, Ref, Row
from agenticworkspace.ui.components.git_log import fmt_short, fmt_time, head_ancestors, table_rows

NOW = datetime(2026, 11, 24, 12, 0)


def _ts(*args: int) -> int:
    return int(datetime(*args).timestamp())


def test_fmt_time_today_yesterday_and_date() -> None:
    assert fmt_time(_ts(2026, 11, 24, 9, 5), NOW) == "danes 09:05"
    assert fmt_time(_ts(2026, 11, 23, 18, 50), NOW) == "včeraj 18:50"
    assert fmt_time(_ts(2026, 11, 21, 19, 47), NOW) == "21. 11. 2026 19:47"
    assert fmt_time(0, NOW) == ""


def test_fmt_short() -> None:
    assert fmt_short(_ts(2026, 11, 24, 11, 59, 30), NOW) == "zdaj"
    assert fmt_short(_ts(2026, 11, 24, 11, 51), NOW) == "pred 9 min"
    assert fmt_short(_ts(2026, 11, 24, 8, 11), NOW) == "08:11"
    assert fmt_short(_ts(2026, 11, 23, 8, 11), NOW) == "včeraj"
    assert fmt_short(_ts(2026, 11, 2, 8, 11), NOW) == "2. 11."
    assert fmt_short(_ts(2025, 5, 3, 8, 11), NOW) == "3. 5. 2025"


def test_fmt_time_en() -> None:
    i18n.init("en")
    now = datetime(2026, 12, 17, 20, 0)
    assert fmt_time(int(datetime(2026, 12, 17, 12, 23).timestamp()), now) == "Today 12:23"
    assert fmt_time(int(datetime(2026, 11, 21, 19, 47).timestamp()), now) == "Nov 21, 2026 19:47"
    assert fmt_short(int(datetime(2026, 12, 17, 19, 51).timestamp()), now) == "9 min ago"


def _c(sha: str, *parents: str, refs: tuple[Ref, ...] = ()) -> LogCommit:
    return LogCommit(sha * 8, tuple(p * 8 for p in parents), "Ana", _ts(2026, 11, 24, 10, 0), refs, f"commit {sha}")


def _page(commits: list[LogCommit], head: str | None, graph: bool = True) -> LogPage:
    rows = [Row(0, 0, (), 1) for _ in commits] if graph else None
    return LogPage(commits, rows, False, head * 8 if head else None)


def test_head_ancestors_dims_only_commits_outside_current_branch() -> None:
    # d (other branch) ─┐   c (HEAD) → b → a ;  d → a
    page = _page([_c("d", "a"), _c("c", "b"), _c("b", "a"), _c("a")], "c")
    assert head_ancestors(page) == {"c" * 8, "b" * 8, "a" * 8}
    rows = table_rows(page)
    assert [v["dim"] for v in rows] == [True, False, False, False]
    assert [v["head"] for v in rows] == [False, True, False, False]
    assert all(v["dshort"] and v["date"] for v in rows)


def test_nothing_dimmed_without_graph_or_head() -> None:
    commits = [_c("d", "a"), _c("a")]
    assert head_ancestors(_page(commits, "c")) is None                 # HEAD is not on the page
    assert head_ancestors(_page(commits, "a", graph=False)) is None     # search: no graph
    assert head_ancestors(_page(commits, None)) is None
    assert not any(v["dim"] for v in table_rows(_page(commits, "c")))


def test_refs_in_rows() -> None:
    refs = (Ref("dev", "local", True), Ref("origin/dev", "remote"), Ref("v1.0", "tag"))
    row = table_rows(_page([_c("a", refs=refs)], "a"))[0]
    assert row["refs"] == [["dev", "local", True], ["origin/dev", "remote", False], ["v1.0", "tag", False]]
    assert row["subject"] == "commit a" and row["short"] == "aaaaaaaa"
