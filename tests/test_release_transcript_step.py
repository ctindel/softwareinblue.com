"""The publish_transcript release step: where it sits, what it records, when it refuses.

Why it matters: the transcript files must be in the SAME deploy commit as the code that turns them into feed
tags, and only after the Anchor RSS has the episode (the guid is the key). A step that ran later would leave
the live feed without the tag until the next unrelated deploy.
"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from scripts.podcast_lib import config
from scripts.podcast_lib.release import feed, steps, transcripts
from scripts.podcast_lib.release.advance import advance
from scripts.podcast_lib.release.context import RunResult
from scripts.podcast_lib.release.steps import build_steps
from tests.release_fakes import FakeIO, T0, anchor_items, new_state, podtrac, rss, write_meta

STEPS = build_steps()
BASE = 47
GUID = "guid-46"
SEGMENTS = {"segments": [{"start": 0, "end": 2, "text": "Hello.", "speaker": "SPEAKER_00"}]}


@pytest.fixture
def io(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ARTIFACTS_BASE", tmp_path / "artifacts")
    io = FakeIO(tmp_path)
    write_meta(io)
    return io


def _make_run(io, speakers=None, segments=SEGMENTS):
    run = config.ARTIFACTS_BASE / "Episode46" / "20261201-10:00:00"
    run.mkdir(parents=True)
    config.ARTIFACTS_BASE.chmod(0o700)  # the engine refuses an artifacts base that is not owner-only
    (run / "transcript.json").write_text(json.dumps(segments))
    (run / "speakers.json").write_text(json.dumps({"SPEAKER_00": "Chad Tindel"} if speakers is None else speakers))
    return run


def test_step_sits_between_the_anchor_feed_and_the_deploy_and_needs_no_go():
    by = {s.name: s for s in STEPS}
    names = [s.name for s in STEPS]
    assert by["publish_transcript"].deps == ("transcribe", "wait_anchor_feed")
    assert not by["publish_transcript"].external  # local repo files only; the deploy is the gated publish
    assert "publish_transcript" in by["site_deploy"].deps
    assert names.index("publish_transcript") < names.index("site_deploy")


def test_the_step_writes_the_files_records_the_url_and_is_then_done(io):
    _make_run(io)
    state = new_state(io, done=("transcribe", "wait_anchor_feed"), anchor_guid=GUID)
    out = steps.publish_transcript(io.ctx, state, True)
    assert out.status == "done", out.message
    assert out.facts["transcript_url"] == "https://www.softwareinblue.com/transcripts/episode46.vtt"
    assert len(out.facts["transcript_sha256"]) == 64
    state.facts.update(out.facts)
    assert steps._transcript_published(io.ctx, state).status == "done"


def test_the_probe_still_says_done_after_the_temporary_run_folder_is_gone(io):
    """/tmp/sib/artifacts is cleaned by the OS; a committed transcript must not be re-opened by that."""
    import shutil
    run = _make_run(io)
    state = new_state(io, done=("transcribe", "wait_anchor_feed"), anchor_guid=GUID)
    state.facts.update(steps.publish_transcript(io.ctx, state, True).facts)
    shutil.rmtree(run.parent)
    assert steps._transcript_published(io.ctx, state).status == "done"


def test_unlabelled_speakers_fail_loudly_naming_the_fix(io):
    _make_run(io, speakers={})
    state = new_state(io, done=("transcribe", "wait_anchor_feed"), anchor_guid=GUID)
    out = steps.publish_transcript(io.ctx, state, True)
    assert out.status == "failed" and "SPEAKER_00" in out.message and "label" in out.message
    assert not (io.repo / "hugosite/static/transcripts/episode46.vtt").exists()


def test_missing_transcript_or_guid_fails_instead_of_guessing(io):
    state = new_state(io, done=("transcribe", "wait_anchor_feed"), anchor_guid=GUID)
    assert steps.publish_transcript(io.ctx, state, True).status == "failed"
    _make_run(io)
    state = new_state(io, done=("transcribe", "wait_anchor_feed"))
    out = steps.publish_transcript(io.ctx, state, True)
    assert out.status == "failed" and "anchor_guid" in out.message


def test_the_deploy_commit_includes_the_transcript_files(io):
    _make_run(io)
    state = new_state(io, done=("transcribe", "wait_anchor_feed"), anchor_guid=GUID)
    steps.publish_transcript(io.ctx, state, True)
    (io.repo / "hugosite/content/episode").mkdir(parents=True)
    (io.repo / "hugosite/content/episode/episode46.md").write_text("page")
    paths = steps._site_paths(io.ctx)
    assert "hugosite/static/transcripts/episode46.vtt" in paths
    assert "hugosite/static/transcripts/transcripts.xml" in paths


def _verify_state(io, ended_ago_s, **facts):
    return new_state(io, done=("spotify_publish",), anchor_ready_at=T0.isoformat(),
                     amplify_job_started_at=(T0 + timedelta(minutes=1)).isoformat(),
                     amplify_job_ended_at=(io.clock() - timedelta(seconds=ended_ago_s)).isoformat(), **facts)


URL = "https://www.softwareinblue.com/transcripts/episode46.vtt"


def _feeds(io, live_tag=True, vtt_status=200):
    a = anchor_items(BASE, newest=46)
    tagged = [{**it, "transcript": URL} if it["guid"] == "guid-46" else it for it in podtrac(a)]
    io.urls[feed.ANCHOR_RSS_URL] = (200, rss(a))
    io.urls[feed.PODTRAC_RSS_URL] = (200, rss(tagged if live_tag else podtrac(a)))
    io.urls[URL] = (vtt_status, "WEBVTT\n")
    io.run_results["xsltproc"] = RunResult(0, rss(tagged), "")


def test_verify_passes_when_the_tag_is_live_and_the_file_is_served(io):
    _feeds(io)
    out = steps.verify_podtrac_feed(io.ctx, _verify_state(io, 10, transcript_url=URL), True)
    assert out.status == "done", out.message


def test_verify_fails_after_the_grace_when_the_tag_is_not_in_the_live_feed(io):
    _feeds(io, live_tag=False)
    out = steps.verify_podtrac_feed(io.ctx, _verify_state(io, 901, transcript_url=URL), True)
    assert out.status == "failed" and "transcript" in out.message


def test_verify_fails_when_the_transcript_file_is_not_served(io):
    _feeds(io, vtt_status=404)
    out = steps.verify_podtrac_feed(io.ctx, _verify_state(io, 901, transcript_url=URL), True)
    assert out.status == "failed" and "404" in out.message
    assert steps.verify_podtrac_feed(io.ctx, _verify_state(io, 10, transcript_url=URL), True).status == "waiting"
