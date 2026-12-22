"""Slovene detection shared by the translation guard (`test_i18n_guard.py`) and the English-code guard
(`test_english_code.py`)."""
from __future__ import annotations

import re
from functools import cache
from pathlib import Path

# Slovenian words that are not English words too (`in`, `so`, `to`, `a` … must never be added).
SLOVENE_WORDS = (
    "je", "ni", "ali", "za", "na", "se", "ki", "pri", "ob", "iz", "že", "še", "tudi", "lahko", "bo", "ste", "smo",
    "brez", "kot", "vse", "nazaj", "naprej", r"datotek\w*", r"projekt\w*", r"nalog\w*", r"nastavitv\w*", "odpri",
    "zapri", "shrani", "prekliči", "izbriši", "preimenuj", "dovoli", "zaupaj", "zavrni", "odgovori", "vklop", "izklop",
    "napaka", "mogoče",
)
_SLOVENE = re.compile(r"[čšžČŠŽ]|\b(?:" + "|".join(SLOVENE_WORDS) + r")\b", re.IGNORECASE)
_WORD = re.compile(r"[A-Za-z]{3,}")
_NAME_PART = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])")
_SLOVENE_LETTER = re.compile(r"[čšžČŠŽ]")
# A design document named in a comment (`docs/superpowers/specs/2026-11-29-predogled-slik-design.md`): the documents
# are Slovene by convention, their file name is a reference, not text.
_DOC_REF = re.compile(r"\b\d{4}-\d{2}-\d{2}-[a-z0-9-]+")


def has_slovene_marker(text: str) -> bool:
    """A Slovene letter or one of the common `SLOVENE_WORDS` — the check for visible texts."""
    return bool(_SLOVENE.search(text.replace("A-Za-z", "")))      # sl-ok: regex classes — "Za" is not the word "za"


@cache
def slovene_words() -> frozenset[str]:
    """Words of `slovene_words.txt` (3+ letters, ASCII, lowercase); lines starting with `#` are comments."""
    lines = Path(__file__).with_name("slovene_words.txt").read_text(encoding="utf-8").splitlines()
    return frozenset(line.strip() for line in lines if line.strip() and not line.startswith("#"))


def is_slovene_text(text: str) -> bool:
    words = slovene_words()
    text = _DOC_REF.sub("", text)
    return has_slovene_marker(text) or any(w.lower() in words for w in _WORD.findall(text))


def name_parts(name: str) -> list[str]:
    """Lowercase parts of a name split at `_`, `-`, `.`, digits and camelCase bounds; parts of 3+ letters only."""
    return [part.lower() for part in _NAME_PART.findall(name) if len(part) >= 3]


def is_slovene_name(name: str) -> bool:
    words = slovene_words()
    return bool(_SLOVENE_LETTER.search(name)) or any(part in words for part in name_parts(name))
