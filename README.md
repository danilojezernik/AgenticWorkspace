# AgenticWorkspace

AgenticWorkspace is a Windows desktop app for working on code projects with AI coding agents. It puts Claude Code and Codex next to a file tree, an editor, real terminals, Git, GitHub and a visual merge tool in one compact, IDE-style window.

It is meant for developers who work with coding agents in local Git repositories and want to review what changed, commit it and resolve conflicts in the same place.

![AgenticWorkspace overview: an agent at work and the Merge Tool](docs/images/agenticworkspace-3200x1800.png)

![Main window with the file tree, a Claude Code session, the Changes panel and a terminal](docs/images/main-window.png)

## Features

**Agents**

- Run Claude Code or Codex in a real terminal.
- Use the Chat tab to talk to your local Claude Code through the Claude Agent SDK, with Markdown answers, tool calls, permission requests, model and effort selection and context usage.
- See when an agent is waiting for you or has finished, including a Windows notification when the window is not in front.
- Start a parallel task: a new branch in a separate Git worktree with its own agent or terminal session.

**Projects and files**

- Open, create or clone projects and keep several open as tabs.
- Browse the file tree, search files and text, and edit with syntax highlighting.
- Split the center area into tab groups.
- Preview images, SVG and HTML pages, and browse SQLite databases read-only.

**Git and GitHub**

- Review staged, unstaged and untracked changes with diffs.
- Commit selected files, manage branches, fetch, pull and push.
- Browse history with a branch graph, and cherry-pick, revert or rebase.
- Preview a merge for conflicts before running it.
- Sign in to GitHub, list your repositories and clone them.

**Merge tool**

- Resolve conflicts in a three-pane view: one side, the result, the other side.
- Take either side or both, edit the result by hand, undo and redo.
- Handle modify/delete and binary conflicts.
- Mark files resolved and continue or abort the merge, rebase or cherry-pick.

**Terminal and appearance**

- Multiple PowerShell, cmd or WSL terminals.
- Light and dark themes.
- Interface in English and Slovenian.

## Requirements

- Windows 10 or 11, with the Microsoft Edge WebView2 Runtime for the app window.
- Git, for the Git features.
- Claude Code and/or Codex, installed and signed in, to use the agents.
- Optional: WSL, for projects that run inside a Linux distribution. The Chat tab is available only for Windows projects.
- Optional: the GitHub CLI (`gh`), as one way to connect to GitHub.

Other operating systems are not supported.

## Install

Releases are published at https://github.com/danilojezernik/agentic-workspace-desktop-izdaje/releases.

## Run from source

You need Python 3.11 or newer.

```
git clone https://github.com/danilojezernik/AgenticWorkspace
cd AgenticWorkspace
python -m pip install -e .[dev]
python -m agenticworkspace
```

You can pass a project folder as an argument to open it. Use `--data-dir` to keep the app data somewhere other than the default `%APPDATA%\agentic-workspace`.

### GitHub sign-in

You can sign in with a personal access token or through `gh`. Browser sign-in (OAuth device flow) also needs the Client ID of an OAuth app, set in Settings or in the `AW_GITHUB_CLIENT_ID` environment variable. The app does not read `.env` files; see `.env.template`.

## Tests and checks

```
python -m ruff check .
python -m pytest -q
python -m agenticworkspace --smoke
```

`--smoke` starts the app without a window, requests the start page and exits. Some JavaScript tests are skipped when Node.js is not installed.

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Contributing](CONTRIBUTING.md)
- [Security policy](SECURITY.md)
- [Code of conduct](CODE_OF_CONDUCT.md)
- [Third-party notices](THIRD_PARTY_NOTICES.md)

## License

This project is licensed under the GNU GPL v3 license (GPL-3.0-only) — see [LICENSE](LICENSE).

```text
AgenticWorkspace
Copyright (C) 2026 Danilo Jezernik

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, version 3 of the License.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.
```
