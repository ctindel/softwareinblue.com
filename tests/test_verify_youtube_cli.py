"""`podcast verify-youtube EPISODE --video-id ID`: expectations come from the metadata YAML, the verdict from the
API fake, the exit code is 0 only when every required check passed. No network, no real token."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from podcast import app
from scripts.podcast_lib import youtube_verify as yv
from scripts.podcast_lib.commands import publish_episode_youtube as pey
from scripts.podcast_lib.commands import verify_youtube as cmd
from tests.test_youtube_verify import CHANNEL, VID, Fake, good_video, gradient
from tests.test_youtube_verify_auth import ACCESS

runner = CliRunner()

META = """\
episode:
  number: 99
  hugo_title: 'Episode 99 | Test Guest'
  recorded_on: '2026-11-20'
  duration: '1:00:08'
  long_description: 'Body text.'
  topics: [sales, presales]
youtube:
  comments: 'off'
templates:
  footer: 'Subscribe!'
"""


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "episodes" / "Episode99").mkdir(parents=True)
    (repo / "episodes" / "Episode99" / "SIB_E99_metadata.yaml").write_text(META)
    thumb = repo / "design" / "generated" / "Episode99" / "d2" / "thumbnail-youtube-1920x1080-blue.png"
    thumb.parent.mkdir(parents=True)
    thumb.write_bytes(gradient())
    monkeypatch.setattr(pey, "REPO_ROOT", repo)
    token = tmp_path / "cfg" / "token.json"
    yv.save_token(token, {"access_token": ACCESS, "refresh_token": "r", "expires_at": 9e12})
    monkeypatch.setattr(cmd, "token_path", lambda: token)
    monkeypatch.delenv("SIB_YOUTUBE_CHANNEL", raising=False)
    video = good_video()
    video["snippet"].update({"title": "Episode 99 | Test Guest", "description": pey._build_description(yaml.safe_load(META)),
                             "tags": ["sales", "presales"]})
    fake = Fake(video=video)
    monkeypatch.setattr(cmd, "http_client", lambda: fake)
    return type("Env", (), {"fake": fake, "video": video, "token": token, "repo": repo})


def invoke(*extra):
    return runner.invoke(app, ["verify-youtube", "99", "--video-id", VID, *extra])


def test_help_lists_the_command_and_the_one_time_setup():
    top = runner.invoke(app, ["--help"])
    assert "verify-youtube" in top.stdout
    sub = runner.invoke(app, ["verify-youtube", "--help"])
    flat = " ".join(re.sub(r"[│╭╮╰╯─]", " ", sub.stdout).split())
    for needle in ("SIB_YOUTUBE_OAUTH_CLIENT", "Desktop app", "login", "--expect-visibility", "--json"):
        assert needle in flat, needle


def test_everything_matches_the_metadata_exits_zero_with_a_ready_banner(env):
    r = invoke()
    assert r.exit_code == 0, r.stdout
    assert "READY TO PUBLISH" in r.stdout and "NOT READY" not in r.stdout
    assert "PASS" in r.stdout and "recording_date" in r.stdout
    assert "notify subscribers" in r.stdout  # the Studio-only list is always printed


def test_a_wrong_setting_exits_nonzero_and_names_the_failing_field(env):
    env.video["status"]["selfDeclaredMadeForKids"] = True
    r = invoke()
    assert r.exit_code == 1
    assert "NOT READY" in r.stdout and "made_for_kids FAIL" in r.stdout


def test_expectations_come_from_the_metadata_not_from_defaults(env):
    env.video["recordingDetails"]["recordingDate"] = "2026-11-19T00:00:00Z"
    env.video["snippet"]["tags"] = ["other"]
    env.video["contentDetails"]["duration"] = "PT30M"
    r = invoke("--json")
    by = {c["field"]: c for c in json.loads(r.stdout)["checks"]}
    assert by["recording_date"]["expected"] == "2026-11-20" and by["recording_date"]["status"] == "FAIL"
    assert by["tags"]["status"] == "FAIL" and by["duration"]["expected"] == 3608


def test_unchecked_blocks_until_explicitly_allowed(env):
    env.fake.thumb = ("404", None)
    assert invoke().exit_code == 1
    r = invoke("--allow-unchecked", "thumbnail")
    assert r.exit_code == 0 and "UNCHECKED" in r.stdout  # allowed, still shown
    assert "by eye" in r.stdout


def test_allow_unchecked_never_forgives_a_fail(env):
    env.video["status"]["embeddable"] = False
    assert invoke("--allow-unchecked", "embeddable").exit_code == 1


def test_default_visibility_is_private_and_public_can_be_expected(env):
    assert invoke().exit_code == 0
    env.video["status"]["privacyStatus"] = "public"
    assert invoke().exit_code == 1
    assert invoke("--expect-visibility", "public").exit_code == 0


def test_bad_visibility_is_a_usage_error(env):
    assert invoke("--expect-visibility", "secret").exit_code == 2


def test_expected_schedule_can_be_given_on_the_command_line(env):
    env.video["status"]["publishAt"] = "2026-12-08T15:00:00Z"
    assert invoke().exit_code == 1
    assert invoke("--expect-publish-at", "2026-12-08T10:00:00-05:00").exit_code == 0


def test_json_output_is_only_json_and_carries_ready(env):
    r = invoke("--json")
    doc = json.loads(r.stdout)
    assert r.exit_code == 0 and doc["ready"] is True and doc["video_id"] == VID and doc["episode"] == "99"
    env.video["status"]["license"] = "creativeCommon"
    r = invoke("--json")
    assert r.exit_code == 1 and json.loads(r.stdout)["ready"] is False


def test_channel_comes_from_the_environment_and_a_mismatch_fails(env, monkeypatch):
    monkeypatch.setenv("SIB_YOUTUBE_CHANNEL", "UC" + "a" * 22)
    r = invoke()
    assert r.exit_code == 1 and "channel FAIL" in r.stdout
    monkeypatch.setenv("SIB_YOUTUBE_CHANNEL", CHANNEL)
    assert invoke().exit_code == 0


def test_no_token_refuses_with_setup_steps_and_sends_no_request(env):
    env.token.unlink()
    r = invoke()
    assert r.exit_code == 75
    assert "Desktop app" in r.output and "SIB_YOUTUBE_OAUTH_CLIENT" in r.output
    assert env.fake.calls == []


def test_group_readable_token_is_refused_without_a_request(env):
    env.token.chmod(0o640)
    r = invoke()
    assert r.exit_code == 75 and "chmod 600" in r.output
    assert env.fake.calls == []


def test_token_never_appears_in_output(env):
    env.video["snippet"]["title"] = f"Episode 99 {ACCESS}"
    for extra in ((), ("--json",)):
        r = invoke(*extra)
        assert ACCESS not in r.output


def test_unknown_video_exits_nonzero_with_a_message(env):
    env.fake.items = []
    r = invoke()
    assert r.exit_code == 1 and "no video" in r.output


def test_missing_metadata_is_a_usage_error(env):
    r = runner.invoke(app, ["verify-youtube", "98", "--video-id", VID])
    assert r.exit_code == 2 and "metadata" in r.output.lower()


def test_malformed_video_id_is_refused_before_any_request(env):
    r = runner.invoke(app, ["verify-youtube", "99", "--video-id", "../x?y=1"])
    assert r.exit_code == 2 and env.fake.calls == []


@pytest.mark.parametrize("value", ["2026-12-08T10:00:00", "2026-12-08", "not a time"])
def test_expect_publish_at_without_an_offset_is_a_usage_error(env, value):
    r = invoke("--expect-publish-at", value)
    assert r.exit_code == 2 and "offset" in r.output
    assert env.fake.calls == []


def test_response_for_another_video_is_not_ready(env):
    env.video["id"] = "zzzzzzzzzzz"
    r = invoke()
    assert r.exit_code == 1 and "zzzzzzzzzzz" in r.output


def test_thumbnail_fail_prints_the_way_forward_and_skip_thumbnail_accepts_it(env):
    env.fake.thumb_bytes = gradient(invert=True)
    r = invoke()
    assert r.exit_code == 1 and "--skip-thumbnail" in r.stdout
    r = invoke("--skip-thumbnail")
    assert r.exit_code == 0
    assert "SKIPPED" in r.stdout and "READY TO PUBLISH (thumbnail skipped by owner)" in r.stdout


def test_skip_thumbnail_does_not_forgive_other_fields(env):
    env.fake.thumb_bytes = gradient(invert=True)
    env.video["status"]["selfDeclaredMadeForKids"] = True
    r = invoke("--skip-thumbnail")
    assert r.exit_code == 1 and "NOT READY" in r.stdout and "made_for_kids" in r.stdout


def test_skip_thumbnail_json(env):
    env.fake.thumb_bytes = gradient(invert=True)
    doc = json.loads(invoke("--skip-thumbnail", "--json").stdout)
    assert doc["ready"] is True and doc["skipped"] == ["thumbnail"]
