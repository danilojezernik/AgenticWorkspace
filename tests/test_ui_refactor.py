"""Refactor › Rename in the tree: a name dialog, a reference search with progress and cancel, a preview with checkboxes,
renaming and writing the chosen references."""
from __future__ import annotations

import time

from nicegui import ui
from nicegui.testing import User
from nicegui.testing.user_interaction import UserInteraction

from agenticworkspace.projects import references, service
from agenticworkspace.projects.references import Found
from agenticworkspace.ui.components import file_tree
from agenticworkspace.ui.components.file_tree import TreeHost
from conftest import wait_until

IMPORT = "import r from '../data/razdelki'\n"


def _project(tmp_path):
    root = tmp_path / "Projekt"
    (root / "app" / "data").mkdir(parents=True)
    (root / "app" / "pages").mkdir(parents=True)
    (root / "app" / "data" / "razdelki.ts").write_text("export const x = 1\n", encoding="utf-8")
    (root / "app" / "pages" / "index.vue").write_text(IMPORT, encoding="utf-8")
    (root / "notes.md").write_text("razdelki\n", encoding="utf-8")
    return service.open_project(str(root))


def _page(path: str, ctx, dirty: set[str] | None = None) -> dict:
    holder: dict = {"moved": [], "reload": []}

    async def moved(old: str, new: str) -> None:
        holder["moved"].append((old, new))

    async def reload(rels: set[str]) -> None:
        holder["reload"].append(set(rels))

    @ui.page(path)
    async def page() -> None:
        host = TreeHost(moved=moved, reload=reload, dirty=lambda: set(dirty or ()))
        tree = file_tree.FileTree(ctx, lambda _rel: None, host=host)
        holder["tree"] = tree
        await tree.load()
        for folder in ("app", "app/data", "app/pages"):
            tree.expanded.add(folder)
            tree.cache[folder] = file_tree.tree.list_dir(ctx, folder)
        tree.render()

    return holder


async def _open(user: User, monkeypatch, tmp_path, path: str, dirty: set[str] | None = None):
    monkeypatch.setattr(file_tree.ui, "run_javascript", lambda code, **_: None)
    ctx = _project(tmp_path)
    holder = _page(path, ctx, dirty)
    await user.open(path)
    await user.should_see(marker="tree:app/data/razdelki.ts")
    return ctx, holder


def _last(user: User, marker: str) -> UserInteraction:
    elements = user.find(marker=marker).elements
    return UserInteraction(user, {max(elements, key=lambda e: e.id)}, None)


async def _refactor(user: User, rel: str, name: str) -> None:
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": rel, "x": 1, "y": 1})
    await user.should_see(marker="tree-menu:refactor_rename")
    user.find(marker="tree-menu:refactor_rename").click()
    await user.should_see(marker="tree-refactor-name")
    field = _last(user, "tree-refactor-name")
    field.clear()
    field.type(name)
    _last(user, "tree-refactor-confirm").click()


def _checkbox(user: User, marker: str):
    return next(iter(user.find(marker=marker).elements))


async def test_refactor_renames_and_updates_chosen(user: User, tmp_path, monkeypatch) -> None:
    ctx, holder = await _open(user, monkeypatch, tmp_path, "/_test_refactor_chosen")
    await _refactor(user, "app/data/razdelki.ts", "sekcije.ts")
    match = f"refactor-match:app/pages/index.vue:1:{IMPORT.index('razdelki')}"
    await user.should_see(marker=match)
    assert _checkbox(user, match).value is True
    assert _checkbox(user, "refactor-match:notes.md:1:0").value is False
    await user.should_see("Preimenuj in posodobi (1)")
    user.find(marker="refactor-confirm").click()
    await wait_until(lambda: (ctx.root / "app" / "data" / "sekcije.ts").is_file())
    await wait_until(lambda: holder["reload"] == [{"app/pages/index.vue"}])
    assert (ctx.root / "app/pages/index.vue").read_text(encoding="utf-8") == "import r from '../data/sekcije'\n"
    assert (ctx.root / "notes.md").read_text(encoding="utf-8") == "razdelki\n"
    assert holder["moved"] == [("app/data/razdelki.ts", "app/data/sekcije.ts")]
    await user.should_see("Preimenovano; posodobljenih sklicev: 1.")


async def test_refactor_unsaved_file_disabled(user: User, tmp_path, monkeypatch) -> None:
    ctx, holder = await _open(user, monkeypatch, tmp_path, "/_test_refactor_unsaved",
                               dirty={"app/pages/index.vue"})
    await _refactor(user, "app/data/razdelki.ts", "sekcije.ts")
    match = f"refactor-match:app/pages/index.vue:1:{IMPORT.index('razdelki')}"
    await user.should_see(marker=match)
    checkbox = _checkbox(user, match)
    assert checkbox.enabled is False and checkbox.value is False
    await user.should_see("Neshranjene spremembe — shrani in ponovi.")
    user.find(marker="refactor-confirm").click()
    await wait_until(lambda: (ctx.root / "app" / "data" / "sekcije.ts").is_file())
    await wait_until(lambda: holder["moved"] == [("app/data/razdelki.ts", "app/data/sekcije.ts")])
    assert (ctx.root / "app/pages/index.vue").read_text(encoding="utf-8") == IMPORT


async def test_refactor_without_references(user: User, tmp_path, monkeypatch) -> None:
    ctx, _holder = await _open(user, monkeypatch, tmp_path, "/_test_refactor_without")
    await _refactor(user, "notes.md", "zapiski.md")
    await user.should_see("Sklicev ni.")
    assert _checkbox(user, "refactor-confirm").text == "Preimenuj"
    user.find(marker="refactor-confirm").click()
    await wait_until(lambda: (ctx.root / "zapiski.md").is_file())
    assert not (ctx.root / "notes.md").exists()


async def test_refactor_search_cancel(user: User, tmp_path, monkeypatch) -> None:
    def waiting(_ctx, _rel, _is_dir, _new, state=None):
        state = {} if state is None else state
        deadline = time.monotonic() + 10
        while not state.get("cancel") and time.monotonic() < deadline:
            time.sleep(0.02)
        return Found([], 0, {}, cancelled=True)

    monkeypatch.setattr(references, "find_references", waiting)
    ctx, holder = await _open(user, monkeypatch, tmp_path, "/_test_refactor_cancel")
    await _refactor(user, "app/data/razdelki.ts", "sekcije.ts")
    await user.should_see(marker="refactor-progress")
    user.find(marker="refactor-cancel").click()
    await user.should_not_see(marker="refactor-confirm")
    assert (ctx.root / "app" / "data" / "razdelki.ts").is_file()
    assert holder["moved"] == []


async def test_refactor_search_error_notifies(user: User, tmp_path, monkeypatch) -> None:
    def fail(_ctx, _rel, _is_dir, _new, state=None):
        raise RuntimeError("disk ni dosegljiv")

    messages: list[tuple[str, str | None]] = []
    monkeypatch.setattr(file_tree.toast, "notify", lambda s, **kw: messages.append((str(s), kw.get("type"))))
    monkeypatch.setattr(references, "find_references", fail)
    ctx, holder = await _open(user, monkeypatch, tmp_path, "/_test_refactor_error")
    await _refactor(user, "app/data/razdelki.ts", "sekcije.ts")
    await wait_until(lambda: ("Iskanje sklicev ni uspelo: disk ni dosegljiv", "negative") in messages)
    assert (ctx.root / "app" / "data" / "razdelki.ts").is_file()
    assert holder["moved"] == []
