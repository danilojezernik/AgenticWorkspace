"""Translation module: plural rules, lookup, formatting, fallback."""
import json
import logging

import pytest

from agenticworkspace import i18n, settings, window_process
from agenticworkspace.ui.components import theme


@pytest.mark.parametrize("n,cat", [(1, "one"), (101, "one"), (2, "two"), (102, "two"), (3, "few"), (4, "few"),
                                   (104, "few"), (0, "other"), (5, "other"), (11, "other"), (12, "other"),
                                   (100, "other"), (111, "other")])
def test_plural_sl(n, cat):
    assert i18n.plural_category("sl", n) == cat


@pytest.mark.parametrize("n,cat", [(1, "one"), (0, "other"), (2, "other"), (101, "other")])
def test_plural_en(n, cat):
    assert i18n.plural_category("en", n) == cat


def test_tn_files():
    i18n.init("sl")
    assert [i18n.tn("common.files", n) for n in (1, 2, 3, 5)] == ["1 datoteka", "2 datoteki", "3 datoteke", "5 datotek"]
    i18n.init("en")
    assert [i18n.tn("common.files", n) for n in (1, 2)] == ["1 file", "2 files"]


@pytest.mark.parametrize(("n", "word"), [
    (0, "datotek"), (1, "datoteka"), (2, "datoteki"), (3, "datoteke"), (4, "datoteke"), (5, "datotek"),
    (11, "datotek"), (12, "datotek"), (101, "datoteka"), (102, "datoteki"), (104, "datoteke"), (111, "datotek"),
])
def test_tn_files_by_last_two_digits(n, word):
    i18n.init("sl")
    assert i18n.tn("common.files", n) == f"{n} {word}"


def test_t_formats_params_and_escaped_braces(monkeypatch):
    i18n.init("sl")
    monkeypatch.setitem(i18n._CATALOGS["sl"], "x", {"hi": "Živjo, {name} {{ok}}", "plain": "a {{b}}"})
    assert i18n.t("x.hi", name="Ana") == "Živjo, Ana {ok}"
    assert i18n.t("x.plain") == "a {b}"                      # always formats, even without parameters


def test_missing_in_en_falls_back_to_sl(monkeypatch, caplog):
    i18n.init("en")
    monkeypatch.setitem(i18n._CATALOGS["sl"], "x", {"only_sl": "Samo slovensko"})
    with caplog.at_level(logging.WARNING):
        assert i18n.t("x.only_sl") == "Samo slovensko"
    assert "x.only_sl" in caplog.text


def test_missing_everywhere_returns_key():
    i18n.init("en")
    assert i18n.t("no.such.key") == "no.such.key"


def test_t_before_init_raises(monkeypatch):
    monkeypatch.setattr(i18n, "_lang", None)
    with pytest.raises(RuntimeError):
        i18n.t("common.files")


def test_init_rejects_unsupported():
    with pytest.raises(ValueError):
        i18n.init("de")


def test_number():
    i18n.init("sl")
    assert i18n.number(4.5) == "4,5" and i18n.number(1234.25, 2) == "1234,25"
    i18n.init("en")
    assert i18n.number(4.5) == "4.5"


@pytest.mark.parametrize("choice,langid,expected", [
    ("sl", 0x0409, "sl"), ("en", 0x0424, "en"), ("system", 0x0424, "sl"),
    ("system", 0x0409, "en"), ("system", 0x0407, "en"), ("system", None, "sl")])
def test_resolve(choice, langid, expected):
    assert i18n.resolve(choice, langid) == expected


def test_env_wins(monkeypatch):
    monkeypatch.setenv(i18n.ENV_VAR, "en")
    assert i18n.startup_language("sl") == "en"


def test_slovenian_until_english_is_ready(monkeypatch):
    monkeypatch.delenv(i18n.ENV_VAR, raising=False)
    monkeypatch.setattr(i18n, "EN_READY", False)
    assert i18n.startup_language("en") == "sl"


def test_system_language_when_ready(monkeypatch):
    monkeypatch.delenv(i18n.ENV_VAR, raising=False)
    monkeypatch.setattr(i18n, "EN_READY", True)
    monkeypatch.setattr(i18n, "system_langid", lambda: 0x0409)
    assert i18n.startup_language("system") == "en"


def test_language_setting():
    d = settings.definition("ui.language")
    assert d.default == "system" and [k for k, _ in d.options] == ["system", "sl", "en"] and not d.hidden


def test_quasar_language():
    i18n.init("en")
    assert i18n.quasar_language() == "en-US"
    i18n.init("sl")
    assert i18n.quasar_language() == "sl"


def test_window_process_uses_env_language(monkeypatch):
    monkeypatch.setenv(i18n.ENV_VAR, "en")
    window_process.init_language()
    assert i18n.lang() == "en"


def test_text_script():
    s = theme.text_script()
    assert s.startswith("<script>window.AW_TEXT = ") and s.endswith(";</script>")
    assert json.loads(s.removeprefix("<script>window.AW_TEXT = ").removesuffix(";</script>")) == i18n.js_texts()


def test_tn_fallback_uses_slovenian_plural_rules(monkeypatch):
    i18n.init("en")
    monkeypatch.setitem(i18n._CATALOGS["sl"], "x", {"cards": {"one": "{n} ena", "two": "{n} dve", "few": "{n} tri",
                                                              "other": "{n} več"}})
    assert i18n.tn("x.cards", 2) == "2 dve"           # the form comes from the catalog that supplied the text


def test_window_process_ignores_invalid_env_language(monkeypatch):
    monkeypatch.setenv(i18n.ENV_VAR, "de")
    window_process.init_language()                     # must not crash the window process
    assert i18n.lang() == i18n.FALLBACK


def test_text_script_cannot_break_out_of_the_script_tag(monkeypatch):
    i18n.init("sl")
    monkeypatch.setitem(i18n._CATALOGS["sl"], "js", {"a": "<!-- <script> </script>"})
    s = theme.text_script()
    assert "<!--" not in s and s.count("</script>") == 1 and s.endswith("</script>")


def test_setting_option_label_en():
    i18n.init("en")
    assert settings.definition("ui.theme").label_for("islands") == "Islands"     # the key stays until phase 3
    assert settings.definition("ui.show_recent").label_for(True) == "On"


def test_has(monkeypatch, caplog):
    i18n.init("en")
    monkeypatch.setitem(i18n._CATALOGS["sl"], "x", {"only_sl": "a"})
    with caplog.at_level(logging.WARNING):
        assert i18n.has("common.files") and i18n.has("x.only_sl") and not i18n.has("no.such.key")
    assert caplog.text == ""                            # asking is not a missing translation


def test_field_named_key(monkeypatch):
    """A catalog field may be called `key` or `n` (chrome.push_tip has `{key}`): the text key is positional-only."""
    i18n.init("sl")
    monkeypatch.setitem(i18n._CATALOGS["sl"], "x", {"tip": "Push ({key})", "few": {f: "{n} {key}" for f in
                                                                                    ("one", "two", "few", "other")}})
    assert i18n.t("x.tip", key="Ctrl+Shift+K") == "Push (Ctrl+Shift+K)"
    assert i18n.tn("x.few", 3, key="a") == "3 a"


def test_relocalize_stored_default_text():
    """A default text stored in one language (the title of a new chat) is shown in the active one; other text, and a
    key that is not plain text, stay as they are."""
    i18n.init("en")
    assert i18n.relocalize("Nov pogovor", "chat.title.new") == "New chat"
    assert i18n.relocalize("New chat", "chat.title.image", "chat.title.new") == "New chat"
    assert i18n.relocalize("Nov pogovor o vremenu", "chat.title.new") == "Nov pogovor o vremenu"
    assert i18n.relocalize("chat.title", "chat.title") == "chat.title"
    i18n.init("sl")
    assert i18n.relocalize("New chat", "chat.title.new") == "Nov pogovor"
