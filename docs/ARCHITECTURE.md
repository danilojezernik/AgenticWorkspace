# Architecture

AgenticWorkspace is a Windows desktop app written in Python. NiceGUI renders the interface from a local server, and pywebview shows it in a native window. There is no separate backend. Modules call each other directly, and data is kept in SQLite (`data.sqlite`) in `%APPDATA%\agentic-workspace`.

## Layers

```
ui/                                           screens: display and events
projects/ git/ merge/ terminal/ github/ chat/ services
core/                                         processes, environments, files, tools
db, models, settings                          storage
```

## Principles

1. **The UI does not block.** Disk, process and network work runs through `run.io_bound` or in background tasks and threads.
2. **No shell.** External commands are argument lists run with `shell=False`.
3. **Real state.** Git, conflict and process state come from Git or the OS. The database holds settings, projects, and session and chat data.
4. **Project isolation.** Services receive a `ProjectContext` (folder and environment).
5. **Explicit dangerous actions.** Commit, push and merge run only on a user action. The app has no force push.

## Where things are

All paths are under `src/agenticworkspace/`.

| Path | Content |
|---|---|
| `__main__.py`, `app.py` | Entry point, startup, window, app timers, `--smoke` |
| `splash.py`, `single_instance.py`, `launch.py` | Splash image, one running instance, folder given on the command line |
| `window_process.py`, `close_guard.py`, `title_bar.py`, `new_window.py`, `os_notice.py` | Code that runs in the window subprocess |
| `core/proc.py` | Process runner and credential masking |
| `core/env.py` | Windows and WSL environments |
| `core/textio.py`, `core/sqlitedb.py` | Text files, read-only SQLite viewer |
| `projects/` | Projects, file tree, file operations, parallel tasks, file watcher |
| `terminal/` | PTY wrapper, session manager, agent registry, agent status |
| `chat/` | Chat tab: SDK backend, session, history, trust, permissions |
| `git/`, `merge/`, `github/` | Git operations, merge model, GitHub access |
| `ui/`, `ui/components/`, `ui/workspace/` | Screens and widgets |
| `db.py`, `models.py`, `migrations.py`, `settings.py` | Storage and settings |
| `events.py` | Publish/subscribe between services and screens |
| `i18n.py`, `locales/` | Slovenian and English text |

## Screens

| Route | Module | Content |
|---|---|---|
| `/` | `ui/start.py` | Open, create or clone a project; recent projects; GitHub; environment status |
| `/tools` | `ui/tools.py` | Detected tools per environment (read-only) |
| `/work` | `ui/workspace/` | Main window |
| dialog | `ui/settings.py` | Settings |
| `/preview/{token}/{path}` | `ui/preview.py` | Project files for the HTML preview tab |

The main window has project tabs in the top bar, a left panel, a center area split into tab groups, a changes panel on the right and a bottom panel for terminals, messages, Git operations and processes. `ui/components/layout.py` manages the panels; `group_tree.py` and `editor_groups.py` manage the split center. Switching projects rebuilds the page, so state that must survive (terminal and chat sessions, open projects, drafts) lives outside it.

## Data flow

1. A screen reacts to a user event and calls a service with a `ProjectContext`.
2. The service runs tools such as Git through `core/proc.py`. `core/env.py` wraps the command for Windows or WSL. For WSL, a fixed `wsl.exe` script receives the arguments in environment variables, so user strings are not part of the script.
3. Output is parsed, for Git from machine formats such as `status --porcelain=v2 -z`, and returned as data objects.
4. Changes are announced through `events.py` (for example `git.changed`, `project.files_changed`, `session.state`, `chat.changed`). Screens subscribe and redraw.
5. `projects/watcher.py` watches project files with `watchfiles`, with polling as a fallback.

## Storage

Tables are defined in `models.py`, including `Setting`, `Project`, `ProjectSetting`, `SessionRecord`, `ConflictSeen`, `ParallelTask`, `ChatRecord` and `PromptHistory`. The schema is additive: missing columns are added at startup. `migrations.py` moves data from older app versions.

- The GitHub token entered or obtained in the app is kept in Windows Credential Manager, not in the database.
- Terminal output is not stored in the database.
- Chat history, including shortened tool results, and sent prompts are stored. Closing a chat tab deletes its record; prompt history stays until you clear it.
- Sessions still marked as running at startup are marked as interrupted.

## Git and the merge tool

`git/runner.py` builds Git commands for the project environment with terminal prompts disabled. `git/errors.py` classifies failures and masks credentials. Selected changes are committed through a temporary index (`git/commit.py`). Merge preview uses `git merge-tree` and needs Git 2.38 or newer.

Conflicts are read from the index stages (`git/conflicts.py`). `merge/markers.py` parses conflict markers, `merge/auto.py` handles simple conflicts, `merge/session.py` holds the edit state with undo and redo, and `merge/view.py` computes the links between the sides and the result. The window is `ui/components/merge_tool.py`.

Parallel tasks (`projects/tasks.py`) are Git worktrees created in a `{repository}.tasks` folder next to the repository.

## Terminals and agents

`terminal/pty.py` wraps pywinpty (ConPTY). `terminal/manager.py` keeps the sessions and buffers their output so a view can be attached again. `terminal/agents.py` registers the agents (`claude`, `codex`).

The Chat tab uses `claude-agent-sdk` with the user's own `claude` executable (`chat/backend.py`). `chat/session.py` turns SDK messages into conversation items and permission requests into cards. In the "all permissions" mode, which the user selects, tool requests are approved without asking; questions and plan approval still wait for the user. `chat/trust.py` decides whether a folder's Claude Code project settings are loaded. `chat/permissions.py` edits the `allow` rules in Claude Code settings files.

## GitHub

`github/account.py` uses the in-app token with the REST API, or the `gh` CLI. `oauth.py` implements the device flow, `http.py` limits the app's own requests to github.com and api.github.com, and `token_store.py` stores the token through `keyring`.

## Local server

The app's server rejects requests whose `Host` header is not a local name (`app.py`). The HTML preview is served with a per-tab token and a sandbox content security policy, and refuses paths outside the project, inside `.git`, and `.env`, `*.pem` and `*.crt` files.

## Updates

In the source tree, `_studio/update.py` does nothing.

## Tests

Tests are in `tests/`. `conftest.py` provides a temporary data folder, fakes for processes, registry, token storage and the chat backend, and fixtures for temporary Git repositories.