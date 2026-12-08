"""asana_client: retry policy (GET only), write refusal, log hygiene, token loading. Fake transport only."""
from __future__ import annotations

import json
import os
import stat

import httpx
import pytest

from scripts.podcast_lib.asana_client import (
    AsanaClient, AsanaError, AsanaRateLimited, AsanaRefused, OutcomeUnknown, WritesDisabled, load_token,
)

TOKEN = "PAT-SENTINEL-0123456789abcdef"


def client_for(handler, tmp_path, *, writes=True, sleeps=None):
    log = tmp_path / "sib-asana" / "writes.jsonl"
    return AsanaClient(TOKEN, writes_enabled=writes, transport=httpx.MockTransport(handler),
                       log_path=log, sleep=(sleeps.append if sleeps is not None else (lambda s: None)))


def test_get_retries_429_honouring_retry_after(tmp_path):
    calls, sleeps = [], []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"})
        return httpx.Response(200, json={"data": {"gid": "1"}, "next_page": None})

    with client_for(handler, tmp_path, sleeps=sleeps) as c:
        assert c.get("/users/me") == {"gid": "1"}
    assert len(calls) == 2
    assert 2 <= sleeps[0] <= 3  # Retry-After plus jitter


def test_get_gives_up_after_bounded_attempts(tmp_path):
    def handler(request):
        return httpx.Response(429, headers={"Retry-After": "1"})

    with client_for(handler, tmp_path) as c, pytest.raises(AsanaRateLimited):
        c.get("/users/me")


def test_write_is_never_retried_on_429(tmp_path):
    calls = []

    def handler(request):
        calls.append(request.method)
        return httpx.Response(429, headers={"Retry-After": "1"})

    with client_for(handler, tmp_path) as c, pytest.raises(AsanaRateLimited):
        c.post("/tasks", {"name": "x"}, op="create_task", key="ep1/clip1")
    assert calls == ["POST"]
    # a refused write is still logged, with its outcome, so the log is a complete record
    records = [json.loads(x) for x in (tmp_path / "sib-asana" / "writes.jsonl").read_text().splitlines()]
    assert [r["phase"] for r in records] == ["attempt", "result"] and records[1]["status"] == 429


def test_timeout_on_a_write_is_outcome_unknown_and_not_retried(tmp_path):
    calls = []

    def handler(request):
        calls.append(request.method)
        raise httpx.ReadTimeout("slow", request=request)

    with client_for(handler, tmp_path) as c, pytest.raises(OutcomeUnknown):
        c.put("/tasks/1", {"completed": True}, op="complete", key="k")
    assert calls == ["PUT"]


def test_5xx_on_a_write_is_outcome_unknown(tmp_path):
    def handler(request):
        return httpx.Response(503, text="busy")

    with client_for(handler, tmp_path) as c, pytest.raises(OutcomeUnknown):
        c.post("/tasks", {"name": "x"}, op="create_task")


def test_4xx_on_a_write_is_refused_not_unknown(tmp_path):
    def handler(request):
        return httpx.Response(400, json={"errors": [{"message": "bad field"}]})

    with client_for(handler, tmp_path) as c, pytest.raises(AsanaRefused, match="bad field"):
        c.post("/tasks", {"name": "x"}, op="create_task")


def test_read_only_client_sends_nothing_for_a_write(tmp_path):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"data": {}})

    with client_for(handler, tmp_path, writes=False) as c, pytest.raises(WritesDisabled):
        c.post("/tasks", {"name": "x"}, op="create_task")
    assert calls == []


def test_only_get_post_put_are_allowed(tmp_path):
    with client_for(lambda r: httpx.Response(200, json={}), tmp_path) as c:
        with pytest.raises(AsanaError, match="not allowed"):
            c._request("DELETE", "/tasks/1")


def test_pagination_follows_offset(tmp_path):
    seen = []

    def handler(request):
        seen.append(request.url.params.get("offset"))
        if request.url.params.get("offset") is None:
            return httpx.Response(200, json={"data": [{"gid": "a"}], "next_page": {"offset": "tok2"}})
        return httpx.Response(200, json={"data": [{"gid": "b"}], "next_page": None})

    with client_for(handler, tmp_path) as c:
        assert [x["gid"] for x in c.get_all("/projects/1/tasks")] == ["a", "b"]
    assert seen == [None, "tok2"]


def test_write_log_is_private_and_holds_names_not_bodies(tmp_path):
    def handler(request):
        return httpx.Response(201, json={"data": {"gid": "9"}})

    with client_for(handler, tmp_path) as c:
        c.post("/tasks", {"name": "Secret title", "notes": "SECRET BODY TEXT"}, op="create_task", key="ep1/clip1")
    log = tmp_path / "sib-asana" / "writes.jsonl"
    text = log.read_text()
    assert TOKEN not in text and "SECRET BODY TEXT" not in text and "Secret title" not in text
    records = [json.loads(line) for line in text.splitlines()]
    assert [r["phase"] for r in records] == ["attempt", "result"]
    assert records[0]["fields"] == ["name", "notes"] and records[0]["key"] == "ep1/clip1"
    assert stat.S_IMODE(os.stat(log).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(log.parent).st_mode) == 0o700


def test_token_from_environment_then_file(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("OTHER=1\nASANA_PAT='from-file'\n")
    env_file.chmod(0o600)
    assert load_token(env_file, environ={"ASANA_PAT": "from-env"}) == "from-env"
    assert load_token(env_file, environ={}) == "from-file"
    with pytest.raises(AsanaError) as ei:
        load_token(tmp_path / "missing.env", environ={})
    assert "from-file" not in str(ei.value)


def test_a_readable_env_file_is_refused_and_its_token_is_never_read(tmp_path):
    """Why: a .env other users can read is a token other users can read. Refuse it; say so; never echo it."""
    env_file = tmp_path / ".env"
    env_file.write_text("ASANA_PAT='from-file'\n")
    env_file.chmod(0o644)
    with pytest.raises(AsanaError, match="unsafe") as ei:
        load_token(env_file, environ={})
    assert "from-file" not in str(ei.value)


def test_an_unreadable_2xx_on_a_write_is_outcome_unknown_and_not_retried(tmp_path):
    calls = []

    def handler(request):
        calls.append(request.method)
        return httpx.Response(200, text="<html>gateway</html>")

    with client_for(handler, tmp_path) as c, pytest.raises(OutcomeUnknown) as ei:
        c.post("/tasks", {"name": "x"}, op="create_task")
    assert "may or may not have been applied" in str(ei.value) and "Re-plan" in str(ei.value)
    assert calls == ["POST"]


def test_an_unreadable_2xx_on_a_read_is_a_plain_error_not_outcome_unknown(tmp_path):
    def handler(request):
        return httpx.Response(200, text="<html>")

    with client_for(handler, tmp_path) as c, pytest.raises(AsanaError) as ei:
        c.get("/users/me")
    assert not isinstance(ei.value, OutcomeUnknown)


def test_default_arguments_resolve_the_patched_paths_at_call_time(monkeypatch, tmp_path):
    """Defaults are looked up when the call runs, so the conftest's patched ENV_PATH and LOG_PATH are
    the ones used. Reverting to import-time defaults makes this fail: the real .env would be read."""
    from scripts.podcast_lib import asana_client

    env = tmp_path / "patched.env"
    env.write_text("ASANA_PAT=from-patched-file\n")
    env.chmod(0o600)  # read_env_file refuses anything that is not 0600 and owned by the user
    monkeypatch.setattr(asana_client, "ENV_PATH", env)
    read_the_patched_file = load_token(environ={}) == "from-patched-file"
    # a boolean, not the token: if this fails, pytest must not print the real .env value
    assert read_the_patched_file, "load_token did not read the patched ENV_PATH"

    log = tmp_path / "patched-log" / "writes.jsonl"
    monkeypatch.setattr(asana_client, "LOG_PATH", log)
    transport = httpx.MockTransport(lambda request: httpx.Response(201, json={"data": {"gid": "1"}}))
    with AsanaClient(TOKEN, writes_enabled=True, transport=transport, sleep=lambda s: None) as c:
        c.post("/tasks", {"name": "x"}, op="create_task")
    assert log.exists() and "create_task" in log.read_text()
