# AGENTS.md

Instructions for AI agents working on this repository.

## What this is

A Windows desktop app. Stack: Python 3.11+, NiceGUI 3 (UI), pywebview 6 (window), SQLModel on SQLite (data), pywinpty (terminals), pytest, ruff. The whole app is one process with function calls between modules. There is no backend and no HTTP API of its own. The only local routes are the HTML preview route (`ui/preview.py`) and the NiceGUI server.

## Commands

```
python -m pip install -e .[dev]     # install
python -m ruff check .              # lint
python -m pytest -q                 # tests
python -m agenticworkspace --smoke  # startup self-check
```

Run all four before finishing a change. CI runs the same four on Windows with Python 3.12. Only Windows is supported, so do not add or document behavior for other platforms.

## Layout

```
src/agenticworkspace/
  __main__.py, app.py     entry point, startup, window, app timers, --smoke
  core/                   processes (proc.py), environments (env.py: Windows/WSL), tool detection,
                          text I/O, images, read-only SQLite, editorconfig, syntax checks, browsers
  projects/               open/recent projects, file tree, file operations, parallel tasks, watcher
  terminal/               PTY (pywinpty), session manager, agent registry
  chat/                   Chat tab backend over the Claude Agent SDK (no UI)
  git/                    Git runner, status, diff, branches, log, actions, commit, conflicts, resolve
  merge/                  conflict markers, auto-merge of simple conflicts, merge session, side/result links
  github/                 account, token store, OAuth device flow, REST API, gh wrapper
  ui/                     screens (start.py, tools.py, settings.py, preview.py, workspace/) and components/
  db.py, models.py        SQLite database and SQLModel tables
  migrations.py           migrations of stored data between app versions
  settings.py             settings registry with typed get/set/reset
  events.py               in-process publish/subscribe between services and screens
  i18n.py, locales/       UI text (sl.json, en.json)
  assets/                 fonts, icons, CSS, JS helpers
tests/                    test_<module>.py for logic, test_ui_<screen>.py for UI (NiceGUI `user` fixture)
```

`src/agenticworkspace/_studio/` and `src/agenticworkspace/identity.py` are maintained outside normal development. Do not edit them.

## Conventions

- **Layers.** `ui/` calls services (`projects/`, `git/`, `merge/`, `terminal/`, `github/`, `chat/`), which call `core/`, which uses `db`, `models` and `settings`. Services do not import `nicegui`. They are plain synchronous code and are tested with plain pytest.
- **Never block the UI.** Any call that reads disk, starts a process or uses the network goes through `await run.io_bound(...)` from an event handler.
- **No shell.** External commands are `list[str]` run through `core.proc.run` with `shell=False`. User input (commit message, branch name, path, URL, agent task) is always one argument, or goes through stdin or the environment. It is never part of a shell command line.
- **Real state.** Git state, conflict state and process state are read from Git or the OS. The database holds settings, the project list, and session and chat metadata.
- **Project isolation.** Services receive an explicit `ProjectContext` (folder and environment). Do not use `os.chdir`. Do not add a global "active repository".
- **Dangerous actions.** Commit, push, merge, marking resolved, continue or abort, sign-out and reset happen only on an explicit user click. Do not add `reset --hard`, `clean` or force push.
- **Secrets.** Do not put tokens, passwords or keys in settings, logs, code or tests. Run any text that may contain credentials through `proc.redact` before it is logged or shown. `tests/test_no_secrets_in_source.py` checks the source.
- **Database.** The schema is additive. New columns must be nullable or have a `DEFAULT`. `create_all` does not change existing tables. Changes to stored values or data files are a new step in `migrations.py`, with a test in `tests/test_migrations.py`.
- **Paths and WSL.** Use `core/env.py` to convert paths between Windows and WSL. Do not mix path styles.
- **Style.** Identifiers and code are in English. Ruff rules are in `pyproject.toml` (line length 120, target py311). UI strings go through `i18n.t`. Keep `locales/sl.json` and `locales/en.json` on the same keys. `tests/test_i18n_guard.py` checks this.
- **Tests.** Tests must not use the real registry (`HKCU`), real remotes or real accounts. Git tests use temporary repositories. Tests never start the real `claude`.
- **Dependencies.** Do not add JS bundles or `npm`. The editor, diff and merge views are built from `ui.codemirror` and decorations computed in Python. The editor and terminal libraries come with the `nicegui` package, and fonts and icons ship in `assets/`, so the interface needs no CDN.
- Do not claim features, versions or guarantees that the code does not show.