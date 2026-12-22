"""Git action dialogs: the card must be IN the dialog. Otherwise it renders in the row of the button that opened the
dialog (e.g. "Branches +"), the dialog opens empty and swallows clicks — the "New branch" dialog hangs, no branch is
created."""
import asyncio

import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace.git.preview import MergePreview
from agenticworkspace.ui.components import git_dialogs
from conftest import wait_until


def _in_dialog(element: ui.element) -> bool:
    e: ui.element | None = element
    while e is not None:
        if isinstance(e, ui.dialog):
            return True
        e = e.parent_slot.parent if e.parent_slot else None
    return False


async def test_new_branch_is_in_dialog_and_returns_name(user: User) -> None:
    result: dict = {}
    calls: list = []

    async def create(name: str, switch: bool) -> str | None:
        calls.append((name, switch))
        return None

    @ui.page("/_test_new_branch")
    def page() -> None:
        async def click() -> None:
            result["name"] = await git_dialogs.new_branch_dialog("dev", create)

        with ui.row():                                   # like the "Branches +" row in the Git panel
            ui.button("Odpri", on_click=click)

    await user.open("/_test_new_branch")
    user.find("Odpri").click()
    await user.should_see(marker="new-branch-name")
    field = next(iter(user.find(marker="new-branch-name").elements))
    assert _in_dialog(field), "the New branch card is not in the dialog"
    await user.should_see("Izhodišče: »dev«.")
    user.find(marker="new-branch-name").type("funkcija/x")
    user.find(marker="new-branch-confirm").click()
    await wait_until(lambda: result.get("name") == "funkcija/x")
    assert calls == [("funkcija/x", True)]


async def test_confirmation_is_in_dialog(user: User) -> None:
    result: dict = {}

    @ui.page("/_test_confirmation")
    def page() -> None:
        async def click() -> None:
            result["ok"] = await git_dialogs.confirm("Merge", "Združi?", "Združi")

        with ui.row():
            ui.button("Odpri", on_click=click)

    await user.open("/_test_confirmation")
    user.find("Odpri").click()
    await user.should_see(marker="confirm")
    button = next(iter(user.find(marker="confirm").elements))
    assert _in_dialog(button), "the confirmation card is not in the dialog"
    user.find(marker="confirm").click()
    await wait_until(lambda: result.get("ok") is True)


async def test_new_branch_cannot_close_while_creating(user: User) -> None:
    """A cancel during creation (e.g. a long switch) would return None although the branch is created — the UI does not
    refresh."""
    result: dict = {}
    release = asyncio.Event()

    async def create(name: str, switch: bool) -> str | None:
        await release.wait()
        return None

    @ui.page("/_test_new_branch_busy")
    def page() -> None:
        async def click() -> None:
            result["name"] = await git_dialogs.new_branch_dialog("dev", create)

        ui.button("Odpri", on_click=click)

    await user.open("/_test_new_branch_busy")
    user.find("Odpri").click()
    await user.should_see(marker="new-branch-name")
    user.find(marker="new-branch-name").type("x")
    user.find(marker="new-branch-confirm").click()
    field = next(iter(user.find(marker="new-branch-name").elements))
    dialog = next(e for e in field.ancestors() if isinstance(e, ui.dialog))
    buttons = [e for e in dialog.descendants() if isinstance(e, ui.button)]
    await wait_until(lambda: "persistent" in dialog.props and not any(g.enabled for g in buttons))
    release.set()
    await wait_until(lambda: result.get("name") == "x")
    assert "persistent" not in dialog.props


async def test_new_branch_error_stays_in_dialog(user: User) -> None:
    result: dict = {}
    answers = ["Veja »x« že obstaja.", None]
    calls: list = []

    async def create(name: str, switch: bool) -> str | None:
        calls.append((name, switch))
        return answers.pop(0)

    @ui.page("/_test_new_branch_error")
    def page() -> None:
        async def click() -> None:
            result["name"] = await git_dialogs.new_branch_dialog("main", create)

        ui.button("Odpri", on_click=click)

    await user.open("/_test_new_branch_error")
    user.find("Odpri").click()
    await user.should_see(marker="new-branch-name")
    user.find(marker="new-branch-name").type("x").trigger("keydown.enter")
    await user.should_see("Veja »x« že obstaja.")
    assert "name" not in result
    await user.should_see(marker="new-branch-name")              # the dialog stays open
    user.find(marker="new-branch-name").trigger("keydown.enter")
    await wait_until(lambda: result.get("name") == "x")
    assert calls == [("x", True), ("x", True)]


async def test_new_branch_without_switch(user: User) -> None:
    result: dict = {}
    calls: list = []

    async def create(name: str, switch: bool) -> str | None:
        calls.append((name, switch))
        return None

    @ui.page("/_test_new_branch_without")
    def page() -> None:
        async def click() -> None:
            result["name"] = await git_dialogs.new_branch_dialog("main", create)

        ui.button("Odpri", on_click=click)

    await user.open("/_test_new_branch_without")
    user.find("Odpri").click()
    await user.should_see(marker="new-branch-switch")
    user.find(marker="new-branch-switch").click()
    user.find(marker="new-branch-name").type("y")
    user.find(marker="new-branch-confirm").click()
    await wait_until(lambda: result.get("name") == "y")
    assert calls == [("y", False)]


async def test_new_branch_during_operation_without_switch(user: User) -> None:
    result: dict = {}
    calls: list = []

    async def create(name: str, switch: bool) -> str | None:
        calls.append((name, switch))
        return None

    @ui.page("/_test_new_branch_operation")
    def page() -> None:
        async def click() -> None:
            result["name"] = await git_dialogs.new_branch_dialog("a1b2c3d4", create, operation="Merge")

        ui.button("Odpri", on_click=click)

    await user.open("/_test_new_branch_operation")
    user.find("Odpri").click()
    await user.should_see(marker="new-branch-operation")
    field = next(iter(user.find(marker="new-branch-switch").elements))
    assert field.value is False and not field.enabled
    user.find(marker="new-branch-name").type("rezerva")
    user.find(marker="new-branch-confirm").click()
    await wait_until(lambda: result.get("name") == "rezerva")
    assert calls == [("rezerva", False)]


async def test_rename_error_and_success(user: User) -> None:
    result: dict = {}
    answers = ["Veja »main« že obstaja.", None]
    calls: list = []

    async def rename(name: str) -> str | None:
        calls.append(name)
        return answers.pop(0)

    @ui.page("/_test_rename_branch")
    def page() -> None:
        async def click() -> None:
            result["name"] = await git_dialogs.rename_dialog("stara", rename)

        ui.button("Odpri", on_click=click)

    await user.open("/_test_rename_branch")
    user.find("Odpri").click()
    await user.should_see(marker="rename-branch-name")
    assert _in_dialog(next(iter(user.find(marker="rename-branch-name").elements)))
    await user.should_see("Preimenuje se le lokalna veja; veja na remotu ostane.")
    assert next(iter(user.find(marker="rename-branch-name").elements)).value == "stara"   # prefilled
    user.find(marker="rename-branch-name").clear().type("main").trigger("keydown.enter")
    await user.should_see("Veja »main« že obstaja.")
    user.find(marker="rename-branch-confirm").click()
    await wait_until(lambda: result.get("name") == "main")
    assert calls == ["main", "main"]


_OUTCOMES = {
    "up_to_date": "Veja »druga« je že združena v »main«. Ni česa združiti.",
    "fast_forward": "Hitri premik (fast-forward), brez konfliktov · commitov: 3",
    "clean": "Brez konfliktov · commitov: 3",
    "conflicts": "Konflikti · datotek: 1",
    "unavailable": "Predogled ni na voljo: star Git",
}


def _preview(kind: str, **kw) -> MergePreview:
    base = {"commits": 3, "conflicts": ("a.txt",) if kind == "conflicts" else (),
            "reason": "star Git" if kind == "unavailable" else ""}
    return MergePreview(kind, "druga", "main", **{**base, **kw})


async def _open_preview(user: User, path: str, p: MergePreview, merge: bool, result: dict) -> None:
    @ui.page(path)
    def page() -> None:
        async def click() -> None:
            result["ok"] = await git_dialogs.preview_dialog(p, merge=merge)

        with ui.row():
            ui.button("Odpri", on_click=click)

    await user.open(path)
    user.find("Odpri").click()
    await user.should_see(marker="preview-outcome")


@pytest.mark.parametrize("merge", [False, True])
@pytest.mark.parametrize("kind", list(_OUTCOMES))
async def test_preview_texts(user: User, kind: str, merge: bool) -> None:
    result: dict = {}
    await _open_preview(user, f"/_test_preview_{kind}_{merge}", _preview(kind), merge, result)
    row = next(iter(user.find(marker="preview-outcome").elements))
    assert _in_dialog(row)
    assert _OUTCOMES[kind] in row.text
    if merge and kind != "up_to_date":
        await user.should_see(marker="preview-merge")
    else:
        await user.should_not_see(marker="preview-merge")


async def test_preview_conflicts_list_and_warning(user: User) -> None:
    result: dict = {}
    p = _preview("conflicts", conflicts=tuple(f"f{i}.txt" for i in range(52)), blocked=("a.txt",))
    await _open_preview(user, "/_test_preview_list", p, True, result)
    await user.should_see("… in še 2")
    await user.should_see(marker="preview-warning")
    await user.should_see("Ob konfliktu se merge ne prekine samodejno — razrešite jih v Merge Toolu.")
    user.find(marker="preview-merge").click()
    await wait_until(lambda: result.get("ok") is True)


async def test_revision_returns_input(user: User) -> None:
    result: dict = {}

    @ui.page("/_test_revision")
    def page() -> None:
        async def click() -> None:
            result["rev"] = await git_dialogs.revision_dialog(["v1", "v2"])

        ui.button("Odpri", on_click=click)

    await user.open("/_test_revision")
    user.find("Odpri").click()
    await user.should_see(marker="revision-box")
    assert _in_dialog(next(iter(user.find(marker="revision-box").elements)))
    user.find(marker="revision-box").trigger("keydown.enter")        # empty: the dialog stays
    await user.should_see(marker="revision-box")
    user.find(marker="revision-box").type("v1").trigger("keydown.enter")
    await wait_until(lambda: result.get("rev") == "v1")


async def test_rename_unchanged_name_closes_silently(user: User) -> None:
    """Enter with an unchanged name closes the dialog without the "Branch already exists" error and without a rename
    call."""
    result: dict = {}
    calls: list = []

    async def rename(name: str) -> str | None:
        calls.append(name)
        return f"Veja »{name}« že obstaja."

    @ui.page("/_test_rename_same")
    def page() -> None:
        async def click() -> None:
            result["name"] = await git_dialogs.rename_dialog("stara", rename)

        ui.button("Odpri", on_click=click)

    await user.open("/_test_rename_same")
    user.find("Odpri").click()
    await user.should_see(marker="rename-branch-name")
    user.find(marker="rename-branch-name").clear().type("stara ").trigger("keydown.enter")
    await wait_until(lambda: "name" in result)
    assert result["name"] is None and calls == []
