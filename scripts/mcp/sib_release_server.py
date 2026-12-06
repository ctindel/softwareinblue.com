#!/usr/bin/env python3
"""Read-only MCP surface for the SIB release engine, for Maggie (a container agent).

Two tools and nothing else:

  release_status(episode)         steps (name, status, link), needs_user keys, wake_in, exit
  release_intake(episode, scope)  the intake checklist as key and state only

WHY READ-ONLY IS BY ENUMERATION. The release CLI can approve things: go_* items, confirm items, one-time tokens,
retries and overrides. This process never builds an argv for any of that. Every subprocess argv is built here
from a validated int (0..999) and a fixed enum, and `_assert_read_only` refuses anything that is not `status` or
`intake` with --json. Maggie can never self-approve: no tool mints tokens, answers go_* items or edits grants.

NEVER A STALE PASS. A failure (state lock busy, engine error, timeout, unreadable or inconsistent output) is
returned as {status, broken_link, since, retry_after_s}, never as data. There is no cache, so there is no earlier
result to replay.

EGRESS. Every string returned passes through `egressed`, a tree walker, which removes this server's own token,
any Bearer value, and anything the release redact rules recognise. A new field added to a result cannot skip it.

TRANSPORT. HTTP MCP on SIB_RELEASE_BIND (an IP literal, default 127.0.0.1; bind the Mac's Tailscale IP to reach it
from the container). Bearer auth with SIB_RELEASE_MCP_TOKEN (at least 24 URL-safe characters; the server refuses to
start without one). The auth middleware is plain ASGI, so it is testable without the `mcp` package. Only
`build_fastmcp` and `serve` need `mcp` and `uvicorn`.
"""
from __future__ import annotations

import functools
import hmac
import ipaddress
import json
import math
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from scripts.podcast_lib.release.redact import redact

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_MODULE = "scripts.podcast_lib.release"
READ_COMMANDS = ("status", "intake")
EPISODE_MIN, EPISODE_MAX = 0, 999
# `intake --scope clips` already includes every release-scope item, so the default 'all' asks for that one call.
INTAKE_SCOPES = {"release": "release", "clips": "clips", "all": "clips"}

TOKEN_ENV = "SIB_RELEASE_MCP_TOKEN"  # secret-guard: allow (the name of an env var, not a secret)
BIND_ENV = "SIB_RELEASE_BIND"
PORT_ENV = "SIB_RELEASE_PORT"
DEFAULT_BIND = "127.0.0.1"
DEFAULT_PORT = 8851
MIN_TOKEN_CHARS = 24  # secret-guard: allow (a length, not a secret)
ENV_ALLOW = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "USER", "LOGNAME")
CLI_TIMEOUT_S = 60
RETRY_AFTER_S = 60
BUSY_EXIT = 3  # the release CLI: another command holds the episode's state lock
GRANTS_PREFIX = "grants:"  # the release CLI's first word on stderr when the grants store is unusable

# Defence in depth: the argv builders above never produce these, and `_assert_read_only` refuses them anyway.
FORBIDDEN_ARGV = frozenset({"--go", "--token", "--confirm-token", "--token-stdin", "--confirm-token-stdin", "answer",
                            "set", "mark", "retry", "--force", "--for", "--accept-drift", "retro-abandon", "advance",
                            "init"})

STEP_STATUSES = frozenset({"pending", "running", "waiting", "blocked", "blocked_on_user", "done", "failed"})
INTAKE_STATES = frozenset({"missing", "invalid", "task"})  # an open intake row; `ok` rows are listed by key only
_STEP_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_KEY = re.compile(r"[a-z][a-z0-9_]{0,63}")
_LINK = re.compile(r"https://[A-Za-z0-9._~:/?#@!$&'()*+,;=%-]{1,280}")
_TOKEN = re.compile(r"[A-Za-z0-9._~-]{24,512}")  # URL-safe: it travels in a header and is compared byte for byte
_BEARER = re.compile(r"(?i)\bbearer\s+\S+")


class Unavailable(Exception):
    """A failure the caller must see as a shape. Raised inside a tool, turned into the shape by `_guarded`."""

    def __init__(self, status: str, broken_link: Optional[str] = None, retry_after_s: Optional[int] = None) -> None:
        super().__init__(status)
        self.status = status
        self.broken_link = broken_link
        self.retry_after_s = retry_after_s


@dataclass(frozen=True)
class CliResult:
    rc: int
    stdout: str
    stderr: str


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


clock: Callable[[], datetime] = _utcnow  # replaced in tests


# ---------------------------------------------------------------------------------------------------------------
# Egress: every string that leaves this process is scrubbed by the tree walker below.
# ---------------------------------------------------------------------------------------------------------------

def _scrub(text: str) -> str:
    """Remove this server's token (read from the environment at call time), any Bearer value, and redact-rule matches."""
    token = os.environ.get(TOKEN_ENV, "")
    if token:
        text = text.replace(token, "<redacted>")
    return redact(_BEARER.sub("Bearer <redacted>", text))


def scrub_tree(obj: Any) -> Any:
    """_scrub applied to every string in a result: keys, values and list items, at any depth."""
    if isinstance(obj, dict):
        return {(_scrub(k) if isinstance(k, str) else k): scrub_tree(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [scrub_tree(v) for v in obj]
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    return _scrub(str(obj))


def egressed(tool: Callable[..., dict]) -> Callable[..., dict]:
    """Wraps a tool so every value it returns goes through scrub_tree. A shaper that forgets a field cannot leak it."""
    @functools.wraps(tool)
    def wrapper(*args: Any, **kwargs: Any) -> dict:
        return scrub_tree(tool(*args, **kwargs))
    return wrapper


def _shape(exc: Unavailable) -> dict[str, Any]:
    """The failure shape. `since` is when this call observed the failure: the server keeps no history."""
    return {"status": exc.status, "broken_link": exc.broken_link, "since": clock().isoformat(),
            "retry_after_s": exc.retry_after_s}


def _guarded(tool: Callable[..., dict]) -> Callable[..., dict]:
    @functools.wraps(tool)
    def wrapper(*args: Any, **kwargs: Any) -> dict:
        try:
            return tool(*args, **kwargs)
        except Unavailable as exc:
            return _shape(exc)
        except Exception:  # a bug must not reach the caller as data, and its text may hold a secret: no text is kept
            return _shape(Unavailable("error", "mac_server"))
    return wrapper


# ---------------------------------------------------------------------------------------------------------------
# The release CLI: fixed argv, no shell, closed stdin, allowlisted environment, bounded time.
# ---------------------------------------------------------------------------------------------------------------

def _child_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in ENV_ALLOW if k in os.environ}
    env["SIB_UNATTENDED"] = "1"  # the child is never a person at a terminal
    return env


def _spawn(argv: list[str]) -> CliResult:
    """The one place a process starts. Replaced in tests through `spawn_cli`."""
    try:
        done = subprocess.run(argv, cwd=str(REPO_ROOT), env=_child_env(), stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=CLI_TIMEOUT_S, shell=False, check=False)
    except subprocess.TimeoutExpired:
        raise Unavailable("unreachable", "engine", RETRY_AFTER_S) from None
    except OSError:
        raise Unavailable("unreachable", "mac_server", RETRY_AFTER_S) from None
    return CliResult(done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace"))


spawn_cli: Callable[[list[str]], CliResult] = _spawn  # replaced in tests


def _assert_read_only(argv: list[str]) -> None:
    if (argv[1:3] != ["-m", CLI_MODULE] or len(argv) < 5 or argv[3] not in READ_COMMANDS
            or argv[-1] != "--json" or FORBIDDEN_ARGV.intersection(argv)):
        raise RuntimeError("refusing a release command that is not a read")


def _status_argv(episode: int) -> list[str]:
    return [sys.executable, "-m", CLI_MODULE, "status", str(episode), "--json"]


def _intake_argv(episode: int, cli_scope: str) -> list[str]:
    return [sys.executable, "-m", CLI_MODULE, "intake", str(episode), "--scope", cli_scope, "--json"]


def _engine() -> Unavailable:
    return Unavailable("error", "engine")


def _run(argv: list[str], ok_rcs: tuple[int, ...]) -> tuple[int, Any]:
    """Run one read. Returns (exit code, parsed JSON) for an accepted code; raises Unavailable otherwise."""
    _assert_read_only(argv)
    result = spawn_cli(argv)
    if result.rc in ok_rcs:
        try:
            return result.rc, json.loads(result.stdout)
        except ValueError:
            raise _engine() from None
    if result.rc == BUSY_EXIT:
        raise Unavailable("busy", None, RETRY_AFTER_S)
    if result.rc == 2 and any(line.startswith(GRANTS_PREFIX) for line in result.stderr.splitlines()):
        raise Unavailable("error", "auth")
    raise _engine()


# ---------------------------------------------------------------------------------------------------------------
# Input validation and output shaping. Every value that reaches a result is checked against its shape first.
# ---------------------------------------------------------------------------------------------------------------

def _episode(value: Any) -> int:
    if type(value) is not int or not EPISODE_MIN <= value <= EPISODE_MAX:  # bool, float and str are not ints here
        raise Unavailable("error")
    return value


def _scope(value: Any) -> str:
    if type(value) is not str or value not in INTAKE_SCOPES:
        raise Unavailable("error")
    return INTAKE_SCOPES[value]


def _link(message: str) -> Optional[str]:
    found = _LINK.search(message)
    return found.group(0) if found else None


def _due(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise _engine()
    try:
        due = datetime.fromisoformat(value)
    except ValueError:
        raise _engine() from None
    return due if due.tzinfo else due.replace(tzinfo=timezone.utc)


def _steps(data: Any) -> list[dict[str, Any]]:
    """The step rows of `status --json`, checked. An empty list is refused: it would otherwise read as all done."""
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list) or not data["steps"]:
        raise _engine()
    rows = []
    for row in data["steps"]:
        if not isinstance(row, dict):
            raise _engine()
        name, status, message = row.get("step"), row.get("status"), row.get("message", "")
        if (not isinstance(name, str) or not _STEP_NAME.fullmatch(name) or not isinstance(status, str)
                or status not in STEP_STATUSES or not isinstance(message, str)):
            raise _engine()
        rows.append({"name": name, "status": status, "link": _link(message),
                     "due": _due(row.get("next_check_at"))})
    return rows


def _intake(data: Any, rc: int) -> tuple[list[dict[str, str]], list[str]]:
    """Open rows as {key, state} and ok keys, checked. Values (suggested, preview, error) are never read out."""
    if not isinstance(data, dict) or not isinstance(data.get("open"), list) or not isinstance(data.get("ok"), list):
        raise _engine()
    open_rows = []
    for row in data["open"]:
        if not isinstance(row, dict):
            raise _engine()
        key, state = row.get("key"), row.get("status")
        if (not isinstance(key, str) or not _KEY.fullmatch(key) or not isinstance(state, str)
                or state not in INTAKE_STATES):
            raise _engine()
        open_rows.append({"key": key, "state": state})
    ok_keys = []
    for key in data["ok"]:
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            raise _engine()
        ok_keys.append(key)
    if (rc == 0) != (not open_rows):  # exit 0 = nothing open, exit 5 = questions open: the two must agree
        raise _engine()
    return open_rows, ok_keys


def _wake_in(steps: list[dict[str, Any]], now: datetime) -> Optional[int]:
    waits = [max(0, math.ceil((s["due"] - now).total_seconds())) for s in steps
             if s["status"] in ("waiting", "running") and s["due"] is not None]
    return min(waits) if waits else None


def _exit_code(statuses: list[str], needs_user: list[str]) -> int:
    """The `advance` vocabulary: 1 failed, 5 needs the user, 4 blocked, 0 done, 3 not finished yet."""
    if "failed" in statuses:
        return 1
    if needs_user or "blocked_on_user" in statuses:
        return 5
    if "blocked" in statuses:
        return 4
    return 0 if all(s == "done" for s in statuses) else 3


# ---------------------------------------------------------------------------------------------------------------
# The two tools. Their signatures are the whole input surface: nothing else reaches argv.
# ---------------------------------------------------------------------------------------------------------------

@egressed
@_guarded
def release_status(episode: int) -> dict:
    """Where one episode's release stands: steps (name, status, link), keys the user must still answer, seconds
    until the next check (wake_in), and exit (0 done, 1 failed, 3 not finished, 4 blocked, 5 needs the user).

    Built from `status --json` and `intake --json` (release scope). Any failure is a shape with status
    unreachable, busy or error, never a result.
    """
    ep = _episode(episode)
    _, status_data = _run(_status_argv(ep), (0,))
    steps = _steps(status_data)
    intake_rc, intake_data = _run(_intake_argv(ep, "release"), (0, 5))
    open_rows, _ = _intake(intake_data, intake_rc)
    needs_user = [row["key"] for row in open_rows]
    return {
        "episode": ep,
        "steps": [{"name": s["name"], "status": s["status"], "link": s["link"]} for s in steps],
        "needs_user": needs_user,
        "wake_in": _wake_in(steps, clock()),
        "exit": _exit_code([s["status"] for s in steps], needs_user),
    }


@egressed
@_guarded
def release_intake(episode: int, scope: str = "all") -> dict:
    """The intake checklist for one episode as {key, state} rows (state: ok, missing, invalid or task).

    Values are never returned: a go_* row carries only its key and state, so a preview of what an approval would
    run stays with the person who approves it.
    """
    ep = _episode(episode)
    cli_scope = _scope(scope)
    rc, data = _run(_intake_argv(ep, cli_scope), (0, 5))
    open_rows, ok_keys = _intake(data, rc)
    rows = [{"key": row["key"], "state": row["state"]} for row in open_rows]
    rows += [{"key": key, "state": "ok"} for key in ok_keys]
    return {"rows": rows}


TOOLS: dict[str, Callable[..., dict]] = {"release_status": release_status, "release_intake": release_intake}


# ---------------------------------------------------------------------------------------------------------------
# Configuration, authentication and transport.
# ---------------------------------------------------------------------------------------------------------------

class ConfigError(RuntimeError):
    """Startup refused. The message names the setting, never its value."""


@dataclass(frozen=True)
class Config:
    token: str
    bind: str
    port: int


def load_config(env: Mapping[str, str]) -> Config:
    token = env.get(TOKEN_ENV, "")
    if not token:
        raise ConfigError(f"{TOKEN_ENV} is unset; refusing to start an unauthenticated server")
    if len(token) < MIN_TOKEN_CHARS:
        raise ConfigError(f"{TOKEN_ENV} must be at least {MIN_TOKEN_CHARS} characters; refusing to start")
    if not _TOKEN.fullmatch(token):
        raise ConfigError(f"{TOKEN_ENV} may use only letters, digits and . _ ~ - (it is sent in a header)")
    bind = env.get(BIND_ENV, DEFAULT_BIND)
    try:
        ipaddress.ip_address(bind)
    except ValueError:
        raise ConfigError(f"{BIND_ENV} must be an IP address literal, not a hostname or host:port") from None
    raw_port = env.get(PORT_ENV, str(DEFAULT_PORT))
    if not raw_port.isdigit() or not 1 <= int(raw_port) <= 65535:
        raise ConfigError(f"{PORT_ENV} must be a TCP port number")
    return Config(token=token, bind=bind, port=int(raw_port))


class BearerAuth:
    """Pure ASGI middleware. Passes a request only with exactly one `Authorization: Bearer <token>` header,
    compared in constant time. Lifespan events pass through so the MCP session manager can start."""

    def __init__(self, app: Any, token: str) -> None:
        if len(token) < MIN_TOKEN_CHARS or not _TOKEN.fullmatch(token):
            raise ConfigError(f"{TOKEN_ENV} is not acceptable; refusing to start")
        self._app = app
        self._expected = f"Bearer {token}".encode("ascii")

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
            return
        values = [v for k, v in (scope.get("headers") or []) if k.lower() == b"authorization"]
        if len(values) != 1 or not hmac.compare_digest(values[0], self._expected):
            await _reject(scope, send)
            return
        await self._app(scope, receive, send)


async def _reject(scope: dict, send: Any) -> None:
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    body = b'{"error":"unauthorized"}'
    await send({"type": "http.response.start", "status": 401,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                            (b"www-authenticate", b"Bearer")]})
    await send({"type": "http.response.body", "body": body})


def build_fastmcp() -> Any:
    """The FastMCP server with exactly TOOLS registered. Needs the `mcp` package."""
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP(name="sib-release")
    for name, tool in TOOLS.items():
        mcp.add_tool(tool, name=name)
    return mcp


def serve(env: Optional[Mapping[str, str]] = None) -> None:
    """Start the HTTP server. Raises ConfigError before anything is bound if the configuration is unsafe."""
    cfg = load_config(os.environ if env is None else env)
    mcp = build_fastmcp()
    from mcp.server.transport_security import TransportSecuritySettings

    mcp.settings.host = cfg.bind
    mcp.settings.port = cfg.port
    # DNS-rebinding protection with the one address this server is reached by.
    mcp.settings.transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[f"{cfg.bind}:{cfg.port}", cfg.bind],
        allowed_origins=[f"http://{cfg.bind}:{cfg.port}"],
    )
    import uvicorn

    app = BearerAuth(mcp.streamable_http_app(), cfg.token)
    uvicorn.run(app, host=cfg.bind, port=cfg.port, log_level="warning")  # no access log of request headers


def main() -> None:
    try:
        serve()
    except ConfigError as exc:
        raise SystemExit(f"sib-release-mcp: {exc}") from None


if __name__ == "__main__":
    main()
