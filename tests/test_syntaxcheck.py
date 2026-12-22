"""core.syntaxcheck: live syntax check of JSON, YAML and TOML."""
import pytest

from agenticworkspace.core import syntaxcheck
from agenticworkspace.core.syntaxcheck import check

yaml = pytest.importorskip("yaml")


def test_json_valid():
    assert check("JSON", "a.json", '{"a": [1, 2, {"b": null}]}\n') is None


def test_json_error_line_and_column():
    p = check("JSON", "a.json", '{\n  "a": 1,\n  "b" 2\n}\n')
    assert p is not None and (p.line, p.column) == (3, 7)
    assert p.message == "Pričakovano je dvopičje »:«"


def test_json_message_without_translation_stays(monkeypatch):
    monkeypatch.setattr(syntaxcheck, "_JSON_MESSAGES", {})
    p = check("JSON", "a.json", "{")
    assert p is not None and p.message.startswith("Expecting property name")


@pytest.mark.parametrize("text", ["", "   \n\t\n"])
@pytest.mark.parametrize("lang,rel", [("JSON", "a.json"), ("YAML", "a.yml"), ("TOML", "a.toml")])
def test_empty_file_is_not_error(lang, rel, text):
    assert check(lang, rel, text) is None


@pytest.mark.parametrize("rel", [
    "a.jsonc", "a.json5", "tsconfig.json", "tsconfig.build.json", "web/jsconfig.json", ".eslintrc.json",
    ".devcontainer/devcontainer.json", ".vscode/settings.json", "web/.vscode/launch.json", "A.JSONC",
])
def test_json_with_comments_is_not_checked(rel):
    assert check("JSON", rel, '{\n  // komentar\n  "a": 1,\n}\n') is None


def test_plain_json_with_comment_is_error():
    p = check("JSON", "package.json", '{\n  // komentar\n  "a": 1\n}\n')
    assert p is not None and p.line == 2


def test_yaml_valid_multiple_documents():
    assert check("YAML", "a.yml", "a: 1\nb:\n  - x\n  - y\n---\nc: {d: 2}\n") is None


def test_yaml_error():
    p = check("YAML", "a.yml", "a: 1\nb:\n  - x\n - y\n")
    assert p is not None and p.line == 4 and p.column >= 1 and p.message


def test_yaml_tab():
    p = check("YAML", "a.yml", "a:\n\tb: 1\n")
    assert p is not None and p.line == 2


def test_yaml_does_not_build_objects():
    # a dangerous tag does not run: the parser reads events only
    assert check("YAML", "a.yml", "a: !!python/object/apply:os.system ['echo x']\n") is None


@pytest.mark.parametrize("text", [
    "a: {{ .Values.ime }}\n{{- if .Values.x }}\nb: 1\n{{- end }}\n",
    "{% if x %}\na: 1\n{% endif %}\n",
])
def test_yaml_template_is_not_checked(text):
    assert check("YAML", "templates/a.yaml", text) is None


def test_yaml_without_library(monkeypatch):
    monkeypatch.setattr(syntaxcheck, "yaml", None)
    assert check("YAML", "a.yml", "a: [\n") is None


def test_toml_valid():
    assert check("TOML", "a.toml", '[project]\nname = "x"\n') is None


def test_toml_error():
    p = check("TOML", "a.toml", '[project]\nname = \n')
    assert p is not None and (p.line, p.column) == (2, 8)
    assert "at line" not in p.message and p.message


def test_toml_error_at_end():
    p = check("TOML", "a.toml", '[project]\nname = "x')
    assert p is not None and p.line == 2


@pytest.mark.parametrize("lang", [None, "Python", "Markdown"])
def test_other_languages_are_not_checked(lang):
    assert check(lang, "a.py", "def (:\n") is None


def test_too_long_text_is_not_checked():
    assert check("JSON", "a.json", "[" + "1," * syntaxcheck.MAX_CHARS) is None


def test_line_limited_to_text():
    p = check("JSON", "a.json", '{"a": 1')
    assert p is not None and p.line == 1


def test_label():
    p = syntaxcheck.SyntaxProblem(3, 7, "x")
    assert syntaxcheck.label("JSON", p) == "Napaka sintakse (JSON): vrstica 3, stolpec 7"


def test_yaml_and_toml_messages_are_slovenian():
    yaml_p = check("YAML", "a.yml", "a: 1\nb:\n  - x\n - y\n")
    toml_p = check("TOML", "a.toml", '[project]\nname = \n')
    twice = check("TOML", "a.toml", "a = 1\na = 2\n")
    assert yaml_p.message == "Nepričakovana vsebina (preveri zamik)"
    assert toml_p.message == "Neveljavna vrednost"
    assert twice.message == "Ključ je določen dvakrat"
