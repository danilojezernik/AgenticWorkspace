"""Reference search for Refactor › Rename: which matches are preselected (paths, aliases, Python imports, Markdown
links), replacing the name and the extension, the limit of unselected ones, canceling and the row preview."""
from __future__ import annotations

import pytest

from agenticworkspace.projects import fileops, references, service
from agenticworkspace.projects.references import Ref
from conftest import git_cmd

TS = ("app/data/razdelki.ts", False, "sekcije.ts")
PY = ("app/data/razdelki.py", False, "sekcije.py")
FOLDER = ("app/data", True, "podatki")


@pytest.mark.parametrize(("file_rel", "line", "target", "result"), [
    ("app/pages/index.vue", "import { x } from '../data/razdelki'", TS,
     (True, "import { x } from '../data/sekcije'")),                                                       # 1
    ("app/pages/index.vue", "import x from '~/data/razdelki.ts'", TS, (True, "import x from '~/data/sekcije.ts'")),
    ("app/data/a.ts", "import x from './razdelki'", TS, (True, None)),                                      # 3
    ("app/x.ts", "import x from '@/data/razdelki'", TS, (True, None)),                                      # 4
    ("app/x.ts", "import x from 'data/razdelki'", TS, (True, None)),                                        # 5
    ("app/x.ts", "import x from 'razdelki'", TS, (False, None)),                                            # 6
    ("app/x.ts", "const razdelki = 1", TS, (False, "const sekcije = 1")),                                   # 7
    ("app/x.ts", "razdelkiX razdelki_2 $razdelki pre-razdelki", TS, None),                                  # 8
    ("app/x.ts", "import x from './razdelki'", TS, (False, None)),                                          # 9
    ("docs/a.md", "[R](../app/data/razdelki.ts)", TS, (True, None)),                                        # 10
    ("app/data/README.md", "[R](razdelki.ts#vrh)", TS, (True, "[R](sekcije.ts#vrh)")),                      # 11
    ("app/data/a.ts", "import x from './razdelki.ts'", ("app/data/razdelki.ts", False, "sekcije.js"),
     (True, "import x from './sekcije.js'")),                                                               # 12
    ("app/x.ts", "'../other/razdelki'", TS, (False, None)),                                                 # 13
    ("app/main.py", "from app.data.razdelki import x", PY, (True, None)),                                   # 14
    ("x.py", "from data import razdelki", PY, (True, "from data import sekcije")),                          # 15
    ("x.py", "import razdelki", PY, (False, None)),                                                         # 16
    ("app/data/b.py", "from . import razdelki", PY, (True, None)),                                          # 17
    ("app/main.py", "from .data import razdelki", PY, (True, None)),                                        # 18
    ("app/sub/c.py", "from ..data.razdelki import x", PY, (True, None)),                                    # 19
    ("notes.txt", "from app.data.razdelki import x", PY, (False, None)),                                    # 21
    ("app/x.ts", "import y from './data/razdelki'", FOLDER, (True, "import y from './podatki/razdelki'")),     # 22
    ("x.py", "from app.data.razdelki import y", FOLDER, (True, "from app.podatki.razdelki import y")),        # 23
    ("x.py", "import data", FOLDER, (False, None)),                                                           # 24
    ("app/x.ts", "const data = 1", FOLDER, (False, None)),                                                    # 25
])
def test_scan_text(file_rel, line, target, result) -> None:
    target_rel, is_dir, new_name = target
    refs = references.scan_text(line, file_rel, target_rel, is_dir, new_name)
    if result is None:
        assert refs == []
        return
    selected, new_path = result
    assert len(refs) == 1
    ref = refs[0]
    assert ref.selected is selected
    assert ref.line == 1
    assert ref.text == line
    assert ref.old == line[ref.start:ref.end]
    if new_path is not None:
        assert line[:ref.start] + ref.new + line[ref.end:] == new_path


def test_multiline_import() -> None:
    text = "from app.data import (\n    razdelki,\n    drugo,\n)\n"
    refs = references.scan_text(text, "app/main.py", "app/data/razdelki.py", False, "sekcije.py")
    assert len(refs) == 1
    assert refs[0].line == 2
    assert refs[0].selected is True


def test_find_references_limit_and_progress(tmp_path) -> None:
    root = tmp_path / "P"
    (root / "app" / "data").mkdir(parents=True)
    (root / "app" / "data" / "razdelki.ts").write_text("export const x = 1\n", encoding="utf-8")
    (root / "app" / "a.ts").write_text("import x from './data/razdelki'\n" * 3, encoding="utf-8")
    (root / "velika.txt").write_text("razdelki\n" * 1005, encoding="utf-8")
    (root / "b.bin").write_bytes(b"\0razdelki")
    (root / "prevelika.txt").write_text("razdelki\n" + "x" * 1_100_000, encoding="utf-8")
    ctx = service.open_project(str(root))
    state: dict = {}
    found = references.find_references(ctx, "app/data/razdelki.ts", False, "sekcije.ts", state)
    assert found.cancelled is False
    assert sum(r.selected for r in found.refs) == 3
    assert sum(not r.selected for r in found.refs) == 1000
    assert found.hidden == 5
    assert not {r.rel_path for r in found.refs} & {"b.bin", "prevelika.txt"}
    assert state["done"] == state["total"]
    assert "app/a.ts" in found.fingerprints
    assert found.refs == sorted(found.refs, key=lambda r: (r.rel_path, r.line, r.start))


def test_find_references_in_git_honors_gitignore(tmp_path, real_git) -> None:
    root = tmp_path / "R"
    root.mkdir()
    git_cmd(root, "init", "-q")
    (root / ".gitignore").write_text("ignorirana.txt\n", encoding="utf-8")
    (root / "razdelki.ts").write_text("x\n", encoding="utf-8")
    (root / "nesledena.txt").write_text("glej razdelki\n", encoding="utf-8")
    (root / "ignorirana.txt").write_text("glej razdelki\n", encoding="utf-8")
    ctx = service.open_project(str(root))
    found = references.find_references(ctx, "razdelki.ts", False, "sekcije.ts")
    files = {r.rel_path for r in found.refs}
    assert "nesledena.txt" in files
    assert "ignorirana.txt" not in files


def test_cancel(tmp_path) -> None:
    root = tmp_path / "P"
    root.mkdir()
    (root / "a.txt").write_text("razdelki\n", encoding="utf-8")
    ctx = service.open_project(str(root))
    found = references.find_references(ctx, "razdelki.ts", False, "sekcije.ts", {"cancel": True})
    assert found.cancelled is True
    assert found.refs == []


def _project(tmp_path, files: dict[str, bytes]):
    root = tmp_path / "P"
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    return root, service.open_project(str(root))


def _selected(found):
    return [r for r in found.refs if r.selected]


def test_apply_keeps_crlf_and_bom(tmp_path) -> None:
    root, ctx = _project(tmp_path, {
        "app/data/razdelki.ts": b"export const x = 1\n",
        "app/data/a.ts": b"\xef\xbb\xbfimport x from './razdelki'\r\nrazdelki\r\n",
    })
    found = references.find_references(ctx, "app/data/razdelki.ts", False, "sekcije.ts")
    failed = references.apply(ctx, _selected(found), found.fingerprints, "app/data/razdelki.ts", "app/data/sekcije.ts")
    assert failed == []
    assert (root / "app/data/a.ts").read_bytes() == b"\xef\xbb\xbfimport x from './sekcije'\r\nrazdelki\r\n"


def test_apply_keeps_mixed_line_endings(tmp_path) -> None:
    # every line keeps its own ending (CRLF or LF) — otherwise Refactor would change unrelated lines too
    root, ctx = _project(tmp_path, {
        "app/data/razdelki.ts": b"export const x = 1\n",
        "app/data/a.ts": b"import x from './razdelki'\r\nconst y = 1\nconst z = 2\r\nconst w = 3",
    })
    found = references.find_references(ctx, "app/data/razdelki.ts", False, "sekcije.ts")
    failed = references.apply(ctx, _selected(found), found.fingerprints, "app/data/razdelki.ts", "app/data/sekcije.ts")
    assert failed == []
    assert (root / "app/data/a.ts").read_bytes() == \
        b"import x from './sekcije'\r\nconst y = 1\nconst z = 2\r\nconst w = 3"


def test_apply_in_renamed_file(tmp_path) -> None:
    root, ctx = _project(tmp_path, {"app/data/razdelki.ts": b"export * from './razdelki'\n"})
    found = references.find_references(ctx, "app/data/razdelki.ts", False, "sekcije.ts")
    assert len(_selected(found)) == 1
    fileops.rename(ctx, "app/data/razdelki.ts", "sekcije.ts")
    failed = references.apply(ctx, _selected(found), found.fingerprints, "app/data/razdelki.ts", "app/data/sekcije.ts")
    assert failed == []
    assert (root / "app/data/sekcije.ts").read_text(encoding="utf-8") == "export * from './sekcije'\n"


def test_apply_outside_change(tmp_path) -> None:
    root, ctx = _project(tmp_path, {
        "app/data/razdelki.ts": b"export const x = 1\n",
        "app/a.ts": b"import x from './data/razdelki'\n",
        "app/b.ts": b"import y from './data/razdelki'\n",
    })
    found = references.find_references(ctx, "app/data/razdelki.ts", False, "sekcije.ts")
    (root / "app/a.ts").write_bytes(b"// zunaj\nimport x from './data/razdelki'\n")
    failed = references.apply(ctx, _selected(found), found.fingerprints, "app/data/razdelki.ts", "app/data/sekcije.ts")
    assert failed == ["app/a.ts"]
    assert (root / "app/a.ts").read_bytes() == b"// zunaj\nimport x from './data/razdelki'\n"
    assert (root / "app/b.ts").read_bytes() == b"import y from './data/sekcije'\n"


def test_preview_parts() -> None:
    text = "    " + "a" * 196 + "razdelki" + "b" * 92
    ref = Ref("x.ts", 1, 200, 208, "razdelki", "sekcije", text, False)
    parts = references.preview_parts(ref)
    pred, old, new, _za = parts
    assert pred.startswith("…")
    assert len(pred) <= 51
    assert (old, new) == ("razdelki", "sekcije")
    assert sum(map(len, parts)) <= 121
