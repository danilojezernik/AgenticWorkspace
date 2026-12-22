"""Syntax colouring in the diff view (Pygments) in the editor theme's colours: classes `aw-hl-*`, tokens `--aw-cm-*` in
`style.css` (DESIGN §2.4) take CodeMirror's colours (`darcula` / `vscodeLight`). Pygments token types only roughly
match the Lezer tags in the editor; flow keywords (if, return, import …) are told apart by word, as Lezer does.

The lexer gets the whole file (context of multi-line comments and strings), the output is the HTML of each line
separately. Call in a thread (`run.io_bound`): the largest coloured file (`MAX_CHARS`) takes ~1 s."""
from __future__ import annotations

from html import escape
from pathlib import PurePosixPath

from pygments.lexer import Lexer
from pygments.lexers import get_lexer_by_name, get_lexer_for_filename
from pygments.token import Comment, Generic, Keyword, Literal, Name, Number, Operator, Punctuation, String, _TokenType
from pygments.util import ClassNotFound

MAX_CHARS = 500_000             # ~1 s per diff side (Pygments, pure Python); larger ones stay plain text

CONTROL = frozenset({
    "assert", "await", "break", "case", "catch", "continue", "debugger", "default", "do", "elif", "else", "except",
    "export", "finally", "for", "if", "import", "match", "pass", "raise", "return", "switch", "throw", "try", "while",
    "with", "yield",
})


def _cls(ttype: _TokenType, value: str) -> str | None:
    """The token class (`aw-hl-<x>`) or None (plain text)."""
    if ttype in Comment:
        return "m" if ttype in Comment.Preproc else "c"
    if ttype in String:
        return "s"
    if ttype in Number or ttype in Literal.Date:
        return "n"
    if ttype in Keyword:
        if ttype in Keyword.Constant:
            return "a"
        if ttype in Keyword.Type:
            return "t"
        return "kc" if ttype in Keyword.Namespace or value in CONTROL else "k"
    if ttype in Name:
        if ttype in Name.Function:
            return "f"
        if ttype in Name.Class:
            return "cls"
        if ttype in Name.Tag:
            return "tag"
        if ttype in Name.Decorator:
            return "m"
        if ttype in Name.Constant or ttype in Name.Builtin.Pseudo:
            return "a"
        if ttype in Name.Attribute or ttype in Name.Property:
            return "p"
        return "v"
    if ttype in Operator.Word:
        return "k"
    if ttype in Operator or ttype in Punctuation:
        return "o"
    if ttype in Generic.Heading or ttype in Generic.Subheading:
        return "h"
    return None


def highlight_lines(path: str, text: str) -> list[str] | None:
    """HTML of each line of the text split on "\\n" as in `git.diff.build` (a final CR is not part of the line). None:
    an unknown file type, empty or too large text, or text the lexer would split differently (a lone CR, BOM) — then it
    stays plain text."""
    if not text or len(text) > MAX_CHARS:
        return None
    try:
        lexer = get_lexer_for_filename(PurePosixPath(path).name, stripnl=False, ensurenl=False)
    except ClassNotFound:
        return None
    return _highlight(lexer, text)


def highlight_code(lang: str, text: str) -> list[str] | None:
    """Like `highlight_lines`, only the lexer by language name (a code block fence in the chat, e.g. "python"). None: an
    unknown or empty language, empty or too large text."""
    if not lang or not text or len(text) > MAX_CHARS:
        return None
    try:
        lexer = get_lexer_by_name(lang, stripnl=False, ensurenl=False)
    except ClassNotFound:
        return None
    return _highlight(lexer, text)


def _highlight(lexer: Lexer, text: str) -> list[str] | None:
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    plain = [line.removesuffix("\r") for line in lines]
    source = "\n".join(plain)
    if "\r" in source:
        return None
    out: list[list[str]] = [[] for _ in plain]
    seen: list[list[str]] = [[] for _ in plain]
    row = 0
    for ttype, value in lexer.get_tokens(source):
        for i, part in enumerate(value.split("\n")):
            if i:
                row += 1
            if not part or row >= len(out):
                continue
            cls = _cls(ttype, part)
            safe = escape(part)
            out[row].append(f'<span class="aw-hl-{cls}">{safe}</span>' if cls else safe)
            seen[row].append(part)
    if ["".join(parts) for parts in seen] != plain:          # the lexer changed the text: rather no colours
        return None
    return ["".join(parts) for parts in out]
