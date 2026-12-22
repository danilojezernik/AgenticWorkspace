"""core.editorconfig: finding .editorconfig files up to the project root and matching patterns."""
import pytest

from agenticworkspace.core import editorconfig


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("pattern,rel,ok", [
    ("*", "a.py", True), ("*", "src/a.py", True),
    ("*.py", "a.py", True), ("*.py", "src/globoko/a.py", True), ("*.py", "a.pyc", False),
    ("*.{js,ts}", "src/a.ts", True), ("*.{js,ts}", "a.tsx", False),
    ("{package.json,.travis.yml}", "package.json", True), ("{package.json,.travis.yml}", "a/.travis.yml", True),
    ("Makefile", "sub/Makefile", True), ("Makefile", "Makefile.in", False),
    ("lib/**.js", "lib/a/b.js", True), ("lib/**.js", "lib/a.js", True), ("lib/**.js", "src/lib/a.js", False),
    ("lib/*.js", "lib/a.js", True), ("lib/*.js", "lib/a/b.js", False),
    ("/koren.py", "koren.py", True), ("/koren.py", "src/koren.py", False),
    ("src/**/a.py", "src/a.py", True), ("src/**/a.py", "src/x/y/a.py", True),
    ("?.py", "a.py", True), ("?.py", "ab.py", False),
    ("[ab].py", "a.py", True), ("[ab].py", "c.py", False), ("[!ab].py", "c.py", True), ("[!ab].py", "a.py", False),
    ("datoteka{1..3}.txt", "datoteka2.txt", True), ("datoteka{1..3}.txt", "datoteka4.txt", False),
    ("*.md", "BERI.MD", False),
    ("{neparen", "{neparen", True),
])
def test_matches(pattern, rel, ok):
    assert editorconfig.matches(pattern, rel) is ok


def test_no_file(tmp_path):
    _write(tmp_path / "a.py", "")
    assert editorconfig.properties(tmp_path / "a.py", tmp_path) == {}


def test_later_section_wins(tmp_path):
    _write(tmp_path / ".editorconfig", "root = true\n\n[*]\nindent_style = space\nindent_size = 4\n\n"
                                      "; komentar\n# komentar\n[*.yml]\nIndent_Size = 2\n")
    assert editorconfig.properties(tmp_path / "a.yml", tmp_path) == {"indent_style": "space", "indent_size": "2"}
    assert editorconfig.properties(tmp_path / "a.py", tmp_path) == {"indent_style": "space", "indent_size": "4"}


def test_nearer_file_wins(tmp_path):
    _write(tmp_path / ".editorconfig", "[*]\nindent_style = space\nindent_size = 4\ntab_width = 8\n")
    _write(tmp_path / "web" / ".editorconfig", "[*.js]\nindent_size = 2\n")
    props = editorconfig.properties(tmp_path / "web" / "src" / "a.js", tmp_path)
    assert props == {"indent_style": "space", "indent_size": "2", "tab_width": "8"}


def test_root_true_stops_search(tmp_path):
    _write(tmp_path / ".editorconfig", "[*]\nindent_style = tab\n")
    _write(tmp_path / "web" / ".editorconfig", "root = TRUE\n[*.js]\nindent_size = 2\n")
    assert editorconfig.properties(tmp_path / "web" / "a.js", tmp_path) == {"indent_size": "2"}


def test_does_not_read_above_project_root(tmp_path):
    _write(tmp_path / ".editorconfig", "[*]\nindent_style = tab\n")
    project = tmp_path / "projekt"
    _write(project / "a.py", "")
    assert editorconfig.properties(project / "a.py", project) == {}


def test_file_outside_root(tmp_path):
    _write(tmp_path / ".editorconfig", "[*]\nindent_style = tab\n")
    (tmp_path / "projekt").mkdir()
    assert editorconfig.properties(tmp_path / "a.py", tmp_path / "projekt") == {}


def test_pattern_with_path_is_relative_to_editorconfig_folder(tmp_path):
    _write(tmp_path / "web" / ".editorconfig", "[src/*.js]\nindent_size = 2\n")
    assert editorconfig.properties(tmp_path / "web" / "src" / "a.js", tmp_path) == {"indent_size": "2"}
    assert editorconfig.properties(tmp_path / "web" / "drugo" / "src" / "a.js", tmp_path) == {}


def test_broken_file_does_not_raise(tmp_path):
    (tmp_path / ".editorconfig").write_bytes(b"\xff\xfe[*\nbrez enacaja\n= 3\n[*]\nindent_size=2\n")
    assert editorconfig.properties(tmp_path / "a.py", tmp_path) == {"indent_size": "2"}


def test_pattern_with_many_stars_does_not_freeze_app():
    """A foreign `.editorconfig`: a regular expression would backtrack endlessly on a pattern with many `*` — such a
    pattern matches nothing."""
    import time

    start = time.perf_counter()
    assert editorconfig.matches("*a*a*a*a*a*a*a*b", "a" * 200 + ".py") is False
    assert time.perf_counter() - start < 1.0
    assert editorconfig.matches("**/*.min.*", "lib/x.min.js") is True          # ordinary patterns keep working
