"""Installed and default web browser (core.browsers): the Windows registry is fake, no programs are started."""
from pathlib import Path

import pytest

from agenticworkspace.core import browsers
from agenticworkspace.core.browsers import Browser

SMI = r"SOFTWARE\Clients\StartMenuInternet"
SMI32 = r"SOFTWARE\WOW6432Node\Clients\StartMenuInternet"
UC = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations"


class FakeRegistry:
    """Keys as {(root, path): {value name: value}}; "" is the key's default value."""

    def __init__(self, keys: dict[tuple[str, str], dict[str, str]]) -> None:
        self.keys = {(k, p.casefold()): v for (k, p), v in keys.items()}
        self.paths = {(k, p.casefold()): p for (k, p) in keys}

    def subkeys(self, root: str, path: str) -> list[str]:
        prefix = path.casefold() + "\\"
        names = {self.paths[(k, p)][len(prefix):].split("\\")[0]
                 for (k, p) in self.keys if k == root and p.startswith(prefix)}
        return sorted(names)

    def value(self, root: str, path: str, name: str = "") -> str | None:
        return self.keys.get((root, path.casefold()), {}).get(name)


def _program(tmp_path: Path, name: str) -> str:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ")
    return str(path)


def _browser(root: str, base: str, key: str, name: str, command: str) -> dict:
    return {(root, f"{base}\\{key}"): {"": name},
            (root, f"{base}\\{key}\\shell\\open\\command"): {"": command}}


def _default(prog_id: str, command: str, *, pod: str = "UserChoice", protocol: str = "https",
              application: str | None = None) -> dict:
    keys = {("HKCU", f"{UC}\\{protocol}\\{pod}"): {"ProgId": prog_id},
              ("HKCR", f"{prog_id}\\shell\\open\\command"): {"": command}}
    if application:
        keys[("HKCR", f"{prog_id}\\Application")] = {"ApplicationName": application}
    return keys


@pytest.mark.parametrize(("command", "program"), [
    (r'"C:\Program Files\Google\Chrome\Application\chrome.exe" --single-argument %1',
     r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    (r'"C:\Program Files\Mozilla Firefox\firefox.exe"', r"C:\Program Files\Mozilla Firefox\firefox.exe"),
    (r'C:\Programi\Opera\launcher.exe -url "%1"', r"C:\Programi\Opera\launcher.exe"),
    (r"C:\Programi\Brez\b.EXE", r"C:\Programi\Brez\b.EXE"),
    # only an `.exe` program: Windows would run `.cmd`/`.bat` through `cmd.exe` (the URL as a shell command)
    (r'"C:\Programi\brskalnik.cmd" "%1"', None),
    (r"C:\Programi\zagon.bat %1", None),
    ("  ", None),
    ("", None),
    ('"nedokoncan', None),
])
def test_program_from_command(command: str, program: str | None) -> None:
    assert browsers.program_from_command(command) == program


def test_program_from_command_expands_variables(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert browsers.program_from_command(r'"%LOCALAPPDATA%\Vivaldi\vivaldi.exe" -- "%1"') == \
        str(tmp_path / "Vivaldi" / "vivaldi.exe")


def test_installed_without_duplicates_or_missing(tmp_path) -> None:
    chrome = _program(tmp_path, "Chrome/chrome.exe")
    edge = _program(tmp_path, "Edge/msedge.exe")
    firefox = _program(tmp_path, "Firefox/firefox.exe")
    reg = FakeRegistry({
        **_browser("HKLM", SMI, "Google Chrome", "Google Chrome", f'"{chrome}"'),
        **_browser("HKLM", SMI, "Microsoft Edge", "Microsoft Edge", f'"{edge}"'),
        **_browser("HKLM", SMI32, "Google Chrome", "Google Chrome (32)", f'"{chrome.upper()}"'),
        **_browser("HKCU", "Software\\Clients\\StartMenuInternet", "Firefox-308046B0AF4A39CB", "Mozilla Firefox",
                     f'"{firefox}" -osint -url "%1"'),
        **_browser("HKLM", SMI, "Odstranjen", "Odstranjen brskalnik", f'"{tmp_path / "ga-ni.exe"}"'),
        ("HKLM", f"{SMI}\\Brez ukaza"): {"": "Brez ukaza"},
    })
    found = browsers.detect(reg)
    assert [(b.key, b.name, b.exe) for b in found.installed] == [
        ("Google_Chrome", "Google Chrome", chrome),
        ("Microsoft_Edge", "Microsoft Edge", edge),
        ("Firefox-308046B0AF4A39CB", "Mozilla Firefox", firefox),
    ]
    assert found.default is None


def test_key_is_unique(tmp_path) -> None:
    """The same key in HKCU and HKLM with a different program (e.g. a per-user and an all-users install): the user's
    wins — the key is the menu item's mark, `find` must find the one that is shown."""
    own = _program(tmp_path, "Uporabnik/firefox.exe")
    shared = _program(tmp_path, "Vsi/firefox.exe")
    reg = FakeRegistry({
        **_browser("HKCU", "Software\\Clients\\StartMenuInternet", "Firefox", "Mozilla Firefox", f'"{own}"'),
        **_browser("HKLM", SMI, "Firefox", "Mozilla Firefox", f'"{shared}"'),
    })
    found = browsers.detect(reg)
    assert [(b.key, b.exe) for b in found.installed] == [("Firefox", own)]


def test_internet_explorer_not_listed(tmp_path) -> None:
    """Retired on Windows 11: `iexplore.exe` opens Edge, so the item would be misleading."""
    ie = _program(tmp_path, "Internet Explorer/iexplore.exe")
    reg = FakeRegistry(_browser("HKLM", SMI, "IEXPLORE.EXE", "Internet Explorer", f'"{ie}"'))
    assert browsers.detect(reg).installed == ()


def test_browser_without_name_gets_key_name(tmp_path) -> None:
    exe = _program(tmp_path, "b/brave.exe")
    reg = FakeRegistry({(("HKLM"), f"{SMI}\\Brave"): {},
                         ("HKLM", f"{SMI}\\Brave\\shell\\open\\command"): {"": f'"{exe}"'}})
    assert [b.name for b in browsers.detect(reg).installed] == ["Brave"]


@pytest.mark.parametrize("pod", ["UserChoiceLatest", "UserChoice"])
def test_default_is_among_installed(tmp_path, pod: str) -> None:
    chrome = _program(tmp_path, "Chrome/chrome.exe")
    edge = _program(tmp_path, "Edge/msedge.exe")
    reg = FakeRegistry({
        **_browser("HKLM", SMI, "Google Chrome", "Google Chrome", f'"{chrome}"'),
        **_browser("HKLM", SMI, "Microsoft Edge", "Microsoft Edge", f'"{edge}"'),
        **_default("MSEdgeHTM", f'"{edge.upper()}" --single-argument %1', pod=pod),
    })
    found = browsers.detect(reg)
    assert found.default == Browser("Microsoft_Edge", "Microsoft Edge", edge)


def test_newer_choice_wins(tmp_path) -> None:
    chrome = _program(tmp_path, "Chrome/chrome.exe")
    edge = _program(tmp_path, "Edge/msedge.exe")
    reg = FakeRegistry({
        **_browser("HKLM", SMI, "Google Chrome", "Google Chrome", f'"{chrome}"'),
        **_browser("HKLM", SMI, "Microsoft Edge", "Microsoft Edge", f'"{edge}"'),
        **_default("MSEdgeHTM", f'"{edge}"', pod="UserChoice"),
        **_default("ChromeHTML", f'"{chrome}"', pod="UserChoiceLatest"),
    })
    assert browsers.detect(reg).default.key == "Google_Chrome"


def test_default_for_http_when_https_unset(tmp_path) -> None:
    chrome = _program(tmp_path, "Chrome/chrome.exe")
    reg = FakeRegistry({**_browser("HKLM", SMI, "Google Chrome", "Google Chrome", f'"{chrome}"'),
                         **_default("ChromeHTML", f'"{chrome}"', protocol="http")})
    assert browsers.detect(reg).default.key == "Google_Chrome"


def test_default_not_on_list(tmp_path) -> None:
    arc = _program(tmp_path, "Arc/arc.exe")
    reg = FakeRegistry(_default("ArcHTML", f'"{arc}" "%1"', application="Arc"))
    found = browsers.detect(reg)
    assert found.installed == ()
    assert found.default == Browser("", "Arc", arc)


def test_default_without_app_name_gets_program_name(tmp_path) -> None:
    exe = _program(tmp_path, "x/vivaldi.exe")
    assert browsers.detect(FakeRegistry(_default("VivaldiHTM", f'"{exe}"'))).default.name == "vivaldi"


def test_default_with_missing_program(tmp_path) -> None:
    reg = FakeRegistry(_default("ChromeHTML", f'"{tmp_path / "ga-ni.exe"}"'))
    assert browsers.detect(reg).default is None


def test_broken_registry_is_not_an_error(tmp_path) -> None:
    class Broken(FakeRegistry):
        def subkeys(self, root: str, path: str) -> list[str]:
            raise OSError("dostop zavrnjen")

        def value(self, root: str, path: str, name: str = "") -> str | None:
            raise OSError("dostop zavrnjen")

    assert browsers.detect(Broken({})) == browsers.Browsers((), None)


def test_find_by_key(tmp_path) -> None:
    chrome = Browser("Google_Chrome", "Google Chrome", "c.exe")
    edge = Browser("Microsoft_Edge", "Microsoft Edge", "e.exe")
    found = browsers.Browsers((chrome, edge), edge)
    assert found.find("Google_Chrome") is chrome
    assert found.find("") is edge                       # "" = the default
    assert found.find("Ga ni") is None
    assert browsers.Browsers((), None).find("") is None


def test_open_in_chosen_browser(monkeypatch, tmp_path) -> None:
    calls = []
    monkeypatch.setattr(browsers.subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw)))
    file = tmp_path / "mapa s presledki" / "index.html"
    file.parent.mkdir()
    file.write_text("<p>a</p>", encoding="utf-8")
    browsers.open_file(file, Browser("Google_Chrome", "Google Chrome", r"C:\Chrome\chrome.exe"))
    argv, kw = calls[0]
    assert argv == [r"C:\Chrome\chrome.exe", file.as_uri()]
    assert "%20" in argv[1]
    assert kw.get("shell") is not True


def test_without_browser_the_system_opens(monkeypatch, tmp_path) -> None:
    calls = []
    monkeypatch.setattr(browsers.os, "startfile", lambda path: calls.append(path), raising=False)
    file = tmp_path / "index.html"
    file.write_text("<p>a</p>", encoding="utf-8")
    browsers.open_file(file, None)
    assert calls == [str(file)]


def test_list_is_cached(monkeypatch) -> None:
    calls = []
    result = browsers.Browsers((), None)

    def detect(reg=None):
        calls.append(1)
        return result

    monkeypatch.setattr(browsers, "detect", detect)
    browsers.forget()
    assert browsers.cached(now=100.0) is result
    assert browsers.cached(now=100.0 + browsers.CACHE_S - 1) is result
    assert len(calls) == 1
    browsers.cached(now=100.0 + browsers.CACHE_S + 1)
    assert len(calls) == 2
    browsers.forget()
