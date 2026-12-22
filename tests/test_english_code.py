"""Guard for English code: file names, comments, docstrings, defined names, `.mark` names, CSS classes, JS and
internal strings in `src` and `tests` are English.

A line with a `# sl-ok` comment may hold Slovene where the code deals with the Slovene language on purpose (plural
rules, Windows language detection, word lists of the guards, old stored values) or where a word only looks Slovene.
"""
from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path

from language_check import is_slovene_name, is_slovene_text, name_parts

ROOT = Path(__file__).resolve().parents[1]
_PKG = "src/agenticworkspace"
_UI = f"{_PKG}/ui"
_SKIP_PARTS = {"_studio", "locales", "__pycache__", "poskusi"}
_SKIP_FILES = {f"{_PKG}/identity.py", "tests/slovene_words.txt"}
SL_OK = "# sl-ok"

def _files() -> list[tuple[str, Path]]:
    """(path relative to the repository root, path) of every checked file in `src` and `tests`."""
    found = []
    for top in ("src", "tests"):
        for path in sorted((ROOT / top).rglob("*")):
            rel = path.relative_to(ROOT).as_posix()
            parts = set(rel.split("/"))
            if (path.is_file() and rel not in _SKIP_FILES and not parts & _SKIP_PARTS
                    and not any(p.endswith(".egg-info") for p in parts)):
                found.append((rel, path))
    return found


def _file_findings(path: Path) -> list[tuple[int, str, str]]:
    try:
        parts = path.resolve().relative_to(ROOT).parts
    except ValueError:
        parts = (path.name,)                      # outside the repository: the file name only
    return [(0, "file", part) for part in parts if is_slovene_name(part)]


def _docstring_nodes(tree: ast.AST) -> list[ast.Constant]:
    nodes = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                    and isinstance(first.value.value, str):
                nodes.append(first.value)
    return nodes


def _defined_names(tree: ast.AST) -> list[tuple[int, str]]:
    """Names this file defines: functions, classes, arguments, assignment targets, `self.x =`, `import … as`."""
    names = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append((node.lineno, node.name))
        elif isinstance(node, ast.arg):
            names.append((node.lineno, node.arg))
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.append((node.lineno, node.id))
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
            names.append((node.lineno, node.attr))
        elif isinstance(node, ast.alias) and node.asname:
            names.append((node.lineno, node.asname))
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.append((node.lineno, node.name))
    return names


def _string_text(node: ast.AST) -> str | None:
    """A literal string, or the literal parts of an f-string joined by spaces."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return " ".join(v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
    return None


def _css_classes(text: str) -> list[str]:
    return re.findall(r"\baw-[\w-]+", text)


def _python_findings(path: Path, *, check_strings: bool) -> list[tuple[int, str, str]]:
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()

    def ok(line: int) -> bool:
        return 0 < line <= len(lines) and SL_OK in lines[line - 1]

    found = []
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.COMMENT and not ok(tok.start[0]) and is_slovene_text(tok.string[1:]):
            found.append((tok.start[0], "comment", tok.string))
    tree = ast.parse(source)
    docstrings = _docstring_nodes(tree)
    found += [(n.lineno, "docstring", n.value.strip()) for n in docstrings
              if not ok(n.lineno) and is_slovene_text(n.value)]
    found += [(line, "name", name) for line, name in _defined_names(tree) if not ok(line) and is_slovene_name(name)]
    skip = {id(n) for n in docstrings}
    for node in ast.walk(tree):
        func = node.func if isinstance(node, ast.Call) else None
        if isinstance(func, ast.Attribute) and func.attr == "mark" and node.args:
            skip |= {id(n) for n in ast.walk(node.args[0])}
            text = _string_text(node.args[0])
            if text is not None and not ok(node.lineno) and (is_slovene_name(text) or is_slovene_text(text)):
                found.append((node.lineno, "mark", text))
    if check_strings:
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)) or id(node) in skip \
                    or ok(node.lineno):
                continue
            text = node.value
            classes = [c for c in _css_classes(text) if is_slovene_name(c)]
            rest = re.sub(r"\baw-[\w-]+", " ", text).strip()       # CSS classes are checked by name only
            if classes:
                found += [(node.lineno, "css", c) for c in classes]
            elif is_slovene_text(rest) or (rest and not any(c.isspace() for c in rest) and is_slovene_name(rest)):
                found.append((node.lineno, "string", text))
    return found


def _blank(match: re.Match[str]) -> str:
    """Keeps line numbers when a comment or a string is cut out."""
    return "\n" * match.group(0).count("\n")


_CSS_COMMENT = re.compile(r"/\*[\s\S]*?\*/")
_JS_TOKENS = re.compile(r"""//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`""")


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def _css_findings(path: Path) -> list[tuple[int, str, str]]:
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    found = [(_line_of(source, m.start()), "comment", m.group(0)) for m in _CSS_COMMENT.finditer(source)
             if is_slovene_text(m.group(0))]
    code = _CSS_COMMENT.sub(_blank, source)
    names = [(m.start(1), m.group(1)) for sel in re.finditer(r"[^{};]+(?=\{)", code)
             for m in re.finditer(r"[.#](-?[A-Za-z_][\w-]*)", sel.group(0))]
    names += [(m.start(1), m.group(1)) for m in re.finditer(r"(--[\w-]+)\s*:", code)]
    names += [(m.start(1), m.group(1)) for m in re.finditer(r"@keyframes\s+([\w-]+)", code)]
    names += [(m.start(1), m.group(1))
              for m in re.finditer(r"(?:@container\s+|container(?:-name)?\s*:\s*)([A-Za-z][\w-]*)", code)]
    for index, name in names:
        line = _line_of(code, index)
        if SL_OK not in lines[line - 1] and is_slovene_name(name):
            found.append((line, "css", name))
    return found


def _js_findings(path: Path, *, check_strings: bool) -> list[tuple[int, str, str]]:
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    found = []
    for m in _JS_TOKENS.finditer(source):
        token, line = m.group(0), _line_of(source, m.start())
        if token.startswith(("//", "/*")):
            if is_slovene_text(token):
                found.append((line, "js", token))
            continue
        classes = [c for c in _css_classes(token) if is_slovene_name(c)]
        found += [(line, "css", c) for c in classes]
        rest = re.sub(r"\baw-[\w-]+", " ", token[1:-1]).strip()     # CSS classes are checked by name only
        if check_strings and not classes and SL_OK not in lines[line - 1].replace("//", "#", 1) \
                and (is_slovene_text(rest) or (rest and not any(c.isspace() for c in rest) and is_slovene_name(rest))):
            found.append((line, "string", token))
    code = _JS_TOKENS.sub(_blank, source)
    seen = set()
    for m in re.finditer(r"[A-Za-z_$][\w$]*", code):
        line = _line_of(code, m.start())
        if (line, m.group(0)) not in seen and is_slovene_name(m.group(0)):
            seen.add((line, m.group(0)))
            found.append((line, "js", m.group(0)))
    return found


def findings(path: Path, *, check_strings: bool) -> list[tuple[int, str, str]]:
    """(line, kind, text) of Slovene in one file; kinds `file`, `comment`, `docstring`, `name`, `mark`, `css`,
    `js` and — with `check_strings` (`src` only) — `string`. Line 0 is the file itself."""
    found = _file_findings(path)
    if path.suffix == ".py":
        found += _python_findings(path, check_strings=check_strings)
    elif path.suffix == ".css":
        found += _css_findings(path)
    elif path.suffix == ".js":
        found += _js_findings(path, check_strings=check_strings)
    return found


def test_name_parts():
    assert name_parts("LaznoZaledje") == ["lazno", "zaledje"]
    assert name_parts("aw-tema-otoki") == ["tema", "otoki"]
    assert name_parts("ui.panel.levi.sirina") == ["panel", "levi", "sirina"]


def test_is_slovene_name():
    assert is_slovene_name("odpri_zgodovino") and not is_slovene_name("open_history")
    assert not is_slovene_name("ElementFilter") and not is_slovene_name("side_map")


def test_design_doc_reference_is_not_text():
    assert not is_slovene_text("design 2026-11-29-razdeljen-urejevalnik")
    assert is_slovene_text("razdeljen urejevalnik")


def test_css_container_names(tmp_path):
    f = tmp_path / "sample.css"
    f.write_text(".a{container:aw-vrstica / inline-size}\n@container aw-vrstica (max-width:10px){.b{c:d}}\n"
                 ".e{container-name:aw-row}\n@container (max-width:5px){.f{g:h}}\n", encoding="utf-8")
    assert [(line, kind) for line, kind, _ in findings(f, check_strings=False)] == [(1, "css"), (2, "css")]


def test_css_class_strings_are_not_text(tmp_path):
    """A string made only of `aw-*` CSS classes is checked by class name, not as prose."""
    f = tmp_path / "sample.py"
    f.write_text('a = "aw-btn aw-btn--pri"\nb = " aw-btn--pri"\nc = "aw-tema-otoki"\n', encoding="utf-8")
    assert [(line, kind) for line, kind, _ in findings(f, check_strings=True)] == [(3, "css")]


def test_js_strings_are_checked(tmp_path):
    """JavaScript strings and templates in `src` are checked like Python strings: a Slovene word in a tooltip or an
    `aria-label` slips past the i18n guard, which looks only for Slovene letters."""
    f = tmp_path / "sample.js"
    f.write_text('const KIND = { local: "lokalna veja" };\nconst c = "aw-btn aw-btn--pri";\n'
                 'const t = `<div aria-label="Zgodovina commitov"></div>`;\nconst k = "nw";  // sl-ok: edge name\n',
                 encoding="utf-8")
    assert [(line, kind) for line, kind, _ in findings(f, check_strings=True)] == [(1, "string"), (3, "string")]
    assert findings(f, check_strings=False) == []


def test_findings_kinds(tmp_path):
    f = tmp_path / "vzorec.py"
    f.write_text('"""Odpre okno."""\nx = 1  # pot do mape\ndef odpri(): ui.label().mark("baza-isci")\n'
                 'y = 2  # sl-ok: plural rule example "datoteki"\n', encoding="utf-8")
    kinds = {k for _, k, _ in findings(f, check_strings=True)}
    assert kinds == {"file", "docstring", "comment", "name", "mark"}   # the sl-ok line is exempt


def test_code_is_english():
    """Every finding fails, as `path:line kind text`."""
    wrong = [f"{rel}:{line} {kind} {text[:70]!r}"
             for rel, path in _files()
             for line, kind, text in findings(path, check_strings=rel.startswith("src/"))]
    assert wrong == [], "Slovene in code — translate it (or mark a line that handles Slovene on purpose `# sl-ok`)"

