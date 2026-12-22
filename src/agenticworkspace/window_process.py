"""Entry in the window subprocess (`webview.start(func=…)`, `app.native.start_args["func"]`): runs in its own thread.

First the WebView2 patch for the own title bar — pywebview starts this thread right before `create_window` and the
patch must apply before the window is created. Then the close guard (× asks the page) and the title bar, which waits
for WebView2. The function is module-level because `start_args` are pickled; the module imports nothing heavy."""
from __future__ import annotations

import os

from agenticworkspace import close_guard, i18n, new_window, os_notice, title_bar


def init_language() -> None:
    """The window process shows texts too (close dialog, OS notices): same language as the app, via `AW_LANG`."""
    value = os.environ.get(i18n.ENV_VAR, "")
    i18n.init(value if value in i18n.SUPPORTED else i18n.FALLBACK)     # a bad value must not crash the window


def install() -> None:
    init_language()
    title_bar.PATCH.apply()
    new_window.PATCH.apply()             # new windows (HTML preview): to the browser only http(s) on a user click
    import webview

    if not webview.windows:
        return
    window = webview.windows[0]
    close_guard.CloseGuard(window).install()
    title_bar.install(window)
    os_notice.install(window)        # Windows notification when the agent waits for you and the window is behind
