# Contributing

Thanks for your interest in AgenticWorkspace. This guide covers how to set up, check and submit a change.

Please read [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) first. To report a security problem, follow [SECURITY.md](SECURITY.md). Do not open a public issue for it.

## Set up

You need Windows and Python 3.11 or newer. CI uses Python 3.12. Git must be on your `PATH`, because many tests create temporary Git repositories.

```
python -m pip install -e .[dev]
```

To run the app:

```
python -m agenticworkspace
```

Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) before a larger change.

## Before you open a pull request

Run these from the repository root. They are the same commands as in CI (`.github/workflows/ci.yml`).

```
python -m ruff check .
python -m pytest -q
python -m agenticworkspace --smoke
```

All three must pass. Add or update tests for what you change. Logic goes in `tests/test_<module>.py`, and UI goes in `tests/test_ui_<screen>.py`.

Tests must not touch the real Windows registry, real remotes or real accounts. They must not start the real `claude`. Use temporary repositories and the fakes in `tests/`.

## Code style

- Python 3.11+. Ruff enforces the rules in `pyproject.toml` (line length 120).
- Identifiers are in English.
- UI text goes through `i18n.t`. Add every new key to both `src/agenticworkspace/locales/sl.json` and `en.json`. `tests/test_i18n_guard.py` checks this.
- Keep layers separate. Services under `projects/`, `git/`, `merge/`, `terminal/`, `github/` and `chat/` must not import `nicegui`.
- Do not block the UI. Run disk, process and network work with `await run.io_bound(...)`.
- Run external commands as `list[str]` through `core.proc.run`, never through a shell.
- Do not add behavior that runs `reset --hard`, `clean` or force push. Dangerous Git actions must need an explicit user click.
- Do not put tokens, passwords or keys in code, settings, logs or tests. Mask credentials with `proc.redact`.
- Database changes must be additive: new columns must be nullable or have a `DEFAULT`.
- Do not add JavaScript bundles or `npm`.
- Do not edit `src/agenticworkspace/_studio/` or `src/agenticworkspace/identity.py`. They are maintained separately.

## Pull requests

- Keep a pull request focused on one change.
- Describe what changed and why, and how you checked it. Use the pull request template in `.github/pull_request_template.md`.
- Only Windows is supported. Say so if a change was verified only partly or not on every setup (for example WSL).

## Reporting bugs and requesting features

Open an issue with the templates in `.github/ISSUE_TEMPLATE/`. For a bug, include:

- what you did and what you expected
- what happened instead
- the app version, if you know it, and your Windows version
- whether the project is in Windows or WSL

Do not paste tokens, passwords or private repository contents into an issue.

## Contributor License Agreement

By submitting a pull request to this project, you agree that:

1. You wrote the contribution yourself, or you have the right to submit it under these terms.
2. Your contribution is licensed to the project under the project's license (GNU GPL v3).
3. You also grant Danilo Jezernik a perpetual, worldwide, non-exclusive, royalty-free, irrevocable license to use, modify,
   sublicense and distribute your contribution under other terms, including commercial licenses.
4. You keep the copyright to your contribution.

Confirm this by ticking the checkbox in the pull request template.
