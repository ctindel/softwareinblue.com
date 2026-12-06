#!/usr/bin/env python3
"""Read-only MCP surface for the SIB release engine, for Maggie (a container agent).

Two tools and nothing else:

  release_status(episode)         the steps of one episode, as `status --json` carries them
  release_intake(episode, scope)  the intake checklist as key and state only

WHAT THIS SERVER DOES NOT DERIVE. `status --json` carries only each step's name, group, status, message and
next_check_at. The engine's exit code, wake interval and needs-user list come from `advance --json`, which runs a
tick (it can publish). They are computed inside advance._report, which also writes state, so they cannot be
re-computed here. This server reports what the reads carry and nothing more.

ONE SNAPSHOT PER TOOL. release_status is one read of one file, so it cannot mix two moments of the episode. The
two tools are two reads: a caller that needs both steps and open questions reads both, and they may differ by an
engine tick between them.

BUSY IS DEFENSIVE. The real `status` and `intake` commands take no episode lock and never exit 3. The exit-3 branch
is kept only so an unexpected busy reply is reported as busy and never as data. A separate concurrency limit
(MAX_CONCURRENT) answers excess calls busy at once, so a looping caller cannot create unbounded processes.

NEVER A STALE PASS. A failure (engine error, timeout, unreadable or inconsistent output, oversized output) is
returned as {status, broken_link, since, retry_after_s}, never as data. There is no cache, so there is no earlier
result to replay.

WRITE AND APPROVAL SURFACE. Every subprocess argv is built here from a validated int (0..999) and a fixed enum.
`_assert_read_only` refuses any argv that is not `status` or `intake` with --json, and any argv containing a
release write or approval word. Maggie can never self-approve: no tool mints tokens, answers go_* items or edits
grants.

EGRESS. Every string returned passes `egressed`, a tree walker, which removes this server's own token, any Bearer
value, and anything the release redact rules recognise. Links keep scheme, host and path only.

TRANSPORT. HTTP MCP on SIB_RELEASE_BIND (an IP literal, default 127.0.0.1; an IPv6 literal is allowed and bracketed
in the Host allowlist). Bearer auth with SIB_RELEASE_MCP_TOKEN (at least 24 URL-safe characters; the server refuses
to start without one). The auth middleware is plain ASGI, so it is testable without the `mcp` package. Only
`build_fastmcp` and `serve` need `mcp` and `uvicorn`.
"""
from __future__ import annotations

import asyncio
import functools
import hmac
import inspect
import ipaddress
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlsplit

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
READER_JOIN_S = 5  # how long a reader may take to finish once the child is gone
WAIT_TICK_S = 0.1  # how often a waiting read checks its stop flag and its deadline
RETRY_AFTER_S = 60
BUSY_EXIT = 3  # defensive: the release CLI's status and intake take no lock, so this is not expected
GRANTS_PREFIX = "grants:"  # the release CLI's first word on stderr when the grants store is unusable
MAX_CONCURRENT = 2  # tool calls in flight at once; excess calls are answered busy immediately
CONCURRENCY_RETRY_S = 5
MAX_CLI_STDOUT_BYTES = 1024 * 1024
MAX_CLI_STDERR_BYTES = 64 * 1024
MESSAGE_CHARS = 500  # a step message is clipped to this many characters before it is returned
TOKEN_PREFIX_MIN = 8  # a piece of the token this long, left at a cut, is dropped

# Defence in depth: the argv builders above never produce these, and `_assert_read_only` refuses them anyway.
FORBIDDEN_ARGV = frozenset({"--go", "--token", "--confirm-token", "--token-stdin", "--confirm-token-stdin", "answer",
                            "set", "mark", "retry", "--force", "--for", "--accept-drift", "retro-abandon", "advance",
                            "init"})

STEP_STATUSES = frozenset({"pending", "running", "waiting", "blocked", "blocked_on_user", "done", "failed"})
_STEP_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_GROUP = re.compile(r"[a-z][a-z0-9-]{0,63}")  # groups are hyphenated, e.g. publish-episode
_KEY = re.compile(r"[a-z][a-z0-9_]{0,63}")
_OPEN_STATE = re.compile(r"missing|invalid|task")  # the states an open intake row can carry
_LINK = re.compile(r"https://[A-Za-z0-9._~:/?#@!$&'()*+,;=%-]{1,280}")
_TOKEN = re.compile(r"[A-Za-z0-9._~-]{1,512}")  # URL-safe: it travels in a header; the length is MIN_TOKEN_CHARS
_BEARER = re.compile(r"(?i)\bbearer\s+\S+")
_slots = threading.BoundedSemaphore(MAX_CONCURRENT)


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


def egressed(tool: Callable[..., Any]) -> Callable[..., Any]:
    """Wraps a tool so every value it returns goes through scrub_tree. A shaper that forgets a field cannot leak it.
    Works for a sync tool and for an async one (the MCP registration)."""
    if inspect.iscoroutinefunction(tool):
        @functools.wraps(tool)
        async def awrapper(*args: Any, **kwargs: Any) -> Any:
            return scrub_tree(await tool(*args, **kwargs))
        return awrapper

    @functools.wraps(tool)
    def wrapper(*args: Any, **kwargs: Any) -> dict:
        return scrub_tree(tool(*args, **kwargs))
    return wrapper


def _shape(exc: Unavailable) -> dict[str, Any]:
    """The failure shape. `since` is when this call observed the failure: the server keeps no history."""
    return {"status": exc.status, "broken_link": exc.broken_link, "since": clock().isoformat(),
            "retry_after_s": exc.retry_after_s}


def _busy() -> dict:
    """Answered at once when the concurrency limit is full. Nothing is started for this call."""
    return _shape(Unavailable("busy", None, CONCURRENCY_RETRY_S))


def _shaped(body: Callable[..., dict], args: tuple, kwargs: dict) -> dict:
    """The body's result, or its failure shape. Holds no slot: the callers take and release one."""
    try:
        return body(*args, **kwargs)
    except Unavailable as exc:
        return _shape(exc)
    except Exception:  # a bug must not reach the caller as data, and its text may hold a secret: no text is kept
        return _shape(Unavailable("error", "mac_server"))


def _guarded(body: Callable[..., dict]) -> Callable[..., dict]:
    """A sync tool: takes a slot, runs the body on the calling thread, releases the slot on every path."""
    @functools.wraps(body)
    def wrapper(*args: Any, **kwargs: Any) -> dict:
        if not _slots.acquire(blocking=False):
            return _busy()
        try:
            return _shaped(body, args, kwargs)
        finally:
            _slots.release()
    return wrapper


def _deliver(loop: asyncio.AbstractEventLoop, future: "asyncio.Future", outcome: dict) -> None:
    """Hand the worker's outcome to the awaiting task (on the loop). A closed loop means the caller has gone."""
    def settle() -> None:
        if not future.done():
            future.set_result(outcome)

    try:
        loop.call_soon_threadsafe(settle)
    except RuntimeError:
        pass


def _async_tool(body: Callable[..., dict]) -> Callable[..., Any]:
    """An MCP tool. The concurrency slot belongs to the WORKER thread, not to the awaiting task: the worker holds it
    until its engine child is killed and reaped, then releases it. So the cap counts live children. A cancelled
    caller (a client that disconnected) only sets the worker's stop flag; the worker kills its child within one wait
    tick and releases the slot. The slot is taken on the event loop before dispatch, so a busy answer is immediate and
    nothing is started for it. Nothing is released on the awaiting side, so it cannot be released twice."""
    @functools.wraps(body)
    async def wrapper(*args: Any, **kwargs: Any) -> dict:
        if not _slots.acquire(blocking=False):
            return _busy()
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        stop = threading.Event()

        def work() -> None:
            _CALL.stop = stop
            try:
                outcome = _shaped(body, args, kwargs)
            except BaseException:  # _shaped shapes every Exception; anything else must still settle the caller
                outcome = _shape(Unavailable("error", "mac_server"))
            finally:
                _CALL.stop = None
                _slots.release()  # after the child is killed and reaped
            _deliver(loop, future, outcome)

        thread = threading.Thread(target=work, name="work", daemon=True)
        try:
            thread.start()
        except RuntimeError:  # no worker could start: nothing ran, so the slot is given back here, once
            _slots.release()
            return _shape(Unavailable("error", "mac_server"))
        try:
            return await future
        except asyncio.CancelledError:
            stop.set()  # the worker stops its child and releases the slot; this side releases nothing
            raise
    return wrapper


# ---------------------------------------------------------------------------------------------------------------
# The release CLI: fixed argv, no shell, closed stdin, allowlisted environment, bounded time and output.
# ---------------------------------------------------------------------------------------------------------------

def _child_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in ENV_ALLOW if k in os.environ}
    env["SIB_UNATTENDED"] = "1"  # the child is never a person at a terminal
    return env


def _kill_child(proc: subprocess.Popen) -> None:
    """Kill the child's whole process group: it leads one (start_new_session), so a grandchild holding the pipes goes
    too. If the group is already gone, the child alone is killed."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()


def _drain(pipe: Any, cap: int, sink: dict, key: str, kill: Callable[[], None]) -> None:
    """Read one pipe to its end. Past `cap` bytes, stop the child and record the overflow instead of buffering more."""
    buf = bytearray()
    while True:
        chunk = pipe.read(65536)
        if not chunk:
            sink[key] = (bytes(buf), False)
            return
        buf += chunk
        if len(buf) > cap:
            sink[key] = (b"", True)
            kill()
            return


_CALL = threading.local()  # the stop flag of the MCP call this thread serves; unset for a sync call


def _stop_requested() -> bool:
    stop = getattr(_CALL, "stop", None)
    return stop is not None and stop.is_set()


def _spawn(argv: list[str]) -> CliResult:
    """The one place a process starts. Replaced in tests through `spawn_cli`.

    Whatever happens after Popen (a reader that cannot start, a wait that raises, a timeout, an overflow), the
    `finally` kills the group if the child still runs, reaps it, and closes the pipes once the readers are done.
    """
    if _stop_requested():  # the caller has gone before the child started: nothing to run
        raise Unavailable("unreachable", "mac_server", RETRY_AFTER_S)
    try:
        proc = subprocess.Popen(argv, cwd=str(REPO_ROOT), env=_child_env(), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False, start_new_session=True)
    except OSError:
        raise Unavailable("unreachable", "mac_server", RETRY_AFTER_S) from None
    sink: dict = {}
    readers: list[threading.Thread] = []
    try:
        for pipe, key, cap in ((proc.stdout, "out", MAX_CLI_STDOUT_BYTES), (proc.stderr, "err", MAX_CLI_STDERR_BYTES)):
            reader = threading.Thread(target=_drain, args=(pipe, cap, sink, key, lambda: _kill_child(proc)),
                                      daemon=True)
            reader.start()
            readers.append(reader)
        deadline = time.monotonic() + CLI_TIMEOUT_S
        while True:  # a ticked wait: a cancelled call stops within one tick, not at the timeout
            try:
                proc.wait(timeout=WAIT_TICK_S)
                break
            except subprocess.TimeoutExpired:
                if _stop_requested():  # the caller is gone; the finally kills the group and reaps the child
                    raise Unavailable("unreachable", "mac_server", RETRY_AFTER_S) from None
                if time.monotonic() >= deadline:
                    raise Unavailable("unreachable", "engine", RETRY_AFTER_S) from None
        for reader in readers:
            reader.join(READER_JOIN_S)
        if any(r.is_alive() for r in readers):  # a grandchild still holds a pipe: the group goes
            _kill_child(proc)
            for reader in readers:
                reader.join(READER_JOIN_S)
        if set(sink) != {"out", "err"} or sink["out"][1] or sink["err"][1]:  # a missing or oversized stream is never data
            raise _engine()
        return CliResult(proc.returncode, sink["out"][0].decode("utf-8", "replace"),
                         sink["err"][0].decode("utf-8", "replace"))
    finally:
        if proc.poll() is None:  # still running: killed, then reaped
            _kill_child(proc)
            proc.wait()
        for reader in readers:
            reader.join(READER_JOIN_S)
        if not any(r.is_alive() for r in readers):
            for pipe in (proc.stdout, proc.stderr):
                pipe.close()


spawn_cli: Callable[[list[str]], CliResult] = _spawn  # replaced in tests


def _assert_read_only(argv: list[str]) -> None:
    if (len(argv) < 5 or argv[1:3] != ["-m", CLI_MODULE] or argv[3] not in READ_COMMANDS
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
    if result.rc == BUSY_EXIT:  # defensive: see the module docstring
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
    """The first https URL in a message, reduced to scheme, host and path. Query, fragment and userinfo are dropped:
    they carry keys, signatures and passwords."""
    found = _LINK.search(message)
    if not found:
        return None
    try:
        parts = urlsplit(found.group(0))
    except ValueError:
        return None
    host = parts.netloc.rpartition("@")[2]
    return f"https://{host}{parts.path}" if host else None


def _clip(text: str) -> str:
    """Cut a message to MESSAGE_CHARS. A cut can split a token, so a trailing piece of the token is dropped too."""
    if len(text) <= MESSAGE_CHARS:
        return text
    body = text[: MESSAGE_CHARS - 3]
    token = os.environ.get(TOKEN_ENV, "")
    for n in range(len(token) - 1, TOKEN_PREFIX_MIN - 1, -1):
        if token and body.endswith(token[:n]):
            body = body[:-n]
            break
    return body + "..."


def _due(value: Any) -> None:
    """next_check_at, when present, must be an ISO time. It is returned as the engine wrote it."""
    if value is None:
        return
    if not isinstance(value, str):
        raise _engine()
    try:
        datetime.fromisoformat(value)
    except ValueError:
        raise _engine() from None


def _is(value: Any, pattern: re.Pattern) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _steps(data: Any) -> list[dict[str, Any]]:
    """The step rows of `status --json`, checked. An empty list is refused: it must never read as all done."""
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list) or not data["steps"]:
        raise _engine()
    rows = []
    for row in data["steps"]:
        if not isinstance(row, dict):
            raise _engine()
        name, group, status = row.get("step"), row.get("group"), row.get("status")
        message = row.get("message", "")
        if (not _is(name, _STEP_NAME) or not _is(group, _GROUP) or not isinstance(status, str)
                or status not in STEP_STATUSES or not isinstance(message, str)):
            raise _engine()
        _due(row.get("next_check_at"))
        rows.append({"name": name, "group": group, "status": status, "message": _clip(message),
                     "link": _link(message), "next_check_at": row.get("next_check_at")})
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
        if not _is(key, _KEY) or not _is(state, _OPEN_STATE):
            raise _engine()
        open_rows.append({"key": key, "state": state})
    ok_keys = []
    for key in data["ok"]:
        if not _is(key, _KEY):
            raise _engine()
        ok_keys.append(key)
    if (rc == 0) != (not open_rows):  # exit 0 = nothing open, exit 5 = questions open: the two must agree
        raise _engine()
    return open_rows, ok_keys


# ---------------------------------------------------------------------------------------------------------------
# The two tools. Their signatures are the whole input surface: nothing else reaches argv.
# ---------------------------------------------------------------------------------------------------------------

def _status_body(episode: int) -> dict:
    """The steps of one episode as `status --json` carries them: name, group, status, message (clipped), link
    (scheme, host and path of the first https URL in the message) and next_check_at.

    One read, so it cannot mix two moments. It does NOT carry the engine's exit code, wake interval or needs-user
    list: those come from `advance --json`, which runs a tick and is not called here. Open questions: release_intake.
    """
    ep = _episode(episode)
    _, data = _run(_status_argv(ep), (0,))
    return {"episode": ep, "steps": _steps(data)}


def _intake_body(episode: int, scope: str = "all") -> dict:
    """The intake checklist for one episode as {key, state} rows (state: ok, missing, invalid or task).

    A separate read from release_status. Values are never returned: a go_* row carries only its key and state, so a
    preview of what an approval would run stays with the person who approves it.
    """
    ep = _episode(episode)
    cli_scope = _scope(scope)
    rc, data = _run(_intake_argv(ep, cli_scope), (0, 5))
    open_rows, ok_keys = _intake(data, rc)
    rows = [{"key": row["key"], "state": row["state"]} for row in open_rows]
    rows += [{"key": key, "state": "ok"} for key in ok_keys]
    return {"rows": rows}


release_status = egressed(_guarded(_status_body))  # sync: the plain Python surface the tests call
release_intake = egressed(_guarded(_intake_body))
TOOLS: dict[str, Callable[..., dict]] = {"release_status": release_status, "release_intake": release_intake}
# The MCP registration: the same two names, async, with the slot taken on the loop before the work is dispatched.
MCP_TOOLS: dict[str, Callable[..., Any]] = {"release_status": egressed(_async_tool(_status_body)),
                                            "release_intake": egressed(_async_tool(_intake_body))}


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


_IPV4_MAPPED_ZERO = 0xFFFF_0000_0000  # ::ffff:0.0.0.0, the IPv4-mapped form of the wildcard


def _is_wildcard(address: Any) -> bool:
    """True for every spelling of the wildcard: 0.0.0.0, ::, ::0, and the IPv4-mapped ::ffff:0.0.0.0 (a v6 socket on
    it reaches every IPv4 interface). Compared by value, so the answer does not depend on the Python version (the
    ipaddress module's is_unspecified is False for the mapped form on 3.9)."""
    return int(address) in (0, _IPV4_MAPPED_ZERO)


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
        address = ipaddress.ip_address(bind)
    except ValueError:
        raise ConfigError(f"{BIND_ENV} must be an IP address literal, not a hostname or host:port") from None
    if _is_wildcard(address):
        raise ConfigError(f"{BIND_ENV} must name one address; 0.0.0.0 and :: would expose every interface")
    raw_port = env.get(PORT_ENV, str(DEFAULT_PORT))
    if not raw_port.isdigit() or not 1 <= int(raw_port) <= 65535:
        raise ConfigError(f"{PORT_ENV} must be a TCP port number")
    return Config(token=token, bind=bind, port=int(raw_port))


def transport_hosts(bind: str, port: int) -> tuple[list[str], list[str]]:
    """(allowed Host headers, allowed Origins) for one bind address. An IPv6 literal is bracketed, as in a URL."""
    host = f"[{bind}]" if ":" in bind else bind
    return [f"{host}:{port}", host], [f"http://{host}:{port}"]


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


def _strict_entry(tool: Callable[..., Any]) -> Callable[..., Any]:
    """The MCP entry point for a tool, with a strict argument schema. Without it, pydantic converts the arguments
    before the tool runs (True becomes 1, "46" becomes 46, 46.0 becomes 46), so the checks in the tool would not be
    the boundary. With it, a bool, float or string is an argument error and the tool does not run."""
    from typing import Annotated, get_type_hints

    from pydantic import Strict

    hints = get_type_hints(tool)
    sig = inspect.signature(tool)
    params = [p.replace(annotation=Annotated[hints[p.name], Strict()]) if p.name in hints else p
              for p in sig.parameters.values()]

    @functools.wraps(tool)
    async def entry(**kwargs: Any) -> Any:
        return await tool(**kwargs)

    # What FastMCP reads for the schema. The return type is kept: without it the result is wrapped as {'result': ...}.
    entry.__signature__ = sig.replace(parameters=params, return_annotation=hints.get("return", Any))
    return entry


def build_fastmcp() -> Any:
    """The FastMCP server with exactly MCP_TOOLS registered, strictly typed. Needs the `mcp` package."""
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP(name="sib-release")
    for name, tool in MCP_TOOLS.items():
        mcp.add_tool(_strict_entry(tool), name=name)
    return mcp


def serve(env: Optional[Mapping[str, str]] = None) -> None:
    """Start the HTTP server. Raises ConfigError before anything is bound if the configuration is unsafe."""
    cfg = load_config(os.environ if env is None else env)
    mcp = build_fastmcp()
    from mcp.server.transport_security import TransportSecuritySettings

    mcp.settings.host = cfg.bind
    mcp.settings.port = cfg.port
    hosts, origins = transport_hosts(cfg.bind, cfg.port)  # DNS-rebinding protection for the one address in use
    mcp.settings.transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins)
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
