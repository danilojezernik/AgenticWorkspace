"""Interface texts from `locales/<lang>.json`: descriptive keys, CLDR plural categories, one language per process.

`init` runs once per process before any UI is built. `t`/`tn` before `init` raise, so a text translated at module
import time (a constant) fails loudly in tests and in the smoke run instead of silently freezing one language.
"""
from __future__ import annotations

import json
import logging
import os
from importlib import resources
from typing import Any

SUPPORTED: tuple[str, ...] = ("sl", "en")
EN_READY: bool = True           # every module group is translated: the system language decides (ui.language)
ENV_VAR = "AW_LANG"             # resolved language for the window process; also a developer override
FALLBACK = "sl"                 # source of truth: a key missing elsewhere shows the Slovenian text, never the key

_CATALOGS: dict[str, dict[str, Any]] = {}
_lang: str | None = None
_log = logging.getLogger(__name__)


def plural_category(lang: str, n: int) -> str:
    """CLDR plural category of `n`: Slovenian by the last two digits (1 · 2 · 3–4 · other), English one/other."""
    if lang == "sl":
        m = abs(n) % 100
        return "one" if m == 1 else "two" if m == 2 else "few" if m in (3, 4) else "other"
    return "one" if n == 1 else "other"


def _load(lang: str) -> dict[str, Any]:
    text = (resources.files("agenticworkspace") / "locales" / f"{lang}.json").read_text(encoding="utf-8")
    return json.loads(text)


def init(lang: str) -> None:
    """Make `lang` the active language; every catalog is loaded once (the fallback is always needed)."""
    global _lang
    if lang not in SUPPORTED:
        raise ValueError(f"unsupported language: {lang!r}")
    for code in SUPPORTED:
        if code not in _CATALOGS:
            _CATALOGS[code] = _load(code)
    _lang = lang


def lang() -> str:
    if _lang is None:
        raise RuntimeError("i18n.init() was not called")
    return _lang


def _find(catalog: dict[str, Any], key: str) -> Any:
    node: Any = catalog
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _lookup(key: str) -> tuple[Any, str]:
    """The catalog node for `key` and the language it came from (active, else the fallback)."""
    active = lang()
    node = _find(_CATALOGS[active], key)
    if node is not None:
        return node, active
    _log.warning("missing translation %r in %s", key, active)
    if active != FALLBACK:
        return _find(_CATALOGS[FALLBACK], key), FALLBACK
    return None, active


def has(key: str) -> bool:
    """Whether `key` exists in the active catalog or the fallback — asking is not a missing translation."""
    return _find(_CATALOGS[lang()], key) is not None or _find(_CATALOGS[FALLBACK], key) is not None


def t(key: str, /, **params: object) -> str:
    """Text for `key` with `{name}` fields filled in; always formatted, so literal braces are `{{` and `}}`."""
    node, _ = _lookup(key)
    if not isinstance(node, str):
        if node is not None:
            _log.warning("translation %r is not a plain text", key)
        return key
    return node.format_map(params)


def relocalize(text: str, /, *keys: str) -> str:
    """A default text stored as text (the title of a new chat) in the active language: when `text` is the plain text of
    one of `keys` in any catalog, that key's active text; any other text stays as it is. A title the user wrote that
    is exactly such a text (a first message "Image") is translated too — accepted."""
    for key in keys:
        if any(_find(catalog, key) == text for catalog in _CATALOGS.values()):
            return t(key)
    return text


def tn(key: str, n: int, /, **params: object) -> str:
    """Plural text for `key`: the form for `n` in the catalog's language; `{n}` is always available."""
    node, source = _lookup(key)
    if not isinstance(node, dict):
        if node is not None:
            _log.warning("translation %r has no plural forms", key)
        return key
    form = node.get(plural_category(source, n), node.get("other", key))
    return form.format_map({"n": n, **params})


def number(x: float, digits: int = 1) -> str:
    """Decimal number in the active language: `4,5` in Slovenian, `4.5` in English."""
    text = f"{x:.{digits}f}"
    return text.replace(".", ",") if lang() == "sl" else text


LANG_SLOVENIAN = 0x24             # Windows primary language id (low 10 bits of a LANGID)
QUASAR_LANGUAGE = {"sl": "sl", "en": "en-US"}


def system_langid() -> int | None:
    """Windows UI language (LANGID), or None when it cannot be read."""
    try:
        import ctypes
        return int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
    except Exception:  # noqa: BLE001 — any failure means "unknown"; the caller falls back to Slovenian
        return None


def resolve(choice: str, langid: int | None) -> str:
    """Language for the setting `ui.language`: an explicit choice, or the system one (Slovenian → sl, else en)."""
    if choice in SUPPORTED:
        return choice
    if langid is None:
        return FALLBACK
    return "sl" if langid & 0x3FF == LANG_SLOVENIAN else "en"


def startup_language(choice: str) -> str:
    """Language for this run: the `AW_LANG` override, Slovenian while English is not ready, else `resolve`."""
    env = os.environ.get(ENV_VAR)
    if env in SUPPORTED:
        return env
    if not EN_READY:
        return FALLBACK
    return resolve(choice, system_langid())


def quasar_language() -> str:
    """Quasar language pack for the active language (texts built into components)."""
    return QUASAR_LANGUAGE[lang()]


def js_texts() -> dict[str, Any]:
    """The `js` branch of the active catalog — the texts the page scripts read as `window.AW_TEXT`."""
    return _CATALOGS[lang()].get("js", {})
