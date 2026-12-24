# AGENTS.md

Instructions for AI agents working on this repository.

## What this is

A Windows desktop app for working with AI coding agents. Stack: Python 3.11+, NiceGUI 3 (UI), pywebview 6 (window), SQLModel on SQLite (data), pywinpty (terminals), pytest and ruff. Modules talk through direct function calls. There is no separate backend or public HTTP API.

See `docs/ARCHITECTURE.md` for how the parts fit together.

## Commands

```
python -m pip install -e .[dev]     # install
python -m ruff check .              # lint
python -m pytest -q                 # tests
python -m agenticworkspace --smoke  # startup self-check
python -m agenticworkspace          # run the app
```

Run lint, tests and the smoke check before finishing a change. CI runs install, lint, tests and smoke on Windows with Python 3.12. Only Windows is supported.

## Layout

```
src/agenticworkspace/
  __main__.py, app.py     entry point, startup, window, app timers, --smoke
  core/                   processes, Windows/WSL environments, tool detection, text I/O,
                          images, read-only SQLite, editorconfig, syntax checks, browsers
  projects/               open and recent projects, file tree, file operations, parallel tasks, watcher
  terminal/               PTY, session manager, agent registry
  chat/                   Chat tab logic over the Claude Agent SDK (no UI)
  git/                    runner, status, diff, branches, log, actions, commit, conflicts, resolve
  merge/                  conflict markers, simple auto-merge, merge session, side/result links
  github/                 account, token store, OAuth device flow, REST API, gh wrapper
  ui/                     screens (start, tools, settings, preview, workspace/) and components/
  db.py, models.py        SQLite database and tables
  migrations.py           migrations of stored data between app versions
  settings.py             settings registry
  events.py               in-process publish/subscribe
  i18n.py, locales/       UI text (sl.json, en.json)
  assets/                 fonts, icons, CSS, JS helpers
tests/                    pytest; test_ui_*.py use the NiceGUI `user` fixture
```

Do not edit `src/agenticworkspace/_studio/` or `src/agenticworkspace/identity.py`. They are maintained separately.

## Code conventions

- **Layers.** `ui/` calls the services (`projects/`, `git/`, `merge/`, `terminal/`, `github/`, `chat/`), which build on `core/`, `db`, `models` and `settings`. Keep `nicegui` out of the services so they can be tested with plain pytest.
- **Never block the UI.** Disk, process and network work started from an event handler goes through `await run.io_bound(...)`.
- **No shell.** External commands are `list[str]` run through `core.proc` with `shell=False`. User input (commit message, branch name, path, URL, agent task) is one argument, or goes through stdin or the environment.
- **Real state.** Read Git, conflict and process state from Git or the OS.
- **Project isolation.** Pass an explicit `ProjectContext`. Do not use `os.chdir` or a global "active repository".
- **Dangerous actions.** Commit, push, merge, mark resolved, continue or abort, sign-out and reset need an explicit user click. Do not add `reset --hard`, `clean` or force push.
- **Secrets.** No tokens, passwords or keys in settings, logs, code or tests. Pass text that may contain credentials through `proc.redact`.
- **Database.** Schema changes are additive: new columns are nullable or have a `DEFAULT`. A change to stored values or data files is a new step in `migrations.py`, with a test.
- **WSL.** Convert paths with `core/env.py`. Do not mix path styles.
- **Language.** File names, identifiers, comments and docstrings are English (`tests/test_english_code.py`). A line that needs Slovenian on purpose is marked `# sl-ok`.
- **UI text.** Use `i18n.t` / `i18n.tn` and keep `locales/sl.json` and `locales/en.json` on the same keys (`tests/test_i18n_guard.py`).
- **Style.** Ruff settings are in `pyproject.toml` (line length 120, target py311).
- **Front end.** No `npm` or JS build step. Editor, diff and merge views use `ui.codemirror`; assets ship with the app or with NiceGUI.

## Tests

- Tests use a temporary data folder and, by default, a fake process runner, registry, token store and chat backend. Network calls to GitHub fail the test.
- Use the `real_git` or `git_project` fixtures when a test needs real Git on a temporary repository.
- UI tests run with the Slovenian catalog, so they compare Slovenian texts.
- Never use real remotes, real accounts or the real `claude`.