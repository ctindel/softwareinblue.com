"""Automatic content flagger for the public transcript (PR #98 security finding S1).

Why it matters: the VTT goes live on the open web and the pipeline is fully automated, so nothing but this scan
stands between a spoken email address, an API key read aloud, a Whisper hallucination loop or an "off the record"
remark and the public feed. It must pass a clean transcript silently, and block with named lines (timestamp +
reason, secret text masked) when it finds something; the only way past is an explicit ack bound to the file's
sha256, so a changed file is checked again.
"""
from __future__ import annotations

import hashlib
import json

import pytest

from scripts.podcast_lib.release import transcript_flags as tf
from scripts.podcast_lib.release import transcripts

SECRET_SK = "sk-proj-AbCdEfGhIjKlMnOpQrStUvWx"
SECRET_AWS = "AKIAIOSFODNN7EXAMPLE"
SECRET_GH = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"
SECRET_SLACK = "xoxb-1234567890-abcdefghijkl"
SECRET_HEX = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
SECRET_B64 = "dGhpcyBpcyBhIHNlY3JldCB0b2tlbiB2YWx1ZTEyMw=="


def vtt(*texts: str) -> str:
    out = ["WEBVTT", ""]
    for i, t in enumerate(texts):
        out += [f"00:00:{i * 5:02d}.000 --> 00:00:{i * 5 + 4:02d}.000", f"<v Chad Tindel>{t}", ""]
    return "\n".join(out)


def reasons(*texts: str) -> list[str]:
    return [f.reason for f in tf.scan(vtt(*texts))]


def test_a_clean_transcript_has_no_flags_including_things_that_only_look_risky():
    clean = vtt("Welcome to the show.", "We shipped version 1.2.3 in 2026 for 4,500 customers.",
                "Right.", "Right.", "Call it a day, see you at 10 30.",
                "Our supercalifragilisticexpialidocious-integration-framework is fine.",
                "Email is a great channel and so is a phone call.")
    assert tf.scan(clean) == []


@pytest.mark.parametrize("text", ["Mail me at chad.tindel+sib@example.co.uk please.", "it's jo_e@sub.domain.io."])
def test_emails_are_flagged(text):
    assert reasons(text) == ["email address"]


@pytest.mark.parametrize("text", ["Call 415-555-0134 today.", "Call (415) 555-0134 today.", "415.555.0134 is the line.",
                                  "Reach me on +1 415 555 0134.", "It is +44 20 7946 0958 in London."])
def test_phone_numbers_are_flagged(text):
    assert reasons(text) == ["phone number"]


@pytest.mark.parametrize("secret", [SECRET_SK, SECRET_AWS, SECRET_GH, SECRET_SLACK, SECRET_HEX, SECRET_B64])
def test_key_and_token_like_strings_are_flagged(secret):
    assert reasons(f"the key is {secret} okay") == ["key or token"]


def test_urls_with_credentials_are_flagged():
    assert reasons("clone https://chad:hunter2@github.com/x/y.git now") == ["URL with credentials"]
    assert reasons("use https://tok3n@host.example/path") == ["URL with credentials"]
    assert reasons("see https://github.com/x/y and https://example.com/a@b") == []


def test_the_same_line_three_times_in_a_row_is_a_whisper_loop():
    assert reasons("Thank you.", "Thank you.", "thank you!") == ["repeated line (3 in a row)"]
    assert reasons("Thank you.", "Thank you.") == []  # twice is a person talking
    assert reasons("Yes.", "Yes.", "No.", "Yes.") == []  # not consecutive


def test_a_sentence_repeated_three_times_inside_one_cue_is_a_loop_too():
    assert reasons("I think so. I think so. I think so.") == ["repeated line (3 in a row)"]


@pytest.mark.parametrize("text", ["Thanks for watching!", "thank you for watching and goodbye", "Subtitles by the Amara.org community"])
def test_whisper_sign_off_hallucinations_are_flagged(text):
    assert reasons(text) == ["whisper hallucination phrase"]


@pytest.mark.parametrize("text", ["That part is off the record.", "[off the record] we lost the deal", "Off-the-record, he quit."])
def test_off_the_record_markers_are_flagged(text):
    assert reasons(text) == ["off the record marker"]


def test_each_flag_carries_the_cue_timestamp_and_masks_the_secret_text():
    flags = tf.scan(vtt("fine.", f"my key is {SECRET_SK} and mail a.b@example.com"))
    assert {f.timestamp for f in flags} == {"00:00:05.000"}
    shown = tf.format_flags(flags)
    assert "00:00:05.000" in shown and "key or token" in shown and "email address" in shown
    assert SECRET_SK not in shown and SECRET_SK[6:] not in shown
    assert "a.b@example.com" not in shown


def test_masked_output_never_contains_the_secret_for_any_category():
    texts = [SECRET_AWS, SECRET_GH, SECRET_SLACK, SECRET_HEX, "415-555-0134", "chad@example.com", "https://u:pw0rd@h.io/"]
    shown = tf.format_flags(tf.scan(vtt(*[f"x {t} y" for t in texts])))
    for t in texts:
        assert t not in shown and t[3:] not in shown


# ---- publishing: flags block before any write, the ack is bound to the file's sha256 -----------------------

SPEAKERS = {"SPEAKER_00": "Chad Tindel"}
GUID = "g-1"


def _run(tmp_path, text, name="run"):
    d = tmp_path / name
    d.mkdir()
    (d / "transcript.json").write_text(json.dumps(
        {"segments": [{"start": 0, "end": 2, "text": text, "speaker": "SPEAKER_00"}]}))
    (d / "speakers.json").write_text(json.dumps(SPEAKERS))
    return d


def test_publish_blocks_on_flags_before_writing_anything_and_reports_the_sha_to_ack(tmp_path):
    repo = tmp_path / "repo"
    run = _run(tmp_path, "Mail me at chad@example.com")
    with pytest.raises(transcripts.TranscriptFlagged) as e:
        transcripts.publish(46, repo, run, GUID)
    assert not (repo / "hugosite").exists()
    assert e.value.sha256 == hashlib.sha256(transcripts.render_from_run(run).encode()).hexdigest()
    assert "email address" in str(e.value) and e.value.sha256 in str(e.value)
    assert "chad@example.com" not in str(e.value)
    assert isinstance(e.value, transcripts.TranscriptError)


def test_the_ack_for_this_exact_file_lets_it_through(tmp_path):
    repo = tmp_path / "repo"
    run = _run(tmp_path, "Mail me at chad@example.com")
    sha = hashlib.sha256(transcripts.render_from_run(run).encode()).hexdigest()
    assert transcripts.publish(46, repo, run, GUID, ack=sha) == "written"
    assert "chad@example.com" in (repo / "hugosite/static/transcripts/episode46.vtt").read_text()


def test_changing_the_file_invalidates_the_ack(tmp_path):
    """Why: an ack approves one specific text; a re-transcription must be scanned again."""
    repo = tmp_path / "repo"
    run = _run(tmp_path, "Mail me at chad@example.com")
    sha = hashlib.sha256(transcripts.render_from_run(run).encode()).hexdigest()
    run2 = _run(tmp_path, "Mail me at chad@example.com and call 415-555-0134", name="run2")
    with pytest.raises(transcripts.TranscriptFlagged):
        transcripts.publish(46, repo, run2, GUID, ack=sha)
    for bogus in ("", "x" * 64, sha[:10], sha.upper() + "0"):
        with pytest.raises(transcripts.TranscriptFlagged):
            transcripts.publish(46, repo, run, GUID, ack=bogus)


def test_a_clean_transcript_needs_no_ack(tmp_path):
    assert transcripts.publish(46, tmp_path / "repo", _run(tmp_path, "All good here."), GUID) == "written"
