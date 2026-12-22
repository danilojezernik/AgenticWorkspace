"""Running external commands WITHOUT a shell: `argv` is always a list, user input is a single argument."""
from __future__ import annotations

import contextlib
import logging
import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Protocol

from agenticworkspace import paths

CODE_MISSING = 127          # the tool does not exist (or the folder does not exist)
CODE_TIMEOUT = -1
CODE_LAUNCH = 126          # did not start (OSError, e.g. WinError 6), the shell does not run it, or no folder in WSL
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
# up to the LAST `@` before the path: a password may contain `@` (see the redact test cases in test_git_oplog.py)
_URL_CREDENTIALS = re.compile(r"(\w+://)[^/\s]*@")
_REDACT: tuple[tuple[re.Pattern[str], str], ...] = (
    # tokens with a known prefix: GitHub, GitLab, Slack, Anthropic/OpenAI, AWS, npm, JWT
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,})"), "***"),
    (re.compile(r"\bgl(?:pat|dt|rt|ptt|cbt|oas)-[A-Za-z0-9_-]{8,}"), "***"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{8,}"), "***"),
    (re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{16,}"), "***"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "***"),
    (re.compile(r"\bnpm_[A-Za-z0-9]{20,}"), "***"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+"), "***"),
    # headers (also in JSON: "Authorization": "…"): everything up to the end of the line is masked
    (re.compile(r"(?i)\b(authorization|proxy-authorization|private-token|x-api-key|cookie|set-cookie)"
                r"([\"']?\s*:\s*)[^\r\n]+"), r"\1\2***"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer ***"),
    # key=value / "key": "value" (--password=x, http.password=x, GITHUB_TOKEN=x, ?token=x)
    (re.compile(r"(?i)((?<![A-Za-z0-9])(?:password|passwd|pwd|token|access_token|private_token|api_key|apikey"
                r"|secret|client_secret)[\"']?\s*[=:]\s*[\"']?)[^\"'&\s;,}]+"), r"\1***"),
)


@dataclass(frozen=True)
class Result:
    """Result of an external command: exit code, raw stdout/stderr and whether it timed out."""
    argv: list[str]
    code: int
    stdout: bytes = b""
    stderr: bytes = b""
    timed_out: bool = False

    def text(self) -> str:
        return self.stdout.decode("utf-8", errors="replace")

    def error_text(self) -> str:
        return self.stderr.decode("utf-8", errors="replace")


class Runner(Protocol):
    """Command runner (replaceable in tests): `run` waits for the end, `stream` emits lines as they come."""
    def run(self, argv: list[str], *, cwd: str | None = None, env: dict[str, str] | None = None,
            stdin: bytes | None = None, timeout: float = 60) -> Result: ...

    def stream(self, argv: list[str], *, cwd: str | None = None, env: dict[str, str] | None = None,
               on_line: Callable[[str], None], timeout: float | None = None) -> Result: ...


# --- log: command and exit code; never stdin, environment or credentials in URLs -------------------------------------

_log = logging.getLogger("agenticworkspace.proc")
_log.propagate = False
_log.setLevel(logging.INFO)
_handler: tuple[Path, RotatingFileHandler] | None = None


def redact(text: str) -> str:
    """Masks credentials: user/password in URLs, known tokens, Authorization/Cookie headers, `token=…`."""
    if not text:
        return ""
    out = _URL_CREDENTIALS.sub(r"\1***@", text)
    for pattern, repl in _REDACT:
        out = pattern.sub(repl, out)
    return out


def _logger() -> logging.Logger:
    global _handler
    target = paths.data_dir() / "app.log"
    if _handler is None or _handler[0] != target:
        close_log()
        handler = RotatingFileHandler(target, maxBytes=1_000_000, backupCount=3, encoding="utf-8", delay=True)
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        _log.addHandler(handler)
        _handler = (target, handler)
    return _log


def close_log() -> None:
    """Releases the log file (tests, another data folder)."""
    global _handler
    if _handler is not None:
        _log.removeHandler(_handler[1])
        _handler[1].close()
        _handler = None


def _record(argv: list[str], code: int) -> None:
    with contextlib.suppress(OSError):      # the log is optional
        _logger().info("%s -> %s", redact(" ".join(argv)), code)


def _full_env(extra: dict[str, str] | None) -> dict[str, str] | None:
    if not extra:
        return None
    merged = dict(os.environ)
    merged.update(extra)
    return merged


class SystemRunner:
    """The real `subprocess`; `env` are EXTRA variables (added to the process environment).

    The child never inherits the application's standard input (`DEVNULL` when there is no input): a windowed application
    has none, and after a closed ConPTY terminal an invalid handle remains, which would make every launch fail with
    "[WinError 6] The handle is invalid". So commands also never wait for console input."""

    def run(self, argv: list[str], *, cwd: str | None = None, env: dict[str, str] | None = None,
            stdin: bytes | None = None, timeout: float = 60) -> Result:
        feed: dict[str, object] = {"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}
        try:
            done = subprocess.run(argv, cwd=cwd, env=_full_env(env), capture_output=True, timeout=timeout,
                                  shell=False, creationflags=_NO_WINDOW, **feed)
        except subprocess.TimeoutExpired as exc:
            result = Result(argv, CODE_TIMEOUT, exc.stdout or b"", exc.stderr or b"", timed_out=True)
        except (FileNotFoundError, NotADirectoryError) as exc:
            result = Result(argv, CODE_MISSING, b"", str(exc).encode("utf-8", errors="replace"))
        except OSError as exc:
            result = Result(argv, CODE_LAUNCH, b"", str(exc).encode("utf-8", errors="replace"))
        else:
            result = Result(argv, done.returncode, done.stdout, done.stderr)
        _record(argv, result.code)
        return result

    def stream(self, argv: list[str], *, cwd: str | None = None, env: dict[str, str] | None = None,
               on_line: Callable[[str], None], timeout: float | None = None) -> Result:
        """Output (stdout + stderr) line by line; `\\r` (Git progress) counts as a line end."""
        try:
            proc = subprocess.Popen(argv, cwd=cwd, env=_full_env(env), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, shell=False,
                                    creationflags=_NO_WINDOW)
        except OSError as exc:
            code = CODE_MISSING if isinstance(exc, FileNotFoundError | NotADirectoryError) else CODE_LAUNCH
            result = Result(argv, code, b"", str(exc).encode("utf-8", errors="replace"))
            _record(argv, result.code)
            return result
        timed_out = threading.Event()

        def _kill() -> None:
            timed_out.set()
            proc.kill()

        timer = threading.Timer(timeout, _kill) if timeout else None
        if timer:
            timer.start()
        collected = bytearray()
        pending = b""
        try:
            assert proc.stdout is not None
            while chunk := proc.stdout.read1(4096):
                collected += chunk
                pending += chunk
                *lines, pending = re.split(rb"[\r\n]+", pending)
                for line in lines:
                    if line:
                        on_line(line.decode("utf-8", errors="replace"))
            if pending:
                on_line(pending.decode("utf-8", errors="replace"))
            proc.wait()
        finally:
            if timer:
                timer.cancel()
        result = Result(argv, CODE_TIMEOUT if timed_out.is_set() else proc.returncode, bytes(collected), b"",
                        timed_out=timed_out.is_set())
        _record(argv, result.code)
        return result


_runner: Runner | None = None


def get_runner() -> Runner:
    """The application's default Runner (tests replace it with `use`)."""
    return _runner if _runner is not None else SystemRunner()


def use(runner: Runner | None) -> None:
    global _runner
    _runner = runner
