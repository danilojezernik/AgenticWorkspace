"""Serving the HTML preview (ui/preview.py): project files under `/preview/<token>/<path>`, always in a sandbox (CSP
`sandbox`, without the app's origin), without caching, nothing outside the project, nothing from `.git` and nothing
secret (`.env`, keys). Each tab has its own token, valid while the tab is open."""
import inspect

import pytest
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.projects import service
from agenticworkspace.ui import preview


@pytest.fixture
def ctx(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Spletna stran"
    (root / "js").mkdir(parents=True)
    (root / "mapa s presledki").mkdir()
    (root / ".git").mkdir()
    (root / "index.html").write_text("<!doctype html><p>Živjo</p>", encoding="utf-8")
    (root / "star.html").write_text('<meta charset="windows-1250"><p>x</p>', encoding="utf-8")
    (root / "js" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (root / "style.css").write_text("p{color:red}", encoding="utf-8")
    (root / "podatki.bin").write_bytes(b"\0\1")
    (root / "mapa s presledki" / "čšž.html").write_text("<p>ok</p>", encoding="utf-8")
    (root / ".git" / "config").write_text("[core]", encoding="utf-8")
    (root / "naslov.html").write_text("<title>O charset</title><p>Živjo</p>", encoding="utf-8")
    for secret in (".env", ".env.local", "kljuc.pem", "potrdilo.crt", "js/.env"):
        (root / secret).write_text("GESLO=skrivnost", encoding="utf-8")
    (tmp_path / "zunaj.html").write_text("<p>skrivnost</p>", encoding="utf-8")
    return service.open_project(str(root))


@pytest.fixture
def token(ctx):
    t = preview.grant(ctx)
    yield t
    preview.revoke(t)


async def _get(user: User, url: str):
    return await user.http_client.get(url)


def test_html_files() -> None:
    assert preview.is_html("index.html") and preview.is_html("A.HTM") and preview.is_html("x.xhtml")
    assert not preview.is_html("index.html.txt") and not preview.is_html("style.css")


def test_url_encodes_path_and_version(token) -> None:
    assert len(token) >= 20
    assert preview.url_for(token, "mapa s presledki/čšž.html", 3) == \
        f"/preview/{token}/mapa%20s%20presledki/%C4%8D%C5%A1%C5%BE.html?v=3"


async def test_each_tab_own_token_until_close(user: User, ctx) -> None:
    """The page in the frame knows the token (and may leak it): after the tab closes it opens nothing any more."""
    first, second = preview.grant(ctx), preview.grant(ctx)
    assert first != second
    assert (await _get(user, preview.url_for(first, "index.html"))).status_code == 200
    preview.revoke(first)
    preview.revoke(first)                                  # twice is not an error
    assert (await _get(user, preview.url_for(first, "index.html"))).status_code == 404
    assert (await _get(user, preview.url_for(second, "index.html"))).status_code == 200
    preview.revoke(second)


def test_sandbox_allows_new_windows_without_escape() -> None:
    """`target=_blank` links and `window.open` may request a new window (in the app the system browser opens it —
    `new_window.py`); the new window stays in the sandbox, the page must not redirect the app window."""
    assert set(preview.SANDBOX.split()) == {"allow-scripts", "allow-forms", "allow-modals", "allow-popups"}
    assert preview.HEADERS["Content-Security-Policy"] == f"sandbox {preview.SANDBOX}"


def test_serving_does_not_run_on_loop() -> None:
    """A path in WSL or a network folder (`realpath`, `is_file`) would freeze the UI: FastAPI runs a plain function in a
    thread."""
    assert not inspect.iscoroutinefunction(preview._serve)


async def test_serve_html_in_sandbox(user: User, token) -> None:
    r = await _get(user, preview.url_for(token, "index.html"))
    assert r.status_code == 200
    assert r.text == "<!doctype html><p>Živjo</p>"
    assert r.headers["content-type"] == "text/html; charset=utf-8"
    csp = r.headers["content-security-policy"]
    assert csp.startswith("sandbox ") and "allow-scripts" in csp and "allow-same-origin" not in csp
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["access-control-allow-origin"] == "null"


async def test_html_with_own_charset(user: User, token) -> None:
    r = await _get(user, preview.url_for(token, "star.html"))
    assert r.headers["content-type"] == "text/html"


async def test_word_charset_in_text_is_not_a_charset(user: User, token) -> None:
    r = await _get(user, preview.url_for(token, "naslov.html"))
    assert r.headers["content-type"] == "text/html; charset=utf-8"


@pytest.mark.parametrize(("rel", "kind"), [
    ("js/app.js", "text/javascript; charset=utf-8"),
    ("style.css", "text/css; charset=utf-8"),
    ("podatki.bin", "application/octet-stream"),
    ("mapa s presledki/čšž.html", "text/html; charset=utf-8"),
])
async def test_file_kinds(user: User, token, rel: str, kind: str) -> None:
    r = await _get(user, preview.url_for(token, rel))
    assert r.status_code == 200
    assert r.headers["content-type"] == kind
    assert r.headers["content-security-policy"].startswith("sandbox ")


@pytest.mark.parametrize("path", [
    "js/%2E%2E/%2E%2E/zunaj.html",
    "..%2Fzunaj.html",
    "%2E%2E/zunaj.html",
    ".git/config",
    ".GIT/config",
    # Windows trims trailing dots and spaces, a short 8.3 name leads to the same folder — `.git` is checked on the
    # resolved path
    ".git./config",
    ".git%20/config",
    ".git.%20./config",
    "GIT~1/config",
    # secrets (the default `server.fs.deny` of the Vite server)
    ".env",
    ".ENV.local",
    "js/.env",
    "kljuc.pem",
    "potrdilo.CRT",
    "js",
    "ga-ni.html",
    "C:%2FWindows%2Fwin.ini",
])
async def test_nothing_outside_project(user: User, token, path: str) -> None:
    r = await _get(user, f"/preview/{token}/{path}")
    assert r.status_code == 404
    assert "skrivnost" not in r.text and "[core]" not in r.text


async def test_unknown_token(user: User, token) -> None:
    r = await _get(user, "/preview/neznan-zeton/index.html")
    assert r.status_code == 404
    assert r.headers["content-security-policy"].startswith("sandbox ")
