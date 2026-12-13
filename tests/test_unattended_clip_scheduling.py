"""Unattended clip scheduling (--unattended with --post) fails closed. One test per refusal, and the success path.

Why: with nobody at the terminal, the only protection is the checks themselves. Each refusal below is a way a post
could go out that a person would have stopped: draft text, a file we do not own, a wrong file name, a platform over its
limit, a pending marker from an earlier run, a run over its cap, an unknown outcome. Each must refuse the whole run and
create nothing; the success path must leave a log and a summary the owner can read.
"""
from __future__ import annotations

import os
import stat

import pytest
from typer.testing import CliRunner

from podcast import app
from scripts.podcast_lib import unattended as ua
from scripts.podcast_lib.drive_share import ClipRef
from tests.test_buffer_commands import CLIP_SOCIAL, set_yaml, world, yaml_of  # noqa: F401 (world is a fixture)
from tests.test_episode_and_topup_commands import TOPUP, three_clips  # noqa: F401 (three_clips is a fixture)

RUNNER = CliRunner()
UNATTENDED = ["--unattended", "--post"]


def run(*args: str):
    return RUNNER.invoke(app, list(args))


@pytest.fixture(autouse=True)
def log_file(tmp_path, monkeypatch):
    path = tmp_path / "logs" / "unattended.jsonl"
    monkeypatch.setenv(ua.LOG_ENV, str(path))
    return path


def creates(world):
    return world.fake.tool_calls("create_post") + world.fake_b.tool_calls("create_post")


# ---- the flags that unattended mode never takes -------------------------------------------------

def test_unattended_without_post_is_refused_not_a_dry_run(three_clips):
    r = run(*TOPUP, "--unattended")
    assert r.exit_code == 2 and creates(three_clips) == []


def test_unattended_never_takes_force(three_clips):
    r = run(*TOPUP, *UNATTENDED, "--force")
    assert r.exit_code == 2 and "never takes --force" in r.output and creates(three_clips) == []


def test_unattended_never_takes_the_foreign_owner_override(three_clips):
    r = run(*TOPUP, *UNATTENDED, "--allow-foreign-owner")
    assert r.exit_code == 2 and creates(three_clips) == []


# ---- the checks: each refuses the whole run ----------------------------------------------------

def test_unpromoted_episode_draft_text_refuses_the_run(three_clips):
    set_yaml(three_clips, lambda m: m["episode"].__setitem__("drafts_pending", {"x": "draft"}))
    r = run(*TOPUP, *UNATTENDED)
    assert r.exit_code == 2 and "drafts_pending" in r.output and creates(three_clips) == []


def test_unpromoted_clip_draft_text_refuses_that_clip(three_clips):
    set_yaml(three_clips, lambda m: m["clips"][0].__setitem__("drafts_pending", {"x": "draft"}))
    r = run(*TOPUP, *UNATTENDED)
    assert r.exit_code == 2 and "clip 1 has drafts_pending" in r.output and creates(three_clips) == []


def test_a_pending_marker_from_an_earlier_run_refuses_the_run(three_clips):
    set_yaml(three_clips, lambda m: m["clips"][0]["links"].__setitem__("buffer_pending", {
        "linkedin_page_V": {"channel": "softwareinblue", "text_sha256": "x", "at": "2030-01-01T00:00:00+00:00",
                            "due_at": "2031-01-06T07:00:00-05:00"}}))
    r = run(*TOPUP, *UNATTENDED)
    assert r.exit_code == 2 and "pending marker" in r.output and creates(three_clips) == []


def test_a_cap_smaller_than_one_clip_says_so_and_exits_nonzero(three_clips):
    """Why: clip 1 needs 6 posts and the cap is 3. No whole clip can ever fit, so the run is misconfigured: it must say
    so clearly and exit non-zero, not quietly do nothing. It never splits a clip."""
    r = run(*TOPUP, *UNATTENDED, "--max-posts", "3")
    assert r.exit_code == 2, r.output
    assert "--max-posts 3 is smaller than one clip" in r.output and "clip 1 needs 6 posts" in r.output
    assert creates(three_clips) == []


def test_a_file_name_that_is_not_the_exact_pattern_is_refused():
    reason = ua.naming_reason(46, 1, "V", "SIB_E46_clip1 V.mov")
    assert reason and "not named SIB_E46_clip1V" in reason
    assert ua.naming_reason(46, 1, "V", "SIB_E46_clip1V.mov") is None


def test_a_drive_file_this_account_does_not_own_is_refused_and_the_owner_is_named():
    foreign = ClipRef(name="SIB_E46_clip1V.mov", size=1, md5="m", modified=None, drive_id="x", owned_by_me=False,
                      owner="someone@example.com")
    reason = ua.ownership_reason(foreign)
    assert reason and "someone@example.com" in reason
    local = ClipRef(name="SIB_E46_clip1V.mov", size=1, md5="m", modified=None, local=None, owned_by_me=None)
    assert ua.ownership_reason(local) is not None  # a Drive ref with no ownership fact is refused too


def test_clip_reasons_collects_every_reason_at_once():
    """Why: the owner must see all the reasons a clip is held, not only the first."""
    meta = {"episode": {"drafts_pending": {"a": "b"}}, "clips": [{"number": 1}]}
    ref = ClipRef(name="wrong.mov", size=1, md5="m", modified=None, owned_by_me=True)
    reasons = ua.clip_reasons(meta=meta, episode=46, clip=1, variants={"V": ref}, markers={"b_x_V": {}})
    assert len(reasons) == 3  # draft text, file name, pending marker
# ---- an unknown outcome stops the run and leaves a marker for a person --------------------------

def test_an_unknown_outcome_stops_the_run_and_leaves_its_marker(three_clips):
    three_clips.fake_b.scheduled(0, due="2030-06-01T09:00:00-04:00")
    three_clips.fake_b.accounts[0]["limits"]["scheduledPosts"] = 20
    three_clips.fake.limit = 20
    three_clips.fake_b.create_status = 500
    r = run(*TOPUP, *UNATTENDED, "--max-posts", "30")
    assert r.exit_code == 1, r.output
    marker_clip1 = yaml_of(three_clips)["clips"][0]["links"]["buffer_pending"]
    assert marker_clip1  # the create may exist: the marker stays for a person
    assert "stopped after clip 1" in r.output  # clip 2 was not attempted
    assert yaml_of(three_clips)["clips"][1]["links"].get("buffer_pending") is None


# ---- the success path: no person, a log, and a summary ------------------------------------------

def test_a_clean_unattended_run_schedules_without_a_person_and_logs_what_it_did(three_clips, log_file):
    three_clips.fake_b.scheduled(6, due="2030-06-01T09:00:00-04:00")
    r = run(*TOPUP, *UNATTENDED)
    assert r.exit_code == 0, r.output
    assert "unattended: 6 post(s) scheduled" in r.output  # clip 1: LinkedIn page, X, Instagram, each V and H
    assert "SIB_E46_clip1V.mov" in r.output and "2031-01-06T07:00" in r.output
    assert log_file.is_file() and stat.S_IMODE(os.stat(log_file).st_mode) == 0o600
    lines = log_file.read_text().splitlines()
    assert len(lines) == 6
    import json
    first = json.loads(lines[0])
    assert {"text", "file", "dueAt", "channel", "account", "post_id", "clip"} <= set(first)
    assert first["file"].startswith("SIB_E46_clip1")


def test_unattended_publish_clip_socials_posts_without_a_person_and_refuses_a_bad_clip(world):
    r = run(*CLIP_SOCIAL, *UNATTENDED)
    assert r.exit_code == 0, r.output
    assert len(world.fake.tool_calls("create_post")) + len(world.fake_b.tool_calls("create_post")) == 6
    bad = run(*CLIP_SOCIAL, *UNATTENDED, "--max-posts", "2")
    assert bad.exit_code == 2 and "unattended cap is 2" in bad.output


def test_unattended_never_moves_asana_dates_for_pending_clips(three_clips):
    """Why: a pending clip's planned date is a change the owner approves with the typed digest. Unattended, nothing
    is approved for it, so its Asana date stays."""
    three_clips.fake_b.scheduled(10, due="2030-06-01T09:00:00-04:00")  # the plan is full: every clip is pending
    three_clips.asana["add"]("ep46/clip1", None)
    r = run(*TOPUP, *UNATTENDED)
    assert r.exit_code == 0, r.output
    assert three_clips.asana["executed"] == []


def _one_entry() -> dict:
    return ua.entry(episode=46, clip=1, channel="X", account="b", due_at="2031-01-06T07:00:00-05:00", file="f.mov",
                    text="a post", post_id="p1")


def test_an_existing_log_file_is_tightened_to_0600_on_the_next_write(tmp_path):
    """Why: the log holds the full text of every scheduled post. A log that already exists at 0644 (from an earlier
    run, a copy, a restore) must not keep its open mode and let other users on the machine read the posts."""
    target = tmp_path / "unattended.jsonl"
    target.write_text("earlier line\n")
    target.chmod(0o644)
    ua.log_entries([_one_entry()], path=target)
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600


def test_a_new_log_folder_is_created_0700(tmp_path):
    """Why: the folder is the default ~/.config/sib-buffer, which holds only this log. A new one is private."""
    target = tmp_path / "sib-buffer" / "unattended.jsonl"
    ua.log_entries([_one_entry()], path=target)
    assert stat.S_IMODE(os.stat(target.parent).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600


def test_every_post_is_logged_even_when_the_summary_fails_after_it(three_clips, log_file, monkeypatch):
    """Why: the log is the owner's record of what an unattended run posted. A post that reached Buffer must have its
    line before anything else in the run can fail; a failing summary must not leave posts with no log line."""
    three_clips.fake_b.scheduled(6, due="2030-06-01T09:00:00-04:00")

    def broken_summary(entries):
        raise RuntimeError("the summary broke after the posts")
    monkeypatch.setattr(ua, "summary_lines", broken_summary)
    run(*TOPUP, *UNATTENDED)
    assert len(creates(three_clips)) == 6
    assert log_file.is_file() and len(log_file.read_text().splitlines()) == 6


def test_publish_clip_socials_logs_its_posts_before_the_summary_can_fail(world, log_file, monkeypatch):
    """Why: the same rule as top-up (F-6), for the single-clip command: a post in Buffer must have its log line before
    the summary, which is only printed text, can raise."""
    def broken_summary(entries):
        raise RuntimeError("the summary broke after the posts")
    monkeypatch.setattr(ua, "summary_lines", broken_summary)
    run(*CLIP_SOCIAL, *UNATTENDED)
    assert len(creates(world)) == 6  # clip 1, both variants, on the company page, X and Instagram
    assert log_file.is_file() and len(log_file.read_text().splitlines()) == 6
