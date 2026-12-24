# Contributing

Thanks for your interest in AgenticWorkspace.

Please read the [Code of Conduct](CODE_OF_CONDUCT.md) first. Report security problems as described in the [Security Policy](SECURITY.md), not in public issues.

## Set up

You need:

- Windows
- Python 3.11 or newer (CI uses 3.12)
- Git on your `PATH`, because many tests create temporary repositories
- Optional: Node.js, without which some JavaScript tests are skipped

```
python -m pip install -e .[dev]
python -m agenticworkspace
```

To keep your development data apart from an installed copy, run with `--data-dir` and a folder of your choice. Note that only one instance of the app runs at a time.

Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) before a larger change.

## Before you open a pull request

Run these from the repository root:

```
python -m ruff check .
python -m pytest -q
python -m agenticworkspace --smoke
```

All three must pass. CI runs them on Windows.

Add or update tests for what you change. Tests must not touch the real Windows registry, real remotes or real accounts, and must not start the real `claude`. Use temporary repositories and the fakes in `tests/`.

## Code style

- Ruff enforces the rules in `pyproject.toml` (line length 120).
- File names, identifiers, comments and docstrings are in English.
- UI text goes through `i18n.t`. Add each new key to both `locales/en.json` and `locales/sl.json`.
- Services (`projects/`, `git/`, `merge/`, `terminal/`, `github/`, `chat/`) must not import `nicegui`.
- Do not block the UI; use `await run.io_bound(...)`.
- Run external commands as argument lists, never through a shell.
- Do not add `reset --hard`, `clean` or force push. Dangerous Git actions need an explicit user click.
- Keep credentials out of code, settings, logs and tests.
- Database changes must be additive.
- Do not add `npm` or JavaScript bundles.
- Do not edit `src/agenticworkspace/_studio/` or `src/agenticworkspace/identity.py`.

## Pull requests

- Keep each pull request to one change.
- Say what changed, why, and how you checked it, using the pull request template.
- Say what you could not verify, for example behavior in WSL.

## Reporting bugs and requesting features

Open an issue using one of the templates. For a bug, include:

- what you did and what you expected
- what happened instead
- the app version, if you know it, and your Windows version
- whether the project runs in Windows or WSL

Do not paste tokens, passwords or private repository contents into an issue.

## Contributor License Agreement

By submitting a pull request to this project, you agree that:

1. You wrote the contribution yourself, or you have the right to submit it under these terms.
2. Your contribution is licensed to the project under the project's license (GNU GPL v3).
3. You also grant Danilo Jezernik a perpetual, worldwide, non-exclusive, royalty-free, irrevocable license to use, modify,
   sublicense and distribute your contribution under other terms, including commercial licenses.
4. You keep the copyright to your contribution.

Confirm this by ticking the checkbox in the pull request template.
