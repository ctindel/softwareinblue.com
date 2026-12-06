"""The outbound gate: a person at a terminal, or the release engine's child holding a token it recorded.

Why: an environment variable is not proof of anything. Only a token whose sha256 the engine recorded in the grants
store, for the same scope, not yet spent and not expired, lets an unattended run through. A token is spent once,
and two concurrent consumers must not both win.
"""
from __future__ import annotations

import hashlib
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from scripts.podcast_lib import human_gate, outbound
from scripts.podcast_lib.release.grants import GrantStore

NOW = datetime(2031, 1, 10, 12, 0, tzinfo=timezone.utc)
SCOPE = outbound.YOUTUBE_PUBLISH_SCOPE


@pytest.fixture
def no_terminal(monkeypatch):
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: False)
    monkeypatch.setattr(human_gate, "_stdout_tty", lambda: False)


def _gate(grants_dir, token, *, scope=SCOPE, now=NOW):
    outbound.require_engine_or_human("test action", episode=46, scope=scope,
                                     environ={outbound.CHILD_ENV: token}, grants_dir=grants_dir, now=now)


def test_an_all_zero_token_that_was_never_issued_is_refused(tmp_path, no_terminal):
    """Why (SEC-H1): a 32-hex value used to be enough. Nothing was recorded for it, so it is refused."""
    with pytest.raises(human_gate.HumanGateError):
        _gate(tmp_path, "0" * 32)


def test_a_token_that_is_not_the_recorded_one_is_refused(tmp_path, no_terminal):
    GrantStore(tmp_path, 46).issue_child(SCOPE, secrets.token_hex(16), NOW)
    with pytest.raises(human_gate.HumanGateError):
        _gate(tmp_path, secrets.token_hex(16))


def test_an_issued_token_passes_exactly_once(tmp_path, no_terminal):
    token = secrets.token_hex(16)
    GrantStore(tmp_path, 46).issue_child(SCOPE, token, NOW)
    _gate(tmp_path, token)  # the engine's child passes
    with pytest.raises(human_gate.HumanGateError):
        _gate(tmp_path, token)  # spent: the same token does not pass again


def test_a_token_issued_for_another_scope_is_refused(tmp_path, no_terminal):
    token = secrets.token_hex(16)
    GrantStore(tmp_path, 46).issue_child("go:spotify_publish", token, NOW)
    with pytest.raises(human_gate.HumanGateError):
        _gate(tmp_path, token)


def test_an_expired_token_is_refused(tmp_path, no_terminal):
    token = secrets.token_hex(16)
    GrantStore(tmp_path, 46).issue_child(SCOPE, token, NOW)
    with pytest.raises(human_gate.HumanGateError):
        _gate(tmp_path, token, now=NOW + timedelta(minutes=11))


def test_a_person_at_the_terminal_passes_with_no_token(tmp_path, monkeypatch):
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: True)
    monkeypatch.setattr(human_gate, "_stdout_tty", lambda: True)
    _gate(tmp_path, "")


def test_two_concurrent_consumes_of_one_token_let_exactly_one_through(tmp_path, monkeypatch):
    """Why (SEC-L3): the check and the spend must be one step. The load is slowed so an unlocked store would
    let both readers see the live record."""
    token = secrets.token_hex(16)
    GrantStore(tmp_path, 46).issue_child(SCOPE, token, NOW)
    real_load = GrantStore.load

    def slow_load(self):
        data = real_load(self)
        time.sleep(0.05)
        return data
    monkeypatch.setattr(GrantStore, "load", slow_load)
    results: list[bool] = []
    barrier = threading.Barrier(2)

    def consume():
        barrier.wait()
        results.append(GrantStore(tmp_path, 46).consume_child(SCOPE, token, NOW))
    threads = [threading.Thread(target=consume) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert sorted(results) == [False, True]


def test_the_recorded_digest_is_the_sha256_of_the_token_not_the_token(tmp_path):
    token = secrets.token_hex(16)
    GrantStore(tmp_path, 46).issue_child(SCOPE, token, NOW)
    text = (tmp_path / "Episode46.grants.json").read_text()
    assert token not in text
    assert hashlib.sha256(token.encode()).hexdigest() in text
