# AgenticWorkspace

![AgenticWorkspace: a Claude Code session, Git changes and the merge tool](docs/images/agenticworkspace-3200x1800.png)

AgenticWorkspace is a Windows desktop app for working on software projects with AI coding agents. It has a compact, IDE-style layout. It runs as one local process, with no backend and no website. Its data is stored locally in SQLite.

It is for developers on Windows 10/11 who use Claude Code or Codex. They can run the agents next to the project files, a real terminal, Git and GitHub, and a visual merge-conflict tool, all in one window.

Windows is the only supported platform. Projects can live in Windows or in WSL. For WSL projects, the terminal, Git and agents run inside the selected distribution.

## Main features

- **Projects.** Open a local folder, create a new project, or clone a repository. Several projects can be open at once as tabs. Terminal and agent sessions of other projects keep running when you switch.
- **File tree and editor.** Lazy file tree with Git status marks and colored file icons. The editor has syntax highlighting, `.editorconfig` indentation, and syntax checks for JSON, YAML and TOML. If a file changes outside the app, the app warns you and never overwrites it silently. The center area can be split into tab groups.
- **Viewers.** Image preview, SVG as code and image, HTML page preview in a sandboxed tab, and a read-only SQLite database viewer with a table list, rows, schema and a read-only query tab.
- **Terminal.** Real interactive terminals (ConPTY) with PowerShell, pwsh, cmd or WSL. Sessions can be moved between the center area and the bottom panel without restarting.
- **AI agents.** Claude Code and Codex run in terminal tabs. For Windows projects there is also a **Chat** tab. It talks to your local `claude` through the Claude Agent SDK and shows permission requests and questions in the conversation. The app never approves a request on its own.
- **Parallel tasks.** Each task gets its own Git branch and worktree, so several agents can work on one repository without mixing changes.
- **Git.** Status, diffs, stage/unstage, commit of selected changes only, branches, fetch, pull, push, merge with a conflict preview, cherry-pick, revert, rebase, and a history view with a branch graph. The app never uses force push, `reset --hard` or `clean`. Git commands run without a shell.
- **Merge tool.** A three-pane editor for text conflicts (left side, editable result, right side) with links between panes. It also handles other conflict kinds, such as modified vs. deleted and binary files. Saving a result, marking it resolved in Git, and finishing the operation are separate steps that you trigger.
- **GitHub.** Sign in with OAuth device flow, a personal token, or the optional `gh` CLI. Tokens are stored in Windows Credential Manager. You can list and clone repositories, and open a branch, pull requests or Actions on github.com.
- **Settings.** A modal settings window with search. Each setting shows its scope (application, project or environment) and the default value.

## Screenshots

The main window: project files on the left, a Claude Code session in the center, Git changes on the right, and a terminal at the bottom.

![AgenticWorkspace main window](docs/images/main-window.png)

## Installation

Release builds are published at:

https://github.com/danilojezernik/agentic-workspace-desktop-izdaje/releases

Installed release builds check that page for a newer version at startup and once a day. You choose when to install it, and you can turn the check off with **Automatic updates** in the settings.

Tools used by the app are not installed by it. Git is required for the Git features. Claude Code, Codex and `gh` are optional. The Tools screen shows which ones were found.

## Build from source

Requirements: Windows and Python 3.11 or newer. CI uses Python 3.12.

```
python -m pip install -e .[dev]
```

Run the app:

```
python -m agenticworkspace
```

Run the startup self-check (also used in CI):

```
python -m agenticworkspace --smoke
```

The `build` extra (`python -m pip install -e .[build]`) adds PyInstaller for packaging.

## Tests and checks

```
python -m ruff check .
python -m pytest -q
python -m agenticworkspace --smoke
```

CI runs the install command above and these three checks on `windows-latest`. See `.github/workflows/ci.yml`.

## Configuration

The interface is available in English and Slovenian. It follows the Windows display language, and you can change it in the settings.

The app does not read `.env` files. The only environment variable you may want to set is `AW_GITHUB_CLIENT_ID`, the public client ID of an OAuth app used for browser sign-in. It is listed in `.env.template`. If it is empty, browser sign-in is not offered. You can still use a personal token or `gh`.

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): architecture and code layout
- [AGENTS.md](AGENTS.md): notes for AI agents working on this code
- [CONTRIBUTING.md](CONTRIBUTING.md): how to contribute
- [SECURITY.md](SECURITY.md): reporting vulnerabilities
- [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)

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
