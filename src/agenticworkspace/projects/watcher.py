"""Watching changes in a project folder (watchfiles in a thread). Publishes `project.files_changed`. The fallback
refresh (a timer in the screen) covers the cases without events (e.g. network/WSL paths)."""
from __future__ import annotations

import logging
import os
import threading

from agenticworkspace import events
from agenticworkspace.projects.service import ProjectContext, excluded_dirs

_log = logging.getLogger("agenticworkspace.watcher")


class ProjectWatcher:
    """Watches the project folder in a thread (watchfiles) and publishes `project.files_changed` with the paths;
    skips excluded folders (`excluded_dirs`)."""
    def __init__(self, ctx: ProjectContext) -> None:
        self.ctx = ctx
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._excluded = excluded_dirs(ctx)

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """Starts the watcher thread if it is not running yet."""
        if self.alive:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=f"watch-{self.ctx.id}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _relevant(self, _change: object, path: str) -> bool:
        try:
            rel = os.path.relpath(path, self.ctx.root)
        except ValueError:
            return False
        parts = rel.replace("\\", "/").split("/")
        return not any(part in self._excluded for part in parts)

    def _run(self) -> None:
        try:
            from watchfiles import watch
            for changes in watch(str(self.ctx.root), watch_filter=self._relevant, stop_event=self._stop,
                                 debounce=400, rust_timeout=1000, yield_on_timeout=False,
                                 ignore_permission_denied=True):
                rels = sorted({os.path.relpath(p, self.ctx.root).replace("\\", "/") for _c, p in changes})
                events.publish("project.files_changed", project_id=self.ctx.id, paths=rels)
        except Exception:  # noqa: BLE001 — without events the fallback refresh works
            _log.warning("Folder watching is not available for %s", self.ctx.root, exc_info=True)
