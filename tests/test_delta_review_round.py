"""Delta review of a9bd183. One test per finding; each fails on a9bd183 and passes after its fix.

1 an OutcomeUnknown on one account stops all posting, on the other account too.
2 posts created before a failure are logged and summarised (also the ones inside the failed account).
3 a YAML null or blank field refuses: it must never render as the text "None".
4 the unattended cap trims to whole clips and schedules what fits; the default cap fits one clip on every channel.
5 a platform that skips a clip (unconnected channel, a variant it cannot take, a limit) is a skip, not a refusal.
6 pending markers are checked whatever --channels and --variants select.
7 --allow-fallback-account is refused in unattended mode.
"""
from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from podcast import app
from scripts.podcast_lib import posting
from scripts.podcast_lib import unattended as ua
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


def weird_on_call(fake, n: int):
    """The first n-1 creates succeed; the n-th answers with no post id: an outcome unknown (it may exist)."""
    calls = {"n": 0}

    def reply(args):
        calls["n"] += 1
        if calls["n"] == n:
            return {"unexpected": True}
        return {"post": {"id": f"{calls['n']:024x}", "status": "scheduled"}}
    fake.create_reply = reply


def logged(log_file):
    return [json.loads(x) for x in log_file.read_text().splitlines()] if log_file.exists() else []


# ---- 1 ------------------------------------------------------------------------------------------

def test_an_unknown_outcome_on_account_a_stops_account_b_too(world, log_file):
    """Why: account a's create may exist. Going on to post on account b in the same run multiplies that risk."""
    weird_on_call(world.fake, 2)
    r = run(*CLIP_SOCIAL, *UNATTENDED)
    assert r.exit_code == 1, r.output
    assert world.fake_b.tool_calls("create_post") == []


# ---- 2 ------------------------------------------------------------------------------------------

def test_posts_created_before_a_failure_inside_one_account_are_logged(world, log_file):
    """Why: linkedin_page_V was created before linkedin_profile_V failed. It is on Buffer, so it must be in the log
    and the summary the owner reads."""
    weird_on_call(world.fake, 2)
    r = run(*CLIP_SOCIAL, *UNATTENDED)
    assert r.exit_code == 1, r.output
    entries = logged(log_file)
    assert [e["channel"] for e in entries] == ["softwareinblue"]
    assert "unattended: 1 post(s) scheduled" in r.output


def test_posts_created_on_account_b_before_its_failure_are_logged_in_the_top_up(three_clips, log_file):
    three_clips.fake_b.scheduled(0, due="2030-06-01T09:00:00-04:00")
    weird_on_call(three_clips.fake_b, 2)
    r = run(*TOPUP, *UNATTENDED)
    assert r.exit_code == 1, r.output
    entries = logged(log_file)
    assert sum(1 for e in entries if e["account"] == "b") == 1  # x V was created before instagram V failed
    assert sum(1 for e in entries if e["account"] == "a") == 4  # account a's four are logged too


# ---- 3 ------------------------------------------------------------------------------------------

def test_a_null_field_renders_as_a_placeholder_never_as_the_text_none():
    """Why: a YAML null (an empty key) rendered as 'None' went into a post. It must render as <TBD: key>."""
    assert posting._FMT.format("a {x} b", x=None) == "a <TBD: x> b"
    assert posting._FMT.format("a {x} b", x="   ") == "a <TBD: x> b"


def test_a_clip_with_a_null_description_is_refused_before_any_post(world):
    set_yaml(world, lambda m: m["clips"][0].__setitem__("description", None))
    r = run(*CLIP_SOCIAL)
    assert "None" not in r.output and "<TBD" in r.output


# ---- 4 ------------------------------------------------------------------------------------------

def test_the_default_cap_fits_one_clip_on_every_channel():
    """Why: a clip on every connected channel is two variants times five channels: 10 posts. A default below that
    means no clip can ever be scheduled unattended."""
    assert ua.DEFAULT_MAX_POSTS >= 2 * 5


def test_the_cap_trims_to_whole_clips_and_schedules_what_fits(three_clips, log_file):
    """Why: the cap is a budget per run, not a reason to stop. Clip 1 (8 posts) fits 12; clip 2 would make 16, so it
    waits for a later run, with its planned time shown. The run succeeds."""
    three_clips.fake_b.accounts[0]["limits"]["scheduledPosts"] = 20
    three_clips.fake.limit = 20
    three_clips.fake_b.scheduled(0, due="2030-06-01T09:00:00-04:00")
    r = run(*TOPUP, *UNATTENDED, "--max-posts", "12")
    assert r.exit_code == 0, r.output
    assert "clip 2: pending" in r.output and "cap" in r.output
    assert len(logged(log_file)) == 8


# ---- 5 ------------------------------------------------------------------------------------------

def test_a_platform_that_skips_a_clip_is_a_skip_and_the_rest_still_post(three_clips, log_file):
    """Why: X and Instagram cannot take a 1300 s clip. That is a skip for those platforms; LinkedIn still posts."""
    from scripts.podcast_lib import clip_files
    three_clips.probe["value"] = clip_files.VideoInfo(1080, 1920, 1300.0)
    r = run(*TOPUP, *UNATTENDED)
    assert r.exit_code == 0, r.output
    assert "skipped X clip 1 V" in r.output
    assert {e["account"] for e in logged(log_file)} == {"a"}


# ---- 6 ------------------------------------------------------------------------------------------

def test_a_pending_marker_refuses_the_run_whatever_the_channel_filter(three_clips):
    """Why: a marker says an earlier run may have created a post. Narrowing --channels must not hide it."""
    done = {"post_id": "x1", "account": "a", "channel": "softwareinblue", "due_at": "2031-01-08T12:00:00+00:00"}
    set_yaml(three_clips, lambda m: m["clips"][1]["links"].update({
        "buffer": {"linkedin_page_V": done, "linkedin_page_H": done},  # nothing left to schedule on linkedin_page
        "buffer_pending": {"b_x_V": {"channel": "softwareinblue", "text_sha256": "x",
                                     "at": "2030-01-01T00:00:00+00:00", "due_at": "2031-01-08T07:00:00-05:00"}}}))
    r = run(*TOPUP, *UNATTENDED, "--channels", "linkedin_page")
    assert r.exit_code == 2 and "pending marker" in r.output and "clip 2" in r.output
    assert three_clips.fake.tool_calls("create_post") == []


# ---- 7 ------------------------------------------------------------------------------------------

def test_unattended_refuses_the_fallback_account_flag(world):
    """Why: the fallback tries another gws account when one is refused. A person must choose that, not an unattended run."""
    r = run(*CLIP_SOCIAL, *UNATTENDED, "--allow-fallback-account")
    assert r.exit_code == 2 and world.fake.tool_calls("create_post") == []
    assert world.fake_b.tool_calls("create_post") == []

