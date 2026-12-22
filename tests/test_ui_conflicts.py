"""The workspace page during a conflict: notice, file list, Merge Tool, marking, continuing."""
import subprocess

from nicegui import ui
from nicegui.testing import User

from agenticworkspace.git import conflicts
from agenticworkspace.git.runner import GitRunner
from agenticworkspace.projects import service
from agenticworkspace.ui.components import conflict_list
from conftest import git_cmd, wait_until

BASE = "".join(f"vrstica {i}\n" for i in range(1, 11))


def _repo(tmp_path):
    repo = tmp_path / "repo ui"
    repo.mkdir()
    git_cmd(repo, "init", "-q", "-b", "main")
    git_cmd(repo, "config", "user.name", "Test")             # the app makes the merge commit (without `-c user.*`)
    git_cmd(repo, "config", "user.email", "test@example.com")
    (repo / "a.txt").write_text(BASE, encoding="utf-8")
    git_cmd(repo, "add", "-A")
    git_cmd(repo, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "-m", "osnova")
    git_cmd(repo, "checkout", "-q", "-b", "feature")
    (repo / "a.txt").write_text(BASE.replace("vrstica 5", "feature 5"), encoding="utf-8")
    git_cmd(repo, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qam", "f")
    git_cmd(repo, "checkout", "-q", "main")
    (repo / "a.txt").write_text(BASE.replace("vrstica 5", "main 5"), encoding="utf-8")
    git_cmd(repo, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qam", "m")
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", "merge", "feature"],
                   cwd=repo, capture_output=True)
    return repo


async def test_conflict_notice_and_merge_tool(user: User, tmp_path, real_git):
    repo = _repo(tmp_path)
    ctx = service.open_project(str(repo))
    assert conflicts.list_conflicts(ctx)[1]
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="conflict-open")
    user.find("conflict-open").click()                 # the banner opens the dialog with the file list
    user.find(marker="conflicts-window:a.txt").click()          # a click selects the row
    user.find(marker="conflicts-resolve").click()             # "Resolve …" opens the three-pane dialog
    await user.should_see(marker="merge-left")              # the Merge Tool dialog is loaded
    user.find("merge-left").click()
    user.find("merge-save").click()
    text = lambda: (repo / "a.txt").read_text(encoding="utf-8")  # noqa: E731
    await wait_until(lambda: "<<<<<<<" not in text())
    assert "main 5" in text() and "feature 5" not in text()
    # saved ≠ resolved: Git still sees a conflict
    assert conflicts.unmerged(ctx, GitRunner(ctx))


async def test_double_click_opens_merge(user: User, tmp_path, real_git):
    """A click (first half of a double click) on a row must not re-render, otherwise "dblclick" hits a deleted
    element."""
    repo = tmp_path / "repo dva"
    repo.mkdir()
    git_cmd(repo, "init", "-q", "-b", "main")
    commit = ("-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q")
    for name in ("a.txt", "b.txt"):
        (repo / name).write_text(BASE, encoding="utf-8")
    git_cmd(repo, "add", "-A")
    git_cmd(repo, *commit, "-m", "osnova")
    for branch, word in (("feature", "feature 5"), ("main", "main 5")):
        git_cmd(repo, "checkout", "-q", *(["-b"] if branch == "feature" else []), branch)
        for name in ("a.txt", "b.txt"):
            (repo / name).write_text(BASE.replace("vrstica 5", word), encoding="utf-8")
        git_cmd(repo, *commit, "-am", word)
    subprocess.run(["git", *commit[:4], "merge", "feature"], cwd=repo, capture_output=True)
    ctx = service.open_project(str(repo))
    assert len(conflicts.unmerged(ctx, GitRunner(ctx))) == 2
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="conflict-open")
    user.find("conflict-open").click()
    await user.should_see(marker="conflicts-window:b.txt")
    row = user.find(marker="conflicts-window:b.txt")
    before = next(iter(row.elements))
    assert "aw-row--on" not in before.classes                    # the first one (a.txt) is selected by default
    row.click()
    after = user.find(marker="conflicts-window:b.txt")
    assert next(iter(after.elements)) is before                   # the same row, not a new one
    assert "aw-row--on" in before.classes
    after.trigger("dblclick")
    await user.should_see(marker="merge-left")
    # Esc must work right after opening: Quasar focuses the card with `autofocus` (otherwise .q-dialog__inner, where
    # `keydown.esc` on the card does not fire)
    card = next(iter(user.find(marker="merge-dialog").elements)).default_slot.children[0]
    assert "autofocus" in card.props and card.props.get("tabindex") == "-1"


async def test_path_with_quotes_does_not_inject_attributes(user: User):
    """A path from the repository goes into `aria-label` outside the `props()` string: `"` does not inject an attribute,
    `\\` does not break the page."""
    path = 'mapa/a" onmouseover="alert(1)\\x.txt'

    @ui.page("/_test_quotes")
    def side() -> None:
        f = conflicts.ConflictFile(path=path, kind="both_modified", stages=frozenset({1, 2, 3}), state="waiting")
        conflict_list.render(None, (f,), "all", on_open=lambda _p: None, on_filter=lambda _f: None,
                             on_continue=_noop, on_abort=_noop)

    await user.open("/_test_quotes")
    row = next(iter(user.find(marker=f"conflict:{path}").elements))
    assert row.props["aria-label"].startswith(path + ": ")
    assert "onmouseover" not in row.props


async def _noop() -> None:
    return None


async def test_merge_from_panel_before_conflict_list(user: User, tmp_path, real_git, monkeypatch):
    """The Changes panel shows a conflict before `list_conflicts` ends; Merge must read the operation by itself."""
    repo = _repo(tmp_path)
    ctx = service.open_project(str(repo))
    monkeypatch.setattr(conflicts, "list_conflicts", lambda *_a, **_k: (None, []))   # the list has not arrived yet
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="change:conflict:a.txt")
    user.find(marker="change:conflict:a.txt").click()
    await user.should_see(marker="merge-left")
    await user.should_see(marker="merge-head-left")
    assert user.find(marker="merge-head-left").elements.pop().text == "Trenutna veja: main"
    assert user.find(marker="merge-head-right").elements.pop().text == "Spremembe iz: feature"


async def test_mark_resolved_and_continue(user: User, tmp_path, real_git):
    repo = _repo(tmp_path)
    ctx = service.open_project(str(repo))
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="conflict-open")
    user.find("conflict-open").click()                 # the banner opens the dialog with the file list
    user.find(marker="conflicts-window:a.txt").click()          # a click selects the row
    user.find(marker="conflicts-resolve").click()             # "Resolve …" opens the three-pane dialog
    await user.should_see(marker="merge-left")              # the Merge Tool dialog is loaded
    user.find("merge-left").click()
    user.find("merge-mark-resolved").click()
    await user.should_see("se izvede `git add` samo za to datoteko", retries=30)
    user.find(marker="confirm").click()
    await wait_until(lambda: not conflicts.unmerged(ctx, GitRunner(ctx)))
    assert "<<<<<<<" not in (repo / "a.txt").read_text(encoding="utf-8")
    # the merge is not finished yet: the app made no commit by itself
    assert (repo / ".git" / "MERGE_HEAD").exists()


async def test_conflicts_dialog_merge_tool_and_completion(user: User, tmp_path, real_git):
    """On a conflict a modal dialog: files and conflict count; click → Merge Tool; when all is resolved, the dialog
    again with "Continue merge" → merge commit."""
    repo = _repo(tmp_path)
    ctx = service.open_project(str(repo))
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="conflicts-window-blocks:a.txt")
    # the simulation does not hide a closed dialog (it only looks at `visible`) — we check the dialog's value instead
    dialog = next(iter(user.find(marker="conflicts-window").elements)).parent_slot.parent
    assert dialog.value is True
    assert next(iter(user.find(marker="conflicts-window-blocks:a.txt").elements)).text == "1 konflikt"
    continue_btn = next(iter(user.find(marker="conflicts-window-continue").elements))
    assert not continue_btn.enabled                         # not resolved yet
    user.find(marker="conflicts-window:a.txt").click()          # a click selects the row
    user.find(marker="conflicts-resolve").click()             # "Resolve …" opens the three-pane dialog
    await user.should_see(marker="merge-left")              # the Merge Tool dialog is loaded
    assert dialog.value is False
    user.find("merge-left").click()
    user.find("merge-mark-resolved").click()
    await user.should_see("se izvede `git add` samo za to datoteko", retries=30)
    user.find(marker="confirm").click()
    await user.should_see("Vse konfliktne datoteke so razrešene.", retries=50)
    await wait_until(lambda: dialog.value is True)
    continue_btn = next(iter(user.find(marker="conflicts-window-continue").elements))
    assert continue_btn.enabled
    user.find(marker="conflicts-window-continue").click()
    await user.should_see(marker="continue-message")
    user.find(marker="continue-confirm").click()
    await wait_until(lambda: not (repo / ".git" / "MERGE_HEAD").exists())
    assert len(git_cmd(repo, "rev-list", "--parents", "-n", "1", "HEAD").split()) == 3      # two parents


async def test_abort_operation_needs_confirmation(user: User, tmp_path, real_git):
    repo = _repo(tmp_path)
    ctx = service.open_project(str(repo))
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="conflict-open")
    user.find("conflict-open").click()                 # the banner opens the dialog with the file list
    user.find(marker="conflicts-window:a.txt").click()          # a click selects the row
    user.find(marker="conflicts-resolve").click()             # "Resolve …" opens the three-pane dialog
    await user.should_see(marker="merge-left")              # the Merge Tool dialog is loaded
    user.find("merge-abort").click()
    await user.should_see("Prekliči")  # confirmation dialog with an explanation
    assert (repo / ".git" / "MERGE_HEAD").exists()  # nothing happens without confirmation
    user.find(marker="confirm").click()
    await wait_until(lambda: not (repo / ".git" / "MERGE_HEAD").exists())


def _repo_two(tmp_path):
    """Merge with two conflicting files (a.txt, b.txt)."""
    repo = tmp_path / "repo dve"
    repo.mkdir()
    git_cmd(repo, "init", "-q", "-b", "main")
    for name in ("a.txt", "b.txt"):
        (repo / name).write_text(BASE, encoding="utf-8")
    git_cmd(repo, "add", "-A")
    git_cmd(repo, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "-m", "osnova")
    git_cmd(repo, "checkout", "-q", "-b", "feature")
    for name in ("a.txt", "b.txt"):
        (repo / name).write_text(BASE.replace("vrstica 5", "feature 5"), encoding="utf-8")
    git_cmd(repo, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qam", "f")
    git_cmd(repo, "checkout", "-q", "main")
    for name in ("a.txt", "b.txt"):
        (repo / name).write_text(BASE.replace("vrstica 5", "main 5"), encoding="utf-8")
    git_cmd(repo, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qam", "m")
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", "merge", "feature"],
                   cwd=repo, capture_output=True)
    return repo


def _result(user: User):
    return next(iter(user.find(marker="merge-result").elements))


async def test_merge_dialog_right_both_and_manual(user: User, tmp_path, real_git):
    """Modal dialog: right side, both sides, manual fix of the result; "Save result" saves everything."""
    repo = _repo(tmp_path)
    ctx = service.open_project(str(repo))
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="conflicts-window:a.txt")
    user.find(marker="conflicts-window:a.txt").click()          # a click selects the row
    user.find(marker="conflicts-resolve").click()             # "Resolve …" opens the three-pane dialog
    await user.should_see(marker="merge-left")
    dialog = next(iter(user.find(marker="merge-dialog").elements))
    assert dialog.value is True                                          # the Merge Tool is a modal dialog, not a tab
    assert "Datoteka 1 od 1" in next(iter(user.find(marker="merge-files").elements)).text
    user.find("merge-right").click()
    assert "feature 5" in _result(user).value and "main 5" not in _result(user).value
    user.find("merge-both_lr").click()
    text = _result(user).value
    assert text.index("main 5") < text.index("feature 5")
    _result(user).set_value(text.replace("feature 5", "ročno 5"))   # manual fix in the result
    await user.should_see(marker="merge-unsaved")
    user.find("merge-save").click()
    await wait_until(lambda: "ročno 5" in (repo / "a.txt").read_text(encoding="utf-8"))
    assert conflicts.unmerged(ctx, GitRunner(ctx))                     # saved ≠ resolved


async def test_merge_dialog_next_file(user: User, tmp_path, real_git):
    repo = _repo_two(tmp_path)
    ctx = service.open_project(str(repo))
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="conflicts-window:a.txt")
    user.find(marker="conflicts-window:a.txt").click()          # a click selects the row
    user.find(marker="conflicts-resolve").click()             # "Resolve …" opens the three-pane dialog
    await user.should_see(marker="merge-left")
    user.find("merge-left").click()
    user.find("merge-mark-resolved").click()
    await user.should_see("se izvede `git add` samo za to datoteko", retries=30)
    user.find(marker="confirm").click()
    await user.should_see(marker="merge-next-file")
    user.find(marker="merge-next-file").click()
    await wait_until(lambda: any(e.text == "b.txt" for e in user.find(marker="merge-path").elements
                              if not e.is_deleted))
    await user.should_see(marker="merge-left")
    dialogs = [e for e in user.find(marker="merge-dialog").elements if not e.is_deleted]
    assert len(dialogs) == 1 and dialogs[0].value is True                    # one dialog at a time
    counter = lambda: next(iter(user.find(marker="merge-files").elements)).text  # noqa: E731
    await wait_until(lambda: counter() == "Datoteka 2 od 2 · nerešenih datotek: 1")     # after the state refresh


async def test_after_picking_side_jump_to_next_conflict(user: User, tmp_path, real_git):
    """As in JetBrains: "Left" resolves the current part and moves to the next unresolved one, "Right" applies to that
    one."""
    repo = tmp_path / "repo dva dela"
    repo.mkdir()
    git_cmd(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text(BASE, encoding="utf-8")
    git_cmd(repo, "add", "-A")
    git_cmd(repo, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "-m", "osnova")
    git_cmd(repo, "checkout", "-q", "-b", "feature")
    (repo / "a.txt").write_text(BASE.replace("vrstica 2\n", "feature 2\n").replace("vrstica 9\n", "feature 9\n"),
                                encoding="utf-8")
    git_cmd(repo, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qam", "f")
    git_cmd(repo, "checkout", "-q", "main")
    (repo / "a.txt").write_text(BASE.replace("vrstica 2\n", "main 2\n").replace("vrstica 9\n", "main 9\n"),
                                encoding="utf-8")
    git_cmd(repo, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qam", "m")
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", "merge", "feature"],
                   cwd=repo, capture_output=True)
    ctx = service.open_project(str(repo))
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="conflicts-window:a.txt")
    user.find(marker="conflicts-window:a.txt").click()          # a click selects the row
    user.find(marker="conflicts-resolve").click()             # "Resolve …" opens the three-pane dialog
    await user.should_see(marker="merge-left")
    position = lambda: next(iter(user.find(marker="merge-position").elements)).text  # noqa: E731
    assert position() == "Konflikt 1 od 2"
    user.find("merge-left").click()
    assert position() == "Konflikt 2 od 2"
    user.find("merge-right").click()
    text = _result(user).value
    assert "main 2" in text and "feature 9" in text and "<<<<<<<" not in text


def _text(user: User, marker: str) -> str:
    el = next(iter(user.find(marker=marker).elements))
    return " ".join(getattr(c, "text", "") for c in [el, *el.descendants()])


async def test_conflicts_dialog_state_sides_search_and_accept_left(user: User, tmp_path, real_git):
    """The table shows the state of both sides from Git; search filters; "Accept left" applies to the whole file only
    after confirmation and is logged in "Git operations"."""
    from agenticworkspace.git import oplog

    oplog.reset()
    repo = _repo(tmp_path)
    ctx = service.open_project(str(repo))
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="conflicts-window:a.txt")
    assert "spremenjeno" in _text(user, "conflicts-side-left:a.txt")
    assert "spremenjeno" in _text(user, "conflicts-side-right:a.txt")
    assert "main" in _text(user, "conflicts-head-left") and "feature" in _text(user, "conflicts-head-right")
    user.find(marker="conflicts-search").type("ni-take")
    await user.should_see("Ni datotek, ki bi ustrezale iskanju.")
    user.find(marker="conflicts-search").clear()
    await user.should_see(marker="conflicts-window:a.txt")
    user.find(marker="conflicts-accept-left").click()
    await user.should_see("Za CELO datoteko")
    assert conflicts.unmerged(ctx, GitRunner(ctx))           # nothing happens without confirmation
    user.find(marker="confirm").click()
    await wait_until(lambda: not conflicts.unmerged(ctx, GitRunner(ctx)))
    text = (repo / "a.txt").read_text(encoding="utf-8")
    assert "main 5" in text and "feature 5" not in text and "<<<<<<<" not in text
    assert (repo / ".git" / "MERGE_HEAD").exists()            # the operation is not finished automatically
    await wait_until(lambda: any(e.action == "Sprejmi celo datoteko" and e.ok for e in oplog.entries(ctx.id)))


async def test_merge_markers_hidden_and_draft_on_disconnect(user: User, tmp_path, real_git):
    """Raw markers are hidden in the result (shown on request); on a disconnect the unsaved result stays in memory, a
    reconnect does not duplicate subscriptions, a new page (after the client is deleted) restores the result."""
    from agenticworkspace import events
    from agenticworkspace.ui.components import merge_tool

    merge_tool.DRAFTS.clear()
    repo = _repo(tmp_path)
    ctx = service.open_project(str(repo))
    op = conflicts.list_conflicts(ctx)[0]
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="conflicts-window:a.txt")
    user.find(marker="conflicts-resolve").click()
    await user.should_see(marker="merge-left")
    result = next(iter(user.find(marker="merge-result").elements))
    # the middle shows the base (common ancestor), without markers and without either side
    assert "<<<<<<<" not in result.value and "vrstica 5" in result.value and "main 5" not in result.value
    assert any("aw-cm-unres" in d.get("class", "") for d in result.decorations)
    user.find("merge-left").click()                      # unsaved result
    assert "<<<<<<<" in (repo / "a.txt").read_text(encoding="utf-8")
    client = user.client
    assert client is not None
    before = {t: len(h) for t, h in events._handlers.items()}
    for handler in list(client.disconnect_handlers):     # a short disconnect (e.g. a frozen window)
        client.safe_invoke(handler)
    key = (ctx.id, "a.txt", op.op_id)
    assert key in merge_tool.DRAFTS
    assert "main 5" in merge_tool.DRAFTS[key].text and "<<<<<<<" not in merge_tool.DRAFTS[key].text
    user.find(marker="merge-undo").click()          # undone: no draft on the next disconnect
    for handler in list(client.disconnect_handlers):
        client.safe_invoke(handler)
    assert key not in merge_tool.DRAFTS
    user.find(marker="merge-redo").click()
    for handler in list(client.disconnect_handlers):
        client.safe_invoke(handler)
    assert key in merge_tool.DRAFTS
    for handler in list(client.connect_handlers):        # back in time: subscriptions stay, no duplicates
        client.safe_invoke(handler)
    assert {t: len(h) for t, h in events._handlers.items()} == before
    # the page reloads (disconnect longer than reconnect_timeout): the Merge dialog restores the result
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="conflict-open")
    user.find("conflict-open").click()
    user.find(marker="conflicts-resolve").click()
    await user.should_see(marker="merge-restored")
    await user.should_see("Obnovljen je neshranjen rezultat")
    user.find("merge-save").click()
    text = lambda: (repo / "a.txt").read_text(encoding="utf-8")  # noqa: E731
    await wait_until(lambda: "<<<<<<<" not in text())
    assert "main 5" in text() and key not in merge_tool.DRAFTS
    # the old client is deleted only now (after reconnect_timeout): its stale state must not bring back the draft
    for handler in list(client.delete_handlers):
        client.safe_invoke(handler)
    assert key not in merge_tool.DRAFTS


# --- behavior as in IntelliJ: "×" on the edge, magic wand, conflict list -----------------------------------------
def _repo_from(tmp_path, base: str, main: str, feature: str):
    """Merge `feature` into `main` with a single file a.txt; the contents decide the conflicts."""
    repo = tmp_path / "repo vedenje"
    repo.mkdir()
    ident = ("-c", "user.name=T", "-c", "user.email=t@example.com")
    git_cmd(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text(base, encoding="utf-8")
    git_cmd(repo, "add", "-A")
    git_cmd(repo, *ident, "commit", "-q", "-m", "osnova")
    git_cmd(repo, "checkout", "-q", "-b", "feature")
    (repo / "a.txt").write_text(feature, encoding="utf-8")
    git_cmd(repo, *ident, "commit", "-qam", "f")
    git_cmd(repo, "checkout", "-q", "main")
    (repo / "a.txt").write_text(main, encoding="utf-8")
    git_cmd(repo, *ident, "commit", "-qam", "m")
    subprocess.run(["git", *ident, "merge", "feature"], cwd=repo, capture_output=True)
    return repo


async def _open_merge(user: User, repo):
    ctx = service.open_project(str(repo))
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="conflicts-window:a.txt")
    user.find(marker="conflicts-window:a.txt").click()
    user.find(marker="conflicts-resolve").click()
    await user.should_see(marker="merge-left")
    return ctx


def _links(user: User, side: str) -> list[dict]:
    edge = next(e for e in user.find(marker=f"merge-links-{side}").elements if not e.is_deleted)
    return edge._props["links"]


def _actions(user: User, side: str, link: str) -> list[str]:
    return [a["act"] for k in _links(user, side) if k["id"] == link for a in k["acts"]]


def _position(user: User) -> str:
    return next(iter(user.find(marker="merge-position").elements)).text


async def test_edge_reject_both_sides_resolves_with_middle(user: User, tmp_path, real_git):
    """"×" next to the arrow rejects a side; when both are rejected, the conflict is resolved with what is in the middle
    (the base)."""
    repo = _repo(tmp_path)
    await _open_merge(user, repo)
    await wait_until(lambda: _actions(user, "left", "k0") == ["apply", "ignore"]
                  and _actions(user, "right", "k0") == ["apply", "ignore"])
    await user.should_not_see(marker="merge-next-unresolved")       # one conflict: the number button is enough
    user.find(marker="merge-links-left").trigger("act", {"link": "k0", "act": "ignore"})
    await wait_until(lambda: _actions(user, "left", "k0") == [])          # the rejected side has no buttons left
    assert next(k for k in _links(user, "left") if k["id"] == "k0")["cls"] == "other"
    assert next(k for k in _links(user, "right") if k["id"] == "k0")["cls"] == "conf"
    assert _actions(user, "right", "k0") == ["apply", "ignore"]        # the other side is still undecided
    user.find(marker="merge-links-right").trigger("act", {"link": "k0", "act": "ignore"})
    # both rejected: resolved with the middle; the arrows stay in case the user changes their mind, "×" does not
    await wait_until(lambda: _actions(user, "right", "k0") == ["apply"] and _actions(user, "left", "k0") == ["apply"])
    assert {k["cls"] for s in ("left", "right") for k in _links(user, s) if k["id"] == "k0"} == {"manual"}
    user.find("merge-save").click()
    text = lambda: (repo / "a.txt").read_text(encoding="utf-8")  # noqa: E731
    await wait_until(lambda: "<<<<<<<" not in text())
    assert "vrstica 5" in text() and "main 5" not in text() and "feature 5" not in text()


async def test_magic_wand_merges_by_words_and_skips_rejected_change(user: User, tmp_path, real_git):
    base = BASE.replace("vrstica 5\n", "alfa beta gama\n")
    repo = _repo_from(tmp_path, base, base.replace("alfa", "ALFA"),
                    base.replace("gama", "GAMA").replace("vrstica 9\n", "feature 9\n"))
    await _open_merge(user, repo)
    assert "alfa beta gama" in _result(user).value                   # the middle shows the base
    user.find(marker="merge-wand").click()
    await wait_until(lambda: "ALFA beta GAMA" in _result(user).value)
    await user.should_see("rešenih konfliktov 1")
    # a non-conflicting change of the right side no longer in the result: it has an arrow and "×"
    _result(user).set_value(_result(user).value.replace("feature 9", "vrstica 9"))
    missing = lambda: [k["id"] for k in _links(user, "right")  # noqa: E731
                      if [a["act"] for a in k["acts"]] == ["apply", "ignore"]]
    await wait_until(lambda: len(missing()) == 1)
    user.find(marker="merge-links-right").trigger("act", {"link": missing()[0], "act": "ignore"})
    await wait_until(lambda: missing() == [])
    user.find(marker="merge-wand").click()  # the wand does not bring back rejected changes
    await user.should_see("Ni ničesar enostavnega")
    assert "feature 9" not in _result(user).value


async def test_more_than_seven_conflicts_list_and_next_unresolved(user: User, tmp_path, real_git):
    base = "".join(f"vrstica {i}\n" for i in range(1, 41))
    def side(name: str) -> str:
        text = base
        for i in range(2, 38, 5):                                      # 8 separate conflicts
            text = text.replace(f"vrstica {i}\n", f"{name} {i}\n")
        return text
    repo = _repo_from(tmp_path, base, side("main"), side("feature"))
    await _open_merge(user, repo)
    assert _position(user) == "Konflikt 1 od 8"
    await user.should_see(marker="merge-next-unresolved")
    buttons = [e for e in user.client.elements.values() if "aw-merge-chips" in e.classes and not e.is_deleted]
    assert len(buttons) == 1 and not list(buttons[0].descendants())        # above 7 there are no number buttons
    assert len(user.find(marker="merge-conflict:8").elements) == 1
    user.find(marker="merge-conflict:5").click()                       # drop-down list: jump to the chosen conflict
    assert _position(user) == "Konflikt 5 od 8"
    user.find("merge-left").click()                                    # resolve 5, jump to 6
    assert _position(user) == "Konflikt 6 od 8"
    user.find(marker="merge-prev").click()
    user.find(marker="merge-prev").click()
    assert _position(user) == "Konflikt 4 od 8"
    user.find(marker="merge-next-unresolved").click()               # skips the resolved one
    assert _position(user) == "Konflikt 6 od 8"


async def test_navigation_on_change_updates_only_changed_widgets(user: User, tmp_path, real_git):
    """Selecting and resolving a conflict does not rebuild the list: the widgets stay the same, only their state
    changes."""
    base = "".join(f"vrstica {i}\n" for i in range(1, 21))
    def side(name: str) -> str:
        text = base
        for i in (3, 10, 17):                                          # 3 separate conflicts
            text = text.replace(f"vrstica {i}\n", f"{name} {i}\n")
        return text
    repo = _repo_from(tmp_path, base, side("main"), side("feature"))
    await _open_merge(user, repo)
    assert _position(user) == "Konflikt 1 od 3"
    row = lambda n: next(e for e in user.find(marker=f"merge-conflict:{n}").elements  # noqa: E731
                             if not e.is_deleted)
    def buttons():
        strip = next(e for e in user.client.elements.values() if "aw-merge-chips" in e.classes and not e.is_deleted)
        return list(strip.default_slot.children)
    def tag(n: int):
        return list(row(n).default_slot.children)[1]
    before = [e.id for e in buttons()] + [row(n).id for n in (1, 2, 3)]
    assert len(buttons()) == 3 and "aw-chip-btn--on" in buttons()[0].classes
    user.find(marker="merge-conflict:3").click()                       # selection: only the current marker moves
    assert _position(user) == "Konflikt 3 od 3"
    assert ["aw-chip-btn--on" in e.classes for e in buttons()] == [False, False, True]
    assert ["aw-merge-menu-item--on" in row(n).classes for n in (1, 2, 3)] == [False, False, True]
    user.find(marker="merge-conflict:2").click()
    user.find("merge-left").click()                                    # resolve 2, jump to 3
    assert _position(user) == "Konflikt 3 od 3"
    assert ["aw-tag--done" in e.classes for e in buttons()] == [False, True, False]
    assert ["aw-tag--wait" in e.classes for e in buttons()] == [True, False, True]
    assert [tag(n).text for n in (1, 2, 3)] == ["nerešen", "rešen", "nerešen"]
    assert "aw-tag--done" in tag(2).classes and "aw-tag--wait" not in tag(2).classes
    assert buttons()[1]._props["aria-label"] == "Konflikt 2: rešen"
    assert [e.id for e in buttons()] + [row(n).id for n in (1, 2, 3)] == before     # nothing was rebuilt
    user.find(marker="merge-undo").click()                       # undo returns the state on the same widgets
    assert ["aw-tag--done" in e.classes for e in buttons()] == [False, False, False]
    assert [e.id for e in buttons()] + [row(n).id for n in (1, 2, 3)] == before


async def test_close_asks_on_hand_edited_unresolved_middle(user: User, tmp_path, real_git):
    """A manual fix of an unresolved part does not change the file's text, but would be lost on close: the dialog
    asks."""
    repo = _repo(tmp_path)
    await _open_merge(user, repo)
    _result(user).set_value(_result(user).value.replace("vrstica 5", "ročno 5"))
    user.find(marker="merge-close").click()
    await user.should_see(marker="unsaved-window")
    await user.should_see("Ročni popravek nerešenega konflikta")
    user.find(marker="unsaved-cancel").click()
    dialog = next(e for e in user.find(marker="merge-dialog").elements if not e.is_deleted)
    assert dialog.value is True
    assert "<<<<<<<" in (repo / "a.txt").read_text(encoding="utf-8")


async def test_first_unresolved_conflict_revealed_on_open(user: User, tmp_path, real_git, monkeypatch):
    """When the edge attaches to the editors, the result scrolls to the first unresolved conflict — once per edge, not
    on every later attach (that would move the user's view)."""
    base = "".join(f"vrstica {i}\n" for i in range(1, 41))
    repo = _repo_from(tmp_path, base, base.replace("vrstica 30\n", "main 30\n"),
                    base.replace("vrstica 30\n", "feature 30\n"))
    revealed: list[int] = []
    monkeypatch.setattr(ui.codemirror, "reveal_line", lambda _self, line, *a, **k: revealed.append(line))
    await _open_merge(user, repo)
    assert revealed == []                                              # the editors are not in the browser yet
    user.find(marker="merge-links-left").trigger("ready")
    assert revealed == [30]
    user.find(marker="merge-links-right").trigger("ready")
    assert revealed == [30, 30]
    user.find(marker="merge-links-left").trigger("ready")           # attaching again does not move the view
    assert revealed == [30, 30]
