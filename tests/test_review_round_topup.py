"""Review round on the clip top-up and the Buffer/Drive code it relies on. One test per finding, each saying why.

(a) a rerun must not move a post that was already planned (the due time is kept in the pending marker and reused),
    and an existing Buffer post is recorded in the ledger, not refused.
(b) Asana dates move only for clips with nothing scheduled or posted before the run.
(c) the dry run shows what would be sent: payloads and the file details.
(d) a Drive file this account does not own is refused, unless the override is given, and then the owner is shown.
(f) Asana still moves the clips that were recorded before a later failure.
(g) an unreadable account does nothing, moves no dates, and exits non-zero.
(h) Asana date moves need the same typed approval as posts, even when no slot is free.
LOW: terminal output is escaped; Retry-After "inf" is not a crash; malformed API answers are a refusal or an outcome
unknown, never a traceback.
"""
from __future__ import annotations

import pytest
from typer.testing import CliRunner

from podcast import app
from scripts.podcast_lib import buffer_client as bc
from scripts.podcast_lib import buffer_publish as bp
from scripts.podcast_lib import clip_files, drive_share
from scripts.podcast_lib.posting import render_clip_post
from tests.buffer_fakes import CH_X, KEY_B, TEST_KEY
from tests.test_buffer_commands import person, set_yaml, world, yaml_of  # noqa: F401 (world is a fixture)
from tests.test_episode_and_topup_commands import three_clips  # noqa: F401 (three_clips is a fixture)
from tests.test_episode_and_topup_commands import TOPUP

RUNNER = CliRunner()


def run(*args: str):
    return RUNNER.invoke(app, list(args))


def _b_posts(world):
    return world.fake_b.tool_calls("create_post")


# ---- (a) a rerun keeps the planned time; an existing post is recorded ------------------------------

def test_a_pending_marker_keeps_the_planned_time_on_a_forced_rerun(three_clips):
    """Why: a timed-out create leaves a marker. The rerun with --force must post at the same instant, or the duplicate
    check (a two-minute window) cannot see the earlier post and the same clip can be scheduled twice."""
    three_clips.fake_b.scheduled(6, due="2030-06-01T09:00:00-04:00")
    person(three_clips)
    three_clips.fake_b.create_status = 500
    r1 = run(*TOPUP, "--post")
    assert r1.exit_code == 1, r1.output
    marker = yaml_of(three_clips)["clips"][0]["links"]["buffer_pending"]["b_x_V"]
    assert marker.get("due_at") == "2031-01-06T07:00:00-05:00"
    three_clips.fake_b.create_status = None
    r2 = run("top-up-clip-socials", "46", "--start", "2031-01-13", "--time", "07:00", "--post", "--force")
    assert r2.exit_code == 0, r2.output
    assert {p["dueAt"] for p in _b_posts(three_clips) if p["text"].startswith("Clip 1")} == {"2031-01-06T07:00:00-05:00"}


def test_an_existing_buffer_post_is_recorded_in_the_ledger_not_refused(three_clips):
    """Why: the top-up docstring promises that a post Buffer already holds is recorded, so the next run skips it.
    Refusing instead would stop the whole account on every run."""
    three_clips.fake_b.scheduled(5, due="2030-06-01T09:00:00-04:00")
    short = render_clip_post(yaml_of(three_clips), 1, short=True)
    three_clips.fake_b.posts.append({"id": "existing1", "channelId": CH_X, "text": short,
                                     "dueAt": "2031-01-06T12:00:00+00:00", "status": "scheduled", "assets": []})
    person(three_clips)
    r = run(*TOPUP, "--variants", "V", "--channels", "x", "--post")
    assert r.exit_code == 0, r.output
    assert yaml_of(three_clips)["clips"][0]["links"]["buffer"]["b_x_V"]["post_id"] == "existing1"
    assert all(p["text"] != short for p in _b_posts(three_clips))


# ---- (b) Asana only for clips with nothing scheduled or posted -----------------------------------

def test_a_partly_recorded_clip_is_not_moved_in_asana(three_clips):
    """Why: clip 1 already has a scheduled LinkedIn post. Moving its Asana date would put the task out of step with
    the post that is already scheduled."""
    three_clips.fake_b.scheduled(6, due="2030-06-01T09:00:00-04:00")
    set_yaml(three_clips, lambda m: m["clips"][0]["links"].__setitem__("buffer", {
        "linkedin_page_V": {"post_id": "x1", "account": "a", "channel": "softwareinblue",
                            "due_at": "2031-01-06T12:00:00+00:00"}}))
    three_clips.asana["add"]("ep46/clip1", None)
    r = run(*TOPUP)
    assert r.exit_code == 0, r.output
    assert "asana ep46/clip1" not in r.output


# ---- (c) the dry run shows what would be sent ----------------------------------------------------

def test_the_dry_run_shows_the_payloads_and_the_file_details(three_clips):
    """Why: a person approves what they can read. The dry run must show the text, the payloads and the file
    (name, size, digest) before anything is typed."""
    three_clips.fake_b.scheduled(6, due="2030-06-01T09:00:00-04:00")
    r = run(*TOPUP)
    assert r.exit_code == 0, r.output
    assert '"mode": "customScheduled"' in r.output
    assert "SIB_E46_clip1V.mov" in r.output and "sha256" in r.output
    assert "Clip 1" in r.output


# ---- (d) a file we do not own is refused unless overridden ---------------------------------------

def _foreign_drive_file(monkeypatch, tmp_path):
    monkeypatch.setattr(drive_share, "episode_dir_default", lambda n: tmp_path)
    monkeypatch.setattr(drive_share, "ensure_episode_folder", lambda episode, create=False: "folder1")
    monkeypatch.setattr(drive_share, "_gws", lambda args, *a, **k: {"files": [{
        "id": "1AbCdEfGhIjKlMnOpQrSt", "name": "SIB_E46_clip1V.mov", "mimeType": "video/quicktime", "size": "100",
        "md5Checksum": "m", "modifiedTime": "2026-12-01T00:00:00Z", "ownedByMe": False,
        "owners": [{"emailAddress": "someone.else@example.com"}]}]})


def test_a_drive_file_not_owned_by_us_is_refused_and_the_owner_is_named(monkeypatch, tmp_path):
    """Why: a foreign file could be made public under our name and then unshared by its owner underneath a post."""
    _foreign_drive_file(monkeypatch, tmp_path)
    with pytest.raises(clip_files.ClipFileError, match="someone.else@example.com"):
        drive_share.clip_ref(46, 1, "V")


def test_the_override_uses_a_foreign_file_and_still_names_its_owner(monkeypatch, tmp_path):
    _foreign_drive_file(monkeypatch, tmp_path)
    ref = drive_share.clip_ref(46, 1, "V", allow_foreign_owner=True)
    assert ref.owned_by_me is False and ref.owner == "someone.else@example.com"


# ---- (f) Asana still moves the clips recorded before a later failure -----------------------------

def test_asana_still_moves_clips_recorded_before_a_later_failure(three_clips):
    """Why: clip 1 is on Buffer when clip 2 is refused. Its Asana date must follow the post, or the task lies."""
    three_clips.fake_b.scheduled(0, due="2030-06-01T09:00:00-04:00")
    three_clips.fake_b.accounts[0]["limits"]["scheduledPosts"] = 20
    three_clips.fake.limit = 20
    three_clips.asana["add"]("ep46/clip1", None)
    calls = {"n": 0}

    def reply(args):
        calls["n"] += 1
        if calls["n"] <= 4:
            return {"post": {"id": f"{calls['n']:024x}", "status": "scheduled"}}
        return {"message": "rejected by the test"}
    three_clips.fake_b.create_reply = reply
    person(three_clips)
    r = run(*TOPUP, "--post", "--variants", "V,H")
    assert r.exit_code == 1, r.output
    moved = [a.changes for a in three_clips.asana["executed"] if a.task.key == "ep46/clip1"]
    assert moved, r.output


# ---- (g) an unreadable account: nothing for it, no dates, non-zero -------------------------------

def test_an_unreadable_account_in_post_does_nothing_for_it_moves_no_dates_and_exits_nonzero(three_clips, monkeypatch):
    real_load = bc.load_key

    def no_b(*a, account="a", **k):
        if account == "b":
            raise bc.BufferError("CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY is not set in scripts/podcast_lib/.env")
        return real_load(*a, account=account, **k)
    monkeypatch.setattr(bc, "load_key", no_b)
    three_clips.asana["add"]("ep46/clip1", None)
    person(three_clips)
    r = run(*TOPUP, "--post")
    assert r.exit_code != 0, r.output
    assert _b_posts(three_clips) == [] and three_clips.fake.tool_calls("create_post") == []
    assert three_clips.asana["executed"] == []


# ---- (h) Asana date moves need the same typed approval -------------------------------------------

def test_asana_date_moves_need_the_typed_approval_even_when_no_slot_is_free(three_clips):
    """Why: with the plan full, nothing is posted, but the pending clips' dates still move in Asana. That is a change
    the owner must approve, the same as a post."""
    three_clips.fake_b.scheduled(10, due="2030-06-01T09:00:00-04:00")
    three_clips.asana["add"]("ep46/clip1", None)
    r = run(*TOPUP, "--post")
    assert r.exit_code == 2, r.output
    assert three_clips.asana["executed"] == []


# ---- LOW ------------------------------------------------------------------------------------------

def test_terminal_text_from_buffer_is_escaped():
    """Why: a post id, link or error from Buffer is printed to a terminal. Escape codes must show, not act."""
    assert "\x1b" not in bp.terminal_text("abc\x1b[31m-def")
    assert bp.terminal_text("https://x.example/ok") == "https://x.example/ok"
    assert len(bp.terminal_text("a" * 1000)) <= 240


def test_retry_after_inf_or_nan_is_treated_as_unknown_not_a_crash():
    """Why: a Retry-After of 'inf' made int() raise OverflowError, which escaped the client's error handling."""
    assert bc.retry_after_seconds("inf") == 0
    assert bc.retry_after_seconds("nan") == 0
    assert bc.retry_after_seconds("1e400") == 0
    assert bc.retry_after_seconds("120") == 120


def test_a_malformed_write_answer_is_an_outcome_unknown_and_a_malformed_read_a_buffer_error():
    """Why: a create that answers with a shape we do not read may have created the post. It must say so (OutcomeUnknown),
    not raise AttributeError; a read that cannot be read is a BufferError."""
    c = bc.BufferClient(TEST_KEY)
    bad = {"result": {"content": ["not-a-dict-item"]}}
    with pytest.raises(bc.OutcomeUnknown):
        c._unwrap("create_post", bad, write=True)
    with pytest.raises(bc.BufferError):
        c._unwrap("list_posts", bad, write=False)
    with pytest.raises(bc.BufferError):
        c._unwrap("list_posts", {"result": "a string, not an object"}, write=False)
    with pytest.raises(bc.OutcomeUnknown):
        c._unwrap("create_post", {"result": "a string"}, write=True)


def test_a_failure_after_hosting_prints_the_public_urls(three_clips):
    """Why: hosting makes a file public before the post. If the run then fails, the person must see which URLs are
    now public, so they can check them."""
    three_clips.fake_b.scheduled(6, due="2030-06-01T09:00:00-04:00")
    person(three_clips)
    three_clips.fake_b.create_status = 500
    r = run(*TOPUP, "--post")
    assert r.exit_code == 1, r.output
    assert "shared (public) URLs from this run: https://drive.usercontent.google.com/download?id=" in r.output
