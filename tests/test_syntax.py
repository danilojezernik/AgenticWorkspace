"""Syntax colouring in the diff view (Changes panel, Git Log): each line gets its own HTML in the editor theme's
colours; the text stays the same (escaped), an unknown file kind stays plain text."""
import html
import re

from agenticworkspace.git import diff as gitdiff
from agenticworkspace.ui.components import diff_tab, syntax


def _text(line: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", line))


def test_typescript_lines_with_multiline_comment() -> None:
    text = "const x: number = 1; // a<b\nlet s = 'n';\n/* ena\ndva */\n"
    lines = syntax.highlight_lines("app/utils/merge.ts", text)
    assert lines is not None and len(lines) == 4
    assert [_text(v) for v in lines] == text.split("\n")[:4]
    assert '<span class="aw-hl-k">const</span>' in lines[0]
    assert "a&lt;b" in lines[0] and 'class="aw-hl-c"' in lines[0]
    assert 'class="aw-hl-s"' in lines[1]
    assert 'class="aw-hl-c"' in lines[2] and 'class="aw-hl-c"' in lines[3]   # a comment over two lines


def test_control_keywords_as_in_editor() -> None:
    lines = syntax.highlight_lines("a.py", "import os\ndef f(x):\n    if x:\n        return 1\n")
    assert lines is not None
    assert '<span class="aw-hl-kc">import</span>' in lines[0]
    assert '<span class="aw-hl-k">def</span>' in lines[1] and '<span class="aw-hl-f">f</span>' in lines[1]
    assert '<span class="aw-hl-kc">if</span>' in lines[2] and '<span class="aw-hl-kc">return</span>' in lines[3]
    assert '<span class="aw-hl-n">1</span>' in lines[3]


def test_line_endings_and_unknown_files() -> None:
    crlf = syntax.highlight_lines("a.py", "a = 1\r\nb = 2\r\n")
    assert crlf is not None and [_text(v) for v in crlf] == ["a = 1", "b = 2"]
    assert syntax.highlight_lines("a.py", "a = 1\rb = 2\n") is None      # a lone CR: the lexer would split differently
    assert syntax.highlight_lines("datoteka.neznano", "x\n") is None
    assert syntax.highlight_lines("a.py", "") is None
    assert syntax.highlight_lines("a.py", "x = 1\n" * (syntax.MAX_CHARS // 6 + 1)) is None


def test_diff_colours_syntax_in_both_views() -> None:
    model = gitdiff.build("a.py", "a.py", "x = 1\n", "x = 1\nif x:\n    y = 'z'\n")
    hl = diff_tab.highlight(model)
    assert hl is not None
    for rendered in (diff_tab.render_unified(model, hl), diff_tab.render_split(model, hl)):
        assert '<span class="aw-hl-kc">if</span>' in rendered and 'class="aw-hl-s"' in rendered
        assert 'class="aw-ln">3<' in rendered                                       # line numbers stay
    assert "aw-hl-" not in diff_tab.render_unified(model)                       # no colouring as before


def test_deleted_lines_from_old_content() -> None:
    model = gitdiff.build("a.py", "a.py", "if a:\n    pass\n", "x = 2\n")
    hl = diff_tab.highlight(model)
    rendered = diff_tab.render_unified(model, hl)
    assert '<span class="aw-hl-kc">if</span>' in rendered and '<span class="aw-hl-kc">pass</span>' in rendered


def test_colouring_error_leaves_diff_uncoloured(monkeypatch) -> None:
    """Colouring is a nicety: a lexer error (recursion, memory …) must not prevent showing the diff."""
    def fail(path, text):
        raise RecursionError("lekser")

    monkeypatch.setattr(syntax, "highlight_lines", fail)
    model = gitdiff.build("a.py", "a.py", "x = 1\n", "x = 2\n")
    assert diff_tab.highlight(model) is None
    assert "x = 2" in diff_tab.render_unified(model, None)


def test_unknown_kind_stays_plain_text() -> None:
    model = gitdiff.build("a.neznano", "a.neznano", "", "<b>\n")
    assert diff_tab.highlight(model) is None
    assert "&lt;b&gt;" in diff_tab.render_unified(model, None)
