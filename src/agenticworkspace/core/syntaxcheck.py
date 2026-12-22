"""Live syntax check for data files (JSON, YAML, TOML): the first error with line and column.

Only parses the text — runs nothing and reads nothing from disk. YAML is read as an event stream (no objects are
built); without the PyYAML library YAML is not checked."""
from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from fnmatch import fnmatchcase

from agenticworkspace.i18n import t

try:
    import yaml
except ImportError:      # optional: without the library the editor works, only YAML is not checked
    yaml = None

MAX_CHARS = 200_000

# JSON with comments and trailing commas (JSONC/JSON5): a strict parser would report false errors
_JSONC_NAMES = ("*.jsonc", "*.json5", "tsconfig*.json", "jsconfig*.json", ".eslintrc.json", "devcontainer.json")
_JSONC_FOLDERS = {".vscode", ".devcontainer"}

_JSON_MESSAGES = {
    "Expecting value": "syntax.msg.expected_value",
    "Expecting ',' delimiter": "syntax.msg.expected_comma",
    "Expecting ':' delimiter": "syntax.msg.expected_colon",
    "Expecting property name enclosed in double quotes": "syntax.msg.expected_property",
    "Extra data": "syntax.msg.extra_data",
    "Unterminated string starting at": "syntax.msg.unterminated_string",
    "Invalid control character at": "syntax.msg.control_character",
    "Invalid \\escape": "syntax.msg.invalid_escape",
    "Invalid \\uXXXX escape": "syntax.msg.invalid_unicode_escape",
    "Illegal trailing comma before end of object": "syntax.msg.trailing_comma_object",
    "Illegal trailing comma before end of array": "syntax.msg.trailing_comma_array",
}
_YAML_MESSAGES = {
    "mapping values are not allowed": "syntax.msg.mapping_not_allowed",
    "could not find expected ':'": "syntax.msg.missing_colon",
    "did not find expected key": "syntax.msg.expected_key",
    "did not find expected '-' indicator": "syntax.msg.expected_dash",
    "block sequence entries are not allowed": "syntax.msg.sequence_not_allowed",
    "expected <block end>": "syntax.msg.unexpected_content",
    "expected ',' or ']'": "syntax.msg.expected_comma_bracket",
    "expected ',' or '}'": "syntax.msg.expected_comma_brace",
    "expected the node content": "syntax.msg.expected_value",
    "found unexpected end of stream": "syntax.msg.unexpected_end",
    "found unknown escape character": "syntax.msg.invalid_escape",
    "found character": "syntax.msg.bad_value_start",
    "found duplicate anchor": "syntax.msg.duplicate_anchor",
    "found undefined alias": "syntax.msg.undefined_alias",
}
_TOML_MESSAGES = {
    "Expected '=' after a key": "syntax.msg.expected_equals",
    "Expected ']' at the end of a table declaration": "syntax.msg.missing_table_bracket",
    "Expected newline or end of document": "syntax.msg.expected_newline",
    "Invalid initial character for a key part": "syntax.msg.invalid_key_start",
    "Invalid value": "syntax.msg.invalid_value",
    "Invalid statement": "syntax.msg.invalid_statement",
    "Unterminated string": "syntax.msg.unterminated_string",
    "Illegal character": "syntax.msg.illegal_character",
    "Unclosed array": "syntax.msg.unclosed_array",
    "Unclosed inline table": "syntax.msg.unclosed_inline_table",
    "Unescaped": "syntax.msg.invalid_escape",
    "Cannot overwrite a value": "syntax.msg.duplicate_key",
    "Cannot declare": "syntax.msg.duplicate_table",
    "Cannot redefine namespace": "syntax.msg.key_redefined",
    "Cannot mutate immutable namespace": "syntax.msg.key_redefined",
}
_TOML_AT = re.compile(r"\s*\(at line (\d+), column (\d+)\)$")


@dataclass(frozen=True)
class SyntaxProblem:
    line: int        # 1-indexed
    column: int      # 1-indexed
    message: str


def label(language: str, problem: SyntaxProblem) -> str:
    return t("syntax.label", language=language, line=problem.line, column=problem.column)


def _local(messages: dict[str, str], message: str, fallback: str) -> str:
    """Library message (English) → interface text by the start of the message; an unknown one gets a generic text."""
    for start, key in messages.items():
        if message.startswith(start):
            return t(key)
    return t(fallback)


def _json_with_comments(rel: str) -> bool:
    *folders, name = rel.lower().split("/")
    return any(fnmatchcase(name, pattern) for pattern in _JSONC_NAMES) or bool(_JSONC_FOLDERS.intersection(folders))


def _json(rel: str, text: str) -> SyntaxProblem | None:
    if _json_with_comments(rel):
        return None
    try:
        json.loads(text)
    except json.JSONDecodeError as exc:
        key = _JSON_MESSAGES.get(exc.msg)
        return SyntaxProblem(exc.lineno, exc.colno, t(key) if key else exc.msg)
    except (RecursionError, ValueError):
        return None
    return None


def _yaml(rel: str, text: str) -> SyntaxProblem | None:
    if yaml is None or "{{" in text or "{%" in text:      # templates (Helm, Jinja) are not YAML until they are rendered
        # (`{{` also turns the check off for GitHub Actions `${{ … }}` — better no check than a false error)
        return None
    try:
        for _ in yaml.parse(text, Loader=yaml.SafeLoader):
            pass
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        message = _local(_YAML_MESSAGES, exc.problem or "", "syntax.yaml.invalid")
        return SyntaxProblem(mark.line + 1, mark.column + 1, message) if mark else SyntaxProblem(1, 1, message)
    except yaml.YAMLError as exc:
        position = getattr(exc, "position", None)
        if not isinstance(position, int):
            return SyntaxProblem(1, 1, t("syntax.yaml.invalid_document"))
        position = min(max(position, 0), len(text))
        return SyntaxProblem(text.count("\n", 0, position) + 1, position - text.rfind("\n", 0, position),
                             t("syntax.yaml.bad_character"))
    except (RecursionError, ValueError):
        return None
    return None


def _toml(rel: str, text: str) -> SyntaxProblem | None:
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        message = str(exc)
        at = _TOML_AT.search(message)       # Python 3.12 has no exc.lineno: the position is only in the message
        if at:
            return SyntaxProblem(int(at[1]), int(at[2]), _local(_TOML_MESSAGES, message, "syntax.toml.invalid"))
        last = text.rsplit("\n", 1)[-1]
        return SyntaxProblem(text.count("\n") + 1, len(last) + 1,
                             _local(_TOML_MESSAGES, message, "syntax.toml.invalid"))
    except (RecursionError, ValueError):
        return None
    return None


_CHECKS = {"JSON": _json, "YAML": _yaml, "TOML": _toml}
LANGUAGES = frozenset(_CHECKS)


def check(language: str | None, rel: str, text: str) -> SyntaxProblem | None:
    """The first syntax error or None. `language` is the editor's language name, `rel` the file path in the project
    (with `/`)."""
    checker = _CHECKS.get(language or "")
    if checker is None or len(text) > MAX_CHARS or not text.strip():
        return None
    problem = checker(rel, text)
    if problem is None:
        return None
    lines = text.count("\n") + 1
    return SyntaxProblem(min(max(problem.line, 1), lines), max(problem.column, 1), problem.message)
