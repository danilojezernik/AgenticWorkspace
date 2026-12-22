"""New windows and external protocols from WebView2 — runs in the window subprocess (`window_process`).

pywebview hands every request for a new window (link `target=_blank`, `window.open`) to `webbrowser.open(uri)`, which
on Windows calls `os.startfile`: a `search-ms:` or `file:` URL or a program path would launch something without asking,
and a quote in the URL would inject an argument into the browser's command line. A page in the HTML preview (the
preview server in `ui/`) is foreign code and may open new windows (sandbox `allow-popups`), so:

- the handler wrapper first tells WebView2 "handled" (never its own window), then lets through to pywebview only
  http(s) URLs with a host, made of safe ASCII characters, triggered by a user action (click, `window.open` on click);
- the module `webbrowser` in pywebview is replaced by a gate that opens only the URL the wrapper has just approved — if
  the wrapper takes effect too late (the handler is already bound to the original), nothing opens;
- navigation to an external protocol (`location.href = "search-ms:…"`, which `allow-popups` also allows the sandbox)
  is canceled by WebView2 (`LaunchingExternalUriScheme`) before it would ask.

So the application itself does not open external URLs (`browser.open_url` on the server)."""
from __future__ import annotations

import contextlib
import importlib
import logging
import re
import threading
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

SCHEMES = frozenset({"http", "https"})
# visible ASCII characters without `"` `<` `>` `\` `` ` `` (Chromium encodes them in a URL; unknown form = reject)
_SAFE = re.compile(r"[!#-;=?-\[\]-_a-~]+")


def allowed(uri: str, user_initiated: bool) -> bool:
    """The URL may go to the system browser: http(s) with a host, safe characters, triggered by a user action."""
    if not user_initiated or not _SAFE.fullmatch(uri):
        return False
    try:
        parts = urlsplit(uri)
    except ValueError:
        return False
    return parts.scheme.casefold() in SCHEMES and bool(parts.hostname)


def _user_initiated(args: Any) -> bool:
    try:
        return bool(args.IsUserInitiated)
    except Exception:                    # older WebView2 or another wrapper: no proof, no click
        return False


class _Gate:
    """Instead of the `webbrowser` module in pywebview: opens only the URL the wrapper in this thread has just
    approved."""

    def __init__(self, real: Any) -> None:
        self.real = real
        self.local = threading.local()

    def open(self, url: str, *args: Any, **kwargs: Any) -> bool:
        if getattr(self.local, "uri", None) != url:
            log.info("New window without approval denied: %.200s", url)
            return False
        return self.real.open(url, *args, **kwargs)


def _cancel_external(sender: Any, args: Any) -> None:
    args.Cancel = True
    with contextlib.suppress(Exception):                     # only a log entry; the cancel already applies
        log.info("External protocol denied: %.200s", args.Uri)


class NewWindowPatch:
    """Wraps `EdgeChrome.on_new_window_request` and `on_webview_ready` (pywebview) and replaces its `webbrowser`.
    `apply` runs before pywebview creates the window (`window_process.install`): the new-window handler is bound when
    WebView2 is ready, and `on_webview_ready` in `EdgeChrome.__init__`."""

    MODULE = "webview.platforms.edgechromium"

    def __init__(self) -> None:
        self.applied = False

    def apply(self) -> bool:
        """Never raises. Without pywebview for Edge (another engine, another version) returns False and logs the
        error."""
        if self.applied:
            return True
        try:
            module = importlib.import_module(self.MODULE)
            cls = module.EdgeChrome
            original, ready = cls.on_new_window_request, cls.on_webview_ready
            gate = _Gate(module.webbrowser)
        except Exception:
            log.error("WebView2 new windows are not restricted (another engine or pywebview version)")
            return False

        def on_new_window_request(self: Any, sender: Any, args: Any) -> Any:
            args.set_Handled(True)                           # WebView2 never opens its own window
            try:
                uri = str(args.get_Uri())
            except Exception:
                log.exception("Could not read the new window's URL")
                return None
            if not allowed(uri, _user_initiated(args)):
                log.info("New window denied: %.200s", uri)
                return None
            gate.local.uri = uri
            try:
                return original(self, sender, args)          # pywebview: the system browser
            finally:
                gate.local.uri = None

        def on_webview_ready(self: Any, sender: Any, args: Any) -> Any:
            try:
                if args.IsSuccess:
                    sender.CoreWebView2.LaunchingExternalUriScheme += _cancel_external
            except Exception:                                # WebView2 before 1.0.1774 lacks the event
                log.warning("WebView2 external protocols are not restricted (the WebView2 prompt remains)")
            return ready(self, sender, args)                 # then the first page

        module.webbrowser = gate                             # the gate first: applies also if the original is bound
        cls.on_new_window_request = on_new_window_request
        cls.on_webview_ready = on_webview_ready
        self.applied = True
        return True


PATCH = NewWindowPatch()
