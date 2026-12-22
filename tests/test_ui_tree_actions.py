"""Tree menu actions in the UI: New, Rename, Copy/Cut → Paste, Delete, Add to .gitignore; the delete message and moving
an open tab (`EditorTab.retarget`)."""
from __future__ import annotations

from nicegui import ui
from nicegui.testing import User
from nicegui.testing.user_interaction import UserInteraction

from agenticworkspace.i18n import t
from agenticworkspace.projects import fileops, service
from agenticworkspace.ui.components import editor_tab, file_tree
from agenticworkspace.ui.components.editor_tab import EditorTab
from agenticworkspace.ui.components.file_dialogs import delete_message
from agenticworkspace.ui.components.file_tree import CLIPBOARD, TreeHost
from conftest import git_cmd, wait_until


def _project(tmp_path):
    root = tmp_path / "Projekt"
    (root / "mapa" / "pod").mkdir(parents=True)
    (root / "mapa" / "drug.txt").write_text("d\n", encoding="utf-8")
    (root / "mapa" / "pod" / "x.txt").write_text("x\n", encoding="utf-8")
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    return service.open_project(str(root))


def _page(path: str, ctx) -> dict:
    holder: dict = {"opened": [], "moved": [], "deleted": []}

    async def moved(old: str, new: str) -> None:
        holder["moved"].append((old, new))

    async def deleted(rel: str) -> None:
        holder["deleted"].append(rel)

    @ui.page(path)
    async def page() -> None:
        host = TreeHost(moved=moved, deleted=deleted)
        holder["tree"] = file_tree.FileTree(ctx, holder["opened"].append, host=host)
        await holder["tree"].load()

    return holder


async def _open(user: User, monkeypatch, tmp_path, path: str):
    monkeypatch.setattr(file_tree.ui, "run_javascript", lambda code, **_: None)
    ctx = _project(tmp_path)
    holder = _page(path, ctx)
    await user.open(path)
    await user.should_see(marker="tree:a.txt")
    return ctx, holder


def _last(user: User, marker: str) -> UserInteraction:
    """The newest element with the mark (closed dialogs stay on the page)."""
    elements = user.find(marker=marker).elements
    return UserInteraction(user, {max(elements, key=lambda e: e.id)}, None)


async def _menu(user: User, rel: str, key: str) -> None:
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": rel, "x": 1, "y": 1})
    await user.should_see(marker=f"tree-menu:{key}")
    user.find(marker=f"tree-menu:{key}").click()


async def _enter_name(user: User, marker: str, name: str) -> None:
    await user.should_see(marker=f"{marker}-name")
    field = _last(user, f"{marker}-name")
    field.clear()
    field.type(name)
    _last(user, f"{marker}-confirm").click()


async def _expand(holder: dict, *folders: str) -> None:
    tree = holder["tree"]
    for folder in folders:
        tree.expanded.add(folder)
        tree.cache[folder] = file_tree.tree.list_dir(tree.ctx, folder)
    tree.render()


async def test_new_python_file_is_created_and_opened(user: User, tmp_path, monkeypatch) -> None:
    ctx, holder = await _open(user, monkeypatch, tmp_path, "/_test_actions_new")
    await _menu(user, "mapa", "new:py")
    await _enter_name(user, "tree-new", "modul")
    await wait_until(lambda: holder["opened"] == ["mapa/modul.py"])
    assert (ctx.root / "mapa" / "modul.py").is_file()
    await user.should_see(marker="tree:mapa/modul.py")


async def test_new_name_exists_stays_open(user: User, tmp_path, monkeypatch) -> None:
    _ctx, holder = await _open(user, monkeypatch, tmp_path, "/_test_actions_exists")
    await _menu(user, "", "new:file")
    await _enter_name(user, "tree-new", "a.txt")
    await user.should_see("»a.txt« že obstaja.")
    error = next(iter(user.find(marker="tree-new-error").elements))
    dialog = next(e for e in error.ancestors() if isinstance(e, ui.dialog))
    assert dialog.value is True
    assert holder["opened"] == []


async def test_new_with_intermediate_folders(user: User, tmp_path, monkeypatch) -> None:
    ctx, holder = await _open(user, monkeypatch, tmp_path, "/_test_actions_intermediate")
    await _menu(user, "", "new:file")
    await _enter_name(user, "tree-new", "x/y/z.txt")
    await wait_until(lambda: (ctx.root / "x" / "y" / "z.txt").is_file())
    await wait_until(lambda: {"x", "x/y"} <= holder["tree"].expanded)
    await user.should_see(marker="tree:x/y/z.txt")


async def test_rename_folder_keeps_expansion_and_tabs(user: User, tmp_path, monkeypatch) -> None:
    ctx, holder = await _open(user, monkeypatch, tmp_path, "/_test_actions_rename")
    await _expand(holder, "mapa", "mapa/pod")
    await _menu(user, "mapa", "rename")
    await _enter_name(user, "tree-rename", "nova")
    await wait_until(lambda: holder["moved"] == [("mapa", "nova")])
    assert holder["tree"].expanded == {"nova", "nova/pod"}
    assert (ctx.root / "nova" / "pod" / "x.txt").is_file()
    await user.should_see(marker="tree:nova/pod/x.txt")


async def test_rename_selects_name_without_extension(user: User, tmp_path, monkeypatch) -> None:
    await _open(user, monkeypatch, tmp_path, "/_test_tree_rename_selection")
    await _menu(user, "a.txt", "rename")
    await user.should_see(marker="tree-rename-name")
    field = next(iter(_last(user, "tree-rename-name").elements))
    dialog = next(e for e in field.ancestors() if isinstance(e, ui.dialog))
    js = [lst.js_handler or "" for lst in dialog._event_listeners.values() if lst.type == "show"]
    # Quasar gives the element's id (c<id>) to the <input> itself: the selection goes to it (querySelector('input') in
    # it returns null).
    assert len(js) == 1
    assert f"getHtmlElement({field.id})" in js[0] and "setSelectionRange(0, 1)" in js[0]
    assert "querySelector" not in js[0]


def _outside(*_args, **_kwargs):
    raise ValueError("Pot je zunaj projekta: x")


async def test_path_outside_project_on_rename_stays_in_dialog(user: User, tmp_path, monkeypatch) -> None:
    await _open(user, monkeypatch, tmp_path, "/_test_actions_outside_rename")
    monkeypatch.setattr(fileops, "rename", _outside)      # e.g. a link or junction leading out of the project
    await _menu(user, "a.txt", "rename")
    await _enter_name(user, "tree-rename", "b.txt")
    error = next(iter(_last(user, "tree-rename-error").elements))
    await wait_until(lambda: error.text == "Pot je zunaj projekta.")


async def test_path_outside_project_notice(user: User, tmp_path, monkeypatch) -> None:
    messages: list[tuple[str, str | None]] = []
    monkeypatch.setattr(file_tree.toast, "notify", lambda s, **kw: messages.append((str(s), kw.get("type"))))
    monkeypatch.setattr(file_tree.ui.clipboard, "write", lambda _t: None)
    ctx, _holder = await _open(user, monkeypatch, tmp_path, "/_test_actions_outside")
    outside = ("Pot je zunaj projekta.", "warning")

    async def action(rel: str, key: str, error: str) -> None:
        messages.clear()
        with monkeypatch.context() as m:
            m.setattr(fileops, error, _outside)
            await _menu(user, rel, key)
            await wait_until(lambda: outside in messages)

    await action("mapa", "delete", "count_files")          # folder: before confirming
    await action("a.txt", "delete", "trash_available")     # file: before confirming
    await action("a.txt", "copy_abs", "abs_path")
    CLIPBOARD[ctx.id] = fileops.Clip("a.txt", False, "copy")
    await action("mapa", "paste", "paste")
    # deleting after confirming
    messages.clear()
    monkeypatch.setattr(fileops, "trash_available", lambda _c, _r: True)
    monkeypatch.setattr(fileops, "delete", _outside)
    await _menu(user, "a.txt", "delete")
    await user.should_see(marker="confirm")
    _last(user, "confirm").click()
    await wait_until(lambda: outside in messages)


async def test_search_follows_rename_and_delete(user: User, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(fileops, "trash_available", lambda _ctx, _rel: False)
    _ctx, holder = await _open(user, monkeypatch, tmp_path, "/_test_actions_search")
    tree = holder["tree"]
    tree.query, tree.results = "txt", ["a.txt", "mapa/drug.txt"]
    tree.render()
    await user.should_see(marker="tree:mapa/drug.txt")
    await _menu(user, "a.txt", "rename")
    await _enter_name(user, "tree-rename", "b.txt")
    await wait_until(lambda: tree.results == ["b.txt", "mapa/drug.txt"])
    await user.should_see(marker="tree:b.txt")
    await _menu(user, "mapa/drug.txt", "delete")
    await user.should_see(marker="confirm")
    _last(user, "confirm").click()
    await user.should_see("Koš ni na voljo — izbrišem trajno?")
    _last(user, "confirm").click()
    await wait_until(lambda: tree.results == ["b.txt"])
    await user.should_not_see(marker="tree:mapa/drug.txt")


async def test_copy_paste_into_same_folder_suggests_copy(user: User, tmp_path, monkeypatch) -> None:
    ctx, _holder = await _open(user, monkeypatch, tmp_path, "/_test_actions_copy")
    await _menu(user, "a.txt", "copy")
    await wait_until(lambda: ctx.id in CLIPBOARD)
    await _menu(user, "", "paste")
    await user.should_see(marker="tree-paste-name")
    assert _last(user, "tree-paste-name").elements.pop().value == "a-kopija.txt"
    _last(user, "tree-paste-confirm").click()
    await wait_until(lambda: (ctx.root / "a-kopija.txt").is_file())
    await user.should_see(marker="tree:a-kopija.txt")


async def test_cut_paste_moves(user: User, tmp_path, monkeypatch) -> None:
    ctx, holder = await _open(user, monkeypatch, tmp_path, "/_test_actions_move")
    await _menu(user, "a.txt", "cut")
    await wait_until(lambda: ctx.id in CLIPBOARD)
    await _menu(user, "mapa", "paste")
    await wait_until(lambda: holder["moved"] == [("a.txt", "mapa/a.txt")])
    assert (ctx.root / "mapa" / "a.txt").is_file()
    assert not (ctx.root / "a.txt").exists()
    assert ctx.id not in CLIPBOARD


async def test_clipboard_follows_rename_and_delete(user: User, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(fileops, "trash_available", lambda _ctx, _rel: False)
    ctx, holder = await _open(user, monkeypatch, tmp_path, "/_test_actions_clipboard")
    await _expand(holder, "mapa")
    await _menu(user, "mapa/drug.txt", "copy")
    await wait_until(lambda: ctx.id in CLIPBOARD)
    await _menu(user, "mapa", "rename")
    await _enter_name(user, "tree-rename", "nova")
    await wait_until(lambda: CLIPBOARD[ctx.id].rel == "nova/drug.txt")
    # the clipboard updates before the tree redraws: the menu for the new folder only once its row is drawn
    await user.should_see(marker="tree:nova")
    await _menu(user, "nova", "delete")
    await user.should_see(marker="confirm")
    _last(user, "confirm").click()
    await user.should_see("Koš ni na voljo — izbrišem trajno?")
    _last(user, "confirm").click()
    await wait_until(lambda: not (ctx.root / "nova").exists())
    assert ctx.id not in CLIPBOARD


async def test_delete_folder_two_confirmations_and_closes_tabs(user: User, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(fileops, "trash_available", lambda _ctx, _rel: False)
    ctx, holder = await _open(user, monkeypatch, tmp_path, "/_test_actions_delete")
    await _menu(user, "mapa", "delete")
    await user.should_see("Izbriši »mapa« in vso vsebino (2 datoteki)?")
    _last(user, "confirm").click()
    await user.should_see("Koš ni na voljo — izbrišem trajno?")
    _last(user, "confirm").click()
    await wait_until(lambda: holder["deleted"] == ["mapa"])
    assert not (ctx.root / "mapa").exists()
    await user.should_not_see(marker="tree:mapa")


def test_delete_message() -> None:
    assert delete_message("a", False, 0, 0, False) == "Izbriši »a«?"
    assert "(1 datoteka)" in delete_message("m", True, 1, 0, False)
    assert "več kot 10 000 datotek" in delete_message("m", True, 10_001, 0, False)
    assert "v 1 datoteki" in delete_message("a", False, 0, 1, False)
    assert "v 3 datotekah" in delete_message("m", True, 5, 3, False)
    assert delete_message("a", False, 0, 0, True).split("\n")[-1] == "Projekt je v WSL: brisanje je trajno."


async def test_add_to_gitignore(user: User, tmp_path, monkeypatch, real_git) -> None:
    monkeypatch.setattr(file_tree.ui, "run_javascript", lambda code, **_: None)
    ctx = _project(tmp_path)
    git_cmd(ctx.root, "init", "-q")
    git_cmd(ctx.root, "add", "a.txt")
    git_cmd(ctx.root, "commit", "-q", "-m", "prvi")
    ctx = service.open_project(str(ctx.root))
    _page("/_test_actions_gitignore", ctx)
    await user.open("/_test_actions_gitignore")
    await user.should_see(marker="tree:a.txt")
    await _menu(user, "a.txt", "gitignore")
    await user.should_see("Dodano v .gitignore: /a.txt")
    await user.should_see("»a.txt« je že v Gitu — .gitignore je ne odstrani iz repozitorija.")
    await _menu(user, "a.txt", "gitignore")
    await user.should_see("Že v .gitignore.")
    assert (ctx.root / ".gitignore").read_text(encoding="utf-8") == "/a.txt\n"


async def test_gitignore_without_git_disabled(user: User, tmp_path, monkeypatch) -> None:
    await _open(user, monkeypatch, tmp_path, "/_test_actions_without_git")
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": "a.txt", "x": 1, "y": 1})
    await user.should_see(marker="tree-menu:gitignore")
    assert not next(iter(user.find(marker="tree-menu:gitignore").elements)).enabled


async def test_retarget_keeps_changes(user: User, tmp_path, monkeypatch) -> None:
    ctx = _project(tmp_path)
    created: list[EditorTab] = []

    @ui.page("/_test_actions_retarget")
    async def page() -> None:
        tabs = ui.tabs()
        panels = ui.tab_panels(tabs)
        tab = EditorTab(ctx, "a.txt", tabs, panels, "darcula", on_close=lambda _e: None, on_state=lambda: None)
        created.append(tab)
        await tab.load()

    await user.open("/_test_actions_retarget")
    await wait_until(lambda: created and created[0].editor is not None)
    tab = created[0]
    tab.editor.value = "spremenjeno"
    (ctx.root / "a.txt").rename(ctx.root / "mapa" / "a.txt")
    # Quasar redraws a panel with a new name; CodeMirror takes its text from the last server update — without it,
    # it would show the text from opening, and unsaved changes would stay only on the server.
    sent: list[str] = []
    monkeypatch.setattr(tab.editor, "update", lambda: sent.append(tab.editor.value))
    with user:
        tab.retarget("mapa/a.txt")
    assert sent == ["spremenjeno"]
    assert tab.tab.props["name"] == tab.panel.props["name"] == "mapa/a.txt"
    assert tab.path == ctx.root / "mapa" / "a.txt"
    assert (tab.rel, tab.name) == ("mapa/a.txt", "a.txt")
    assert tab.dirty is True
    # The "deleted or moved" banner (sync saw the old path during the rename) disappears — the file is at the new path;
    # the other banner (changed outside the app) stays, as it applies to the moved file too.
    tab._show_banner(t(editor_tab.MISSING_BANNER))
    with user:
        tab.retarget("mapa/b.txt")
    assert tab.banner_text is None and not tab.banner.visible
    tab._show_banner("Datoteka se je spremenila zunaj aplikacije, vi pa imate neshranjene spremembe.")
    with user:
        tab.retarget("mapa/c.txt")
    assert tab.banner.visible
