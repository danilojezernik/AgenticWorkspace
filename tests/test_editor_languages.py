"""Editor: language detection by file name and indent by language / .editorconfig."""
import typing

import pytest
from nicegui.elements.codemirror.constants import SUPPORTED_LANGUAGES

from agenticworkspace.ui.components import editor_tab
from agenticworkspace.ui.components.editor_tab import indent_for, language_for


@pytest.mark.parametrize("name,lang", [
    ("a.py", "Python"), ("A.PY", "Python"), ("tip.pyi", "Python"),
    ("Dockerfile", "Dockerfile"), ("dockerfile", "Dockerfile"), ("Dockerfile.dev", "Dockerfile"),
    ("api.dockerfile", "Dockerfile"), ("Containerfile", "Dockerfile"), ("Containerfile.prod", "Dockerfile"),
    ("CMakeLists.txt", "CMake"), ("pravila.cmake", "CMake"), ("nginx.conf", "Nginx"),
    (".editorconfig", "Properties files"), (".env", "Properties files"), (".env.local", "Properties files"),
    ("nastavitve.ini", "Properties files"), ("setup.cfg", "Properties files"), ("app.conf", "Properties files"),
    ("slog.scss", "SCSS"), ("slog.sass", "Sass"), ("slog.less", "LESS"),
    ("a.cjs", "JavaScript"), ("a.mts", "TypeScript"), ("a.cts", "TypeScript"),
    ("a.rb", "Ruby"), ("a.kt", "Kotlin"), ("build.gradle", "Groovy"), ("a.lua", "Lua"), ("a.R", "R"),
    ("popravek.patch", "diff"), ("a.diff", "diff"), ("predloga.j2", "Jinja2"),
    ("tsconfig.json", "JSON"), ("a.jsonc", "JSON"), ("a.json5", "JSON"),
    ("ikona.svg", "XML"), ("a.proto", "ProtoBuf"), ("a.cc", "C++"), ("a.mdx", "Markdown"), ("a.tex", "LaTeX"),
    ("skripta.bash", "Shell"), ("modul.psm1", "PowerShell"),
    # 2026-12-05: more languages and approximations
    ("Main.hs", "Haskell"), ("a.erl", "Erlang"), ("a.fsx", "F#"), ("a.ml", "OCaml"), ("a.jl", "Julia"),
    ("a.clj", "Clojure"), ("a.cljs", "ClojureScript"), ("a.f90", "Fortran"), ("a.pas", "Pascal"),
    ("Modul.vb", "VB.NET"), ("a.vbs", "VBScript"), ("a.pug", "Pug"), ("prijava.feature", "Gherkin"),
    ("a.vhd", "VHDL"), ("a.sv", "SystemVerilog"), ("a.coffee", "CoffeeScript"), ("zahteve.http", "HTTP"),
    ("a.pyx", "Cython"), ("zvezek.ipynb", "JSON"), ("App.csproj", "XML"), ("a.pm", "Perl"), ("a.m", "Objective-C"),
    ("Gumb.svelte", "HTML"), ("stran.astro", "HTML"), ("app.ex", "Ruby"), ("Makefile", "Shell"),
    ("GNUmakefile", "Shell"), (".gitignore", "Shell"), (".bashrc", "Shell"), ("Pipfile", "TOML"),
    ("poetry.lock", "TOML"), ("Gemfile", "Ruby"), ("Jenkinsfile", "Groovy"), (".gitconfig", "Properties files"),
])
def test_language_for(name, lang):
    assert language_for(name) == lang


@pytest.mark.parametrize("name", ["opombe.txt", "brez_koncnice", "shema.graphql", "zagon.bat", "a.zig",
                                  "Dockerfiles", ""])
def test_language_for_unknown(name):
    assert language_for(name) is None


def test_all_languages_exist_in_codemirror():
    known = set(typing.get_args(SUPPORTED_LANGUAGES))
    used = set(editor_tab._LANGUAGES.values()) | set(editor_tab._NAMES.values()) | {"Dockerfile"}
    assert used <= known, used - known


@pytest.mark.parametrize("name,indent", [
    ("a.py", "    "), ("a.yml", "  "), ("a.json", "  "), ("a.ts", "  "), ("a.tsx", "  "), ("a.html", "  "),
    ("a.scss", "  "), ("a.rb", "  "), ("a.md", "  "), ("a.go", "\t"), ("Makefile", "\t"), ("GNUmakefile", "\t"),
    ("a.rs", "    "), ("opombe.txt", "    "), ("a.java", "    "),
])
def test_indent_default_by_language(name, indent):
    assert indent_for(name) == indent


@pytest.mark.parametrize("name,props,indent", [
    ("a.py", {"indent_style": "space", "indent_size": "2"}, "  "),
    ("a.py", {"indent_style": "tab"}, "\t"),
    ("a.py", {"indent_style": "tab", "indent_size": "8"}, "\t"),
    ("a.yml", {"indent_size": "4"}, "    "),                       # size only: the style stays the default (spaces)
    ("a.go", {"indent_size": "4"}, "\t"),                           # size only: Go stays with tabs
    ("a.go", {"indent_style": "space", "indent_size": "4"}, "    "),
    ("a.go", {"indent_style": "space"}, "    "),
    ("a.py", {"indent_style": "space", "indent_size": "tab", "tab_width": "3"}, "   "),
    ("a.py", {"indent_style": "space", "indent_size": "tab"}, "    "),
    ("a.py", {"indent_size": "unset", "indent_style": "unset"}, "    "),
    ("a.py", {"indent_size": "nekaj"}, "    "),
    ("a.py", {"indent_size": "0"}, "    "),
    ("a.py", {"indent_size": "99"}, "    "),
])
def test_indent_editorconfig(name, props, indent):
    assert indent_for(name, props) == indent


def test_reveal_js_sets_cursor_and_focus() -> None:
    from agenticworkspace.ui.components.editor_tab import reveal_js
    js = reveal_js(7, 4, 2)
    assert "getElement(7)" in js and "Math.min(4, d.lines)" in js and "2 - 1" in js
    assert "selection" in js and "v.focus()" in js
