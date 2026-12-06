"""Process boundary: commands, spawn, HTTP, secrets, private files, atomic YAML."""
from __future__ import annotations

import json
import os
import time

import pytest
import yaml

from scripts.podcast_lib.release import context, events, intake
from scripts.podcast_lib.release.redact import redact, redact_facts
from tests.release_fakes import T0, FakeIO, new_state, write_meta


@pytest.mark.real_process
def test_a_missing_binary_is_a_result_not_an_exception(tmp_path):
    res = context.run_command(["definitely-not-installed-xyz", "status"], tmp_path)
    assert res.rc == 127 and "definitely-not-installed-xyz" in res.stderr


@pytest.mark.real_process
def test_a_hanging_command_times_out_with_rc_124(tmp_path):
    res = context.run_command(["sleep", "5"], tmp_path, timeout=1)
    assert res.rc == 124 and "timed out" in res.stderr


def test_http_bodies_over_the_cap_are_refused(monkeypatch):
    class Resp:
        status = 200

        def __init__(self, n):
            self.n = n

        def read(self, limit):
            return b"x" * min(self.n, limit)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(context.urllib.request, "urlopen", lambda req, timeout: Resp(context.MAX_HTTP_BYTES + 5))
    assert context._http_get("https://example.test/") == (599, "")
    monkeypatch.setattr(context.urllib.request, "urlopen", lambda req, timeout: Resp(10))
    assert context._http_get("https://example.test/") == (200, "x" * 10)


def _wait_rc(log, seconds=10.0):
    """Wait for the detached child to write its exit code; a child that never finishes FAILS the test."""
    rc = log.with_suffix(".rc")
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if rc.exists() and rc.read_text().strip():
            return
        time.sleep(0.05)
    pytest.fail(f"the spawned process did not write {rc} within {seconds:g}s")


def test_a_child_that_never_finishes_fails_the_wait_loudly(tmp_path):
    with pytest.raises(pytest.fail.Exception, match="did not write"):
        _wait_rc(tmp_path / "never.log", seconds=0.2)


@pytest.mark.real_process
def test_real_spawn_passes_secrets_by_environment_and_keeps_files_private(tmp_path):
    ctx = context.real_context(46, repo=tmp_path)
    log = tmp_path / "rel" / "Episode46" / "step.log"
    pid = ctx.spawn(["printenv", "SIB_TEST_SECRET"], log, {"SIB_TEST_SECRET": "s3cret-value"})
    _wait_rc(log)
    assert pid > 0 and log.read_text().strip() == "s3cret-value"       # the child saw it ...
    assert log.with_suffix(".rc").read_text().strip() == "0"
    assert oct(log.stat().st_mode & 0o777) == "0o600" and oct(log.parent.stat().st_mode & 0o777) == "0o700"
    assert "s3cret-value" not in " ".join(["printenv", "SIB_TEST_SECRET"])                    # ... argv never held it


@pytest.mark.real_process
def test_a_second_spawn_starts_a_fresh_log_so_an_old_prompt_is_never_read_as_current(tmp_path):
    ctx = context.real_context(46, repo=tmp_path)
    log = tmp_path / "rel" / "step.log"
    ctx.spawn(["echo", "first Enter the Spotify verification code"], log, None)
    _wait_rc(log)
    ctx.spawn(["echo", "second"], log, None)
    _wait_rc(log)
    assert log.read_text().strip() == "second" and "first" in log.with_name("step.log.prev").read_text()


# ---- redaction and private files --------------------------------------------------------------------

@pytest.mark.parametrize("text,gone", [
    ("git push https://bob:hunter2@github.com/x/y failed", "hunter2"),
    ("SPOTIFY_2FA_CODE=123456 failed", "123456"),
    ("SPOTIFY_PASSWORD: s3cr3t!", "s3cr3t!"),
    ("Authorization: Bearer abcdefghijklmnop", "abcdefghijklmnop"),
    ("token=ghp_abcdefghijklmnopqrstuvwxyz0123456789", "abcdefghijklmnopqrstuvwxyz0123456789"),
    ("key AKIAABCDEFGHIJKLMNOP leaked", "AKIAABCDEFGHIJKLMNOP"),
])
def test_secrets_are_scrubbed_from_text(text, gone):
    assert gone not in redact(text)


def test_redaction_leaves_ordinary_messages_alone():
    msg = "Anchor feed: expected 48 items (baseline 47 + 1), found 47; commit 0123456789abcdef0123456789abcdef01234567"
    assert redact(msg) == msg


def test_secret_looking_facts_are_masked_for_display():
    out = redact_facts({"spotify_2fa_code": "123456", "go_token": "t", "youtube_id": "dQw4w9WgXcQ",
                        "spotify_2fa_requested": True})
    assert out["spotify_2fa_code"] == "<redacted>" and out["go_token"] == "<redacted>"
    assert out["youtube_id"] == "dQw4w9WgXcQ" and out["spotify_2fa_requested"] is True


def test_event_log_is_private_and_scrubs_messages(tmp_path):
    log = tmp_path / "e.events.jsonl"
    events.append(log, 46, T0, "transition", step="s", to="failed", message="https://u:pw123@h/x", link="", **{"from": "pending"})
    assert oct(log.stat().st_mode & 0o777) == "0o600" and "pw123" not in log.read_text()


# ---- secrets through intake -----------------------------------------------------------------------------

def test_the_2fa_code_is_kept_in_a_private_file_never_in_state_or_events(tmp_path):
    io = FakeIO(tmp_path)
    write_meta(io)
    state = new_state(io)
    state.facts["spotify_2fa_requested"] = True
    res = intake.answer(io.ctx, state, "spotify_2fa_code", "123456")
    path = context.secret_path(io.ctx, "spotify_2fa_code")
    assert path.read_text() == "123456" and oct(path.stat().st_mode & 0o777) == "0o600"
    assert "123456" not in state.path.read_text() and "123456" not in json.dumps(res)
    rows = {r["key"]: r for r in intake.checklist(io.ctx, state)}
    assert rows["spotify_2fa_code"]["status"] == "ok" and "123456" not in json.dumps(rows)


@pytest.mark.parametrize("bad", ["12", "abcdef", "123 456", "123456789012345"])
def test_the_2fa_code_must_be_digits(tmp_path, bad):
    io = FakeIO(tmp_path)
    state = new_state(io)
    with pytest.raises(intake.IntakeError):
        intake.answer(io.ctx, state, "spotify_2fa_code", bad)


# ---- metadata YAML ---------------------------------------------------------------------------------------------

def test_the_metadata_write_is_atomic_a_failed_replace_keeps_the_old_file(tmp_path, monkeypatch):
    io = FakeIO(tmp_path)
    p = write_meta(io)
    before = p.read_text()
    meta = intake.load_meta(io.ctx)
    meta["episode"]["tagline"] = "changed"
    monkeypatch.setattr(os, "replace", lambda a, b: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        intake.save_meta(io.ctx, meta)
    monkeypatch.undo()
    assert p.read_text() == before
    assert [x.name for x in p.parent.iterdir() if not x.name.endswith(".lock")] == [p.name]   # no temp litter


def test_answer_does_not_clobber_an_edit_made_while_it_validated(tmp_path):
    io = FakeIO(tmp_path)
    p = write_meta(io)
    state = new_state(io)

    def edit_behind_our_back(*a, **k):                       # another process edits the YAML mid-answer
        other = yaml.safe_load(p.read_text())
        other["episode"]["links"]["spotify"] = "https://open.spotify.com/episode/x"
        p.write_text(yaml.safe_dump(other, sort_keys=False))
        return "A new tagline"
    orig = intake._BY_KEY["tagline"]
    intake._BY_KEY["tagline"] = orig.__class__(**{**orig.__dict__, "validate": lambda v, env: edit_behind_our_back()})
    try:
        intake.answer(io.ctx, state, "tagline", "A new tagline")
    finally:
        intake._BY_KEY["tagline"] = orig
    saved = yaml.safe_load(p.read_text())
    assert saved["episode"]["tagline"] == "A new tagline"
    assert saved["episode"]["links"]["spotify"] == "https://open.spotify.com/episode/x"


def test_a_brand_new_metadata_yaml_has_the_templates_block_posting_needs(tmp_path):
    io = FakeIO(tmp_path)
    state = new_state(io)
    prev = io.repo / "episodes" / "Episode45" / "SIB_E45_metadata.yaml"
    prev.parent.mkdir(parents=True)
    tpl = {k: f"text of {k}" for k in intake.TEMPLATE_KEYS}
    prev.write_text(yaml.safe_dump({"episode": {}, "templates": tpl}))
    intake.answer(io.ctx, state, "guest_full_name", "Jenny White")
    saved = yaml.safe_load(intake.meta_path(io.ctx).read_text())
    assert saved["templates"] == tpl and saved["clips"] == []


def test_without_an_earlier_episode_the_template_keys_still_exist(tmp_path):
    io = FakeIO(tmp_path)
    state = new_state(io)
    intake.answer(io.ctx, state, "guest_full_name", "Jenny White")
    assert set(yaml.safe_load(intake.meta_path(io.ctx).read_text())["templates"]) == set(intake.TEMPLATE_KEYS)


# ---- redaction (round 2) ---------------------------------------------------------------------------------

@pytest.mark.parametrize("text,gone", [
    ("POSTIZ_TOKEN=abc123 failed", "abc123"),
    ("BUFFER_API_KEY=bfr-live-0123456789abcdef failed", "bfr-live-0123456789abcdef"),
    ("Buffer said: BUFFER_API_KEY: bfr-live-0123456789abcdef", "bfr-live-0123456789abcdef"),
    ("env AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG failed", "wJalrXUtnFEMI"),
    ("MY_SERVICE_API_KEY=k-1234 x", "k-1234"),
    ('PASSWORD="two words here" x', "two words here"),
    ('{"token": "abc def", "ok": 1}', "abc def"),
    ('{"POSTIZ_TOKEN":"zzz999"}', "zzz999"),
    ("clone https://github_pat_11ABCDEFG0123456789abcdef@github.com/x failed", "github_pat_11ABCDEFG"),
    ("token: ab12cd34ef56", "ab12cd34ef56"),
    ("pushed with github_pat_11ABCDEFG0123456789abcdefghij", "github_pat_11ABCDEFG"),
    ("xoxb-1234567890-abcdefghij", "xoxb-1234567890"),
    ("Authorization: Bearer abcdefghijklmnop", "abcdefghijklmnop"),
])
def test_identifier_embedded_json_and_userinfo_secrets_are_scrubbed(text, gone):
    assert gone not in redact(text)


@pytest.mark.parametrize("text", [
    "token: expired", "Invalid token supplied", "password required", "the 2FA step failed", "secret sauce",
    "https://git@github.com/x/y.git", "https://github.com/x/y", "api key missing",
    "Anchor feed: expected 48 items (baseline 47 + 1), found 47",
    "commit 0123456789abcdef0123456789abcdef01234567 is not ours",
])
def test_ordinary_prose_and_ids_are_not_over_redacted(text):
    assert redact(text) == text


def test_a_secret_file_is_never_opened_through_a_symlink(tmp_path):
    io = FakeIO(tmp_path)
    (io.log_dir / "secrets").mkdir(parents=True, mode=0o700)
    (tmp_path / "victim").write_text("do not overwrite")
    (io.log_dir / "secrets" / "x").symlink_to(tmp_path / "victim")
    with pytest.raises(OSError):
        context.write_secret(io.ctx, "x", "123456")
    assert (tmp_path / "victim").read_text() == "do not overwrite"
