"""Closing the window without the system confirmation dialog: the application itself asks.

The window (pywebview) runs in a subprocess, and NiceGUI does not bridge the "closing" event. `CloseGuard.install`
therefore runs in the subprocess (`window_process.install`): it intercepts closing, sends the page the event
`aw-close-request` and waits for the page to confirm receipt (`aw_close_ack`). The page then shows the dialog itself
and confirms closing with `aw_close_confirm`. If the page does not answer (server not running, page not loaded), the
window closes, so the user is never stuck with a window that cannot be closed. The module imports nothing heavy — it
loads on its own in the subprocess."""
from __future__ import annotations

import contextlib
import threading
from typing import Any

ACK_S = 1.5                      # this long the page has to confirm it received the question
REQUEST_JS = "window.dispatchEvent(new CustomEvent('aw-close-request'))"


class CloseGuard:
    def __init__(self, window: Any, ack_s: float = ACK_S) -> None:
        self.window = window
        self.ack_s = ack_s
        self.allowed = False
        self._ack = threading.Event()
        self._asking = threading.Lock()

    def install(self) -> None:
        def aw_close_ack() -> None:
            self._ack.set()

        def aw_close_confirm() -> None:
            self.close()

        self.window.expose(aw_close_ack, aw_close_confirm)
        self.window.events.closing += self.on_closing

    def on_closing(self) -> bool:
        """False = closing is canceled (the page decides)."""
        if self.allowed:
            return True
        threading.Thread(target=self.ask, daemon=True).start()     # evaluate_js from the window thread would hang
        return False

    def ask(self) -> None:
        if not self._asking.acquire(blocking=False):
            return                                   # the question is already on its way (double click on ×)
        try:
            self._ack.clear()
            # in its own thread: `evaluate_js` waits for a ready page (up to 20 s), the deadline runs from the click
            threading.Thread(target=self.send, daemon=True).start()
            if not self._ack.wait(self.ack_s):
                self.close()
        finally:
            self._asking.release()

    def send(self) -> None:
        with contextlib.suppress(Exception):         # the page is not loaded or the window is going away
            self.window.evaluate_js(REQUEST_JS)

    def close(self) -> None:
        self.allowed = True
        self.window.destroy()
