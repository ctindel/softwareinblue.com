"""Publishing a speaker-labeled WebVTT transcript for the podcast:transcript feed tag.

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


def test_unlabeled_speakers_are_refused_by_name():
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


# ---- review round 1 fixes (PR #98): placeholder names, word-level speakers, malformed input -----------------

def _one(speaker_map, speaker="SPEAKER_00"):
    return transcripts.render_vtt(
        {"segments": [{"start": 0, "end": 1, "text": "Hi.", "speaker": speaker}]}, speaker_map)


def test_a_speaker_mapped_to_a_speaker_nn_name_is_still_unnamed():
    """Why: `label SPEAKER_00=SPEAKER_00` must not publish a transcript that shows the generic label (C1/S3).
    Kills the mutant that drops the _UNNAMED check on the mapped name."""
    with pytest.raises(transcripts.TranscriptError, match="SPEAKER_00"):
        _one({"SPEAKER_00": "SPEAKER_00"})
    with pytest.raises(transcripts.TranscriptError, match="SPEAKER_00"):
        _one({"SPEAKER_00": "speaker_07"})


@pytest.mark.parametrize("name", ["Unknown", "unknown", "UNKNOWN SPEAKER", "Speaker 1", "speaker 12", "Speaker",
                                  "Guest", "guest 2", "  Guest  ", "",
                                  "Speaker A", "speaker b", "Speaker_A", "Host", "host", "Host 2", "Co-Host", "SPK_1",
                                  "spk 02", "Narrator", "Person 1", "person 12", "Interviewer", "Interviewee 2",
                                  "Guest 3", "Guest A", "Participant 4", "Anonymous", "Moderator"])
def test_placeholder_names_are_refused_case_insensitively(name):
    with pytest.raises(transcripts.TranscriptError, match="SPEAKER_00"):
        _one({"SPEAKER_00": name})


@pytest.mark.parametrize("name", ["Chad Tindel", "Guest Lecturer Jane Roe", "Unknowna Smith", "Speakeasy Sam",
                                  "Hosta Lee", "Personal Pat", "Narrator Nina Roe", "Hostetler Jo", "Spkr Smith",
                                  "Guest Lecturer Jane Roe", "Anon Ymous", "Interviewer Ian Fry"])
def test_real_names_that_merely_start_like_a_placeholder_are_accepted(name):
    assert f"<v {name}>" in _one({"SPEAKER_00": name})


WORDS_SEGMENT = {"segments": [{
    "start": 10.0, "end": 16.0, "speaker": "SPEAKER_00", "text": " So what do you think? Honestly I agree. Great.",
    "words": [
        {"word": " So", "start": 10.0, "end": 10.2, "speaker": "SPEAKER_00"},
        {"word": " what", "start": 10.2, "end": 10.4, "speaker": "SPEAKER_00"},
        {"word": " do", "start": 10.4, "end": 10.5},  # no word speaker: inherits the segment's
        {"word": " you", "start": 10.5, "end": 10.6, "speaker": "SPEAKER_00"},
        {"word": " think?", "start": 10.6, "end": 11.0, "speaker": "SPEAKER_00"},
        {"word": " Honestly", "start": 11.5, "end": 12.0, "speaker": "SPEAKER_01"},
        {"word": " I", "start": 12.0, "end": 12.1, "speaker": "SPEAKER_01"},
        {"word": " agree.", "start": 12.1, "end": 12.8, "speaker": "SPEAKER_01"},
        {"word": " Great.", "start": 13.0, "end": 13.5, "speaker": "SPEAKER_00"},
    ]}]}


def test_words_that_carry_another_speaker_split_the_cue_so_nobody_is_misattributed():
    """Why: whisperx labels each word; attributing the whole segment to seg['speaker'] puts the guest's answer
    under the host's name on a public transcript (C2). Kills the mutant that ignores word speakers."""
    lines = transcripts.render_vtt(WORDS_SEGMENT, SPEAKERS).splitlines()
    assert "00:00:10.000 --> 00:00:11.000" in lines
    assert "<v Chad Tindel>So what do you think?" in lines
    assert "00:00:11.500 --> 00:00:12.800" in lines
    assert "<v Jenny White>Honestly I agree." in lines
    assert "00:00:13.000 --> 00:00:13.500" in lines
    assert "<v Chad Tindel>Great." in lines
    assert sum(" --> " in line for line in lines) == 3  # consecutive same-speaker words are ONE cue, not one per word


def test_a_segment_whose_words_all_agree_keeps_one_cue_with_the_segment_text():
    seg = {"segments": [{"start": 1, "end": 4, "speaker": "SPEAKER_00", "text": "Hello, there.",
                         "words": [{"word": "Hello,", "start": 1, "end": 2, "speaker": "SPEAKER_00"},
                                   {"word": "there.", "start": 2, "end": 4, "speaker": "SPEAKER_00"}]}]}
    vtt = transcripts.render_vtt(seg, SPEAKERS)
    assert vtt.count(" --> ") == 1 and "<v Chad Tindel>Hello, there." in vtt


def test_a_word_speaker_without_a_real_name_is_refused_too():
    with pytest.raises(transcripts.TranscriptError, match="SPEAKER_01"):
        transcripts.render_vtt(WORDS_SEGMENT, {"SPEAKER_00": "Chad Tindel"})


@pytest.mark.parametrize("bad, why", [
    ([], "JSON object"),
    ("text", "JSON object"),
    ({"segments": "x"}, "segments"),
    ({"segments": [3]}, "segment 0"),
    ({"segments": [{"text": "a", "speaker": "SPEAKER_00", "end": 1}]}, "segment 0.*start"),
    ({"segments": [{"text": "a", "speaker": "SPEAKER_00", "start": None, "end": 1}]}, "segment 0.*start"),
    ({"segments": [{"text": "a", "speaker": "SPEAKER_00", "start": 0}]}, "segment 0.*end"),
    ({"segments": [{"text": "a", "speaker": "SPEAKER_00", "start": 0, "end": float("nan")}]}, "segment 0.*end"),
    ({"segments": [{"text": "a", "speaker": "SPEAKER_00", "start": float("inf"), "end": 1}]}, "segment 0.*start"),
    ({"segments": [{"text": "a", "speaker": "SPEAKER_00", "start": "0", "end": 1}]}, "segment 0.*start"),
    ({"segments": [{"text": "a", "speaker": "SPEAKER_00", "start": True, "end": 1}]}, "segment 0.*start"),
    ({"segments": [{"text": ["a"], "speaker": "SPEAKER_00", "start": 0, "end": 1}]}, "segment 0.*text"),
    ({"segments": [{"text": "a", "speaker": 7, "start": 0, "end": 1}]}, "segment 0.*speaker"),
    ({"segments": [{"text": "a", "speaker": "SPEAKER_00", "start": 5, "end": 6},
                   {"text": "b", "speaker": "SPEAKER_00", "start": 4, "end": 7}]}, "segment 1.*earlier"),
    ({"segments": [{"text": "a", "speaker": "SPEAKER_00", "start": 0, "end": 1, "words": "x"}]}, "segment 0.*words"),
    ({"segments": [{"text": "a", "speaker": "SPEAKER_00", "start": 0, "end": 1, "words": [{"word": "a", "start": "z"}]}]},
     "segment 0.*word"),
])
def test_malformed_transcript_json_raises_transcript_error_naming_the_fix(bad, why):
    """Why: a KeyError/TypeError would crash the step instead of failing it with a named fix (C3/S4)."""
    with pytest.raises(transcripts.TranscriptError, match=why) as e:
        transcripts.render_vtt(bad, {"SPEAKER_00": "Chad Tindel"})
    assert "transcribe" in str(e.value)  # names the fix: re-run the transcribe step


def test_a_malformed_transcript_file_on_disk_is_a_transcript_error_and_writes_nothing(tmp_path):
    repo = tmp_path / "repo"
    run = _run_dir(tmp_path, transcript=[1, 2])
    with pytest.raises(transcripts.TranscriptError, match="JSON object"):
        transcripts.publish(46, repo, run, GUID)
    assert not (repo / "hugosite").exists()
    (run / "transcript.json").write_text("NaN")
    with pytest.raises(transcripts.TranscriptError):
        transcripts.publish(46, repo, run, GUID)
    (run / "transcript.json").write_text(json.dumps(TRANSCRIPT))
    (run / "speakers.json").write_text("[1]")
    with pytest.raises(transcripts.TranscriptError, match="speakers"):
        transcripts.publish(46, repo, run, GUID)


def test_a_write_that_fails_midway_leaves_the_old_file_and_no_temp_file(tmp_path, monkeypatch):
    """Why: the release commits whatever is in the site folder; a half-written VTT must never be there."""
    repo = tmp_path / "repo"
    transcripts.publish(46, repo, _run_dir(tmp_path), GUID)
    vtt = repo / "hugosite/static/transcripts/episode46.vtt"
    before = vtt.read_text()
    run2 = tmp_path / "run2"
    run2.mkdir()
    (run2 / "transcript.json").write_text(json.dumps(
        {"segments": [{"start": 0, "end": 1, "text": "New.", "speaker": "SPEAKER_00"}]}))
    (run2 / "speakers.json").write_text(json.dumps(SPEAKERS))

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        transcripts.publish(46, repo, run2, GUID)
    assert vtt.read_text() == before
    assert [p.name for p in vtt.parent.iterdir() if p.name.endswith(".tmp")] == []
