""""Search everywhere" (Shift twice) and a right click in the tree → a terminal in the folder."""
import json
import os
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest
from nicegui import events as ng_events
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.projects import service, tree
from agenticworkspace.terminal import manager
from agenticworkspace.ui.components import editor_tab, search_everywhere, terminal_dock
from conftest import git_cmd, wait_until
from test_ui_terminal_view import EndedPty

# A fake DOM: listeners by event name, a clock under the test's control; counts emitted `aw_search_everywhere`.
SHIFT_PROBE = r"""
const L = {}; let ura = 1000, n = 0;
Date.now = () => ura;
global.window = { innerWidth: 1280, innerHeight: 800, addEventListener() {},
                  emitEvent: (ime) => { if (ime === "aw_search_everywhere") n++; } };
global.document = { addEventListener: (ime, f) => { L[ime] = f; }, body: { style: {} }, querySelectorAll: () => [] };
require(process.argv[1]);
const t = { closest: () => null };
const dol = (key, o) => L.keydown(Object.assign({ key, target: t }, o || {}));
const gor = (key) => L.keyup({ key, target: t });
const dotik = () => { dol("Shift"); gor("Shift"); };
function primer(f) { n = 0; ura += 5000; f(); return n; }
const izid = {
  dvojni: primer(() => { dotik(); ura += 150; dotik(); }),
  tipka_vmes: primer(() => { dotik(); dol("a"); gor("a"); dotik(); }),
  klik_vmes: primer(() => { dotik(); L.pointerdown({ button: 2, target: t }); dotik(); }),
  kolesce_vmes: primer(() => { dotik(); L.wheel({}); dotik(); }),
  pocasi: primer(() => { dotik(); ura += 900; dotik(); }),
  ctrl_shift: primer(() => { const c = { ctrlKey: true };
                             dol("Shift", c); gor("Shift"); dol("Shift", c); gor("Shift"); }),
  drzan: primer(() => { dol("Shift"); dol("A"); gor("A"); gor("Shift");
                        dol("Shift"); dol("B"); gor("B"); gor("Shift"); }),
  trojni: primer(() => { dotik(); ura += 100; dotik(); ura += 100; dotik(); }),
};
console.log(JSON.stringify(izid));
"""


@pytest.fixture
def project(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Moj projekt"
    for folder in ("docs", "iskanje", "node_modules", "src/globoko"):
        (root / folder).mkdir(parents=True)
    (root / "iskanje.py").write_text("print('prva')\nALFA = 1\n", encoding="utf-8")
    (root / "docs" / "iskanje-opis.md").write_text("# Opis\n\nbeseda alfa je tu\n", encoding="utf-8")
    (root / "moje-iskanje.txt").write_text("nič\n", encoding="utf-8")
    (root / "iskanje" / "drugo.txt").write_text("drugo\n", encoding="utf-8")
    (root / "node_modules" / "iskanje.js").write_text("alfa\n", encoding="utf-8")
    (root / "src" / "globoko" / "modul.py").write_text("x = 1\n" * 40 + "ciljna_vrstica = 2\n", encoding="utf-8")
    (root / "slika.bin").write_bytes(b"\0\1alfa\2")
    return service.open_project(str(root))


# --- core ----
def test_files_first_by_name(project) -> None:
    assert tree.find_files(project, "iskanje") == [
        "iskanje.py", "docs/iskanje-opis.md",          # the name starts with the query (shorter path first)
        "moje-iskanje.txt"]                            # query mid-name; a match only in the path drops out
    assert tree.find_files(project, "globoko") == ["src/globoko/modul.py"]         # no matches in names: by path
    assert tree.find_files(project, "node_modules") == []                          # excluded folder
    assert tree.find_files(project, "docs opis") == ["docs/iskanje-opis.md"]       # all words, also from the path
    assert tree.find_files(project, "ISKANJE", limit=1) == ["iskanje.py"]
    assert tree.find_files(project, "   ") == [] and tree.find_files(project, "ni-take") == []


def test_text_without_git_reads_from_disk(project) -> None:
    results = tree.find_text(project, "alfa")
    assert [(h.rel_path, h.line, h.text) for h in results] == [
        ("iskanje.py", 2, "ALFA = 1"), ("docs/iskanje-opis.md", 3, "beseda alfa je tu")]   # no binary, no excluded
    assert tree.find_text(project, "a") == []                                       # too short
    assert [h.line for h in tree.find_text(project, "ciljna_vrstica")] == [41]
    assert len(tree.find_text(project, "x = 1")) == 5                               # at most five per file
    assert len(tree.find_text(project, "x = 1", limit=2)) == 2


def test_git_grep_output() -> None:
    output = ("a/b.py\x0012\x00  prva vrstica  \nc.txt\x003:stari zapis: z dvopičjem\n"
             "node_modules/x.js\x001\x00ne\nsmeti\n")
    assert tree.parse_grep(output, frozenset({"node_modules"}), 10) == [
        tree.Hit("a/b.py", 12, "prva vrstica"), tree.Hit("c.txt", 3, "stari zapis: z dvopičjem")]
    assert len(tree.parse_grep(output, frozenset(), 1)) == 1


def test_text_with_git(tmp_path, real_git) -> None:
    """A real `git grep` in a folder with a space: tracked and untracked files, without ignored ones; a query with `-`
    is text, not a switch."""
    if shutil.which("git") is None:
        pytest.skip("Git ni nameščen")
    root = tmp_path / "Moj repo"
    root.mkdir()
    git_cmd(root, "init", "-q")
    (root / ".gitignore").write_text("prezrto.txt\n", encoding="utf-8")
    (root / "sledena.txt").write_text("prva\nIščem ALFA tukaj\n--help ni stikalo\n", encoding="utf-8")
    (root / "prezrto.txt").write_text("alfa\n", encoding="utf-8")
    git_cmd(root, "add", ".gitignore", "sledena.txt")
    git_cmd(root, "commit", "-qm", "prvi")
    (root / "nova.txt").write_text("alfa v nesledeni\n", encoding="utf-8")
    ctx = service.open_project(str(root))
    assert ctx.is_git
    assert sorted((h.rel_path, h.line) for h in tree.find_text(ctx, "alfa")) == [("nova.txt", 1), ("sledena.txt", 2)]
    assert [(h.rel_path, h.line, h.text) for h in tree.find_text(ctx, "--help")] == [
        ("sledena.txt", 3, "--help ni stikalo")]
    assert tree.find_text(ctx, "-e") == [] and tree.find_text(ctx, "ni-tega-niza") == []


def test_lines_as_in_editor(project) -> None:
    """Form feed and U+2028 are not line breaks: the match's line number agrees with Git and the editor."""
    (project.root / "posebna.txt").write_text("ena\x0cše ena isto\ndva\r\ncilj_tukaj\n", encoding="utf-8",
                                               newline="")
    assert [(h.rel_path, h.line) for h in tree.find_text(project, "cilj_tukaj")] == [("posebna.txt", 3)]


def test_stale_search_does_not_start(project, monkeypatch) -> None:
    monkeypatch.setattr(tree, "find_files", lambda *a, **k: pytest.fail("iskanje se ne sme začeti"))
    assert search_everywhere.search(project, "alfa", "all", stale=lambda: True) == ([], [])


def test_search_by_mode(project) -> None:
    files, text = search_everywhere.search(project, "alfa", "all")
    assert files == [] and [f.line for f in text] == [2, 3]
    files, text = search_everywhere.search(project, "iskanje", "files")
    assert len(files) == 3 and text == [] and all(f.line is None for f in files)
    assert search_everywhere.search(project, "iskanje", "text")[0] == []


def test_double_shift_in_window_js() -> None:
    js = (Path(str(files("agenticworkspace"))) / "assets" / "windows.js").read_text(encoding="utf-8")
    assert '"aw_search_everywhere"' in js and '"keyup"' in js and '"keydown"' in js
    assert "e.repeat" in js and "ctrlKey" in js            # holding Shift and Ctrl+Shift are not a tap
    assert "scrollIntoView: true" in editor_tab.goto_js(7, 41)


def test_double_shift_behaviour() -> None:
    """The tap automaton in windows.js: two clean taps fire; a key, click, wheel or too long a pause in between do
    not."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node ni nameščen")
    js = Path(str(files("agenticworkspace"))) / "assets" / "windows.js"
    out = subprocess.run([node, "-e", SHIFT_PROBE, str(js)], capture_output=True, text=True, encoding="utf-8",
                         timeout=30, check=True).stdout
    assert json.loads(out) == {"dvojni": 1, "tipka_vmes": 0, "klik_vmes": 0, "kolesce_vmes": 0, "pocasi": 0,
                               "ctrl_shift": 0, "drzan": 0, "trojni": 1}


# --- UI ---
def _fire(user: User, tip: str) -> None:
    """A page event (`emitEvent` from windows.js) through the layout's listeners."""
    layout = user.client.layout
    args = ng_events.GenericEventArguments(sender=layout, client=user.client, args=None)
    for listener in list(layout._event_listeners.values()):
        if listener.type == tip:
            listener.handler(args)


def _dialog_open(user: User) -> bool:
    return any(isinstance(e, ui.dialog) and e.value for e in user.client.elements.values())


async def test_shift_twice_opens_dialog_and_enter_opens_file(user: User, project) -> None:
    await user.open("/work")
    _fire(user, "aw_search_everywhere")
    await user.should_see(marker="search-everywhere")
    await user.should_see("Vpiši ime datoteke ali besedilo")
    _fire(user, "aw_search_everywhere")  # again: the dialog is already open, not duplicated
    assert len(user.find(marker="search-field").elements) == 1
    user.find(marker="search-field").type("modul")
    await user.should_see(marker="search-result:0")
    await user.should_see("src/globoko")
    user.find(marker="search-field").trigger("keydown.enter.prevent")
    await wait_until(lambda: any(isinstance(e, ui.codemirror) for e in user.client.elements.values()))
    await wait_until(lambda: not _dialog_open(user))
    await user.should_see(marker="tree:src/globoko/modul.py")        # the tree expands down to the file
    assert "aw-row--on" in user.find(marker="tree:src/globoko/modul.py").elements.pop().classes


async def test_enter_right_after_typing_searches_for_typed(user: User, project) -> None:
    """The field sends its value with a delay: Enter brings it itself and opens the match for it, not for the old
    list."""
    await user.open("/work")
    _fire(user, "aw_search_everywhere")
    field = user.find(marker="search-field").elements.pop()
    assert not field.value
    enter = [lst for lst in field._event_listeners.values() if lst.js_handler == search_everywhere._ENTER_JS]
    assert len(enter) == 1 and enter[0].args != [[]]            # an empty argument list would cut off the value
    with user.client.content:
        await enter[0].handler(ng_events.GenericEventArguments(sender=field, client=user.client, args="modul"))
    await wait_until(lambda: not _dialog_open(user))
    await user.should_see(marker="tree:src/globoko/modul.py")


async def test_text_match_jumps_to_line(user: User, project, monkeypatch) -> None:
    jumps: list[tuple[int, int]] = []
    monkeypatch.setattr(editor_tab.EditorTab, "goto", lambda self, line, column=1: jumps.append((line, column)))
    await user.open("/work")
    _fire(user, "aw_search_everywhere")
    user.find(marker="search-field").type("ciljna_vrstica")
    await user.should_see("modul.py:41")
    await user.should_see("Besedilo")
    user.find(marker="search-result:0").click()
    await wait_until(lambda: jumps == [(41, 1)])


async def test_no_results_and_arrows(user: User, project) -> None:
    await user.open("/work")
    _fire(user, "aw_search_everywhere")
    field = user.find(marker="search-field")
    field.type("ni-take-datoteke")
    await user.should_see("Ni zadetkov za »ni-take-datoteke«.")
    field.clear()
    field.type("iskanje")
    await user.should_see(marker="search-result:2")
    field.trigger("keydown.down.prevent")
    await wait_until(lambda: "aw-row--on" in user.find(marker="search-result:1").elements.pop().classes)
    field.trigger("keydown.up.prevent")
    field.trigger("keydown.up.prevent")                                # from the top to the last one
    last = max(int(m.split(":")[1]) for e in user.client.elements.values() for m in e._markers
                 if m.startswith("search-result:"))
    await wait_until(lambda: "aw-row--on" in user.find(marker=f"search-result:{last}").elements.pop().classes)


async def test_right_click_opens_terminal_in_folder(user: User, project) -> None:
    manager.get().use_factory(lambda argv, **kw: EndedPty(argv, **kw))
    await user.open("/work")
    dock = terminal_dock.ACTIVE[project.id]
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": "docs", "x": 1, "y": 1})
    user.find(marker="tree-menu:terminal").click()
    await wait_until(lambda: len(manager.get().for_project(project.id)) == 1)
    session = manager.get().for_project(project.id)[0]
    assert os.path.normcase(session.cwd) == os.path.normcase(str(project.root / "docs"))
    await wait_until(lambda: session.id in "".join(dock.keys("bottom")))  # bottom panel (tab comes after the session)
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": "iskanje.py", "x": 1, "y": 1})  # → folder (root)
    user.find(marker="tree-menu:terminal").click()
    await wait_until(lambda: len(manager.get().for_project(project.id)) == 2)
    cwds = {os.path.normcase(s.cwd) for s in manager.get().for_project(project.id)}
    assert os.path.normcase(str(project.root)) in cwds


async def test_rename_in_tree_moves_open_tab(user: User, project) -> None:
    from agenticworkspace.ui.workspace import memory
    await user.open("/work")
    user.find(marker="tree:iskanje.py").click()
    await wait_until(lambda: memory.OPEN_FILES.get(project.id) == ["iskanje.py"])
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": "iskanje.py", "x": 1, "y": 1})
    await user.should_see(marker="tree-menu:rename")
    user.find(marker="tree-menu:rename").click()
    await user.should_see(marker="tree-rename-name")
    field = user.find(marker="tree-rename-name")
    field.clear()
    field.type("iskalnik.py")
    user.find(marker="tree-rename-confirm").click()
    await wait_until(lambda: memory.OPEN_FILES.get(project.id) == ["iskalnik.py"])
    assert (project.root / "iskalnik.py").is_file()


# --- Open project and Clone dialogs: "Browse…" next to the path field; themes on <body> ---
async def test_browse_is_next_to_path_field(user: User, project, monkeypatch) -> None:
    from agenticworkspace.ui.components import clone_dialog, dialogs

    async def choose(_start=None):
        return str(project.root / "docs")

    monkeypatch.setattr(dialogs, "pick_folder", choose)

    @ui.page("/_test_dialogs_path")
    def page() -> None:
        ui.button("Odpri okno", on_click=dialogs.open_project_dialog)
        ui.button("Kloniraj okno", on_click=lambda: clone_dialog.clone_dialog())

    await user.open("/_test_dialogs_path")
    user.find("Odpri okno").click()
    await user.should_see(marker="open-browse")
    user.find(marker="open-browse").click()
    await wait_until(lambda: user.find(marker="open-path").elements.pop().value == str(project.root / "docs"))
    user.find("Kloniraj okno").click()
    await user.should_see(marker="clone-browse")
    user.find(marker="clone-browse").click()
    await wait_until(lambda: user.find(marker="clone-target").elements.pop().value == str(project.root / "docs"))


async def test_theme_class_on_body_is_replaced(user: User, project) -> None:
    from agenticworkspace.ui.components import theme

    await user.open("/work")
    with user.client.content:
        theme.set_body_theme("graphite")
        assert "aw-theme-graphite" in ui.query("body").element.props["classes"]
        theme.set_body_theme("sand")
        classes = ui.query("body").element.props["classes"]
        assert "aw-theme-sand" in classes and "aw-theme-graphite" not in classes
        theme.set_body_theme("system")
        assert not [c for c in ui.query("body").element.props["classes"] if c.startswith("aw-theme-")]
