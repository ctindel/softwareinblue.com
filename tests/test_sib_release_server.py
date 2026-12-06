"""Tests for the SIB release MCP server (scripts/mcp/sib_release_server.py).

Why this server exists: Maggie, a container agent, may ask where an episode's release stands, but must never be
able to approve anything. So the server exposes exactly two read tools, builds every CLI call from validated ints
and enums (never free-form text), answers only from a fresh successful read, and scrubs secrets from everything it
returns. It reports only what the engine's `status --json` and `intake --json` actually carry: it does not
re-derive the engine's exit codes, wake times or needs.

These tests run the real module against fake CLI output and a fake process layer. A guard fixture makes any real
subprocess a test failure, so the real engine is never run.
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import hmac
import io
import json
import random
import signal
import itertools
import contextlib
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from scripts.mcp import sib_release_server as srv
from scripts.mcp.sib_release_server import CliResult

NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
SINCE = NOW.isoformat()
# A fake token: URL-safe, at least 24 characters, lower case so that it can also sit inside a snake_case step or
# intake key (the places a planted secret could try to hide in valid-looking output).
TOKEN = "sibtestmcptoken" + "0123456789abcdef" * 2
BEARER_VALUE = "FAKEBEARERVALUE123456"
# Every write or approval word the release CLI owns. Each one is tested on its own below.
FORBIDDEN_WORDS = ["--go", "--token", "--confirm-token", "--token-stdin", "--confirm-token-stdin", "answer", "set",
                   "mark", "retry", "--force", "--for", "--accept-drift", "retro-abandon", "advance", "init"]


def _killpg_recorder(pid: int, sig: int) -> None:
    """Stands in for os.killpg: records the target and never signals a real group."""
    child = FakePopen.BY_PID.get(pid)
    if child is None:
        raise ProcessLookupError(pid)
    child._group_kill(sig)


@pytest.fixture(autouse=True)
def _no_real_process(monkeypatch):
    """Any real subprocess or signal in these tests is a bug: fail loudly rather than run the real engine."""
    def refuse(*args, **kwargs):
        pytest.fail("a test tried to start a real process; the real release engine must not run here")

    class RefusedPopen:  # a class, not a function: mcp annotates subprocess.Popen[bytes] when it is imported
        def __class_getitem__(cls, item):
            return cls

        def __init__(self, *args, **kwargs):
            refuse()

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", RefusedPopen)
    monkeypatch.setattr(srv.os, "killpg", _killpg_recorder)


@pytest.fixture(autouse=True)
def _short_engine_timeout(monkeypatch):
    """A child that hangs ends at this bound, so a test never waits for the real 60 s; the registry is per test."""
    monkeypatch.setattr(srv, "CLI_TIMEOUT_S", 0.5)
    FakePopen.LIVE.clear()
    FakePopen.BY_PID.clear()
    yield
    for child in list(FakePopen.LIVE):  # release any fake child a test left hanging
        child._die()
    for worker in threading.enumerate():  # a worker still running would release into the next test's slots
        if worker.name == "work":
            worker.join(5)


@pytest.fixture(autouse=True)
def _token_and_clock(monkeypatch):
    monkeypatch.setenv(srv.TOKEN_ENV, TOKEN)
    monkeypatch.setattr(srv, "clock", lambda: NOW)
    monkeypatch.setattr(srv, "_slots", threading.BoundedSemaphore(2), raising=False)


def ok(doc) -> CliResult:
    return CliResult(0, json.dumps(doc), "")


def rc(code: int, err: str = "") -> CliResult:
    return CliResult(code, "", err)


def step(name, status, message="", next_check_at=None, group="prepare-content") -> dict:
    return {"step": name, "group": group, "status": status, "message": message, "next_check_at": next_check_at}


def status_doc(steps=None) -> dict:
    """Shaped like `status --json`: facts and go are present and must never be returned."""
    rows = steps if steps is not None else [step("wait_build", "done")]
    return {"facts": {"youtube_id": "x"}, "go": ["go_publish"], "steps": rows}


def intake_doc(open_rows=(), ok_keys=()) -> dict:
    return {"open": list(open_rows), "ok": list(ok_keys)}


def open_row(key, status="missing", **extra) -> dict:
    """Shaped like an open row of `intake --json`; suggested, preview and error must never be returned."""
    return {"key": key, "status": status, "kind": "ask", "prompt": "p", "format": "text", "suggested": None,
            "error": None, **extra}


class FakeSpawn:
    """Stands in for spawn_cli: records every argv and answers per subcommand."""

    def __init__(self, status: CliResult, intake: CliResult) -> None:
        self.routes = {"status": status, "intake": intake}
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> CliResult:
        self.calls.append(list(argv))
        route = self.routes[argv[3]]
        if isinstance(route, BaseException):
            raise route
        return route


@pytest.fixture
def cli(monkeypatch) -> FakeSpawn:
    fake = FakeSpawn(status=ok(status_doc()), intake=ok(intake_doc(ok_keys=["guest_full_name"])))
    monkeypatch.setattr(srv, "spawn_cli", fake)
    return fake


class BlockingPipe:
    """A pipe a grandchild holds open: a read blocks until the process group is killed (10 s at most)."""

    def __init__(self, owner: "FakePopen") -> None:
        self.owner = owner
        self.closed = False

    def read(self, n: int) -> bytes:
        self.owner._group_killed.wait(10)
        return b""

    def close(self) -> None:
        self.closed = True


class FakePopen:
    """Stands in for subprocess.Popen. A child can hang (its wait blocks until killed, then times out), hold its
    pipes open (a straggler), or fail one wait. kill and killpg end it; a wait that returns reaps it, and
    poll() reports None until then, as the real one does. LIVE is the set of children not yet dead."""

    last: "FakePopen | None" = None
    BY_PID: dict = {}
    LIVE: set = set()
    _pids = itertools.count(90000)

    def __init__(self, stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0, timeout: bool = False,
                 fail_wait: BaseException | None = None, hang: bool = False, straggler: bool = False):
        self.stdout_bytes, self.stderr_bytes = stdout, stderr
        self.returncode, self.fail_wait = returncode, fail_wait
        self.hang = hang or timeout
        self.straggler = straggler
        self.pid = next(FakePopen._pids)
        self.killed = False
        self.reaped = False
        self.slots_at_reap = None
        self.events: list[tuple] = []
        self.wait_timeout = None
        self.argv = None
        self.kwargs = None
        self.stdout = self.stderr = None
        self._dead = threading.Event()
        self._group_killed = threading.Event()

    def __call__(self, argv, **kwargs):
        self.argv, self.kwargs = argv, kwargs
        if self.straggler:
            self.stdout = BlockingPipe(self)
            self.stderr = io.BytesIO(b"")
        else:
            self.stdout = io.BytesIO(self.stdout_bytes)
            self.stderr = io.BytesIO(self.stderr_bytes)
        FakePopen.last = self
        FakePopen.BY_PID[self.pid] = self
        FakePopen.LIVE.add(self)
        return self

    def _die(self) -> None:
        self._dead.set()
        FakePopen.LIVE.discard(self)

    def _group_kill(self, sig: int) -> None:
        self.events.append(("killpg", sig))
        self.killed = True
        self._group_killed.set()  # only a kill releases a grandchild's pipe; the child exiting does not
        self._die()

    def poll(self):
        return self.returncode if self.reaped else None

    def wait(self, timeout=None):
        self.events.append(("wait", timeout))
        self.wait_timeout = timeout
        if self.fail_wait is not None:
            err, self.fail_wait = self.fail_wait, None
            raise err
        if self.hang and not self._dead.is_set():
            if not self._dead.wait(timeout if timeout is not None else 5):
                raise subprocess.TimeoutExpired(self.argv, timeout)
        self.slots_at_reap = srv._slots._value
        self._die()
        self.reaped = True
        return self.returncode

    def kill(self):
        self.events.append(("kill",))
        self.killed = True
        self._group_killed.set()
        self._die()


def popen_factory(monkeypatch, **kwargs) -> list:
    """A new fake child per call (for tests that run several calls at once); returns the list of children."""
    made: list = []

    def make(argv, **kw):
        child = FakePopen(**kwargs)
        child(argv, **kw)
        made.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", make)
    return made


def fake_popen(monkeypatch, **kwargs) -> FakePopen:
    fake = FakePopen(**kwargs)
    monkeypatch.setattr(subprocess, "Popen", fake)
    return fake


# ---------------------------------------------------------------------------------------------------------------
# Tool surface: the server is read-only by enumeration, not by a prompt's promise.
# ---------------------------------------------------------------------------------------------------------------

def test_tool_surface_is_exactly_the_two_read_tools():
    # Why: a third tool (anything that mints a token, answers a go_* item or edits grants) must fail here.
    assert set(srv.TOOLS) == {"release_status", "release_intake"}


def test_tool_parameters_are_only_episode_and_scope():
    # Why: no other argument can reach argv, so there is no free-form text to smuggle a subcommand through.
    import inspect
    assert list(inspect.signature(srv.release_status).parameters) == ["episode"]
    params = inspect.signature(srv.release_intake).parameters
    assert list(params) == ["episode", "scope"]
    assert params["scope"].default == "all"


def test_the_mcp_tools_are_the_same_two_names_as_the_plain_surface():
    # Why: the registered (async) tools must be exactly the tools the tests exercise, under the same names.
    assert set(srv.MCP_TOOLS) == set(srv.TOOLS) == {"release_status", "release_intake"}


def _payload(res):
    """A FastMCP call result as the JSON document the tool returned (content text, or structured output)."""
    if isinstance(res, tuple):
        res = res[1]
    if isinstance(res, dict):
        return res
    return json.loads(res[0].text)


def test_a_slow_engine_call_does_not_block_the_event_loop(monkeypatch):
    # Why: FastMCP calls a sync tool on the event loop, so one 2 s engine call would stall every request, including
    # the busy answer for a third concurrent call. The loop must stay free; the third call must get busy at once.
    # Skipped where the `mcp` package is not installed. Verified with mcp 1.30 in a throwaway venv (see the docs).
    pytest.importorskip("mcp.server.fastmcp")

    def slow(argv):
        time.sleep(2)
        return ok(status_doc())

    monkeypatch.setattr(srv, "spawn_cli", slow)
    mcp = srv.build_fastmcp()

    async def timed():
        t0 = time.monotonic()
        res = await mcp.call_tool("release_status", {"episode": 46})
        return time.monotonic() - t0, _payload(res)

    async def three():
        return await asyncio.gather(timed(), timed(), timed())

    results = asyncio.run(three())
    busy = [(e, p) for e, p in results if p.get("status") == "busy"]
    done = [(e, p) for e, p in results if p.get("status") != "busy"]
    assert len(busy) == 1 and busy[0][0] < 1.0
    assert len(done) == 2 and all(p["steps"] for _, p in done)


def test_mcp_arguments_are_not_coerced_before_the_tool_sees_them(monkeypatch):
    # Why: FastMCP's pydantic layer converts arguments before the tool runs: True becomes episode 1, "46" becomes 46,
    # 46.0 becomes 46. The int check inside the tool is therefore not the boundary. The MCP schema must be strict: a
    # bool, float or string is refused, and no CLI process starts. A plain int still works.
    pytest.importorskip("mcp.server.fastmcp")
    calls = []

    def fake(argv):
        calls.append(argv)
        return ok(status_doc())

    monkeypatch.setattr(srv, "spawn_cli", fake)
    mcp = srv.build_fastmcp()
    for bad in (True, "46", 46.0):
        try:
            res = asyncio.run(mcp.call_tool("release_status", {"episode": bad}))
        except Exception:  # refused at the boundary by the schema
            continue
        assert "steps" not in str(res), f"{bad!r} reached the tool"
    assert calls == []
    assert _payload(asyncio.run(mcp.call_tool("release_status", {"episode": 46})))["episode"] == 46


def _settled() -> bool:
    """No child is alive AND every slot is back: the slot is released after the child is reaped, a moment later."""
    return not FakePopen.LIVE and srv._slots._value == srv.MAX_CONCURRENT


async def _until(pred, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            return False
        await asyncio.sleep(0.01)
    return True


@pytest.mark.parametrize("kind", ["engine-refused", "unexpected-exception", "unreachable"])
def test_the_async_slot_is_released_after_every_kind_of_failure(cli, kind):
    # Why: a slot the async path does not release wedges the MCP tool busy after MAX_CONCURRENT failures.
    failure = {"engine-refused": rc(1), "unexpected-exception": RuntimeError("boom"),
               "unreachable": srv.Unavailable("unreachable", "engine", 60)}[kind]
    cli.routes["status"] = failure
    tool = srv._async_tool(srv._status_body)
    for _ in range(3):
        assert asyncio.run(tool(46))["status"] != "busy"
    cli.routes["status"] = ok(status_doc())
    assert asyncio.run(tool(46))["episode"] == 46


def test_the_async_slot_is_released_after_success(cli):
    tool = srv._async_tool(srv._status_body)
    for _ in range(3):
        assert asyncio.run(tool(46))["episode"] == 46


def test_a_cancelled_call_kills_its_child_within_two_seconds(monkeypatch):
    # Why: a client that disconnects must not leave an engine run going for the full 60 s timeout.
    monkeypatch.setattr(srv, "CLI_TIMEOUT_S", 30)
    made = popen_factory(monkeypatch, hang=True)
    tool = srv._async_tool(srv._status_body)

    async def main():
        task = asyncio.create_task(tool(46))
        assert await _until(lambda: made, 5)
        t0 = time.monotonic()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        assert await _until(_settled, 2.0), "the child outlived the cancelled call"
        return time.monotonic() - t0

    elapsed = asyncio.run(main())
    assert elapsed < 2.0
    assert ("killpg", signal.SIGKILL) in made[0].events and made[0].reaped


def test_cancelled_calls_never_exceed_the_cap_on_live_children(monkeypatch):
    # Why: the cap is on live children. Six start-then-cancel cycles must never leave more than MAX_CONCURRENT
    # children running, and each cycle's child must be gone within two seconds of its cancellation.
    monkeypatch.setattr(srv, "CLI_TIMEOUT_S", 30)
    made = popen_factory(monkeypatch, hang=True)
    tool = srv._async_tool(srv._status_body)
    peak = [0]

    async def main():
        for _ in range(6):
            before = len(made)
            task = asyncio.create_task(tool(46))
            await _until(lambda: len(made) > before or task.done(), 5)
            peak[0] = max(peak[0], len(FakePopen.LIVE))
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            assert await _until(_settled, 2.0)
        assert await _until(_settled, 2.0)
        return srv._slots._value

    assert asyncio.run(main()) == srv.MAX_CONCURRENT  # the slots are back in full
    assert peak[0] <= srv.MAX_CONCURRENT
    assert all(("killpg", signal.SIGKILL) in c.events for c in made)


def test_busy_only_while_children_truly_live(monkeypatch):
    monkeypatch.setattr(srv, "CLI_TIMEOUT_S", 30)
    made = popen_factory(monkeypatch, hang=True)
    tool = srv._async_tool(srv._status_body)

    async def main():
        first = asyncio.create_task(tool(46))
        second = asyncio.create_task(tool(46))
        assert await _until(lambda: len(made) == 2, 5)
        third = await tool(46)  # both children live: answered busy, nothing started
        assert third["status"] == "busy" and len(made) == 2
        for task in (first, second):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        assert await _until(_settled, 2.0)
        assert srv._slots._value == srv.MAX_CONCURRENT
        fourth = asyncio.create_task(tool(46))  # the children are dead: this one starts a child
        assert await _until(lambda: len(made) == 3, 5)
        fourth.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await fourth

    asyncio.run(main())


class CountingSemaphore(threading.BoundedSemaphore):
    """Counts successful acquires and releases, so a test can check that every slot is given back exactly once."""

    def __init__(self, value: int) -> None:
        super().__init__(value)
        self.acquired = 0
        self.released = 0

    def acquire(self, blocking: bool = True, timeout=None) -> bool:
        got = super().acquire(blocking, timeout) if timeout is not None else super().acquire(blocking)
        if got:
            self.acquired += 1
        return got

    def release(self, n: int = 1) -> None:
        super().release()
        self.released += 1


def test_every_acquired_slot_is_released_exactly_once_across_cancels_and_failures(monkeypatch):
    # Why: a double release (the awaiting side and the worker both releasing) or a dropped release both break the cap
    # without any visible error at the call site. Acquires and releases must match, one for one.
    counting = CountingSemaphore(srv.MAX_CONCURRENT)
    monkeypatch.setattr(srv, "_slots", counting)
    monkeypatch.setattr(srv, "CLI_TIMEOUT_S", 30)
    popen_factory(monkeypatch, hang=True)
    tool = srv._async_tool(srv._status_body)

    async def main():
        for _ in range(4):  # cancelled mid-call
            task = asyncio.create_task(tool(46))
            await asyncio.sleep(0.05)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        assert await _until(_settled, 3.0)

    asyncio.run(main())
    assert await_settled_counts(counting)


def await_settled_counts(counting) -> bool:
    deadline = time.monotonic() + 3.0
    while counting.acquired != counting.released and time.monotonic() < deadline:
        time.sleep(0.01)
    assert counting.acquired == counting.released, (counting.acquired, counting.released)
    return True


def test_the_slot_is_released_only_after_the_child_is_reaped(monkeypatch):
    # Why: the cap counts children, so the slot must still be held when the child is reaped.
    monkeypatch.setattr(srv, "CLI_TIMEOUT_S", 30)
    made = popen_factory(monkeypatch, hang=True)
    tool = srv._async_tool(srv._status_body)

    async def main():
        task = asyncio.create_task(tool(46))
        assert await _until(lambda: made, 5)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        assert await _until(_settled, 2.0)

    asyncio.run(main())
    assert made[0].slots_at_reap < srv.MAX_CONCURRENT  # one slot was still held at the reap
    assert srv._slots._value == srv.MAX_CONCURRENT


def test_the_pipes_are_closed_after_a_normal_run(monkeypatch):
    # Why: each call holds two pipe descriptors; leaving them open leaks them one call at a time.
    popen = fake_popen(monkeypatch, stdout=json.dumps(intake_doc()).encode())
    srv._spawn(["x"])
    assert popen.stdout.closed and popen.stderr.closed


def test_a_grandchild_holding_the_pipes_is_killed_with_its_group(monkeypatch):
    # Why: the child exits but a grandchild keeps a pipe open: the readers never finish, so the group must go.
    monkeypatch.setattr(srv, "READER_JOIN_S", 0.2)
    popen = popen_factory(monkeypatch, straggler=True)
    result = srv._spawn(["x"])  # the child's own output was complete; the group is killed, not waited for
    assert result.rc == 0
    assert ("killpg", signal.SIGKILL) in popen[0].events


def test_a_wildcard_is_refused_even_where_is_unspecified_says_otherwise(monkeypatch):
    # Why: on Python 3.9 ipaddress reports is_unspecified False for ::ffff:0.0.0.0. The check must not depend on
    # it: this forces the 3.9 answer and still expects the refusal, so it runs on any Python version.
    monkeypatch.setattr(ipaddress.IPv6Address, "is_unspecified", property(lambda self: False))
    assert ipaddress.IPv6Address("::ffff:0.0.0.0").is_unspecified is False
    assert srv._is_wildcard(ipaddress.IPv6Address("::ffff:0.0.0.0")) is True
    with pytest.raises(srv.ConfigError):
        srv.load_config({srv.TOKEN_ENV: TOKEN, srv.BIND_ENV: "::ffff:0.0.0.0"})


def test_registered_fastmcp_tools_match_the_surface():
    # Why: the real MCP registration must expose the same two names as TOOLS, nothing added by the framework.
    # Skipped (not passed) where the `mcp` package is not installed; see the report for what was not verified.
    pytest.importorskip("mcp.server.fastmcp")
    mcp = srv.build_fastmcp()
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert names == {"release_status", "release_intake"}


# ---------------------------------------------------------------------------------------------------------------
# argv: fixed shape, validated inputs, nothing that approves.
# ---------------------------------------------------------------------------------------------------------------

def test_status_argv_is_the_fixed_read_command(cli):
    srv.release_status(46)
    assert cli.calls == [[sys.executable, "-m", srv.CLI_MODULE, "status", "46", "--json"]]


def test_intake_argv_maps_scope_to_the_cli_scope(cli):
    srv.release_intake(46, "release")
    assert cli.calls[-1] == [sys.executable, "-m", srv.CLI_MODULE, "intake", "46", "--scope", "release", "--json"]
    srv.release_intake(46)  # default 'all' -> 'clips', which already includes every release-scope item
    assert cli.calls[-1] == [sys.executable, "-m", srv.CLI_MODULE, "intake", "46", "--scope", "clips", "--json"]


@pytest.mark.parametrize("bad", [True, False, 1.0, 46.0, "46", b"46", None, [46], {"n": 46}, -1, 1000, 10 ** 9,
                                 float("nan"), "--go", "../", "1; rm -rf /", "46\n"])
def test_invalid_episode_never_reaches_the_subprocess(cli, bad):
    # Why: bool and float coerce quietly in Python, and a string is free-form text. Only a plain int 0..999 may
    # become argv. Anything else is refused before a single process starts.
    assert srv.release_status(bad) == {"status": "error", "broken_link": None, "since": SINCE, "retry_after_s": None}
    assert cli.calls == []
    assert srv.release_intake(bad) == {"status": "error", "broken_link": None, "since": SINCE, "retry_after_s": None}
    assert cli.calls == []


@pytest.mark.parametrize("bad", ["--go", "../", "release; rm", "ALL", "", "mark", "release\n", "clips ", None,
                                 ["release"], "answer"])
def test_invalid_scope_never_reaches_the_subprocess(cli, bad):
    # Why: scope is an enum. A word such as "mark" or "--go" must not become a CLI argument.
    out = srv.release_intake(46, bad)
    assert out["status"] == "error" and out["broken_link"] is None
    assert cli.calls == []


@pytest.mark.parametrize("word", FORBIDDEN_WORDS)
def test_each_write_or_approval_word_is_refused_by_the_read_only_guard(word):
    # Why: each word is tested on its own, so dropping any one entry from the guard's list fails a test.
    argv = [sys.executable, "-m", srv.CLI_MODULE, "status", "46", word, "--json"]
    with pytest.raises(RuntimeError):
        srv._assert_read_only(argv)


def test_guard_requires_the_json_flag_as_the_last_argument():
    # Why: the reader parses JSON; an argv without --json would print prose that the parser must not guess at.
    with pytest.raises(RuntimeError):
        srv._assert_read_only([sys.executable, "-m", srv.CLI_MODULE, "status", "46"])
    with pytest.raises(RuntimeError):
        srv._assert_read_only([sys.executable, "-m", srv.CLI_MODULE, "status", "46", "--json", "--plain"])


def test_guard_accepts_only_the_two_read_commands_of_the_release_module():
    # Why: a command outside status and intake (even one not in the forbidden list) is not a read.
    with pytest.raises(RuntimeError):
        srv._assert_read_only([sys.executable, "-m", srv.CLI_MODULE, "retro-data", "46", "--json"])
    with pytest.raises(RuntimeError):
        srv._assert_read_only([sys.executable, "-m", "scripts.podcast_lib.other", "status", "46", "--json"])
    srv._assert_read_only([sys.executable, "-m", srv.CLI_MODULE, "status", "46", "--json"])
    srv._assert_read_only([sys.executable, "-m", srv.CLI_MODULE, "intake", "46", "--scope", "clips", "--json"])


def test_seeded_fuzz_only_safe_argv_is_ever_spawned(cli):
    # Why: whatever a caller sends, either it is refused with zero spawns, or the spawn is a fixed read command.
    rng = random.Random(20261206)
    pieces = ["--go", "answer", "set", "mark", "retry", "../", "1; rm", " ", "46", "release", "clips", "all", "-",
              "\n", "--token", "go_publish", "0", "999"]
    accepted = refused = 0
    for _ in range(400):
        kind = rng.random()
        if kind < 0.3:
            value = rng.randint(-5, 1200)
        elif kind < 0.4:
            value = rng.choice([True, False, 1.5, None])
        else:
            value = "".join(rng.choice(pieces) for _ in range(rng.randint(1, 3)))
        before = len(cli.calls)
        if rng.random() < 0.5:
            out = srv.release_status(value)
        else:
            out = srv.release_intake(value, rng.choice(["release", "clips", "all", "--go", "../"]))
        new = cli.calls[before:]
        if out.get("status") == "error" and out.get("broken_link") is None and not new:
            refused += 1
        else:
            accepted += 1
        for argv in new:
            assert not set(srv.FORBIDDEN_ARGV).intersection(argv), argv
            assert argv[3] in {"status", "intake"} and argv[-1] == "--json"
            assert argv[4].isdigit() and 0 <= int(argv[4]) <= 999
    assert refused > 0 and accepted > 0  # the fuzz exercised both paths


# ---------------------------------------------------------------------------------------------------------------
# One snapshot: release_status is a single read of `status --json`. It never mixes two reads.
# ---------------------------------------------------------------------------------------------------------------

def test_release_status_is_one_read_so_it_cannot_mix_snapshots(cli):
    # Why: two separate reads can straddle an advance tick and disagree. One read of one file cannot.
    srv.release_status(46)
    assert len(cli.calls) == 1 and cli.calls[0][3] == "status"


def test_release_status_carries_only_what_status_json_carries(cli):
    # Why: exit, wake_in and needs_user exist only in `advance --json`. Re-deriving them here would let the
    # server claim engine semantics it does not have. Open questions come from release_intake instead.
    cli.routes["status"] = ok(status_doc([step("wait_build", "waiting", "polling", "2026-12-06T12:05:00+00:00")]))
    out = srv.release_status(46)
    assert set(out) == {"episode", "steps"}
    assert set(out["steps"][0]) == {"name", "group", "status", "message", "link", "next_check_at"}


def test_release_status_has_no_engine_derived_fields_even_with_open_intake(cli):
    # Why: the intake route (a second read) is not consulted by release_status at all.
    cli.routes["intake"] = CliResult(5, json.dumps(intake_doc([open_row("guest_bio")])), "")
    out = srv.release_status(46)
    assert not {"exit", "wake_in", "needs_user", "open_intake_keys", "snapshot_skew_possible"} & set(out)


# ---------------------------------------------------------------------------------------------------------------
# Subprocess hygiene: shell=False, argv list, closed stdin, allowlisted environment, bounded time and output.
# ---------------------------------------------------------------------------------------------------------------

def test_process_is_started_without_a_shell_and_with_closed_stdin(monkeypatch):
    # Why: a shell would reinterpret argv; an inherited stdin could let the child read a terminal.
    popen = fake_popen(monkeypatch, stdout=json.dumps(status_doc()).encode())
    monkeypatch.setattr(srv, "spawn_cli", srv._spawn)
    srv.release_status(46)
    assert popen.kwargs["shell"] is False
    assert isinstance(popen.argv, list) and all(isinstance(a, str) for a in popen.argv)
    assert popen.kwargs["stdin"] is subprocess.DEVNULL
    assert popen.kwargs["cwd"] == str(srv.REPO_ROOT)
    assert popen.wait_timeout == srv.WAIT_TICK_S  # the wait is ticked so a cancelled call can stop it


def test_child_environment_is_an_allowlist_and_drops_every_secret(monkeypatch):
    # Why: the release CLI can mint and spend approvals with env tokens. The MCP child must not see any of them,
    # and must run unattended.
    secrets = {srv.TOKEN_ENV: TOKEN, "SIB_CONFIRM_TOKEN": "confirmtokenfakevalue0123456789",
               "SIB_RELEASE_CHILD": "childfakevalue0123456789", "BUFFER_API_KEY": "bufferfakevalue0123456789"}
    for k, v in secrets.items():
        monkeypatch.setenv(k, v)
    popen = fake_popen(monkeypatch, stdout=json.dumps(intake_doc()).encode())
    srv._spawn(["x"])
    env = popen.kwargs["env"]
    assert set(env) <= set(srv.ENV_ALLOW) | {"SIB_UNATTENDED"}
    assert env["SIB_UNATTENDED"] == "1"
    for v in secrets.values():
        assert v not in env.values()


def test_a_timed_out_engine_is_unreachable_not_a_pass(monkeypatch):
    # Why: a hung engine proves nothing about the episode. It is reported as unreachable with a retry hint.
    fake_popen(monkeypatch, timeout=True)
    monkeypatch.setattr(srv, "spawn_cli", srv._spawn)
    assert srv.release_status(46) == {"status": "unreachable", "broken_link": "engine", "since": SINCE,
                                      "retry_after_s": 60}


def test_spawn_failure_on_the_mac_is_unreachable_mac_server(monkeypatch):
    # Why: if the server cannot even start the interpreter, the broken link is the Mac host, not the engine.
    def refuse(argv, **kwargs):
        raise OSError("no such interpreter")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(srv, "spawn_cli", srv._spawn)
    assert srv.release_intake(46) == {"status": "unreachable", "broken_link": "mac_server", "since": SINCE,
                                      "retry_after_s": 60}


def test_a_child_is_started_in_its_own_session_so_the_group_can_be_killed(monkeypatch):
    # Why: a grandchild that inherits the pipes would otherwise keep a reader waiting after the direct child died.
    popen = fake_popen(monkeypatch, stdout=json.dumps(intake_doc()).encode())
    srv._spawn(["x"])
    assert popen.kwargs["start_new_session"] is True


def test_a_timed_out_child_is_killed_by_its_group_and_then_reaped(monkeypatch):
    # Why: a hung engine must be killed (the whole group) and reaped, not left to run or become a zombie. The order
    # matters: the reap comes after the kill.
    popen = fake_popen(monkeypatch, timeout=True)
    monkeypatch.setattr(srv, "spawn_cli", srv._spawn)
    assert srv.release_status(46)["status"] == "unreachable"
    kill_at = popen.events.index(("killpg", signal.SIGKILL))
    reap_at = popen.events.index(("wait", None))
    assert kill_at < reap_at and popen.reaped


def test_group_kill_falls_back_to_the_child_when_the_group_is_gone(monkeypatch):
    popen = fake_popen(monkeypatch, timeout=True)

    def gone(pid, sig):
        raise ProcessLookupError(pid)

    monkeypatch.setattr(srv.os, "killpg", gone)
    monkeypatch.setattr(srv, "spawn_cli", srv._spawn)
    assert srv.release_status(46)["status"] == "unreachable"
    assert popen.killed and popen.reaped


def test_output_over_the_cap_kills_the_child_group(monkeypatch):
    # Why: a reader that only stops buffering leaves the engine writing forever; the cap must stop the child too.
    doc = status_doc()
    doc["facts"] = {"pad": "x" * (srv.MAX_CLI_STDOUT_BYTES + 10)}
    popen = fake_popen(monkeypatch, stdout=json.dumps(doc).encode())
    monkeypatch.setattr(srv, "spawn_cli", srv._spawn)
    assert srv.release_status(46)["status"] == "error"
    assert ("killpg", signal.SIGKILL) in popen.events and popen.reaped


def test_a_reader_thread_that_cannot_start_still_kills_and_reaps_the_child(monkeypatch):
    # Why: if the second reader cannot start, the first is running and the child is alive. Nothing may leak.
    popen = fake_popen(monkeypatch, stdout=b"{}")
    real_start = threading.Thread.start
    started = []

    def flaky_start(self):
        started.append(1)
        if len(started) == 2:
            raise RuntimeError("can't start new thread")
        return real_start(self)

    monkeypatch.setattr(threading.Thread, "start", flaky_start)
    monkeypatch.setattr(srv, "spawn_cli", srv._spawn)
    assert srv.release_status(46) == {"status": "error", "broken_link": "mac_server", "since": SINCE,
                                      "retry_after_s": None}
    assert ("killpg", signal.SIGKILL) in popen.events and popen.reaped


def test_a_wait_failure_other_than_a_timeout_still_kills_and_reaps_the_child(monkeypatch):
    popen = fake_popen(monkeypatch, stdout=json.dumps(status_doc()).encode(), fail_wait=OSError("wait failed"))
    monkeypatch.setattr(srv, "spawn_cli", srv._spawn)
    assert srv.release_status(46)["status"] == "error"
    assert ("killpg", signal.SIGKILL) in popen.events and popen.reaped


def test_output_over_the_cap_is_refused_as_an_error(monkeypatch):
    # Why: an unbounded stdout is a memory exhaustion path. The payload is valid JSON that WOULD be read, so only
    # the cap can refuse it.
    doc = status_doc([step("wait_build", "done")])
    doc["facts"] = {"pad": "x" * (srv.MAX_CLI_STDOUT_BYTES + 10)}
    fake_popen(monkeypatch, stdout=json.dumps(doc).encode())
    monkeypatch.setattr(srv, "spawn_cli", srv._spawn)
    assert srv.release_status(46) == {"status": "error", "broken_link": "engine", "since": SINCE,
                                      "retry_after_s": None}


def test_stderr_over_the_cap_is_refused_as_an_error(monkeypatch):
    # Why: stderr is read too; a valid stdout does not excuse an oversized stderr.
    fake_popen(monkeypatch, stdout=json.dumps(intake_doc()).encode(), stderr=b"x" * (srv.MAX_CLI_STDERR_BYTES + 10))
    monkeypatch.setattr(srv, "spawn_cli", srv._spawn)
    assert srv.release_intake(46) == {"status": "error", "broken_link": "engine", "since": SINCE, "retry_after_s": None}


def test_output_just_under_the_cap_is_still_read(monkeypatch):
    # Why: the cap must not reject a normal large-but-legal read.
    doc = status_doc([step("wait_build", "done", "x" * 2000)])
    payload = json.dumps(doc).encode()
    assert len(payload) < srv.MAX_CLI_STDOUT_BYTES
    fake_popen(monkeypatch, stdout=payload)
    monkeypatch.setattr(srv, "spawn_cli", srv._spawn)
    assert srv.release_status(46)["episode"] == 46


def test_excess_concurrent_calls_get_busy_at_once_and_spawn_nothing(monkeypatch):
    # Why: a bearer-authenticated caller looping in parallel must not create unbounded processes. Past the limit a
    # call is answered busy at once; it does not queue behind the others.
    gate = threading.Event()
    entered = []
    lock = threading.Lock()

    def slow(argv):
        with lock:
            entered.append(argv)
        gate.wait(10)
        return ok(status_doc())

    monkeypatch.setattr(srv, "spawn_cli", slow)
    threads = [threading.Thread(target=srv.release_status, args=(46,)) for _ in range(srv.MAX_CONCURRENT)]
    for t in threads:
        t.start()
    deadline = time.monotonic() + 10
    while len(entered) < srv.MAX_CONCURRENT and time.monotonic() < deadline:
        time.sleep(0.01)
    try:
        out = srv.release_status(46)
        assert out == {"status": "busy", "broken_link": None, "since": SINCE, "retry_after_s": 5}
        assert len(entered) == srv.MAX_CONCURRENT
    finally:
        gate.set()
        for t in threads:
            t.join(10)


@pytest.mark.parametrize("failure", [rc(1), RuntimeError("boom"), srv.Unavailable("unreachable", "engine", 60)],
                         ids=["engine-refused", "unexpected-exception", "unreachable"])
def test_the_slot_is_released_after_every_kind_of_failure(cli, failure):
    # Why: a slot that is not released on an error path makes the server answer busy forever after MAX_CONCURRENT
    # failures. Three failing calls in a row must each reach the engine (MAX_CONCURRENT is 2).
    cli.routes["status"] = failure
    for _ in range(3):
        assert srv.release_status(46)["status"] != "busy"
    cli.routes["status"] = ok(status_doc())
    assert srv.release_status(46)["episode"] == 46


def test_the_slot_is_released_after_success(cli):
    for _ in range(3):
        assert srv.release_status(46)["episode"] == 46


def test_the_limit_is_two_by_default():
    # Why: the default bound is part of the contract the docs state.
    assert srv.MAX_CONCURRENT == 2


# ---------------------------------------------------------------------------------------------------------------
# Failure shapes: every failure is a structured shape, never data, and never a stale pass.
# ---------------------------------------------------------------------------------------------------------------

# exit 3 is busy. The real status and intake reads take no lock, so it is a defensive branch, not an expected one.
STATUS_FAILURES = [
    (rc(3), ("busy", None, 60)),
    (rc(2), ("error", "engine", None)),  # the engine refused (no state, usage)
    (rc(2, "grants: unreadable store"), ("error", "auth", None)),
    (rc(1), ("error", "engine", None)),
    (CliResult(0, "not json", ""), ("error", "engine", None)),
    (ok({"facts": {}, "go": []}), ("error", "engine", None)),  # no steps list
    (ok(status_doc([])), ("error", "engine", None)),  # an empty step list is not an all-done pass
    (ok(status_doc([step("Bad Name", "done")])), ("error", "engine", None)),  # charset check
    (ok(status_doc([step("wait_build", "finished")])), ("error", "engine", None)),  # unknown step status
    (ok(status_doc([step("wait_build", "waiting", "", "not a time")])), ("error", "engine", None)),
    (ok(status_doc([step("wait_build", "done", group="Bad Group")])), ("error", "engine", None)),
    (rc(5), ("error", "engine", None)),  # `status` never exits 5
    (CliResult(5, json.dumps(status_doc()), ""), ("error", "engine", None)),  # a valid document is still refused
]


@pytest.mark.parametrize("result, want", STATUS_FAILURES)
def test_status_failures_are_shapes_never_data(cli, result, want):
    cli.routes["status"] = result
    out = srv.release_status(46)
    assert set(out) == {"status", "broken_link", "since", "retry_after_s"}
    assert (out["status"], out["broken_link"], out["retry_after_s"]) == want
    assert out["since"] == SINCE


INTAKE_FAILURES = [
    (rc(3), ("busy", None, 60)),
    (rc(2), ("error", "engine", None)),
    (rc(2, "grants: bad permissions"), ("error", "auth", None)),
    (rc(1), ("error", "engine", None)),
    (CliResult(0, "{", ""), ("error", "engine", None)),
    (ok(intake_doc([open_row("guest_bio", "maybe")])), ("error", "engine", None)),  # unknown row state
    (CliResult(5, json.dumps(intake_doc([open_row("guest_bio", "bogus")])), ""), ("error", "engine", None)),
    (CliResult(5, json.dumps(intake_doc([open_row("guest_bio", "ok")])), ""), ("error", "engine", None)),
    (ok(intake_doc([open_row("Guest Bio")])), ("error", "engine", None)),  # key charset
    (CliResult(0, json.dumps(intake_doc([open_row("guest_bio")])), ""),
     ("error", "engine", None)),  # rc 0 but a question is open: the exit code and the rows disagree
    (CliResult(5, json.dumps(intake_doc()), ""), ("error", "engine", None)),  # rc 5 but nothing is open
]


@pytest.mark.parametrize("result, want", INTAKE_FAILURES)
def test_intake_failures_are_shapes_never_data(cli, result, want):
    cli.routes["intake"] = result
    out = srv.release_intake(46)
    assert set(out) == {"status", "broken_link", "since", "retry_after_s"}
    assert (out["status"], out["broken_link"], out["retry_after_s"]) == want


def test_never_a_stale_pass_after_a_good_read(cli):
    # Why: once a read succeeded, a later failure must not replay it. A green status from earlier is not a pass now.
    first = srv.release_status(46)
    assert first["steps"][0]["name"] == "wait_build"
    cli.routes["status"] = rc(1)
    second = srv.release_status(46)
    assert second == {"status": "error", "broken_link": "engine", "since": SINCE, "retry_after_s": None}


def test_intake_rc_5_is_the_normal_open_questions_case(cli):
    # Why: exit 5 from `intake` means questions are open; that is a valid answer, not a failure.
    cli.routes["intake"] = CliResult(5, json.dumps(intake_doc([open_row("guest_bio")], ["guest_full_name"])), "")
    out = srv.release_intake(46, "release")
    assert out["rows"] == [{"key": "guest_bio", "state": "missing"}, {"key": "guest_full_name", "state": "ok"}]


# ---------------------------------------------------------------------------------------------------------------
# release_status content: what status carries, with links reduced to scheme, host and path.
# ---------------------------------------------------------------------------------------------------------------

def test_status_steps_carry_name_group_status_message_link_and_next_check(cli):
    cli.routes["status"] = ok(status_doc([
        step("wait_build", "waiting", "polling https://example.invalid/build/1 now", "2026-12-06T12:05:00+00:00",
             group="publish-episode"),
        step("youtube_publish", "done", "", None, group="publish-episode")]))
    out = srv.release_status(46)
    assert out == {"episode": 46, "steps": [
        {"name": "wait_build", "group": "publish-episode", "status": "waiting",
         "message": "polling https://example.invalid/build/1 now", "link": "https://example.invalid/build/1",
         "next_check_at": "2026-12-06T12:05:00+00:00"},
        {"name": "youtube_publish", "group": "publish-episode", "status": "done", "message": "", "link": None,
         "next_check_at": None}]}


@pytest.mark.parametrize("raw, want", [
    ("https://x.example.invalid/a?key=AIzaFAKEKEY123&x=1#frag", "https://x.example.invalid/a"),
    ("https://x.example.invalid/a?sig=FAKESIG123456", "https://x.example.invalid/a"),
    ("https://user:FAKEPASS@x.example.invalid/p", "https://x.example.invalid/p"),
    ("https://user:FAKEPASS@x.example.invalid/p?token=abc#t", "https://x.example.invalid/p"),
])
def test_link_keeps_scheme_host_and_path_only(cli, raw, want):
    # Why: query strings carry keys and signatures; userinfo carries passwords; fragments carry nothing useful.
    cli.routes["status"] = ok(status_doc([step("wait_build", "waiting", f"see {raw}", "2026-12-06T12:05:00+00:00")]))
    link = srv.release_status(46)["steps"][0]["link"]
    assert link == want
    for leaked in ("key=", "sig=", "token=", "FAKEPASS", "frag", "AIza", "FAKESIG"):
        assert leaked not in link


def test_a_long_message_is_clipped_to_the_limit_and_a_limit_length_one_is_kept(cli):
    # Why: an oversized engine message must not be returned in full; a message of exactly the limit is not cut.
    cli.routes["status"] = ok(status_doc([step("wait_build", "done", "a" * 600), step("wait_b", "done", "b" * 500)]))
    long_msg, exact = (row["message"] for row in srv.release_status(46)["steps"])
    assert len(long_msg) == srv.MESSAGE_CHARS == 500 and long_msg.endswith("...")
    assert exact == "b" * 500


def test_message_is_scrubbed_and_clipped_without_leaking_a_token_prefix(cli):
    # Why: a clip can cut a token in two. The part left at the cut must not be a usable prefix of the token.
    message = "x" * (srv.MESSAGE_CHARS - 20) + TOKEN
    cli.routes["status"] = ok(status_doc([step("wait_build", "done", message)]))
    msg = srv.release_status(46)["steps"][0]["message"]
    assert len(msg) <= srv.MESSAGE_CHARS
    assert TOKEN[:srv.TOKEN_PREFIX_MIN] not in msg and TOKEN not in msg  # the cut left 17 characters of it
    assert msg.endswith("...") or "<redacted>" in msg


def test_planted_token_never_leaves_in_any_valid_position(cli):
    # Why: the token is planted in every position a valid-looking CLI field could carry it. None may leave.
    cli.routes["status"] = ok(status_doc([
        step(f"wait_{TOKEN}", "waiting", f"see https://example.invalid/{TOKEN}/x", "2026-12-06T12:05:00+00:00",
             group=f"publish-{TOKEN}")]))
    cli.routes["intake"] = CliResult(5, json.dumps(intake_doc([open_row(f"guest_{TOKEN}")], [f"ok_{TOKEN}"])), "")
    s = json.dumps(srv.release_status(46))
    i = json.dumps(srv.release_intake(46))
    assert TOKEN not in s and TOKEN not in i
    assert "<redacted>" in s


@pytest.mark.parametrize("planted", [
    f"Bearer {BEARER_VALUE}", f"authorization: Bearer {BEARER_VALUE}", f"{TOKEN} and Bearer {BEARER_VALUE}",
    f"https://user:{BEARER_VALUE}@example.invalid/x",
])
def test_planted_secrets_in_every_field_of_fake_output_never_leak(cli, planted):
    # Why: whatever shape the engine's output takes, the token and bearer strings never reach the caller. Either the
    # shape is refused (error) or the planted text is scrubbed out of it.
    cli.routes["status"] = ok({"facts": {"note": planted}, "go": [planted], "steps": [
        {"step": f"wait_{TOKEN}", "group": planted, "status": "waiting", "message": planted,
         "next_check_at": "2026-12-06T12:05:00+00:00"}]})
    cli.routes["intake"] = CliResult(5, json.dumps({"open": [open_row(planted)], "ok": [planted]}), "")
    for out in (srv.release_status(46), srv.release_intake(46)):
        text = json.dumps(out)
        assert TOKEN not in text
        assert BEARER_VALUE not in text


# ---------------------------------------------------------------------------------------------------------------
# release_intake content: go_* values are never returned.
# ---------------------------------------------------------------------------------------------------------------

def test_intake_rows_are_key_and_state_only(cli):
    cli.routes["intake"] = CliResult(5, json.dumps(intake_doc(
        [open_row("guest_bio", "task", suggested="SUGGESTEDVALUE123")], ["guest_full_name"])), "")
    out = srv.release_intake(46, "release")
    assert out == {"rows": [{"key": "guest_bio", "state": "task"}, {"key": "guest_full_name", "state": "ok"}]}


def test_go_items_return_state_only_never_their_preview(cli):
    # Why: a go_* row's preview is the exact command an approval would run. Maggie gets the state, not the text.
    cli.routes["intake"] = CliResult(5, json.dumps(intake_doc([open_row(
        "go_youtube_publish", "missing", preview="would run: upload SECRETGOPREVIEW to channel",
        suggested="SECRETGOSUGGESTION", error="SECRETGOERROR")])), "")
    out = srv.release_intake(46, "all")
    assert out["rows"] == [{"key": "go_youtube_publish", "state": "missing"}]
    assert "SECRETGOPREVIEW" not in json.dumps(out)
    assert "SECRETGOSUGGESTION" not in json.dumps(out)
    assert "SECRETGOERROR" not in json.dumps(out)


# ---------------------------------------------------------------------------------------------------------------
# Egress: every string leaving the process is scrubbed, through a walker no field can skip.
# ---------------------------------------------------------------------------------------------------------------

def test_scrub_tree_walks_keys_values_and_lists():
    # Why: the walker, not the individual shaper, is the guarantee. Keys, nested dicts and list items all pass.
    out = srv.scrub_tree({f"k_{TOKEN}": {"deep": [f"a {TOKEN} b", {"x": f"Bearer {BEARER_VALUE}"}]}})
    text = json.dumps(out)
    assert TOKEN not in text and BEARER_VALUE not in text
    assert "<redacted>" in text


def test_a_short_bearer_value_is_scrubbed_even_where_the_redact_rules_miss_it():
    # Why: the Bearer rule is ours on top of the redact rules, which need a longer value with a digit.
    assert "tok" not in srv.scrub_tree({"f": "Bearer tok"})["f"]
    assert "abc" not in srv.scrub_tree({"f": "bearer abc"})["f"]


def test_egressed_wrapper_scrubs_a_new_field_it_has_never_seen():
    # Why: a future shaper that adds a field must not be able to skip the scrub. The decorator is the funnel.
    @srv.egressed
    def tool() -> dict:
        return {"brand_new_field": {"v": [f"leak {TOKEN}"]}}

    assert TOKEN not in json.dumps(tool())


def test_scrubber_is_applied_to_a_secret_assignment_shape():
    # Why: the repo's redact rules are reused, so a KEY=value shape in any string is also removed.
    out = srv.scrub_tree({"f": "SPOTIFY_CLIENT_SECRET=FAKEVALUE0123456789abc"})
    assert "FAKEVALUE0123456789abc" not in json.dumps(out)


# ---------------------------------------------------------------------------------------------------------------
# Configuration and authentication: refuse to start without a real token; 401 on anything else.
# ---------------------------------------------------------------------------------------------------------------

def test_startup_refuses_without_a_token(monkeypatch):
    # Why: an unauthenticated server would answer any caller on the bind address.
    monkeypatch.setattr(srv, "build_fastmcp", lambda: pytest.fail("must not build a server without a token"))
    with pytest.raises(srv.ConfigError):
        srv.serve({})
    with pytest.raises(srv.ConfigError):
        srv.load_config({srv.TOKEN_ENV: ""})


@pytest.mark.parametrize("short", ["x" * (srv.MIN_TOKEN_CHARS - 1), "short-token", "y" * 5])
def test_short_token_refused_and_the_error_never_echoes_it(short):
    # Why: the refusal must not print the value it rejected (it would land in logs).
    with pytest.raises(srv.ConfigError) as info:
        srv.load_config({srv.TOKEN_ENV: short})
    assert short not in str(info.value)


def test_bearer_middleware_refuses_a_short_token_on_its_own():
    # Why: the middleware is also a boundary: built with a short token it must refuse, whatever load_config said.
    with pytest.raises(srv.ConfigError):
        srv.BearerAuth(None, "x" * (srv.MIN_TOKEN_CHARS - 1))


def test_a_token_of_exactly_the_minimum_length_is_accepted():
    # Why: the boundary is 24 characters inclusive; 23 is refused above.
    assert srv.MIN_TOKEN_CHARS == 24
    assert srv.load_config({srv.TOKEN_ENV: "a" * 24}).token == "a" * 24


@pytest.mark.parametrize("bad", ["has space " + "a" * 30, "tab\t" + "a" * 30, "non-ascii-é" + "a" * 30,
                                 "slash/" + "a" * 30])
def test_token_must_be_url_safe_because_it_is_sent_in_a_header(bad):
    with pytest.raises(srv.ConfigError) as info:
        srv.load_config({srv.TOKEN_ENV: bad})
    assert bad not in str(info.value)


def test_valid_config_defaults_to_loopback_and_port_8851():
    cfg = srv.load_config({srv.TOKEN_ENV: TOKEN})
    assert cfg.token == TOKEN and cfg.bind == "127.0.0.1" and cfg.port == 8851


@pytest.mark.parametrize("bind", ["mac.local", "localhost", "", "100.64.0.1:8851", "[::1]", "[::1]:8851"])
def test_bind_must_be_an_ip_literal_not_a_name(bind):
    # Why: a hostname could resolve somewhere unexpected; the Tailscale address is set as a literal.
    with pytest.raises(srv.ConfigError):
        srv.load_config({srv.TOKEN_ENV: TOKEN, srv.BIND_ENV: bind})


@pytest.mark.parametrize("bind", ["100.64.0.1", "::1", "fd7a:115c:a1e0::1"])
def test_tailscale_and_loopback_addresses_are_accepted_ipv4_and_ipv6(bind):
    assert srv.load_config({srv.TOKEN_ENV: TOKEN, srv.BIND_ENV: bind}).bind == bind


WILDCARD_BINDS = ["0.0.0.0", "::", "::0", "0:0:0:0:0:0:0:0", "::ffff:0.0.0.0", "::ffff:0:0"]
SINGLE_BINDS = ["127.0.0.1", "::1", "fd7a:115c:a1e0::1", "::ffff:127.0.0.1", "100.64.0.1"]


@pytest.mark.parametrize("bind", WILDCARD_BINDS)
def test_binding_to_every_interface_is_refused_in_every_spelling(bind):
    # Why: "all interfaces" would expose the server beyond the Tailscale address it is meant for. The IPv4-mapped
    # spellings are the ones ipaddress.is_unspecified misses on some Python versions (3.9 says False for
    # ::ffff:0.0.0.0), so the forms are listed explicitly here, and the check does not depend on the interpreter.
    with pytest.raises(srv.ConfigError):
        srv.load_config({srv.TOKEN_ENV: TOKEN, srv.BIND_ENV: bind})


@pytest.mark.parametrize("bind", SINGLE_BINDS)
def test_single_addresses_are_not_mistaken_for_wildcards(bind):
    assert srv.load_config({srv.TOKEN_ENV: TOKEN, srv.BIND_ENV: bind}).bind == bind


@pytest.mark.parametrize("bind, hosts, origins", [
    ("127.0.0.1", ["127.0.0.1:8851", "127.0.0.1"], ["http://127.0.0.1:8851"]),
    ("::1", ["[::1]:8851", "[::1]"], ["http://[::1]:8851"]),
    ("fd7a:115c:a1e0::1", ["[fd7a:115c:a1e0::1]:8851", "[fd7a:115c:a1e0::1]"],
     ["http://[fd7a:115c:a1e0::1]:8851"]),
])
def test_transport_allowlists_bracket_ipv6_literals(bind, hosts, origins):
    # Why: an unbracketed IPv6 host ("::1:8851") never matches the Host header, so every request would be refused.
    assert srv.transport_hosts(bind, 8851) == (hosts, origins)


@pytest.mark.parametrize("port", ["0", "65536", "http", "-1"])
def test_port_must_be_a_valid_tcp_port(port):
    with pytest.raises(srv.ConfigError):
        srv.load_config({srv.TOKEN_ENV: TOKEN, srv.PORT_ENV: port})


def _run_asgi(headers, scope_type="http"):
    return asyncio.run(_asgi(headers, scope_type))


async def _asgi(headers, scope_type="http"):
    sent = []
    called = []

    async def inner(scope, receive, send):
        called.append(scope["type"])
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    guarded = srv.BearerAuth(inner, TOKEN)
    await guarded({"type": scope_type, "headers": headers, "path": "/mcp"}, receive, send)
    status = sent[0]["status"] if sent and sent[0]["type"] == "http.response.start" else None
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, body, sent, called


BAD_AUTH = [
    [],
    [(b"authorization", b"Bearer " + b"w" * 40)],
    [(b"authorization", b"Basic " + TOKEN.encode())],
    [(b"authorization", TOKEN.encode())],  # bare token, no scheme
    [(b"authorization", b"bearer " + TOKEN.encode())],  # the scheme is exact, the way the client sends it
    [(b"authorization", b"Bearer " + TOKEN.encode()), (b"authorization", b"Bearer " + TOKEN.encode())],
    [(b"x-authorization", b"Bearer " + TOKEN.encode())],
]


@pytest.mark.parametrize("headers", BAD_AUTH)
def test_missing_wrong_or_malformed_auth_is_401_and_never_reaches_the_app(headers):
    status, _, _, called = _run_asgi(headers)
    assert status == 401
    assert called == []


def test_401_body_and_headers_never_contain_the_token_or_the_expected_value():
    # Why: the rejection must not confirm or echo what it expected.
    status, body, sent, _ = _run_asgi([(b"authorization", b"Bearer nope")])
    assert status == 401
    assert TOKEN.encode() not in body and b"Bearer" not in body
    for m in sent:
        assert TOKEN.encode() not in json.dumps(m, default=repr).encode()


def test_correct_bearer_passes_to_the_app():
    status, _, _, called = _run_asgi([(b"authorization", b"Bearer " + TOKEN.encode())])
    assert status == 200 and called == ["http"]


def test_lifespan_passes_through_so_the_session_manager_can_start():
    # Why: FastMCP's streamable transport needs its lifespan events; a 401 there would kill startup.
    _, _, _, called = _run_asgi([], scope_type="lifespan")
    assert called == ["lifespan"]


def test_the_header_comparison_is_constant_time(monkeypatch):
    # Why: a short-circuiting == leaks how much of the token matched. hmac.compare_digest must do the check.
    calls = []
    real = hmac.compare_digest

    def spy(a, b):
        calls.append(1)
        return real(a, b)

    monkeypatch.setattr(srv.hmac, "compare_digest", spy)
    _run_asgi([(b"authorization", b"Bearer " + TOKEN.encode())])
    assert calls


# ---------------------------------------------------------------------------------------------------------------
# Grants and state: the server reads, and its fuzz run leaves every file byte-identical.
# ---------------------------------------------------------------------------------------------------------------

def _tree_digest(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def test_fuzz_run_leaves_grants_and_state_files_byte_identical(cli, tmp_path):
    # Why: Maggie's reads must never change an approval record or the release state. The server has no setting
    # that points at these files; this fuzz run (fake spawner, tmp tree) checks it writes nothing. It does NOT prove
    # the real engine is read-only: that is the engine's own code and is not run here.
    state = tmp_path / "state"
    grants = tmp_path / "grants"
    state.mkdir()
    grants.mkdir()
    (state / "Episode46.json").write_text(json.dumps({"schema_version": 1, "steps": {}}))
    (grants / "46.json").write_text(json.dumps({"tokens": [], "granted": {"go:publish": "fakedigest"}}))
    before = (_tree_digest(state), _tree_digest(grants))
    rng = random.Random(46)
    for _ in range(200):
        srv.release_status(rng.randint(-2, 1001))
        srv.release_intake(rng.randint(0, 999), rng.choice(["release", "clips", "all", "--go"]))
    assert (_tree_digest(state), _tree_digest(grants)) == before


# ---------------------------------------------------------------------------------------------------------------
# Real transport: registration with the `mcp` package. Skipped where it is not installed.
# ---------------------------------------------------------------------------------------------------------------

def test_real_transport_rejects_a_request_without_the_bearer(monkeypatch):
    pytest.importorskip("mcp.server.fastmcp")
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient

    app = srv.BearerAuth(srv.build_fastmcp().streamable_http_app(), TOKEN)
    with TestClient(app) as client:
        assert client.post("/mcp", json={}).status_code == 401
