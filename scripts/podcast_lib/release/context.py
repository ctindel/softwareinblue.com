"""Everything the release steps do to the outside world goes through Context,
so tests can replace it. `real_context` wires the real implementations."""
from __future__ import annotations

import os
import shlex
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .. import calendar_lookup
from ..config import ARTIFACTS_BASE
from .private import open_private, private_dir
from ..secrets_env import subprocess_env
from .state import REPO_ROOT


@dataclass(frozen=True)
class RunResult:
    rc: int
    stdout: str
    stderr: str


@dataclass
class Context:
    episode: int
    repo: Path
    log_dir: Path
    now: Callable[[], datetime]
    http_get: Callable[[str], tuple[int, str]]
    run: Callable[[list[str]], RunResult]
    # spawn(argv, log, env) starts a detached process, returns its pid, and arranges
    # for the exit code to be written to log.with_suffix(".rc"). `env` holds extra
    # environment variables for the child only (secrets go here, never into argv).
    spawn: Callable[[list[str], Path, Optional[dict[str, str]]], int]
    pid_alive: Callable[[int], bool]
    grants_dir: Optional[Path] = None  # None = ~/.cache/sib-release (per user, outside the repo)
    # Read-only calendar lookup (calendar_lookup.CalendarRunner). None = not configured: intake says so and asks.
    # Only real_context wires the real gws runner, so a test can never reach a real calendar by accident.
    calendar_runner: Optional[Callable[[list[str]], Any]] = None
    # Where `release lookup-recorded-on` stores its result (0700 dir, 0600 file, outside the repo). None = no cache:
    # the explicit lookup refuses. Only real_context sets the real directory, so tests never touch the home dir.
    calendar_cache_dir: Optional[Path] = None
    # `advance --keep-page-body`: the site step keeps an existing episode page body that differs from the template
    # render (the owner chose it); without it the step refuses.
    keep_page_body: bool = False


MAX_HTTP_BYTES = 10 * 1024 * 1024
RUN_TIMEOUT_S = 120


def _http_get(url: str) -> tuple[int, str]:
    """(status, body). A transport error or a body over MAX_HTTP_BYTES is 599 with no body."""
    req = urllib.request.Request(url, headers={"User-Agent": "sib-release/1", "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read(MAX_HTTP_BYTES + 1)
            if len(raw) > MAX_HTTP_BYTES:
                return 599, ""
            return r.status, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except (urllib.error.URLError, TimeoutError, OSError):
        return 599, ""


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def run_command(argv: list[str], cwd: Path, timeout: int = RUN_TIMEOUT_S) -> RunResult:
    """Run a command; a missing binary or a hang is a result (127 / 124), never an exception."""
    try:
        p = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           env=subprocess_env())
    except subprocess.TimeoutExpired:
        return RunResult(124, "", f"{argv[0]}: timed out after {timeout}s")
    except OSError as e:
        return RunResult(127, "", f"{argv[0]}: {e.strerror or e}")
    return RunResult(p.returncode, p.stdout, p.stderr)


def secret_path(ctx: "Context", name: str) -> Path:
    return ctx.log_dir / "secrets" / name


def write_secret(ctx: "Context", name: str, value: str) -> None:
    """One-time secrets (e.g. a 2FA code) live in a 0600 file outside the repo, never in state or argv."""
    path = secret_path(ctx, name)
    private_dir(path.parent)
    fd = open_private(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    with os.fdopen(fd, "w") as f:
        f.write(value)


def read_secret(ctx: "Context", name: str) -> Optional[str]:
    path = secret_path(ctx, name)
    if not path.exists() and not path.is_symlink():
        return None
    with os.fdopen(open_private(path, os.O_RDONLY)) as f:
        return f.read().strip() or None


def clear_secret(ctx: "Context", name: str) -> None:
    secret_path(ctx, name).unlink(missing_ok=True)


def real_context(episode: int, repo: Path = REPO_ROOT) -> Context:
    def run(argv: list[str]) -> RunResult:
        return run_command(argv, repo)

    def spawn(argv: list[str], log: Path, env: Optional[dict[str, str]] = None) -> int:
        private_dir(log.parent)
        rc_file = log.with_suffix(".rc")
        rc_file.unlink(missing_ok=True)
        if log.exists():  # fresh log per attempt, so a stale prompt is never read as current
            os.replace(log, log.with_name(log.name + ".prev"))
        script = f"umask 077; {shlex.join(argv)}; echo $? > {shlex.quote(str(rc_file))}"
        fd = open_private(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        with os.fdopen(fd, "wb") as out:
            p = subprocess.Popen(["/bin/sh", "-c", script], cwd=repo, stdout=out,
                                 stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                 start_new_session=True, env=subprocess_env(env))
        return p.pid

    return Context(
        episode=episode, repo=repo,
        # Not under ARTIFACTS_BASE/Episode<N>/: config.latest_run_dir() takes the
        # last directory there as the newest transcribe run.
        log_dir=ARTIFACTS_BASE.parent / "release" / f"Episode{episode}",
        now=lambda: datetime.now(timezone.utc),
        http_get=_http_get, run=run, spawn=spawn, pid_alive=_pid_alive,
        calendar_runner=calendar_lookup.gws_runner(),
        calendar_cache_dir=Path("~/.config/sib-release").expanduser(),
    )
