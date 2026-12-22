"""Colored file icons (DESIGN.md §2.9): mapping, files in the package, safe SVG content, stylesheet."""
from __future__ import annotations

import re
from importlib.resources import files
from pathlib import Path

import pytest

from agenticworkspace.projects import file_icons, tree
from agenticworkspace.ui.components import icons

FOLDER = Path(str(files("agenticworkspace"))) / "assets" / "file-icons"
UNSAFE = re.compile(r"<script|<foreignObject|\son[a-z]+\s*=|(?:xlink:)?href\s*=\s*[\"'](?!#)", re.I)


@pytest.mark.parametrize(("name", "icon"), [
    ("main.py", "python"), ("tipi.pyi", "python"), ("App.tsx", "react_ts"), ("Gumb.jsx", "react"),
    ("index.ts", "typescript"), ("tipi.d.ts", "typescript-def"), ("a.test.ts", "test-ts"), ("app.vue", "vue"),
    ("Dockerfile", "docker"), ("Dockerfile.dev", "docker"), ("docker-compose.yml", "docker"),
    (".env", "tune"), (".env.local", "tune"), ("README.md", "readme"), ("navodila.md", "markdown"),
    ("CLAUDE.md", "claude"), ("AGENTS.md", "agent"), ("pyproject.toml", "python-misc"), ("Cargo.toml", "toml"),
    ("package.json", "nodejs"), ("podatki.json", "json"), (".gitignore", "git"), ("Makefile", "makefile"),
    ("zagon.bat", "console"), ("skripta.ps1", "powershell"), ("orodje.pl", "perl"), ("main.rs", "rust"),
    ("Slika.PNG", "image"), ("dokument.pdf", "pdf"), ("arhiv.zip", "zip"), ("brez_koncnice", "file"),
    ("neznano.xyz", "file"),
])
def test_mapping(name: str, icon: str) -> None:
    assert file_icons.icon_key(name) == icon
    assert tree.icon_for(name) == f"fi-{icon}"


def test_folder_stays_lucide() -> None:
    assert tree.icon_for("src", is_dir=True) == "folder"


def test_each_icon_has_file_and_folder_has_no_extras() -> None:
    expected = {f"{k}.svg" for k in file_icons.all_icons()}
    expected |= {f"{k}_light.svg" for k in file_icons.LIGHT}
    expected.add("LICENSE-material-icon-theme.txt")
    assert {p.name for p in FOLDER.iterdir()} == expected
    assert set(file_icons.all_icons()) >= file_icons.LIGHT


def test_svg_is_safe() -> None:
    for p in FOLDER.glob("*.svg"):
        svg = p.read_text("utf-8")
        assert "<svg" in svg, p.name
        assert not UNSAFE.search(svg), p.name


def test_license_mit() -> None:
    assert "MIT License" in (FOLDER / "LICENSE-material-icon-theme.txt").read_text("utf-8")


def test_stylesheet_has_class_for_each_icon_and_light_variant() -> None:
    head = icons.head_html()
    for k in file_icons.all_icons():
        assert f'.aw-fi-{k}{{--aw-fi-src:url("/assets/file-icons/{k}.svg?v=' in head, k
    for k in file_icons.LIGHT:
        assert f'body:not(.body--dark) .aw-fi-{k}{{--aw-fi-src:url("/assets/file-icons/{k}_light.svg?v=' in head
    css = (Path(str(files("agenticworkspace"))) / "assets" / "style.css").read_text("utf-8")
    assert ".q-icon.aw-fi{background:var(--aw-fi-src) center/contain no-repeat}" in css
