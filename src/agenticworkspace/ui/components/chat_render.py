"""Pure helpers for drawing a chat (no NiceGUI): action labels, outcome, duration, counting changes, grouping reads,
splitting text into Markdown and code blocks, and highlighted code (a command, a read file, an edit diff) as HTML."""
from __future__ import annotations

import difflib
import html
import json
import logging
import re
import unicodedata
from collections import OrderedDict
from collections.abc import Collection, Mapping
from html.parser import HTMLParser
from pathlib import PureWindowsPath
from urllib.parse import quote, unquote, urlparse

import markdown2

from agenticworkspace import i18n
from agenticworkspace.chat import links
from agenticworkspace.chat.model import Item
from agenticworkspace.i18n import t, tn
from agenticworkspace.ui.components import syntax

log = logging.getLogger(__name__)

MD_EXTRAS = ["fenced-code-blocks", "tables", "break-on-newline"]    # a line break stays (Claude writes line by line)
_MD_TAGS = frozenset({"p", "br", "hr", "em", "strong", "b", "i", "del", "s", "code", "pre", "blockquote", "ul", "ol",
                      "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "thead", "tbody", "tr", "th", "td", "a"})
_MD_VOID = frozenset({"br", "hr"})
_MD_DROP = frozenset({"script", "style", "template", "iframe", "object", "noscript", "textarea", "title", "svg"})

COMMAND_MAX = 80
VALUE_MAX = 60

# tool → key of the action line verb (past tense)
VERBS: dict[str, str] = {
    "Read": "chat.action.verb.read",
    "Edit": "chat.action.verb.edit",
    "MultiEdit": "chat.action.verb.edit",
    "NotebookEdit": "chat.action.verb.edit",
    "Write": "chat.action.verb.write",
    "Bash": "chat.action.verb.run",
    "Grep": "chat.action.verb.search",
    "Glob": "chat.action.verb.search_files",
    "WebFetch": "chat.action.verb.open",
    "WebSearch": "chat.action.verb.search_web",
    "Task": "chat.action.verb.subagent",
    "Agent": "chat.action.verb.subagent",
    "TodoWrite": "chat.action.verb.todos",
}

_PASSED = re.compile(r"(\d+) passed")
_FAILED = re.compile(r"(\d+) failed")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})\s*([^\s`]*)")


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _target(tool: str, inp: dict) -> str:
    for key in ("file_path", "notebook_path"):
        if isinstance(inp.get(key), str) and inp[key]:
            return PureWindowsPath(inp[key]).name
    if isinstance(inp.get("command"), str):
        first = next((v for v in inp["command"].splitlines() if v.strip()), "")
        return _cut(first.strip(), COMMAND_MAX)
    if isinstance(inp.get("pattern"), str):
        return inp["pattern"]
    if isinstance(inp.get("url"), str):
        return urlparse(inp["url"]).hostname or inp["url"]
    for key in ("query", "description"):
        if isinstance(inp.get(key), str):
            return inp[key]
    if tool in VERBS:
        return ""
    first = next((v for v in inp.values() if isinstance(v, str) and v), "")
    return _cut(first, VALUE_MAX)


# Invisible and misleading characters (security review S7): the shown text could differ from what runs. By
# Unicode category: control (ESC, CR …), format (zero width, direction, tag characters U+E00xx), line and
# paragraph separators, private use and surrogates, and spaces other than the plain one; also variation selectors
# and blank fillers.
_HIDDEN_CATS = frozenset({"Cc", "Cf", "Co", "Cs", "Zl", "Zp", "Zs"})
_HIDDEN_EXTRA = frozenset({0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180B, 0x180C, 0x180D, 0x180F, 0x2800, 0x3164,
                           0xFFA0})
# Kept: plain ASCII, \t, \n, \r\n (Windows line ends) and a single emoji selector after a visible character (⚠️).
_HIDDEN_SCAN = re.compile(r"(?P<keep>\r\n|(?<=[^\x00-\x7f])[︎️](?![︀-️\U000e0100-\U000e01ef]))"
                          r"|[^\t\n\x20-\x7e]")


def _is_hidden(ch: str) -> bool:
    cp = ord(ch)
    return (unicodedata.category(ch) in _HIDDEN_CATS or cp in _HIDDEN_EXTRA or 0xFE00 <= cp <= 0xFE0F
            or 0xE0100 <= cp <= 0xE01EF)


def reveal_hidden(text: str) -> str:
    """Replaces invisible and misleading characters with a visible `⟨U+XXXX⟩` (permission card: what you see is what
    gets approved)."""
    def sub(m: re.Match[str]) -> str:
        ch = m.group()
        return ch if m.group("keep") or not _is_hidden(ch) else f"⟨U+{ord(ch):04X}⟩"
    return _HIDDEN_SCAN.sub(sub, text)


_DETAIL_MAIN = ("file_path", "notebook_path", "url", "pattern", "query")
DETAIL_CONTENT = frozenset({"content", "old_string", "new_string", "edits", "new_source"})   # content: "Diffs"


def params_text(inp: dict, skip: Collection[str]) -> str:
    """Tool input without the `skip` keys as "key: value" lines (compound values as JSON), invisible characters
    revealed."""
    lines = [f"{key}: {value if isinstance(value, str | int | float | bool) else json.dumps(value, ensure_ascii=False)}"
             for key, value in inp.items() if key not in skip]
    return reveal_hidden("\n".join(lines))


def action_detail(inp: dict) -> str:
    """Input of an expanded action (not Bash) for reading: the path or URL on the first line, then "key: value"; no
    content of a write or an edit (that is in the diffs and on the permission card). Invisible characters are
    revealed."""
    main = next((k for k in _DETAIL_MAIN if isinstance(inp.get(k), str) and inp[k]), None)
    params = params_text(inp, DETAIL_CONTENT | {main})
    return "\n".join(part for part in (reveal_hidden(inp[main]) if main else "", params) if part)


# --- highlighted code (HTML for <pre>; every text part escaped) ---------------------------------------------------
SHELL_LANG = {"Bash": "bash", "PowerShell": "powershell"}       # tool → command language
_READ_LINE = re.compile(r"^ *(\d+)(?:\t|→)(.*)$")              # Read output: "   12→code" or "   12<TAB>code"


def code_html(text: str, *, path: str = "", lang: str = "") -> str:
    """Code highlighted as in the editor (`aw-hl-*` classes): the language from the extension of `path` or by the
    name `lang`. An unknown language, too large or unusual text (a lone CR) → escaped plain text."""
    lines = syntax.highlight_lines(path, text) if path else syntax.highlight_code(lang, text) if lang else None
    return "\n".join(lines) if lines is not None else html.escape(text)


def read_html(output: str, path: str) -> str | None:
    """Read tool output: line numbers in the gutter (`aw-chat-ln`, not selectable), code highlighted by the file
    extension (all lines together — multi-line strings and comments stay right). Other lines (e.g. a note) stay plain.
    None: the output is not in the Read shape."""
    rows = [r.removesuffix("\r") for r in output.split("\n")]
    found = [_READ_LINE.match(r) for r in rows]
    code = [m.group(2) for m in found if m]
    if not code:
        return None
    lit = syntax.highlight_lines(path, "\n".join(code)) if path else None
    out, k = [], 0
    for row, m in zip(rows, found, strict=True):
        if m is None:
            out.append(html.escape(row))
            continue
        body = lit[k] if lit is not None and k < len(lit) else html.escape(m.group(2))
        k += 1
        out.append(f'<span class="aw-chat-ln">{m.group(1)}</span>{body}')
    return "\n".join(out)


def diff_html(edits: list[list[str]], path: str, limit: int) -> str:
    """Edit diffs (` `/`-`/`+` lines from `difflib`) as in the Diff tab: removed `aw-dl--del`, added `aw-dl--add`,
    the sign in the gutter; code highlighted by extension, the old and the new side each as a whole. Edits are separated
    by "…"; after `limit` characters the rest is left out with the note "… shortened (N characters)"."""
    total = sum(len(line) + 1 for lines in edits for line in lines)
    out: list[str] = []
    used = 0
    for n, lines in enumerate(edits):
        if n:
            out.append('<span class="aw-chat-dl aw-chat-dl--gap">…</span>')
        old = syntax.highlight_lines(path, "\n".join(x[1:] for x in lines if x[:1] != "+")) if path else None
        new = syntax.highlight_lines(path, "\n".join(x[1:] for x in lines if x[:1] != "-")) if path else None
        i = j = 0
        for line in lines:
            if used >= limit:
                note = html.escape(tn("chat.truncated", total))
                out.append(f'<span class="aw-chat-dl aw-chat-dl--gap">{note}</span>')
                return "".join(out)
            used += len(line) + 1
            mark, body = line[:1], line[1:]
            side, at = (old, i) if mark == "-" else (new, j)
            src = side[at] if side is not None and at < len(side) else html.escape(body)
            if mark != "+":
                i += 1
            if mark != "-":
                j += 1
            cls = {"+": " aw-dl--add", "-": " aw-dl--del"}.get(mark, "")
            sign = {"+": "+", "-": "−"}.get(mark, " ")
            out.append(f'<span class="aw-chat-dl{cls}"><span class="aw-chat-dl-sign">{sign}</span>{src}</span>')
    return "".join(out)


def action_summary(item: Item) -> tuple[str, str]:
    """(verb, target) of an action line, e.g. ("Read", "x.py"); invisible characters of the target revealed."""
    verb = t(VERBS[item.tool]) if item.tool in VERBS else item.tool
    return verb, reveal_hidden(_target(item.tool, item.input or {}))


def fmt_seconds(s: float) -> str:
    """Duration in the interface language: "3,4 s" / "3.4 s", "12 s", "1 min 15 s" (at least "0,1 s")."""
    if s >= 60:
        total = int(round(s))
        return t("chat.duration.min_s", m=total // 60, s=total % 60)
    if s >= 10:
        return t("chat.duration.s", s=int(round(s)))
    return t("chat.duration.s", s=i18n.number(max(0.1, round(s, 1))))


def _tests(output: str) -> str:
    passed, failed = _PASSED.search(output), _FAILED.search(output)
    parts = []
    if passed:
        parts.append(tn("chat.tests.passed", int(passed.group(1))))
    if failed:
        parts.append(tn("chat.tests.failed", int(failed.group(1))))
    return ", ".join(parts)


def outcome(item: Item) -> str:
    """The right part of an action line: "error" or a test summary, then the duration; empty while running."""
    if item.state == "running":
        return ""
    if item.state == "denied":
        return t("chat.action.denied")
    parts = []
    if item.state == "error":
        parts.append(t("chat.action.failed"))
    elif item.tool == "Bash" and (summary := _tests(item.output)):
        parts.append(summary)
    if item.duration_s is not None:
        parts.append(fmt_seconds(item.duration_s))
    return " · ".join(parts)


def _lines(text: object) -> int:
    return len(text.splitlines()) if isinstance(text, str) else 0


def _diff(old: object, new: object) -> tuple[int, int]:
    """(+added, −removed) lines between two strings — context the tool repeats in both does not count."""
    return _diff_text(old if isinstance(old, str) else "", new if isinstance(new, str) else "")


DIFF_MEMO_MAX = 256
_DIFF_MEMO: OrderedDict[tuple[int, int, int], tuple[int, int]] = OrderedDict()


def _diff_text(old: str, new: str) -> tuple[int, int]:
    """Cached: an action line is drawn several times while a reply runs, and difflib is not cheap on a large edit.
    The key is a fingerprint of the strings, not the strings themselves: the content of large edits does not stay in
    memory."""
    key = (hash(old), hash(new), len(old) + len(new))
    counts = _DIFF_MEMO.get(key)
    if counts is None:
        counts = _DIFF_MEMO[key] = _count_diff(old, new)
        if len(_DIFF_MEMO) > DIFF_MEMO_MAX:
            _DIFF_MEMO.popitem(last=False)
    else:
        _DIFF_MEMO.move_to_end(key)
    return counts


def _count_diff(old: str, new: str) -> tuple[int, int]:
    a, b = old.splitlines(), new.splitlines()
    added = removed = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            removed += i2 - i1
            added += j2 - j1
    return added, removed


def edit_counts(item: Item) -> tuple[int, int] | None:
    """(+added, −removed) lines of an edit; None for other tools."""
    inp = item.input or {}
    if item.tool == "Edit":
        return _diff(inp.get("old_string"), inp.get("new_string"))
    if item.tool == "MultiEdit":
        counts = [_diff(e.get("old_string"), e.get("new_string")) for e in inp.get("edits") or []
                  if isinstance(e, dict)]
        return sum(c[0] for c in counts), sum(c[1] for c in counts)
    if item.tool == "Write":
        return _lines(inp.get("content")), 0
    return None


def _ok_read(item: Item) -> bool:
    return item.kind == "action" and item.tool == "Read" and item.state == "ok"


def group_reads(items: list[Item]) -> list[Item | list[Item]]:
    """Consecutive successful reads (at least two) are grouped into a list — drawn as one line "Read N files"."""
    out: list[Item | list[Item]] = []
    run: list[Item] = []

    def flush() -> None:
        if len(run) >= 2:
            out.append(list(run))
        else:
            out.extend(run)
        run.clear()

    for item in items:
        if _ok_read(item):
            run.append(item)
            continue
        flush()
        out.append(item)
    flush()
    return out


def split_blocks(text: str) -> list[tuple[str, str, str]]:
    """Text → [("md", "", part) | ("code", language, code)]; fences ``` and ~~~; an unclosed fence = code to the end
    (while streaming)."""
    out: list[tuple[str, str, str]] = []
    md: list[str] = []
    code: list[str] = []
    fence: str | None = None
    lang = ""

    def flush_md() -> None:
        part = "\n".join(md)
        if part.strip():
            out.append(("md", "", part))
        md.clear()

    for line in text.split("\n"):
        if fence is None:
            m = _FENCE.match(line)
            if m:
                flush_md()
                fence, lang = m.group(1), m.group(2)
                code.clear()
            else:
                md.append(line)
        elif line.strip().startswith(fence[0] * len(fence)) and not line.strip().strip(fence[0]):
            out.append(("code", lang, "\n".join(code)))
            fence = None
        else:
            code.append(line)
    if fence is not None:
        out.append(("code", lang, "\n".join(code)))
    else:
        flush_md()
    return out


# a prompt to the user in the last paragraph (an imperative, also the polite plural); past participles and
# infinitives are not prompts. The imperative counts only at the start of a sentence or a bullet or after a
# conditional clause: the same form is often 3rd person. The patterns are Slovene on purpose.
_ASK_VERB = (r"(?:napiši|potrdi|povej|sporoči|izberi|odgovori|odloči|javi|reci|vnesi|odobri"  # sl-ok
             r"|dovoli|klikni|preveri|poženi|zaženi)(?:te)?\b")  # sl-ok
_ASK_LEAD = r"(?:(?:prosim|mi|to|nam|ga|jo|jih)[,\s]+){0,3}"  # sl-ok
_ASK_WORDS = re.compile(rf"(?:^|[.!?:;]\s+)[\s*_>\-–•\d.)»\"'(]*{_ASK_LEAD}{_ASK_VERB}"
                        rf"|\b(?:če|ko|kadar|preden)\b[^.!?]*?,\s*{_ASK_LEAD}{_ASK_VERB}"  # sl-ok
                        r"|\bdaj(?:te)? mi vedeti\b", re.IGNORECASE | re.MULTILINE)  # sl-ok
_ASK_TAIL = " \t*_`)»\"'"           # Markdown marks and quotes after the question mark


def asks_user(text: str) -> bool:
    """The last paragraph of a reply asks the user something (ends with "?") or gives an instruction ("write",
    "confirm" …) — a heuristic for emphasis in the chat, it can miss. A reply that ends with code, never."""
    blocks = split_blocks(text)
    if not blocks or blocks[-1][0] != "md":
        return False
    paras = [p.strip() for p in re.split(r"\n\s*\n", blocks[-1][2]) if p.strip()]
    if not paras:
        return False
    return paras[-1].rstrip(_ASK_TAIL).endswith("?") or bool(_ASK_WORDS.search(paras[-1]))


# --- Markdown of a reply ------------------------------------------------------------------------------------------
def _http_url(url: str | None) -> str | None:
    url = (url or "").strip()
    try:
        p = urlparse(url)
    except ValueError:      # a host `urlparse` refuses: `http://[::1` (no closing bracket), `http://[name]/`
        return None
    return url if p.scheme in ("http", "https") and p.netloc else None


PATH_HREF = "#awp:"             # address of a path link: the candidate text, percent-encoded (never a real address)
LINK_CANDIDATES_MAX = 200       # this many path candidates of one text go to the disk check
_LEAD = "([{«»\"'„“‘"           # punctuation around a word in running text stays outside the link
_TRAIL = ".,;:!?)]}«»\"'”’…"
_PAIRS = {")": "(", "]": "[", "}": "{"}     # a closing bracket stays when the word has its opening one
_WORD = re.compile(r"\S+")
_NAME_EXT = re.compile(r"[\w.\-]+\.(?=\d*[^\W\d_])\w{1,8}")     # `README.md`, `app.log`; not `3.14` or `v1.2`
_ANY_FOLDER = "C:\\"            # `links.local_path` needs a folder; here only the form of the text is asked


def link_candidate(uri: object) -> str | None:
    """The candidate text a path link's address carries; None = another address (a web link)."""
    if not isinstance(uri, str) or not uri.startswith(PATH_HREF):
        return None
    return unquote(uri[len(PATH_HREF):]) or None


def _path_like(text: str, *, running_text: bool) -> bool:
    """Text with the form of a local path (worth a disk check). In running text only a word with a folder separator or
    a name with an extension; in inline code and in a link address anything in one piece — text with a space needs a
    separator (`git status` is a command)."""
    separated = "/" in text or "\\" in text
    if running_text:
        if not separated and _NAME_EXT.fullmatch(links.split_line(text)[0]) is None:     # `app.py:12` is a name too
            return False
    elif " " in text and not separated:
        return False
    return links.local_path(text, _ANY_FOLDER) is not None


class _MdClean(HTMLParser):
    """Of the markdown2 output keeps only Markdown tags without attributes; an image becomes a link (WebView would load
    it itself — data leaking in the image URL), everything else only text.

    Links: a web address (http(s) only) written as a Markdown link, as a word in the text or as inline code; and a
    local path in the same three places — but only one the caller has found on disk (`found`), with an address that
    carries the candidate's text (`PATH_HREF`), never the path. Every path candidate goes to `seen`, so the caller
    knows what to check. No links in code blocks or inside another link; a Markdown link that leads nowhere shows as
    plain text."""

    def __init__(self, found: Mapping[str, links.Target | None] | None = None, seen: set[str] | None = None) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.found = found or {}
        self.seen = seen
        self._skip = 0
        self._pre = 0                       # depth of code blocks
        self._anchors: list[bool] = []      # open `<a>` of the source: whether it became a link
        self._code: list[str] | None = None     # the text of the inline code being read

    def _open(self, text: str, *, running_text: bool = False, web: bool = True) -> str | None:
        """The opening tag of a link for text that is a web address or a checked path; None = not a link."""
        if web and text.startswith(("http://", "https://")):
            url = _http_url(text)
            return f'<a href="{html.escape(url)}">' if url else None
        if not _path_like(text, running_text=running_text):
            return None
        if self.seen is not None and len(self.seen) < LINK_CANDIDATES_MAX:
            self.seen.add(text)
        target = self.found.get(text)
        if target is None:
            return None
        return (f'<a class="aw-chat-path" href="{PATH_HREF}{quote(text, safe="")}" '
                f'title="{html.escape(target.path)}">')

    @staticmethod
    def _core(token: str) -> tuple[int, int]:
        """Where a word starts and ends without the punctuation around it. A closing bracket that has its opening one
        in the word belongs to it (`…/A_(b)`, `http://[::1]`). Linear — each kind of bracket is counted once: a reply
        is drawn on the interface loop, and a wall of brackets in it must not stop the app."""
        start = len(token) - len(token.lstrip(_LEAD))
        end = len(token)
        counts: dict[str, int] = {}
        while end > start and token[end - 1] in _TRAIL:
            closing = token[end - 1]
            opening = _PAIRS.get(closing)
            if opening is not None:
                for ch in (opening, closing):
                    if ch not in counts:
                        counts[ch] = token.count(ch, start, end)
                if counts[opening] >= counts[closing]:
                    break
                counts[closing] -= 1
            end -= 1
        return start, end

    def _linked(self, data: str) -> str:
        """Running text with its web addresses and checked paths as links."""
        out: list[str] = []
        done = 0
        for word in _WORD.finditer(data):
            token = word.group()
            start, end = self._core(token)
            core = token[start:end]
            tag = self._open(core, running_text=True) if core else None
            if tag is None:
                continue
            at = word.start() + start
            out.append(html.escape(data[done:at], quote=False))
            out.append(f"{tag}{html.escape(core, quote=False)}</a>")
            done = at + len(core)
        out.append(html.escape(data[done:], quote=False))
        return "".join(out)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _MD_DROP:
            self._skip += 1
            return
        if self._skip or self._code is not None:
            return
        a = dict(attrs)
        if tag == "img":
            label = html.escape(a.get("alt") or t("chat.render.image"), quote=False)
            href = _http_url(a.get("src"))
            self.out.append(f'<a href="{html.escape(href)}">{label}</a>' if href else label)
        elif tag == "a":
            href = _http_url(a.get("href"))
            address = a.get("href") or ""
            opening = (f'<a href="{html.escape(href)}">' if href
                       else self._open(unquote(address), web=False) if address.strip("#") else None)
            self._anchors.append(opening is not None)
            self.out.append(opening or "")
        elif tag == "code" and not self._pre:
            self._code = []
        elif tag == "ol" and (a.get("start") or "").isdigit():
            self.out.append(f'<ol start="{a["start"]}">')
        elif tag in _MD_TAGS:
            self._pre += tag == "pre"
            self.out.append(f"<{tag} />" if tag in _MD_VOID else f"<{tag}>")

    def handle_endtag(self, tag: str) -> None:
        if tag in _MD_DROP:
            self._skip = max(0, self._skip - 1)
        elif self._skip:
            return
        elif self._code is not None:
            if tag == "code":
                text, self._code = "".join(self._code), None
                code = f"<code>{html.escape(text, quote=False)}</code>"
                opening = None if self._anchors else self._open(text)       # nothing links inside a source link
                self.out.append(f"{opening}{code}</a>" if opening else code)
        elif tag == "a":
            if self._anchors and self._anchors.pop():
                self.out.append("</a>")
        elif tag in _MD_TAGS and tag not in _MD_VOID:
            self._pre = max(0, self._pre - (tag == "pre"))
            self.out.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._code is not None:
            self._code.append(data)
        elif self._pre or self._anchors:
            # also the text of a Markdown link that led nowhere: `[README.md](missing/README.md)` names another file
            # than the `README.md` its text would find
            self.out.append(html.escape(data, quote=False))
        else:
            self.out.append(self._linked(data))


class _Markdown(markdown2.Markdown):
    """markdown2 whose safe mode keeps the address of a link. The original swaps every address it does not know for
    `#` — `C:\\x\\a.py`, `file:///…`, `a b.md` — so a path in a Markdown link would never be seen. The allow list is
    `_MdClean`: it writes a link only for an http(s) address or a checked path and never copies the address itself."""

    _safe_href = re.compile("")         # matches every address


def md_html(text: str, found: Mapping[str, links.Target | None] | None = None, seen: set[str] | None = None) -> str:
    """Markdown of a reply → safe HTML. A reply is untrusted input (prompt injection from files or the web): raw HTML
    shows as text (`safe_mode`, as in the terminal), and the output also goes through an allow list of tags. `found`:
    the path candidates checked on disk (`chat.links.resolve`) — those with a target become links; `seen` collects the
    candidates of this text (see `_MdClean`)."""
    try:
        raw = _Markdown(extras=MD_EXTRAS, safe_mode="escape").convert(text)
        clean = _MdClean(found, seen)
        clean.feed(str(raw))
        clean.close()
        return "".join(clean.out)
    except Exception:
        # Markdown is a third-party parser fed untrusted text, and a chat is drawn again at every start: a reply it
        # trips on must not take the page with it — it shows as plain text
        log.exception("a reply could not be drawn as Markdown; it is shown as plain text")
        return "<p>" + html.escape(text, quote=False).replace("\n", "<br />") + "</p>"


def path_candidates(text: str) -> set[str]:
    """The path candidates of a whole reply (of its text, not of its code blocks) — for a caller that checks them on
    disk before it draws the reply, because it draws it only once."""
    seen: set[str] = set()
    for kind, _lang, part in split_blocks(text):
        if kind == "md":
            md_html(part, seen=seen)
    return seen
