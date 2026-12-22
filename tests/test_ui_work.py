import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.projects import service
from agenticworkspace.ui.workspace import lifecycle
from conftest import wait_until


@pytest.fixture
def project(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Moj projekt"
    (root / "podmapa").mkdir(parents=True)
    (root / "a.txt").write_bytes("živjo\n".encode())
    (root / "podmapa" / "b.py").write_text("print(1)\n")
    (root / "slika.bin").write_bytes(b"\0\1\2")
    (root / "velika.txt").write_text("x" * 3_000_000)
    return service.open_project(str(root))


async def test_work_shows_name_path_and_tree(user: User, project) -> None:
    await user.open("/work")
    await user.should_see(project.name)
    await user.should_see(str(project.root))
    await user.should_see("a.txt")
    await user.should_see("podmapa")
    await user.should_see("Mapa ni Git repozitorij.")
    assert not (project.root / ".git").exists()


async def test_work_without_project_redirects(user: User) -> None:
    settings.set("app.first_run_done", True)
    await user.open("/work")
    await user.should_see(marker="start-recent")         # the start screen (recent projects)


async def test_open_file_with_click(user: User, project) -> None:
    await user.open("/work")
    user.find(marker="tree:a.txt").click()
    await wait_until(lambda: any(isinstance(e, ui.codemirror) for e in user.client.elements.values()))
    cm = next(e for e in user.client.elements.values() if isinstance(e, ui.codemirror))
    assert cm.value == "živjo\n"
    await user.should_see("UTF-8 · LF")


@pytest.mark.parametrize("name,text", [("slika.bin", "Binarne datoteke"), ("velika.txt", "prevelika")])
async def test_binary_and_large_show_notice(user: User, project, name, text) -> None:
    await user.open("/work")
    user.find(marker=f"tree:{name}").click()
    await user.should_see(text)
    assert not any(isinstance(e, ui.codemirror) for e in user.client.elements.values())


async def test_external_change_of_dirty_file_shows_warning(user: User, project, monkeypatch) -> None:
    monkeypatch.setattr(lifecycle, "TICK_S", 0.1)
    monkeypatch.setattr(lifecycle, "FALLBACK_S", 0.1)
    await user.open("/work")
    user.find(marker="tree:a.txt").click()
    await wait_until(lambda: any(isinstance(e, ui.codemirror) for e in user.client.elements.values()))
    cm = next(e for e in user.client.elements.values() if isinstance(e, ui.codemirror))
    cm.set_value("moje urejanje\n")
    (project.root / "a.txt").write_text("zunaj\n", encoding="utf-8")
    await user.should_see("spremenila zunaj aplikacije")
    assert (project.root / "a.txt").read_text(encoding="utf-8") == "zunaj\n"


async def test_terminal_in_left_menu_is_a_toggle(user: User, project) -> None:
    """The terminal is not a view: an open dock = --pressed (grey) and aria-pressed, never --on (blue)."""
    await user.open("/work")
    button = next(iter(user.find(marker="rail-terminal").elements))
    assert "aw-rail-btn--pressed" not in button.classes and button.props["aria-pressed"] == "false"
    user.find(marker="rail-terminal").click()
    await wait_until(lambda: "aw-rail-btn--pressed" in button.classes)
    assert button.props["aria-pressed"] == "true" and "aw-rail-btn--on" not in button.classes
    user.find(marker="rail-terminal").click()
    await wait_until(lambda: "aw-rail-btn--pressed" not in button.classes)
    assert button.props["aria-pressed"] == "false"


async def test_panes_take_focus_on_click(user: User, project) -> None:
    """A click in a panel (also on a row without tabindex) moves the focus into the panel: the selection is blue, not
    grey."""
    await user.open("/work")
    panes = [e for e in user.client.elements.values() if "aw-pane" in e.classes]
    assert len(panes) >= 3
    assert all(e.props.get("tabindex") == "-1" for e in panes)


async def test_tree_returns_focus_to_selected_row_after_click(user: User, project, monkeypatch) -> None:
    """The tree redraws on selection; without this the focus would fall to <body> and the selection would be grey."""
    from agenticworkspace.ui.components import file_tree

    calls: list[str] = []
    monkeypatch.setattr(file_tree.ui, "run_javascript", lambda code, **_: calls.append(code))
    await user.open("/work")
    user.find(marker="tree:a.txt").click()
    await wait_until(lambda: any(".focus(" in k for k in calls))
    row = next(iter(user.find(marker="tree:a.txt").elements))
    assert any(f"getHtmlElement({row.id})" in k and ".focus(" in k for k in calls)


async def test_tree_has_guide_lines_per_level(user: User, project) -> None:
    """Every level above a row has its own vertical guide line (as in JetBrains); the root has none."""
    (project.root / "mapa" / "pod").mkdir(parents=True)
    (project.root / "mapa" / "pod" / "x.txt").write_text("x\n", encoding="utf-8")
    await user.open(f"/work?project={project.id}")
    user.find(marker="tree:mapa").click()
    await user.should_see(marker="tree:mapa/pod")
    user.find(marker="tree:mapa/pod").click()
    await user.should_see(marker="tree:mapa/pod/x.txt")

    def guides(rel: str) -> list[str]:
        row = next(iter(user.find(marker=f"tree:{rel}").elements))
        return [c.style.get("--aw-lvl") for c in row.default_slot.children if "aw-tree-guide" in c.classes]

    assert guides("mapa") == []
    assert guides("mapa/pod") == ["0"]
    assert guides("mapa/pod/x.txt") == ["0", "1"]


def _editor(user: User) -> ui.codemirror:
    return next(e for e in user.client.elements.values() if isinstance(e, ui.codemirror))


async def test_editor_shows_syntax_error_and_clears_it(user: User, project, monkeypatch) -> None:
    from agenticworkspace.ui.components import editor_tab
    monkeypatch.setattr(editor_tab, "_CHECK_DELAY", 0.01)
    (project.root / "a.json").write_text('{\n  "a": 1,\n  "b" 2\n}\n')
    await user.open("/work")
    user.find(marker="tree:a.json").click()
    await user.should_see("Napaka sintakse (JSON): vrstica 3, stolpec 7")
    cm = _editor(user)
    assert cm.decorations == [{"kind": "line", "line": 3, "class": "aw-cm-syntax-err"}]
    assert cm.line_tooltips == {3: "Pričakovano je dvopičje »:«"}
    cm.set_value('{\n  "a": 1,\n  "b": 2\n}\n')
    await user.should_not_see("Napaka sintakse")
    assert cm.decorations == [] and cm.line_tooltips == {}


async def test_editor_indent_by_language_and_editorconfig(user: User, project) -> None:
    (project.root / "a.yml").write_text("a: 1\n")
    (project.root / ".editorconfig").write_text("[*.py]\nindent_style = tab\n")
    await user.open("/work")
    user.find(marker="tree:a.yml").click()
    await wait_until(lambda: any(isinstance(e, ui.codemirror) for e in user.client.elements.values()))
    assert _editor(user).props["indent"] == "  "
    user.find(marker="tree:podmapa").click()
    await user.should_see(marker="tree:podmapa/b.py")
    user.find(marker="tree:podmapa/b.py").click()
    await wait_until(lambda: sum(isinstance(e, ui.codemirror) for e in user.client.elements.values()) == 2)
    indents = {e.props["language"]: e.props["indent"] for e in user.client.elements.values()
              if isinstance(e, ui.codemirror)}
    assert indents == {"YAML": "  ", "Python": "\t"}
