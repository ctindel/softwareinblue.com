"""Publishing a speaker-labelled WebVTT transcript for the podcast:transcript feed tag.

Why it matters: Apple Podcasts shows a transcript you provide only when it is VTT/SRT and passes its quality
checks, and a VTT with real speaker names is the only way Apple shows who is talking. A transcript with
SPEAKER_00 labels, or an unparsable one, must never reach the feed.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from scripts.podcast_lib.release import transcripts

TRANSCRIPT = {"segments": [
    {"start": 0.0, "end": 2.5, "text": " Welcome to the show. ", "speaker": "SPEAKER_00"},
    {"start": 2.5, "end": 3599.9996, "text": "Thanks <Chad> & Steve for having me.", "speaker": "SPEAKER_01"},
    {"start": 3600.0, "end": 3601.0, "text": "   ", "speaker": "SPEAKER_01"},
    {"start": 3661.5, "end": 3662.25, "text": "Bye.", "speaker": "SPEAKER_00"},
]}
SPEAKERS = {"SPEAKER_00": "Chad Tindel", "SPEAKER_01": "Jenny White"}
GUID = "00a486bd-49a7-456f-8030-15d0cecb3cc5"


def _run_dir(tmp_path: Path, transcript=TRANSCRIPT, speakers=SPEAKERS) -> Path:
    d = tmp_path / "run"
    d.mkdir()
    (d / "transcript.json").write_text(json.dumps(transcript))
    if speakers is not None:
        (d / "speakers.json").write_text(json.dumps(speakers))
    return d


def test_vtt_has_header_timestamps_and_a_voice_tag_per_cue():
    vtt = transcripts.render_vtt(TRANSCRIPT, SPEAKERS)
    lines = vtt.splitlines()
    assert lines[0] == "WEBVTT"
    assert "00:00:00.000 --> 00:00:02.500" in lines
    assert "<v Chad Tindel>Welcome to the show." in lines
    assert "01:01:01.500 --> 01:01:02.250" in lines


def test_vtt_timestamp_never_shows_sixty_seconds_when_rounding_up():
    # 3599.9996 s must round to 01:00:00.000, not 00:59:60.000 (an invalid timestamp apps reject)
    vtt = transcripts.render_vtt(TRANSCRIPT, SPEAKERS)
    assert "00:00:02.500 --> 01:00:00.000" in vtt
    assert ":60." not in vtt


def test_vtt_escapes_markup_so_the_text_cannot_inject_cue_tags():
    vtt = transcripts.render_vtt(TRANSCRIPT, SPEAKERS)
    assert "<v Jenny White>Thanks &lt;Chad&gt; &amp; Steve for having me." in vtt
    assert "-->" not in vtt.replace(" --> ", "")  # only real cue timing lines contain the arrow


def test_vtt_skips_blank_segments():
    vtt = transcripts.render_vtt(TRANSCRIPT, SPEAKERS)
    assert vtt.count(" --> ") == 3


def test_unlabelled_speakers_are_refused_by_name():
    with pytest.raises(transcripts.TranscriptError, match="SPEAKER_01.*podcast.py label"):
        transcripts.render_vtt(TRANSCRIPT, {"SPEAKER_00": "Chad Tindel"})


def test_a_transcript_without_any_text_is_refused():
    with pytest.raises(transcripts.TranscriptError, match="no text"):
        transcripts.render_vtt({"segments": []}, SPEAKERS)


def test_a_file_over_the_five_megabyte_limit_is_refused():
    big = {"segments": [{"start": 0, "end": 1, "text": "x" * (transcripts.MAX_BYTES + 1), "speaker": "SPEAKER_00"}]}
    with pytest.raises(transcripts.TranscriptError, match="5 MB"):
        transcripts.render_vtt(big, SPEAKERS)


def test_urls_use_the_www_host_because_the_apex_redirects():
    assert transcripts.transcript_url(46) == "https://www.softwareinblue.com/transcripts/episode46.vtt"


def test_publish_writes_the_file_and_a_manifest_entry_and_a_rerun_changes_nothing(tmp_path):
    repo = tmp_path / "repo"
    run = _run_dir(tmp_path)
    assert transcripts.publish(46, repo, run, GUID) == "written"
    vtt = repo / "hugosite/static/transcripts/episode46.vtt"
    manifest = repo / "hugosite/static/transcripts/transcripts.xml"
    before = (vtt.read_bytes(), manifest.read_bytes(), os.stat(vtt).st_mtime_ns)
    assert f'guid="{GUID}"' in manifest.read_text()
    assert 'file="episode46.vtt"' in manifest.read_text()
    assert transcripts.is_published(46, repo, GUID, run)
    assert transcripts.publish(46, repo, run, GUID) == "unchanged"
    assert (vtt.read_bytes(), manifest.read_bytes(), os.stat(vtt).st_mtime_ns) == before


def test_a_corrected_transcript_replaces_the_published_one(tmp_path):
    repo = tmp_path / "repo"
    transcripts.publish(46, repo, _run_dir(tmp_path), GUID)
    fixed = {"segments": [{"start": 0, "end": 1, "text": "Fixed.", "speaker": "SPEAKER_00"}]}
    run2 = tmp_path / "run2"
    run2.mkdir()
    (run2 / "transcript.json").write_text(json.dumps(fixed))
    (run2 / "speakers.json").write_text(json.dumps(SPEAKERS))
    assert not transcripts.is_published(46, repo, GUID, run2)
    assert transcripts.publish(46, repo, run2, GUID) == "written"
    assert "Fixed." in (repo / "hugosite/static/transcripts/episode46.vtt").read_text()


def test_two_episodes_keep_separate_manifest_entries_sorted_by_episode(tmp_path):
    repo = tmp_path / "repo"
    run = _run_dir(tmp_path)
    transcripts.publish(46, repo, run, GUID)
    transcripts.publish(9, repo, run, "guid-9")
    entries = transcripts.read_manifest(repo)
    assert [e["episode"] for e in entries] == ["9", "46"]
    assert {e["guid"] for e in entries} == {GUID, "guid-9"}


def test_a_failed_gate_writes_nothing(tmp_path):
    repo = tmp_path / "repo"
    run = _run_dir(tmp_path, speakers={})
    with pytest.raises(transcripts.TranscriptError):
        transcripts.publish(46, repo, run, GUID)
    assert not (repo / "hugosite/static/transcripts/episode46.vtt").exists()
    assert not (repo / "hugosite/static/transcripts/transcripts.xml").exists()


def test_publishing_refuses_to_write_through_a_symlinked_site_folder(tmp_path):
    repo = tmp_path / "repo"
    (repo / "hugosite/static").mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (repo / "hugosite/static/transcripts").symlink_to(elsewhere)
    with pytest.raises(transcripts.TranscriptError, match="symlink"):
        transcripts.publish(46, repo, _run_dir(tmp_path), GUID)
    assert list(elsewhere.iterdir()) == []


def test_a_manifest_with_a_doctype_is_refused(tmp_path):
    repo = tmp_path / "repo"
    d = repo / "hugosite/static/transcripts"
    d.mkdir(parents=True)
    (d / "transcripts.xml").write_text('<?xml version="1.0"?><!DOCTYPE t [<!ENTITY a "b">]><transcripts/>')
    with pytest.raises(transcripts.TranscriptError, match="DOCTYPE"):
        transcripts.read_manifest(repo)


def test_site_paths_are_what_the_deploy_commit_must_contain():
    assert transcripts.site_paths(46) == ["hugosite/static/transcripts/episode46.vtt",
                                          "hugosite/static/transcripts/transcripts.xml"]


def test_backfill_plan_lists_every_feed_item_without_a_manifest_entry(tmp_path):
    items = [transcripts.PlanItem(guid=GUID, episode="46", title="E46", duration_s=3600, audio_url="https://a/46.mp3"),
             transcripts.PlanItem(guid="g1", episode=None, title="The Pilot", duration_s=1800, audio_url="https://a/p.mp3")]
    repo = tmp_path / "repo"
    transcripts.publish(46, repo, _run_dir(tmp_path), GUID)
    todo = transcripts.backfill_todo(items, repo)
    assert [i.guid for i in todo] == ["g1"]
