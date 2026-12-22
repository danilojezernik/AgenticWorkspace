"""Entry point: `python -m agenticworkspace` (and the console script `agenticworkspace`)."""
import multiprocessing
import sys


def _already_running() -> bool:
    """Light check before the heavy imports (only `ctypes`); an error = as if the application is not running."""
    try:
        from agenticworkspace import single_instance
        from agenticworkspace.identity import APP_ID
        return single_instance.is_running(APP_ID)
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    """The splash shows BEFORE the heavy imports (NiceGUI, screens) — so the application is imported only here."""
    multiprocessing.freeze_support()      # packaged application: the NiceGUI window runs in a subprocess
    args = sys.argv[1:] if argv is None else argv
    # a second launch (`_already_running`) only shows the first one's window: the splash would merely flash
    if multiprocessing.current_process().name == "MainProcess" and "--smoke" not in args and not _already_running():
        from agenticworkspace import splash
        splash.show()
    from agenticworkspace.app import main as app_main
    return app_main(argv)


if __name__ in {"__main__", "__mp_main__"}:
    code = main()
    if code:                              # only an error exits with a code (NiceGUI tests run in the same process)
        sys.exit(code)
