"""Guards for the translation catalogs and for Slovenian text left in the source.

Every visible text lives in `locales/`. A line with a `sl-ok` comment is exempt (Slovenian on purpose, or a false
hit) — for a string that spans lines, put it on the line where the string starts. Page scripts must name keys
literally (`AW_TEXT.chat.copied`), never through an alias or `AW_TEXT[name]`, so the used-key and unused-key checks
can see them.
"""
from __future__ import annotations

import ast
import json
import re
import string
from pathlib import Path

import agenticworkspace
from language_check import has_slovene_marker

SRC = Path(agenticworkspace.__file__).parent
PLURAL = {"one", "two", "few", "other"}
CATEGORIES = {"sl": {"one", "two", "few", "other"}, "en": {"one", "other"}}
_JS_STRING = re.compile(r"""(["'`])((?:\\.|(?!\1).)*)\1""")
_JS_REF = re.compile(r"AW_TEXT\.([A-Za-z_][\w.]*)")
_CSS_CONTENT = re.compile(r"content\s*:\s*(.+)")
_KEY_SHAPE = re.compile(r"^[a-z_][a-z0-9_]*(\.[a-z0-9_]+)+$")
_DYNAMIC_PREFIX = re.compile(r"^[a-z_][a-z0-9_]*(\.[a-z0-9_]+)*\.$")       # f"settings.area.{area}" → "settings.area."


def _sources(suffix: str) -> list[Path]:
    return sorted(p for p in SRC.rglob(f"*{suffix}")
                  if not {"_studio", "locales", "__pycache__"} & set(p.relative_to(SRC).parts)
                  and p.name != "identity.py")


def _rel(path: Path) -> str:
    return path.relative_to(SRC).as_posix()


def _catalog(lang: str) -> dict:
    return json.loads((SRC / "locales" / f"{lang}.json").read_text(encoding="utf-8"))


def _is_plural(node: object) -> bool:
    return (isinstance(node, dict) and bool(node) and set(node) <= PLURAL
            and all(isinstance(v, str) for v in node.values()))


def _flatten(node: dict, prefix: str = "") -> dict[str, object]:
    leaves: dict[str, object] = {}
    for key, value in node.items():
        full = f"{prefix}{key}"
        if isinstance(value, dict) and not _is_plural(value):
            leaves.update(_flatten(value, f"{full}."))
        else:
            leaves[full] = value
    return leaves


def _fields(leaf: object) -> set[str]:
    texts = leaf.values() if isinstance(leaf, dict) else [leaf]
    return {re.split(r"[.\[!:]", f)[0] for text in texts for _, f, _, _ in string.Formatter().parse(text) if f}


def _docstrings(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


def _selectors(tree: ast.AST) -> set[int]:
    """Strings inside `.mark(...)` and `.classes(...)` arguments: selectors, renamed in phase 3."""
    ids = set()
    for node in ast.walk(tree):
        func = node.func if isinstance(node, ast.Call) else None
        if isinstance(func, ast.Attribute) and func.attr in ("mark", "classes"):
            ids |= {id(n) for arg in (*node.args, *(k.value for k in node.keywords)) for n in ast.walk(arg)}
    return ids


def _python_strings(path: Path, *, keep_ignored: bool = False) -> list[tuple[int, str]]:
    """(line, text) of every string constant that is not a docstring, a selector or (unless `keep_ignored`) on a
    `sl-ok` line."""
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    tree = ast.parse(source)
    skip = _docstrings(tree) | _selectors(tree)
    return [(n.lineno, n.value) for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip
            and (keep_ignored or "sl-ok" not in lines[n.lineno - 1])]


def _js_strings(path: Path) -> list[tuple[int, str]]:
    found = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith(("//", "*", "/*")) or "sl-ok" in line:
            continue
        found += [(number, m.group(2)) for m in _JS_STRING.finditer(line)]
    return found


def _css_strings(path: Path) -> list[tuple[int, str]]:
    """Quoted texts in `content:` declarations — the only CSS that shows words."""
    found = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        m = _CSS_CONTENT.search(line)
        if m and "sl-ok" not in line:
            found += [(number, s.group(2)) for s in _JS_STRING.finditer(m.group(1))]
    return found


def _table_keys(paths: list[Path]) -> list[tuple[Path, int, str]]:
    """Key-shaped strings whose parent is a catalog node of two or more parts (`fileops.new` for
    `fileops.new.py_title`): keys kept in tables and handed to `t()` later, which `_used_keys` does not see. A
    one-part parent is left out — event names (`git.changed`) and setting keys share that shape."""
    flat = _flatten(_catalog("sl"))
    nodes = {k.rsplit(".", i)[0] for k in flat for i in range(1, k.count(".") + 1)}
    return [(path, line, text) for path in paths for line, text in _python_strings(path, keep_ignored=True)
            if _KEY_SHAPE.match(text) and text.count(".") >= 2 and text.rpartition(".")[0] in nodes]


def _used_keys() -> list[tuple[str, str, str, set[str] | None]]:
    """(where, key, function, keyword names or None when `**kwargs` is passed) for every literal key given to
    `t`/`tn`/`i18n.t`/`i18n.tn`."""
    used = []
    for path in _sources(".py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and node.args):
                continue
            func = node.func
            named = (isinstance(func, ast.Name) and func.id in ("t", "tn")) or (
                isinstance(func, ast.Attribute) and func.attr in ("t", "tn")
                and isinstance(func.value, ast.Name) and func.value.id == "i18n")
            arg = node.args[0]
            if named and isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                names = None if any(k.arg is None for k in node.keywords) else {k.arg for k in node.keywords}
                func_name = func.id if isinstance(func, ast.Name) else func.attr
                used.append((f"{_rel(path)}:{node.lineno}", arg.value, func_name, names))
    return used


def _js_refs() -> set[str]:
    """`AW_TEXT.<key>` in page scripts and in JS handlers written as Python strings (`js_handler=`)."""
    return {f"js.{m}" for p in _sources(".js") + _sources(".py")
            for m in _JS_REF.findall(p.read_text(encoding="utf-8"))}


def test_catalogs_have_same_keys():
    sl, en = _flatten(_catalog("sl")), _flatten(_catalog("en"))
    assert sorted(set(sl) - set(en)) == [], "missing in en.json"
    assert sorted(set(en) - set(sl)) == [], "missing in sl.json"


def test_placeholders_match():
    sl, en = _flatten(_catalog("sl")), _flatten(_catalog("en"))
    wrong = [k for k in sl if k in en and not k.startswith("format.") and _fields(sl[k]) != _fields(en[k])]
    assert wrong == []


def test_plural_nodes_have_language_categories():
    for lang, categories in CATEGORIES.items():
        wrong = [k for k, v in _flatten(_catalog(lang)).items() if isinstance(v, dict) and set(v) != categories]
        assert wrong == [], lang


def test_every_used_key_exists():
    sl = _flatten(_catalog("sl"))
    prefixes = {k.rsplit(".", i)[0] for k in sl for i in range(1, k.count(".") + 1)}
    wrong = []
    for where, key, func, names in _used_keys():
        if key not in sl:
            wrong.append(f"{where}: {key} — missing")
            continue
        plural = isinstance(sl[key], dict)
        if plural != (func == "tn"):
            wrong.append(f"{where}: {key} — {func}() on a {'plural' if plural else 'plain'} text")
        fields = _fields(sl[key]) - ({"n"} if func == "tn" else set())
        if names is not None and not fields <= names:
            wrong.append(f"{where}: {key} — missing parameters {sorted(fields - names)}")
    wrong += [f"{ref} — missing" for ref in sorted(_js_refs()) if ref not in sl and ref not in prefixes]
    assert wrong == []


def test_only_named_fields():
    """`{}` or `{0}` would make `format_map` fail at run time."""
    for lang in CATEGORIES:
        bad = [k for k, leaf in _flatten(_catalog(lang)).items()
               for text in (leaf.values() if isinstance(leaf, dict) else [leaf])
               for _, f, _, _ in string.Formatter().parse(text) if f is not None and (f == "" or f[0].isdigit())]
        assert bad == [], lang


def test_no_unused_keys():
    constants = {text for p in _sources(".py") for _, text in _python_strings(p, keep_ignored=True)}
    dynamic = tuple(c for c in constants if _DYNAMIC_PREFIX.match(c))
    refs = _js_refs()
    unused = [k for k in _flatten(_catalog("sl"))
              if k not in constants and not k.startswith(dynamic)
              and not any(k == r or k.startswith(f"{r}.") for r in refs)]
    assert unused == []


def test_no_slovenian_in_src():
    hits: dict[str, list[str]] = {}
    readers = {".py": _python_strings, ".js": _js_strings, ".css": _css_strings}
    for path in _sources(".py") + _sources(".js") + _sources(".css"):
        strings = readers[path.suffix](path)
        lines = [f"{_rel(path)}:{line}: {text[:70]!r}" for line, text in strings if has_slovene_marker(text)]
        if lines:
            hits[_rel(path)] = lines
    assert [line for lines in hits.values() for line in lines] == [], \
        "Slovenian text outside locales/ — move it to the catalogs"


def test_mark_selectors_are_not_texts(tmp_path):
    """`.mark(...)` names and `.classes(...)` are selectors, not visible texts; they stay until phase 3."""
    path = tmp_path / "m.py"
    path.write_text('ui.label("Nastavitve").mark("nastavitve-okno")\nx.mark(f"nastavitev:{k}")\n'
                    'x.classes("aw-btn--pri")\nx.classes(remove="aw-brez")\n', encoding="utf-8")
    assert [text for _, text in _python_strings(path)] == ["Nastavitve"]


def test_ignored_line_still_names_keys(tmp_path):
    """`# sl-ok` exempts a line from the Slovenian check only; a key on it is still a used key."""
    path = tmp_path / "k.py"
    path.write_text('f(t("a.b"), "okno-zapri")  # sl-ok: old stored value\n', encoding="utf-8")
    assert _python_strings(path) == []
    assert sorted(text for _, text in _python_strings(path, keep_ignored=True)) == ["a.b", "okno-zapri"]


def test_no_ignore_markers_left():
    """`# sl-ok` is the one exemption marker, as in test_english_code.py; `i18n-ignore` is gone."""
    assert [_rel(p) for p in _sources(".py") + _sources(".js") + _sources(".css")
            if "i18n-ignore" in p.read_text(encoding="utf-8")] == []


def test_table_keys_are_found(tmp_path):
    """A key kept in a table (`NEW_KINDS`, tool specs, view rails) reaches `t()` later; a typo would show the bare key.
    Event names (`git.changed`), setting keys and file names share the dotted shape but no catalog node."""
    path = tmp_path / "k.py"
    path.write_text('K = ("fileops.new.py", "fileops.new.pyy", "git.changed", "settings.local.json", "ui.theme")\n',
                    encoding="utf-8")
    assert [text for _, _, text in _table_keys([path])] == ["fileops.new.py", "fileops.new.pyy"]


def test_table_keys_exist():
    sl = _flatten(_catalog("sl"))
    missing = [f"{_rel(path)}:{line}: {text}" for path, line, text in _table_keys(_sources(".py")) if text not in sl]
    assert missing == []


def test_setting_and_theme_texts_exist():
    """`SettingDef.label/options` and `Theme.label` build their keys at run time."""
    from agenticworkspace import settings
    from agenticworkspace.ui.components import theme

    sl = _flatten(_catalog("sl"))
    wanted = [f"setting.{d.key}.label" for d in settings.SETTINGS.values() if not d.hidden]
    wanted += [f"setting.{d.key}.option.{v}" for d in settings.SETTINGS.values() for v in d.choices]
    wanted += [f"setting.ui.theme.option.{th.key}" for th in theme.THEMES]
    assert [k for k in wanted if k not in sl] == []
