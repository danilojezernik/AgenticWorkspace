# Architecture

AgenticWorkspace is a single-process Windows desktop app. NiceGUI renders the UI, and pywebview shows it in a native window. There is no backend and no HTTP API of its own. "Contracts" between parts are Python module signatures and data shapes. Data lives in SQLite in the application data folder (`data.sqlite`).

## Principles

1. **Layers.** `ui/` (screens, display and events only) → services (`projects/`, `git/`, `merge/`, `terminal/`, `github/`, `chat/`) → core (`core/`: processes, environments, text files, tools) → `db` / `models` / `settings`. Services do not import `nicegui`. They are synchronous and testable with plain pytest.
2. **The UI never blocks.** Calls that read disk, start processes or use the network go through `await run.io_bound(...)`.
3. **No shell.** All external commands are `list[str]` passed to `core.proc.run` (`shell=False`). User input is a single argument or goes through stdin or the environment.
4. **Real state.** Git state, conflict state and process state are read from Git or the OS. The database holds settings, the project list and session metadata.
5. **Project isolation.** Every service gets an explicit `ProjectContext` (folder and environment). The process working directory is never changed, and services have no global "active repository".
6. **Dangerous actions** (commit, push, merge, mark resolved, continue/abort, sign-out, reset, global Git config) run only after an explicit user click. `reset --hard`, `clean` and force push are not implemented.

## Dependencies

Declared in `pyproject.toml`. Main ones:

| Package | Purpose |
|---|---|
| `nicegui` (3.18 up to 4) | UI. Its `ui.xterm` (xterm.js) and `ui.codemirror` (CodeMirror 6) ship inside the package, so there is no CDN. |
| `pywebview` (6.2 up to 7) | Native window |
| `sqlmodel` | Database |
| `pywinpty` (Windows only) | ConPTY for real terminals |
| `watchfiles` | File change watching |
| `pyyaml` | YAML syntax check in the editor |
| `keyring` | GitHub token in Windows Credential Manager |
| `claude-agent-sdk` | Chat tab. The CLI used is always the user's own `claude`. |
| `pygments`, `markdown2` | Diff highlighting, safe rendering of chat answers |

Fonts (IBM Plex Sans and Mono, Inter, JetBrains Mono) and icons (Lucide for the UI, Material Icon Theme for file icons) ship in `src/agenticworkspace/assets/`. Third-party notices are in `THIRD_PARTY_NOTICES.md`.

## Code layout

```
src/agenticworkspace/
  __main__.py, app.py    entry point; startup, window, app timers, --smoke
  splash.py              startup image shown before the heavy imports
  close_guard.py         window close handling (runs in the window subprocess)
  title_bar.py           custom title bar
  os_notice.py           Windows notification when an agent waits for you
  new_window.py          new-window requests: only http(s) links, on user click
  window_process.py      entry point of the window subprocess
  win_clipboard.py, win_trash.py   Windows clipboard text and Recycle Bin
  paths.py, single_instance.py, autostart.py
  launch.py              project folder given on the command line
  window.py              opacity of the application window
  db.py, models.py       database and tables
  migrations.py          migrations of stored data between app versions
  settings.py            settings registry (key, scope, type, default)
  events.py              in-process publish/subscribe
  i18n.py, locales/      UI text: sl.json, en.json
  core/
    proc.py              run() without a shell, Result, Runner protocol (injectable in tests)
    env.py               WindowsEnv / WslEnv: path translation, argv wrapping
    tools.py             tool detection (git, shells, claude, gh, WSL distributions); read-only
    textio.py            text read/write: encoding, BOM, line endings, binary detection, fingerprint
    images.py            image preview helpers (data: URLs, size limit)
    sqlitedb.py          read-only SQLite access with an authorizer, time limits and paging
    editorconfig.py, syntaxcheck.py, browsers.py
  projects/              service, tree, file_icons, fileops, references, browse,
                         new_project, tasks (parallel tasks via git worktree), watcher
  terminal/              pty (pywinpty), manager (SessionManager), agents (registry),
                         agent_status, paste
  chat/                  model, convert, backend, session, store, history, trust,
                         context, permissions
  git/                   runner, errors, status, diff, branches, log, oplog, sides, preview,
                         actions, history, commit, clone, operation, conflicts, resolve, credentials
  merge/                 markers, auto, session, view
  github/                account, token_store, http, oauth, api, gh, access, links
  ui/                    start.py, tools.py, settings.py, preview.py, workspace/, components/
  assets/                fonts, icons, file-icons, CSS, JS helpers
tests/                   test_<module>.py (logic), test_ui_<screen>.py (NiceGUI user fixture)
```

## Screens

| Route | Module | Content |
|---|---|---|
| `/` | `ui/start.py` | Start screen: open, create or clone a project, recent projects, GitHub, environment status |
| `/tools` | `ui/tools.py` | Tool detection table by environment (read-only) |
| `/work` | `ui/workspace/` | Main window |
| (dialog) | `ui/settings.py` | Settings as a modal dialog |
| `/preview/<token>/<path>` | `ui/preview.py` | Project files for the HTML preview tab (sandboxed) |

The main window has a top bar with project tabs, a left panel (tree, Git, GitHub), a center area of tabs split into groups, a right panel with changes, and a bottom panel with terminals, messages and processes. The panel layout is managed by `components/layout.py`, and the split center by `components/group_tree.py` and `editor_groups.py`. Switching projects navigates to `/work?project=ID`. State that must survive a switch (terminal sessions, open project list, drafts) lives outside the page, in `SessionManager`, the database, or per-project in-memory modules.

## Data

SQLite tables are defined in `models.py` and created with `SQLModel.metadata.create_all`. The schema is additive. Columns added later are added at startup with `ALTER TABLE ... ADD COLUMN`. `migrations.py` moves settings, stored values and data files of older app versions to the current data version. Tables include `Setting`, `Project`, `ProjectSetting`, `SessionRecord`, `ConflictSeen`, `ParallelTask`, `ChatRecord` and `PromptHistory`.

- Tokens, passwords, file contents and terminal output are not stored in the database. Chat history, with tool results shortened, and sent prompts are stored. A chat record is deleted when its tab is closed. Prompt history stays until the user clears it.
- On startup, sessions left in `running` state are set to `interrupted`. The app never claims a process is still running.
- Live PTY handles are held by one `SessionManager`, because OS handles cannot be stored.

## Data flow

1. A screen reacts to a user event and calls a service with a `ProjectContext`, through `run.io_bound`.
2. The service runs external tools (Git, shells, `gh`) with `core.proc.run`. `core/env.py` wraps the command for the project environment. For WSL it runs a fixed `wsl.exe` command and passes arguments in environment variables, so user strings are never part of a script.
3. Output is parsed from machine formats (for example `git status --porcelain=v2 -z`) and returned as dataclasses (`RepoStatus`, `DiffModel`, `MergePreview`, ...).
4. Changes are announced through `events.py` (`project.files_changed`, `git.changed`, `session.state`, `chat.changed`, `agent.attention`, ...). Screens subscribe when built and unsubscribe when the client is deleted.
5. `projects/watcher.py` uses `watchfiles`, with polling as a fallback for WSL and network folders. It publishes file change events.

## Core

- **`core/proc.py`.** `SystemRunner` uses `subprocess` without a shell and without a console window. Missing tools, launch failures and timeouts become result codes (127, 126, -1) and never an unhandled exception. `proc.redact` is the single source of credential-masking patterns, used for logs, the Git operation log and error messages.
- **`core/env.py`.** `Environment` has two implementations. `WindowsEnv` keeps paths as they are. `WslEnv(distro)` converts between `\\wsl.localhost\<distro>\...` and `/home/...`, and between `C:\...` and `/mnt/c/...`.
- **`core/textio.py`.** Reads and writes text while preserving encoding, BOM and the dominant line ending. Writes are atomic (temporary file and `os.replace`) and checked against a fingerprint to detect external changes.
- **`core/sqlitedb.py`.** Each operation opens its own read-only connection and closes it. A `set_authorizer` allows only `SELECT`-type reads and informational pragmas. There are time limits and row limits.

## Git

`git/runner.py` builds `git` commands for the project environment with `GIT_TERMINAL_PROMPT=0` and no shell. Paths come after `--`, and long path lists go through stdin. Errors are classified in `git/errors.py` (kind, message, next step) and are redacted when created.

- `status`, `diff`, `branches`, `log` read state.
- `actions` covers stage, unstage, commit, fetch, pull, push and merge. Pull mode is always explicit. Push never forces.
- `commit` commits only the selected changes, using a temporary index.
- `preview` previews a merge with `git merge-tree` and changes nothing.
- `history` covers cherry-pick, revert and rebase. Rebase is refused for commits that are already published.
- `conflicts`, `sides`, `operation` and `resolve` describe and resolve the conflict state from index stages 1/2/3.
- `oplog` keeps an in-memory log of Git operations per project, with credentials masked.

## Merge tool

`merge/markers.py` parses conflict markers into parts. `merge/auto.py` resolves simple conflicts without guessing. `merge/session.py` holds the parts, actions and undo/redo of an editing session. `merge/view.py` computes the links between the sides and the result. The UI is a modal window (`components/merge_tool.py`) with a conflict list (`conflict_list.py`).

## Terminal and agents

`terminal/pty.py` wraps pywinpty. `terminal/manager.py` keeps a registry of sessions with a ring buffer of output, so a tab can be reattached. `terminal/agents.py` is the agent registry (`claude`, `codex`). Adding an agent is one registry entry. Agents are started in a real terminal, and the app never types into the terminal on its own.

The `chat/` package runs the Chat tab. `chat/backend.py` wraps `ClaudeSDKClient` and always uses the user's own `claude`. `chat/session.py` (`ChatSession`) keeps the conversation, turns SDK messages into items through `chat/convert.py`, and turns permission requests into items that only the user can answer. Chat history is stored by `chat/store.py`. `chat/trust.py` decides whether project settings of Claude Code are loaded, and `chat/permissions.py` edits the `allow` permission rules in Claude Code settings files. Chat runs only for Windows projects.

## GitHub

`github/http.py` is the only place for GitHub sign-in and API calls. It allows only github.com and api.github.com, without redirects. `account.py` is the facade: an in-app token is used with the REST API (`api.py`), otherwise the `gh` CLI (`gh.py`). `oauth.py` implements the device flow. `token_store.py` keeps the token in Windows Credential Manager through `keyring`. `access.py` keeps API access and Git access as separate statuses. `links.py` builds github.com addresses from remotes without network calls.

## Window and process model

The pywebview window runs in a subprocess. Code that must run there (`close_guard.py`, `title_bar.py`, `new_window.py`, `os_notice.py`) is installed by `window_process.py`. The page talks to it through the pywebview API and `assets/windows.js`. The splash image (`splash.py`) is shown before the heavy imports. A second launch only brings the first window to the front (`single_instance.py`).

## Updates

In the source tree, `_studio/update.py` is a stub that does nothing. Release builds replace it with an updater. At startup and every 24 hours it reads the latest release of the releases repository on GitHub, checks its Ed25519 signature and the SHA-256 of the installer, and lets the user install now or at the next start. The check can be turned off in the settings.

## Tests

`tests/` holds one `test_<module>.py` per logic module and `test_ui_<screen>.py` for UI. `conftest.py` provides fixtures such as a temporary Git repository and a bare remote. Tests use fake runners and a replaceable chat backend factory, so they never call real remotes, accounts or `claude`.