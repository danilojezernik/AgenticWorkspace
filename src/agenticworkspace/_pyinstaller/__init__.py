"""PyInstaller hooks for the packaged application (entry point `pyinstaller40` in pyproject.toml; the Studio build
finds them on its own). Not imported while the application runs."""
from __future__ import annotations

import importlib.util
from pathlib import Path


def get_hook_dirs() -> list[str]:
    return [str(Path(__file__).parent)]


def winpty_helpers() -> list[tuple[str, str]]:
    """Programs pywinpty starts only at run time (`OpenConsole.exe` for the bundled `conpty.dll`,
    `winpty-agent.exe`), so the analysis does not find them. They go to `winpty/`, next to the DLLs."""
    spec = importlib.util.find_spec("winpty")
    if spec is None or not spec.submodule_search_locations:
        return []
    pkg = Path(next(iter(spec.submodule_search_locations)))
    return [(str(p), "winpty") for p in sorted(pkg.glob("*.exe"))]
