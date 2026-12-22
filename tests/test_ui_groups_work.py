"""The split centre in the workspace: the tab menu, moving between groups, the active group, the tree
(design 2026-11-29-razdeljen-urejevalnik)."""
import asyncio
import threading
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction

from agenticworkspace import settings
from agenticworkspace.core import textio
from agenticworkspace.projects import fileops, service
from agenticworkspace.terminal import manager
from agenticworkspace.ui.components import terminal_dock, theme
from agenticworkspace.ui.components.editor_groups import EditorGroups
from agenticworkspace.ui.components.git_oplog import OPS_KEY
from conftest import git_cmd, wait_until
from test_ui_terminal_dock import CountingFactory


@pytest.fixture
def project(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Moj projekt"
    root.mkdir()
    for name in ("a.py", "b.py", "c.py"):
        (root / name).write_text(f"# {name}\n", encoding="utf-8")
    return service.open_project(str(root))


@pytest.fixture
def other_project(tmp_path):
    root = tmp_path / "Drugi"
    root.mkdir()
    return service.open_project(str(root))


@pytest.fixture
def git_project(tmp_path, real_git):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Git projekt"
    root.mkdir()
    git_cmd(root, "init", "-q", "-b", "main")
    (root / "a.py").write_text("# a\n", encoding="utf-8")
    (root / "nova.txt").write_text("n\n", encoding="utf-8")
    return service.open_project(str(root))


async def _workspace(user: User, project, *files: str) -> EditorGroups:
    await user.open(f"/work?project={project.id}")
    groups = terminal_dock.ACTIVE[project.id].centre
    for rel in files:
        user.find(marker=f"tree:{rel}").click()
        await wait_until(lambda rel=rel: groups.tree.group_of(rel) is not None and _cm(user, rel) is not None)
    return groups


def _cm(user: User, rel: str) -> ui.codemirror | None:
    """The file's editor (CodeMirror in the panel named `rel`)."""
    for e in user.client.elements.values():
        if isinstance(e, ui.codemirror) and any(isinstance(a, ui.tab_panel) and a.props.get("name") == rel
                                                for a in e.ancestors()):
            return e
    return None


def _menu(user: User, groups: EditorGroups, key: str) -> None:
    """Right click on a tab: the menu is built for that tab."""
    UserInteraction(user, {groups.tab(key)}, None).trigger("contextmenu", {"x": 1, "y": 1})


def _item(user: User, marker: str) -> ui.menu_item:
    return next(iter(user.find(marker=marker).elements))


def _keys(groups: EditorGroups) -> list[list[str]]:
    return [g.keys for g in groups.tree.groups()]


async def test_split_right_moves_file(user: User, project) -> None:
    groups = await _workspace(user, project, "a.py", "b.py")
    _menu(user, groups, "b.py")
    user.find(marker="tab-split-right:b.py").click()
    assert _keys(groups) == [["a.py"], ["b.py"]]
    assert groups.tab("b.py").parent_slot.parent is groups.host("g2")[0] and groups.active_key() == "b.py"


async def test_split_disabled_for_only_tab(user: User, project) -> None:
    groups = await _workspace(user, project, "a.py")
    _menu(user, groups, "a.py")
    for m in ("tab-split-right:a.py", "tab-split-down:a.py", "tab-merge:a.py",
              "tab-close-others:a.py"):
        assert _item(user, m).props.get("disable") is True, m
    assert _item(user, "tab-move-to:a.py").props.get("disable") is True


async def test_move_to_submenu_of_other_groups(user: User, project) -> None:
    groups = await _workspace(user, project, "a.py", "b.py", "c.py")
    _menu(user, groups, "c.py")
    user.find(marker="tab-split-right:c.py").click()
    _menu(user, groups, "a.py")
    assert user.find(marker="tab-move:a.py:g2").elements
    await user.should_see("ob c.py")
    user.find(marker="tab-move:a.py:g2").click()
    assert _keys(groups) == [["b.py"], ["c.py", "a.py"]] and groups.active_key() == "a.py"


async def test_editor_move_keeps_unsaved(user: User, project) -> None:
    groups = await _workspace(user, project, "a.py", "b.py")
    cm = _cm(user, "a.py")
    cm.set_value("spremenjeno\n")
    await user.should_see(marker="unsaved:a.py")
    _menu(user, groups, "a.py")
    user.find(marker="tab-split-right:a.py").click()
    assert _cm(user, "a.py") is cm and cm.value == "spremenjeno\n"
    await user.should_see(marker="unsaved:a.py")
    assert groups.tree.group_of("a.py").id == "g2"


async def test_terminal_move_same_process(user: User, project) -> None:
    factory = CountingFactory()
    manager.get().use_factory(factory)
    groups = await _workspace(user, project, "a.py")
    dock = terminal_dock.ACTIVE[project.id]
    with user.client.content:
        s = await dock.new_terminal("center")
    await wait_until(lambda: factory.n == 1)
    pid, key = s.pid, f"s:{s.id}"
    _menu(user, groups, key)
    user.find(marker=f"tab-split-right:{key}").click()
    assert groups.tree.group_of(key).id == "g2" and key in dock.centre_items()
    _menu(user, groups, key)
    user.find(marker=f"tab-move:{key}:g1").click()
    assert _keys(groups) == [["a.py", key]]
    assert (s.pid, factory.n) == (pid, 1) and manager.get().for_project(project.id) == [s]
    assert sum(isinstance(e, ui.xterm) for e in user.client.elements.values()) == 1
    assert dock.items[key].view.xterm.parent_slot is not None


async def test_terminal_menu_in_center_has_rename_and_bottom_panel(user: User, project) -> None:
    manager.get().use_factory(CountingFactory())
    groups = await _workspace(user, project)
    dock = terminal_dock.ACTIVE[project.id]
    with user.client.content:
        s = await dock.new_terminal("center")
    key = f"s:{s.id}"
    _menu(user, groups, key)
    user.find(marker=f"tab-to-bottom:{key}").click()
    await wait_until(lambda: s.place == "bottom" and key not in dock.centre_items())
    assert groups.tree.group_of(key) is None


async def test_tab_menu_hides_tooltip(user: User, project, monkeypatch) -> None:
    """The mouse stays on the tab: the tooltip (name, folder, session) would cover the context menu — it hides when the
    menu opens."""
    manager.get().use_factory(CountingFactory())
    groups = await _workspace(user, project)
    dock = terminal_dock.ACTIVE[project.id]
    with user.client.content:
        s = await dock.new_terminal("center")
    key = f"s:{s.id}"
    calls: list[str] = []
    monkeypatch.setattr(dock.items[key].tip, "run_method", lambda name, *a, **k: calls.append(name))
    _menu(user, groups, key)
    assert calls == ["hide"]


async def test_merge_all(user: User, project) -> None:
    groups = await _workspace(user, project, "a.py", "b.py", "c.py")
    _menu(user, groups, "b.py")
    user.find(marker="tab-split-right:b.py").click()
    _menu(user, groups, "c.py")
    user.find(marker="tab-split-down:c.py").click()          # ([a] / [c]) | [b]
    assert _keys(groups) == [["a.py"], ["c.py"], ["b.py"]]
    _menu(user, groups, "a.py")
    user.find(marker="tab-merge:a.py").click()
    assert _keys(groups) == [["a.py", "c.py", "b.py"]] and groups.active_key() == "a.py"
    assert all(groups.tab(k).parent_slot.parent is groups.host("g1")[0] for k in ("a.py", "b.py", "c.py"))


async def test_close_others_in_group(user: User, project) -> None:
    groups = await _workspace(user, project, "a.py", "b.py", "c.py")
    _cm(user, "b.py").set_value("spremenjeno\n")
    _menu(user, groups, "c.py")
    user.find(marker="tab-close-others:c.py").click()
    await user.should_see(marker="unsaved-window")
    user.find(marker="unsaved-cancel").click()
    await wait_until(lambda: _keys(groups) == [["b.py", "c.py"]])     # a closed, b stays (cancel), c stays
    _menu(user, groups, "c.py")
    user.find(marker="tab-close-others:c.py").click()
    await user.should_see(marker="unsaved-window")
    user.find(marker="unsaved-discard").click()
    await wait_until(lambda: _keys(groups) == [["c.py"]])


async def test_closing_last_with_unsaved_and_cancel(user: User, project) -> None:
    """Focus 1: the last tab of a group with an unsaved file, cancel → the group and the tab stay."""
    groups = await _workspace(user, project, "a.py", "b.py")
    _menu(user, groups, "b.py")
    user.find(marker="tab-split-right:b.py").click()
    _cm(user, "b.py").set_value("spremenjeno\n")
    _menu(user, groups, "b.py")
    user.find(marker="tab-close:b.py").click()
    await user.should_see(marker="unsaved-window")
    user.find(marker="unsaved-cancel").click()
    await user.should_not_see(marker="unsaved-window")
    assert _keys(groups) == [["a.py"], ["b.py"]] and _cm(user, "b.py") is not None
    await user.should_see(marker="group:g2")


async def test_open_from_tree_into_active_and_already_open_elsewhere(user: User, project) -> None:
    groups = await _workspace(user, project, "a.py", "b.py")
    _menu(user, groups, "b.py")
    user.find(marker="tab-split-right:b.py").click()            # g2 active
    user.find(marker="tree:c.py").click()
    await wait_until(lambda: groups.tree.group_of("c.py") is not None)
    assert groups.tree.group_of("c.py").id == "g2"
    user.find(marker="tree:a.py").click()                            # already open in g1: it shows there
    await wait_until(lambda: groups.tree.active_id == "g1")
    assert groups.active_key() == "a.py" and _keys(groups) == [["a.py"], ["b.py", "c.py"]]


async def test_late_load_does_not_take_focus(user: User, project, monkeypatch) -> None:
    """A file still loading does not take the focus when loading ends if the user chose another one meanwhile."""
    groups = await _workspace(user, project, "a.py", "b.py")
    _menu(user, groups, "b.py")
    user.find(marker="tab-split-right:b.py").click()            # g2 active
    gate, original = threading.Event(), textio.read_text

    def slow(path, *args, **kwargs):
        if Path(path).name == "c.py":
            gate.wait(5)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(textio, "read_text", slow)
    user.find(marker="tree:c.py").click()                            # loading c.py in g2 waits
    await wait_until(lambda: groups.tree.group_of("c.py") is not None)
    user.find(marker="tree:a.py").click()                            # meanwhile: a.py in g1
    await wait_until(lambda: groups.tree.active_id == "g1")
    gate.set()
    await wait_until(lambda: _cm(user, "c.py") is not None)
    await asyncio.sleep(0.3)                                          # syntax check and the end of open_file
    assert groups.tree.active_id == "g1" and groups.active_key() == "a.py"


async def test_tree_deletes_in_inactive_group(user: User, project, monkeypatch) -> None:
    """Focus 2: deleting a file open in an inactive group → the tab closes there, the active group stays."""
    monkeypatch.setattr(fileops, "trash_available", lambda _ctx, _rel: False)
    groups = await _workspace(user, project, "a.py", "b.py", "c.py")
    _menu(user, groups, "c.py")
    user.find(marker="tab-split-right:c.py").click()            # [a, b] | [c], g2 active
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": "a.py", "x": 1, "y": 1})
    await user.should_see(marker="tree-menu:delete")
    user.find(marker="tree-menu:delete").click()
    await user.should_see(marker="confirm")                             # "Delete?"
    _last(user, "confirm").click()
    await user.should_see("Koš ni na voljo — izbrišem trajno?")  # 2nd dialog (the 1st is still on the page)
    _last(user, "confirm").click()
    await wait_until(lambda: groups.tree.group_of("a.py") is None)
    assert _keys(groups) == [["b.py"], ["c.py"]] and groups.tree.active_id == "g2"
    assert groups.host("g1")[0].value == "b.py" and groups.active_key() == "c.py"


async def test_tab_rows_without_arrows_with_hidden(user: User, project) -> None:
    """DESIGN §6.3: tab rows (centre groups and the dock) have no scroll arrows; each has ▾ "Hidden tabs" right after
    the tabs (CSS shows it only on overflow)."""
    groups = await _workspace(user, project, "a.py", "b.py")
    _menu(user, groups, "b.py")
    user.find(marker="tab-split-right:b.py").click()
    dock = terminal_dock.ACTIVE[project.id]
    for mark, tabs in (("g1", groups.host("g1")[0]), ("g2", groups.host("g2")[0]), ("dock", dock.bottom_tabs)):
        assert "outside-arrows" not in tabs.props, mark
        btn = next(iter(user.find(marker=f"hidden-tabs:{mark}").elements))
        kind = tabs.parent_slot.children
        assert kind[kind.index(tabs) + 1] is btn, mark  # right after the tabs (CSS: `.aw-tabs + .aw-tab-more`)
        assert "aw-tab-more" in btn.classes and btn.props.get("aria-label") == "Skriti zavihki", mark


async def test_dock_hidden_tabs(user: User, project) -> None:
    """▾ in the dock lists the hidden tabs by caption; a choice opens the tab in the dock."""
    await _workspace(user, project)
    dock = terminal_dock.ACTIVE[project.id]
    ops = next(t for t in dock.bottom_tabs.default_slot.children if t.props.get("name") == OPS_KEY)
    btn = next(iter(user.find(marker="hidden-tabs:dock").elements))
    UserInteraction(user, {btn}, None).trigger("click", {"ids": [ops.html_id]})
    menu = next(e for e in btn.descendants() if isinstance(e, ui.menu))
    items = [e for e in menu.descendants() if isinstance(e, ui.menu_item)]
    assert [next(s.text for s in p.descendants() if isinstance(s, ui.item_section)) for p in items] \
        == ["Git opravila"]
    assert menu.value is True
    user.find(marker=f"hidden-tab:{OPS_KEY}").click()
    assert dock.bottom_tabs.value == OPS_KEY


async def test_tab_captions_are_shortened(user: User, git_project) -> None:
    """The caption of a file or diff tab has `aw-tab-title` (like a terminal): in a narrow group the name is shortened
    with "…" and ✕ stays in the tab, it does not slide over its edge."""
    groups = await _workspace(user, git_project, "a.py")
    key = "diff:untracked:nova.txt"
    await user.should_see(marker="change:untracked:nova.txt")
    user.find(marker="change:untracked:nova.txt").click()
    await wait_until(lambda: groups.tree.group_of(key) is not None)
    for k in ("a.py", key):
        caption = next(e for e in groups.tab(k).descendants() if isinstance(e, ui.label))
        assert "aw-tab-title" in caption.classes, k


async def _rename_in_tree(user: User, groups: EditorGroups, rel: str, new: str) -> None:
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": rel, "x": 1, "y": 1})
    await user.should_see(marker="tree-menu:rename")
    user.find(marker="tree-menu:rename").click()
    await user.should_see(marker="tree-rename-name")
    field = user.find(marker="tree-rename-name")
    field.clear()
    field.type(new)
    user.find(marker="tree-rename-confirm").click()
    await wait_until(lambda: groups.tree.group_of(new) is not None)


async def test_tree_renames_in_inactive_group(user: User, project) -> None:
    """Focus 2: renaming a file open in an inactive group → the tab is renamed there (its place and the group's active
    tab stay), the active group stays."""
    groups = await _workspace(user, project, "a.py", "b.py", "c.py")
    _menu(user, groups, "c.py")
    user.find(marker="tab-split-right:c.py").click()            # [a, b] | [c], g2 active
    await _rename_in_tree(user, groups, "a.py", "z.py")
    assert _keys(groups) == [["z.py", "b.py"], ["c.py"]] and groups.tree.active_id == "g2"
    assert groups.host("g1")[0].value == "b.py" and groups.active_key() == "c.py"
    assert groups.tab("z.py") is not None and groups.tab("a.py") is None


async def test_tree_renames_active_tab_of_inactive_group(user: User, project) -> None:
    """Focus 2: the renamed tab is the one active in an inactive group → that group's tab row follows the new name
    (still selected), the active group stays."""
    groups = await _workspace(user, project, "a.py", "b.py", "c.py")
    _menu(user, groups, "c.py")
    user.find(marker="tab-split-right:c.py").click()            # [a, b] | [c]; b is active in g1
    await _rename_in_tree(user, groups, "b.py", "y.py")
    assert _keys(groups) == [["a.py", "y.py"], ["c.py"]] and groups.tree.active_id == "g2"
    await wait_until(lambda: groups.host("g1")[0].value == "y.py")
    assert groups.tree.group("g1").active == "y.py" and groups.active_key() == "c.py"


async def test_session_ends_by_itself_in_inactive_group(user: User, project) -> None:
    """Focus 3: a session ends by itself in an inactive group → the tab stays with the code, the group does not
    disappear, the active one stays."""
    manager.get().use_factory(CountingFactory())
    groups = await _workspace(user, project, "a.py", "b.py")
    dock = terminal_dock.ACTIVE[project.id]
    with user.client.content:
        s = await dock.new_terminal("center")
    await wait_until(lambda: s.pid is not None)
    key = f"s:{s.id}"
    _menu(user, groups, key)
    user.find(marker=f"tab-split-right:{key}").click()          # [a, b] | [session], g2 active
    groups.activate("a.py")                                            # the session is now in an inactive group
    s.terminate()
    await wait_until(lambda: not s.active)
    await user.should_see("Seja je končana (koda 0)")
    assert _keys(groups) == [["a.py", "b.py"], [key]] and groups.tree.active_id == "g1"
    assert key in dock.items and groups.active_key() == "a.py"


async def test_mixed_endings_warning_has_full_text_in_tooltip(user: User, project) -> None:
    """In a narrow group the warning in the file row is shortened with "…"; the full text stays in the tooltip (the
    status bar does not show it)."""
    (project.root / "m.txt").write_bytes(b"a\r\nb\nc\r\n")
    await _workspace(user, project, "m.txt")
    text = "Mešani konci vrstic (ohrani se prevladujoči)"
    await user.should_see(text)
    [mark] = [e for e in user.find(text).elements if isinstance(e, ui.label)]
    assert any(isinstance(t, ui.tooltip) and t.text == text and t.props.get("target") == f"#{mark.html_id}"
               for t in user.client.elements.values())


async def _away_and_back(user: User, project, other_project, meanwhile=lambda: None) -> EditorGroups:
    """Switching to another project (`meanwhile()` in between) and back: the centre is rebuilt from the remembered
    layout. Waits until the page has been built (with the files restored) — otherwise the restore loop would only end in
    the next test."""
    old = terminal_dock.ACTIVE[project.id].centre
    await user.open(f"/work?project={other_project.id}")
    await wait_until(lambda: user.client.id not in theme._splash_hold)
    meanwhile()
    await user.open(f"/work?project={project.id}")
    await wait_until(lambda: terminal_dock.ACTIVE[project.id].centre is not old
                  and user.client.id not in theme._splash_hold)
    return terminal_dock.ACTIVE[project.id].centre


async def test_layout_stays_on_return_to_project(user: User, project, other_project) -> None:
    factory = CountingFactory()
    manager.get().use_factory(factory)
    groups = await _workspace(user, project, "a.py", "b.py")
    dock = terminal_dock.ACTIVE[project.id]
    _menu(user, groups, "b.py")
    user.find(marker="tab-split-right:b.py").click()                # [a] | [b]
    with user.client.content:
        s = await dock.new_terminal("center", group="g2")                # [a] | [b, terminal]
    await wait_until(lambda: factory.n == 1)
    key = f"s:{s.id}"
    groups.tree.set_ratio(groups.tree.separators()[0].split_id, 30.0)
    groups.activate("a.py")                                                # g1 active; the change is remembered
    pred = groups.tree.snapshot()
    groups = await _away_and_back(user, project, other_project)
    assert _keys(groups) == [["a.py"], ["b.py", key]]
    assert groups.tree.snapshot()["root"] == pred["root"] and groups.tree.active_id == "g1"
    assert groups.active_key() == "a.py" and groups.host("g2")[0].value == key
    assert all(groups.tab(k).parent_slot.parent is groups.host("g2")[0] for k in ("b.py", key))
    assert factory.n == 1 and manager.get().for_project(project.id) == [s]      # the same session, no new process


async def test_deleted_file_skipped_on_restore(user: User, project, other_project) -> None:
    """Focus 5: a file from the remembered layout was deleted meanwhile → the group without it (or no group)."""
    # import inside the test (like test_search_everywhere.py): the page module reloads between tests, a top import
    # would be stale
    from agenticworkspace.ui.workspace import memory
    groups = await _workspace(user, project, "a.py", "b.py", "c.py")
    _menu(user, groups, "c.py")
    user.find(marker="tab-split-right:c.py").click()                # [a, b] | [c]

    def delete() -> None:
        (project.root / "b.py").unlink()
        (project.root / "c.py").unlink()

    groups = await _away_and_back(user, project, other_project, delete)
    assert memory.OPEN_FILES[project.id] == ["a.py"]
    assert _keys(groups) == [["a.py"]] and groups.active_key() == "a.py"
    assert _cm(user, "b.py") is None and _cm(user, "c.py") is None


async def test_diffs_are_not_restored(user: User, git_project, other_project) -> None:
    groups = await _workspace(user, git_project, "a.py")
    key = "diff:untracked:nova.txt"
    await user.should_see(marker="change:untracked:nova.txt")
    user.find(marker="change:untracked:nova.txt").click()
    await wait_until(lambda: groups.tree.group_of(key) is not None)
    _menu(user, groups, key)
    user.find(marker=f"tab-split-right:{key}").click()              # [a] | [diff]
    assert _keys(groups) == [["a.py"], [key]]
    groups = await _away_and_back(user, git_project, other_project)
    assert _keys(groups) == [["a.py"]] and groups.tree.group_of(key) is None


def _last(user: User, marker: str) -> UserInteraction:
    """The newest element with the mark (closed dialogs stay on the page)."""
    elements = user.find(marker=marker).elements
    return UserInteraction(user, {max(elements, key=lambda e: e.id)}, None)


# --- dragging tabs (design 2026-11-29-vlecenje-zavihkov) --------
async def test_terminal_drag_same_process(user: User, project) -> None:
    from test_ui_groups import _drop
    factory = CountingFactory()
    manager.get().use_factory(factory)
    groups = await _workspace(user, project, "a.py")
    dock = terminal_dock.ACTIVE[project.id]
    with user.client.content:
        s = await dock.new_terminal("center")
    await wait_until(lambda: factory.n == 1)
    pid, key = s.pid, f"s:{s.id}"
    _drop(user, groups, key, "g1", "right")
    assert _keys(groups) == [["a.py"], [key]] and groups.active_key() == key
    assert (s.pid, factory.n) == (pid, 1) and manager.get().for_project(project.id) == [s]
    assert sum(isinstance(e, ui.xterm) for e in user.client.elements.values()) == 1
    assert dock.items[key].view.xterm.parent_slot is not None


async def test_editor_drag_keeps_unsaved(user: User, project) -> None:
    from test_ui_groups import _drop
    groups = await _workspace(user, project, "a.py", "b.py")
    cm = _cm(user, "a.py")
    cm.set_value("spremenjeno\n")
    await user.should_see(marker="unsaved:a.py")
    _drop(user, groups, "a.py", "g1", "bottom")
    assert _keys(groups) == [["b.py"], ["a.py"]]
    assert _cm(user, "a.py") is cm and cm.value == "spremenjeno\n"
    await user.should_see(marker="unsaved:a.py")
