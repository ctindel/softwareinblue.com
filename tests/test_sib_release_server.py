"""Tests for the SIB release MCP server (scripts/mcp/sib_release_server.py).

Why this server exists: Maggie, a container agent, may ask whether an episode is ready, but must never be
able to approve anything. So the server exposes exactly two read tools, builds every CLI call from validated
ints and enums (never free-form text), answers only from a fresh successful read, and scrubs secrets from
everything it returns. These tests encode those properties. They run the real module against fake CLI
output and a fake spawner: no real engine, network, gws, Buffer or YouTube call.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import random
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from scripts.mcp import sib_release_server as srv
from scripts.mcp.sib_release_server import CliResult

NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
SINCE = NOW.isoformat()
# A fake token: URL-safe, at least 24 characters, and lower case so that it can also sit inside a
# snake_case step or intake key (the places a planted secret could try to hide in valid-looking output).
TOKEN = "sibtestmcptoken" + "0123456789abcdef" * 2
BEARER_VALUE = "FAKEBEARERVALUE123456"
FORBIDDEN_ARGV = {"--go", "--token", "--confirm-token", "--token-stdin", "--confirm-token-stdin", "answer", "set",
                  "mark", "retry", "--force", "--for", "--accept-drift", "retro-abandon", "advance", "init"}


@pytest.fixture(autouse=True)
def _token_and_clock(monkeypatch):
    monkeypatch.setenv(srv.TOKEN_ENV, TOKEN)
    monkeypatch.setattr(srv, "clock", lambda: NOW)


def ok(doc) -> CliResult:
    return CliResult(0, json.dumps(doc), "")


def rc(code: int, err: str = "") -> CliResult:
    return CliResult(code, "", err)


def status_doc(steps=(("wait_build", "done", "", None),)) -> dict:
    """Shaped like `status --json`: facts and go are present and must be ignored by the server."""
    return {"facts": {"youtube_id": "x"}, "go": ["go_publish"],
            "steps": [{"step": n, "group": "g", "status": s, "message": m, "next_check_at": nca}
                      for n, s, m, nca in steps]}


def intake_doc(open_rows=(), ok_keys=()) -> dict:
    return {"open": list(open_rows), "ok": list(ok_keys)}


def open_row(key, status="missing", **extra) -> dict:
    """Shaped like an open row of `intake --json`; extra fields (suggested, preview) must never be returned."""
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
    assert cli.calls[0] == [sys.executable, "-m", srv.CLI_MODULE, "status", "46", "--json"]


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
    out = srv.release_status(bad)
    assert out == {"status": "error", "broken_link": None, "since": SINCE, "retry_after_s": None}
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


def test_no_argv_element_is_ever_a_write_or_approval_word(cli):
    # Why: `--go`, tokens, `answer`, `set`, `mark` and `retry` are the engine's approval and override surface.
    srv.release_status(0)
    srv.release_status(999)
    srv.release_intake(46, "release")
    srv.release_intake(46, "clips")
    srv.release_intake(46, "all")
    assert cli.calls
    for argv in cli.calls:
        assert not FORBIDDEN_ARGV.intersection(argv), argv
        assert argv[3] in {"status", "intake"}


def test_seeded_fuzz_only_safe_argv_is_ever_spawned(cli):
    # Why: whatever a caller sends, either it is refused with zero spawns, or the spawn is the fixed read command.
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
            assert not FORBIDDEN_ARGV.intersection(argv), argv
            assert argv[3] in {"status", "intake"} and argv[-1] == "--json"
            assert argv[4].isdigit() and 0 <= int(argv[4]) <= 999
    assert refused > 0 and accepted > 0  # the fuzz exercised both paths


# ---------------------------------------------------------------------------------------------------------------
# Subprocess hygiene: shell=False, argv list, closed stdin, allowlisted environment, bounded time.
# ---------------------------------------------------------------------------------------------------------------

def test_subprocess_is_started_without_a_shell_and_with_closed_stdin(monkeypatch):
    # Why: a shell would reinterpret argv (`1; rm` style input); an inherited stdin could let the child read a TTY.
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs, argv=argv)
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(status_doc()).encode(), stderr=b"")

    monkeypatch.setattr(srv.subprocess, "run", fake_run)
    monkeypatch.setattr(srv, "spawn_cli", srv._spawn)
    monkeypatch.setattr(srv, "clock", lambda: NOW)
    srv.release_status(46)  # the intake call uses the same fake; only the first call's kwargs are asserted
    assert seen["shell"] is False
    assert isinstance(seen["argv"], list) and all(isinstance(a, str) for a in seen["argv"])
    assert seen["stdin"] is subprocess.DEVNULL
    assert seen["cwd"] == str(srv.REPO_ROOT)
    assert isinstance(seen["timeout"], int) and seen["timeout"] > 0


def test_child_environment_is_an_allowlist_and_drops_every_secret(monkeypatch):
    # Why: the release CLI can mint and spend approvals with env tokens. The MCP child must not see any of them,
    # and must run unattended.
    secrets = {srv.TOKEN_ENV: TOKEN, "SIB_CONFIRM_TOKEN": "confirmtokenfakevalue0123456789",
               "SIB_RELEASE_CHILD": "childfakevalue0123456789", "BUFFER_API_KEY": "bufferfakevalue0123456789"}
    for k, v in secrets.items():
        monkeypatch.setenv(k, v)
    envs = []

    def fake_run(argv, **kwargs):
        envs.append(kwargs["env"])
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(intake_doc()).encode(), stderr=b"")

    monkeypatch.setattr(srv.subprocess, "run", fake_run)
    srv._spawn(["x"])
    env = envs[0]
    assert set(env) <= set(srv.ENV_ALLOW) | {"SIB_UNATTENDED"}
    assert env["SIB_UNATTENDED"] == "1"
    for v in secrets.values():
        assert v not in env.values()


def test_a_timed_out_engine_is_unreachable_not_a_pass(monkeypatch):
    # Why: a hung engine proves nothing about the episode. It is reported as unreachable with a retry hint.
    def fake_run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(srv.subprocess, "run", fake_run)
    monkeypatch.setattr(srv, "spawn_cli", srv._spawn)
    out = srv.release_status(46)
    assert out == {"status": "unreachable", "broken_link": "engine", "since": SINCE, "retry_after_s": 60}


def test_spawn_failure_on_the_mac_is_unreachable_mac_server(monkeypatch):
    # Why: if the server cannot even start the interpreter, the broken link is the Mac host, not the engine.
    def fake_run(argv, **kwargs):
        raise OSError("no such interpreter")

    monkeypatch.setattr(srv.subprocess, "run", fake_run)
    monkeypatch.setattr(srv, "spawn_cli", srv._spawn)
    out = srv.release_intake(46)
    assert out == {"status": "unreachable", "broken_link": "mac_server", "since": SINCE, "retry_after_s": 60}


# ---------------------------------------------------------------------------------------------------------------
# Failure shapes: every failure is a structured shape, never data, and never a stale pass.
# ---------------------------------------------------------------------------------------------------------------

STATUS_FAILURES = [
    (rc(3), ("busy", None, 60)),  # exit 3: the state lock is held; try again, do not treat as a pass
    (rc(2), ("error", "engine", None)),  # the engine refused (no state, usage)
    (rc(2, "grants: unreadable store"), ("error", "auth", None)),
    (rc(1), ("error", "engine", None)),
    (CliResult(0, "not json", ""), ("error", "engine", None)),
    (ok({"facts": {}, "go": []}), ("error", "engine", None)),  # no steps list
    (ok(status_doc([("Bad Name", "done", "", None)])), ("error", "engine", None)),  # charset check
    (ok(status_doc([("wait_build", "finished", "", None)])), ("error", "engine", None)),  # unknown step status
    (ok(status_doc([("wait_build", "waiting", "", "not a time")])), ("error", "engine", None)),
    (rc(5), ("error", "engine", None)),  # `status` never exits 5; that is `intake` saying questions are open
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
    (ok(intake_doc([open_row("Guest Bio")])), ("error", "engine", None)),  # key charset
    (ok(intake_doc([open_row("guest_bio", "ok")])), ("error", "engine", None)),  # an open row cannot be ok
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
    assert "steps" in first and first["exit"] == 0
    cli.routes["status"] = rc(1)
    second = srv.release_status(46)
    assert second == {"status": "error", "broken_link": "engine", "since": SINCE, "retry_after_s": None}


def test_intake_rc_5_is_the_normal_open_questions_case(cli):
    # Why: exit 5 from `intake` means questions are open; that is a valid answer, not a failure.
    cli.routes["intake"] = CliResult(5, json.dumps(intake_doc([open_row("guest_bio")], ["guest_full_name"])), "")
    out = srv.release_intake(46, "release")
    assert out["rows"] == [{"key": "guest_bio", "state": "missing"}, {"key": "guest_full_name", "state": "ok"}]


# ---------------------------------------------------------------------------------------------------------------
# release_status content.
# ---------------------------------------------------------------------------------------------------------------

def test_status_steps_are_name_status_link_only(cli):
    cli.routes["status"] = ok(status_doc([("wait_build", "waiting", "polling https://example.invalid/build/1 now",
                                           "2026-12-06T12:05:00+00:00"), ("youtube_publish", "done", "", None)]))
    out = srv.release_status(46)
    assert out == {"episode": 46,
                   "steps": [{"name": "wait_build", "status": "waiting", "link": "https://example.invalid/build/1"},
                             {"name": "youtube_publish", "status": "done", "link": None}],
                   "needs_user": [], "wake_in": 300, "exit": 3}


def test_wake_in_is_the_soonest_wait_and_never_negative(cli):
    cli.routes["status"] = ok(status_doc([("a_wait", "waiting", "", "2026-12-06T12:10:00+00:00"),
                                          ("b_wait", "waiting", "", "2026-12-06T11:59:00+00:00")]))
    assert srv.release_status(46)["wake_in"] == 0  # already due: 0, not -60
    cli.routes["status"] = ok(status_doc([("a_wait", "waiting", "", "2026-12-06T12:10:00+00:00")]))
    assert srv.release_status(46)["wake_in"] == 600
    cli.routes["status"] = ok(status_doc([("a_done", "done", "", None)]))
    assert srv.release_status(46)["wake_in"] is None


@pytest.mark.parametrize("steps, open_keys, want_exit", [
    ([("a", "done", "", None)], [], 0),
    ([("a", "done", "", None), ("b", "failed", "", None)], [], 1),
    ([("a", "blocked_on_user", "", None)], [], 5),
    ([("a", "done", "", None)], ["guest_bio"], 5),
    ([("a", "blocked", "", None)], [], 4),
    ([("a", "waiting", "", None)], [], 3),
    ([("a", "pending", "", None)], [], 3),
    ([("a", "failed", "", None), ("b", "blocked_on_user", "", None)], [], 1),  # a failure outranks a question
])
def test_exit_follows_the_advance_vocabulary(cli, steps, open_keys, want_exit):
    cli.routes["status"] = ok(status_doc(steps))
    cli.routes["intake"] = CliResult(5 if open_keys else 0, json.dumps(intake_doc([open_row(k) for k in open_keys])),
                                     "")
    assert srv.release_status(46)["exit"] == want_exit


def test_needs_user_lists_keys_only_never_values(cli):
    # Why: an open row carries a suggested default and a go preview. Neither is for Maggie to read.
    cli.routes["intake"] = CliResult(5, json.dumps(intake_doc([open_row(
        "guest_bio", suggested="SECRETSUGGESTIONVALUE", preview="would run: SECRETPREVIEWVALUE")])), "")
    out = srv.release_status(46)
    assert out["needs_user"] == ["guest_bio"]
    assert "SECRETSUGGESTIONVALUE" not in json.dumps(out)
    assert "SECRETPREVIEWVALUE" not in json.dumps(out)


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

def test_planted_token_never_leaves_in_any_valid_position(cli):
    # Why: the token is planted in every position a valid-looking CLI field could carry it. None may leave.
    cli.routes["status"] = ok(status_doc([
        (f"wait_{TOKEN}", "waiting", f"see https://example.invalid/{TOKEN}/x", "2026-12-06T12:05:00+00:00")]))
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
    # Why: the property. Whatever shape the engine's output takes, the token and bearer strings never reach
    # the caller. Either the shape is refused (error) or the planted text is scrubbed out of it.
    steps = [(f"wait_{TOKEN.lower()}", "waiting", planted, "2026-12-06T12:05:00+00:00")]
    cli.routes["status"] = ok({"facts": {"note": planted}, "go": [planted], "steps": [
        {"step": s, "group": planted, "status": st, "message": m, "next_check_at": nca} for s, st, m, nca in steps]})
    cli.routes["intake"] = CliResult(5, json.dumps({"open": [open_row(planted)], "ok": [planted]}), "")
    for out in (srv.release_status(46), srv.release_intake(46)):
        text = json.dumps(out)
        assert TOKEN not in text
        assert BEARER_VALUE not in text


def test_scrub_tree_walks_keys_values_and_lists():
    # Why: the walker, not the individual shaper, is the guarantee. Keys, nested dicts and list items all pass.
    out = srv.scrub_tree({f"k_{TOKEN}": {"deep": [f"a {TOKEN} b", {"x": f"Bearer {BEARER_VALUE}"}]}})
    text = json.dumps(out)
    assert TOKEN not in text and BEARER_VALUE not in text
    assert "<redacted>" in text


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


@pytest.mark.parametrize("bad", ["has space " + "a" * 30, "tab\t" + "a" * 30, "non-ascii-é" + "a" * 30,
                                 "slash/" + "a" * 30])
def test_token_must_be_url_safe_because_it_is_sent_in_a_header(bad):
    with pytest.raises(srv.ConfigError) as info:
        srv.load_config({srv.TOKEN_ENV: bad})
    assert bad not in str(info.value)


def test_valid_config_defaults_to_loopback_and_port_8851():
    cfg = srv.load_config({srv.TOKEN_ENV: TOKEN})
    assert cfg.token == TOKEN and cfg.bind == "127.0.0.1" and cfg.port == 8851


@pytest.mark.parametrize("bind", ["mac.local", "localhost", "", "100.64.0.1:8851"])
def test_bind_must_be_an_ip_literal_not_a_name(bind):
    # Why: a hostname could resolve somewhere unexpected; the Tailscale IP is set as a literal.
    with pytest.raises(srv.ConfigError):
        srv.load_config({srv.TOKEN_ENV: TOKEN, srv.BIND_ENV: bind})


def test_tailscale_bind_address_is_accepted():
    assert srv.load_config({srv.TOKEN_ENV: TOKEN, srv.BIND_ENV: "100.64.0.1"}).bind == "100.64.0.1"


@pytest.mark.parametrize("port", ["0", "65536", "http", "-1"])
def test_port_must_be_a_valid_tcp_port(port):
    with pytest.raises(srv.ConfigError):
        srv.load_config({srv.TOKEN_ENV: TOKEN, srv.PORT_ENV: port})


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


def _run_asgi(headers, scope_type="http"):
    return asyncio.run(_asgi(headers, scope_type))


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
    # Why: Maggie's reads must never change an approval record or the release state. The server has no
    # setting that points at these files; this fuzz run (fake spawner, tmp tree) checks it writes nothing.
    # It does NOT prove the real engine is read-only: that is the engine's own code and is not run here.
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
