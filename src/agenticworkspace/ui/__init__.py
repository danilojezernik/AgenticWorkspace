"""App screens: every module in this folder has a `register()` function that registers its pages (`@ui.page`).
`register_all()` registers them on EVERY start — also in NiceGUI tests, which clear the routes after each test
(a module-level decorator would run only on the first import)."""
from __future__ import annotations

import importlib
import pkgutil


def register_all() -> None:
    for info in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
        module = importlib.import_module(f"{__name__}.{info.name}")
        register = getattr(module, "register", None)
        if callable(register):
            register()
