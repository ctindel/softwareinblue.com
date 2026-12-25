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
                "Right.", "Right.", "Right.", "Yeah. Yeah. Yeah.", "Call it a day, see you at 10 30.",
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


def test_the_same_long_line_three_times_in_a_row_is_a_whisper_loop():
    assert reasons("Please like and subscribe.", "Please like and subscribe.", "please like and subscribe!") == [
        "repeated line (3 in a row)"]
    assert reasons("Please like and subscribe.", "Please like and subscribe.") == []  # twice is a person talking
    assert reasons("Yes sir I do.", "Yes sir I do.", "No.", "Yes sir I do.") == []  # not consecutive


def test_a_sentence_repeated_three_times_inside_one_cue_is_a_loop_too():
    assert reasons("I think so too. I think so too. I think so too.") == ["repeated line (3 in a row)"]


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
    assert "my key" not in shown and "fine" not in shown  # N1: no part of the cue text is printed at all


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


# ---- PR #98 fix round 3 -------------------------------------------------------------------------------------

import time  # noqa: E402


def vtt_speakers(*pairs):
    out = ["WEBVTT", ""]
    for i, (who, t) in enumerate(pairs):
        out += [f"00:00:{i * 5:02d}.000 --> 00:00:{i * 5 + 4:02d}.000", f"<v {who}>{t}", ""]
    return "\n".join(out)


def _timed(text: str) -> tuple[float, list]:
    start = time.perf_counter()
    flags = tf.scan(vtt(text))
    return time.perf_counter() - start, flags


# N2: ReDoS. Pathological space-free runs took 3-37 s; every one must now finish well under 1 s and, being a
# cue longer than the cap, fail closed (flagged) instead of being skipped silently.
@pytest.mark.parametrize("unit,count", [("a", 80_000), ("a.", 40_000), ("a1", 100_000), ("1-", 100_000),
                                        ("a@", 40_000), ("+1", 40_000), ("1 ", 40_000)])
def test_pathological_unbroken_runs_scan_fast_and_fail_closed(unit, count):
    elapsed, flags = _timed(unit * count)
    assert elapsed < 1.0, elapsed
    assert any(f.reason == "suspicious very long unbroken run" for f in flags)


@pytest.mark.parametrize("unit,count", [("a", 2_500), ("a.", 1_200), ("a1", 1_200), ("1-", 1_200), ("a@", 1_000),
                                        ("a://", 600), ("+1", 1_200), ("aaaaaaaa.", 500)])
def test_pathological_runs_under_the_cap_are_also_fast(unit, count):
    """Why: the regexes themselves must be linear (bounded quantifiers), the cap is only the second line."""
    assert len(unit * count) < tf.MAX_CUE_CHARS
    elapsed, _ = _timed(unit * count)
    assert elapsed < 0.5, elapsed


def test_many_pathological_cues_stay_linear():
    start = time.perf_counter()
    tf.scan(vtt(*["a1" * 1_400] * 800))  # ~2.2 MB of just-under-cap cues
    assert time.perf_counter() - start < 3.0


def test_a_5mb_normal_transcript_still_scans_in_about_a_second():
    cue = "So what we found is that the team shipped the release on Tuesday, and then we talked about pricing. "
    parts = ["WEBVTT", ""]
    for i in range(26_000):  # real timestamps (hh:mm:ss), so every cue is really parsed
        t = i * 3
        parts += [f"{t // 3600:02d}:{t // 60 % 60:02d}:{t % 60:02d}.000 --> {t // 3600:02d}:{t // 60 % 60:02d}:{t % 60:02d}.900",
                  f"<v Chad Tindel>{cue}Point {i} was about onboarding and churn.", ""]
    big = "\n".join(parts)
    assert 4_000_000 < len(big) < 5 * 1024 * 1024
    assert len(tf._cues(big)) == 26_000
    start = time.perf_counter()
    assert tf.scan(big) == []
    assert time.perf_counter() - start < 3.0


# N1: nothing of the cue (not even for non-secret kinds) reaches the blocked message / state / outcome text.
@pytest.mark.parametrize("text", ["Off the record, the CEO quit and the deal with Acme died.",
                                  "Thanks for watching, see the internal roadmap!",
                                  "Please like and subscribe. Please like and subscribe. Please like and subscribe."])
def test_flags_for_every_kind_print_timestamp_and_reason_only(text):
    flags = tf.scan(vtt("fine.", text))
    assert flags
    shown = tf.format_flags(flags)
    assert "00:00:05.000" in shown
    for word in ("CEO", "Acme", "roadmap", "Off the", "Please"):
        assert word not in shown


def test_the_blocked_outcome_and_state_never_contain_flagged_content(tmp_path):
    run = _run(tmp_path, "Off the record, the CEO quit. Call 415-555-0134 or mail chad@example.com")
    with pytest.raises(transcripts.TranscriptFlagged) as e:
        transcripts.publish(46, tmp_path / "repo", run, GUID)
    msg = str(e.value)
    for leak in ("CEO", "quit", "415", "chad@", "example.com", "Off the"):
        assert leak not in msg


# N3: cheap detections.
@pytest.mark.parametrize("text,reason", [
    ("the key is pk_live_51HabcdefGhijKLmn ok", "key or token"),
    ("the key is sk_live_51HabcdefGhijKLmn ok", "key or token"),
    ("the secret is whsec_abcdEFGH1234 ok", "key or token"),
    ("token eyJhbGci.eyJzdWIi.SflKxwRJ here", "key or token"),
    ("mail chad＠example.com please", "email address"),
    ("mail josé.müller@exämple.de please", "email address"),
    ("call 415\u2011555\u20110134 now", "phone number"),
    ("call 415\u2013555\u20130134 now", "phone number"),
    ("call 4155550134 now", "phone number"),
    ("ssn 123-45-6789 ok", "social security number shape"),
    ("card 4111 1111 1111 1111 ok", "card number"),
    ("card 4111-1111-1111-1111 ok", "card number"),
    ("card 4111111111111111 ok", "card number"),
])
def test_cheap_detection_gaps_from_the_security_review_are_closed(text, reason):
    assert reasons(text) == [reason]


@pytest.mark.parametrize("text", ["We grew to 1234567890 in 2026.", "Order 4111 1111 1111 1112 failed.",
                                  "Epoch 1700000000 was a Tuesday.", "version 12.345.6789 shipped",
                                  "my.long.domainnames are not jwt", "www.example.com is the site"])
def test_new_detections_do_not_flag_common_lookalikes(text):
    assert reasons(text) == []


# C-N1: backchannel is not a whisper loop; real loops still are.
@pytest.mark.parametrize("text", ["Yeah. Yeah. Yeah.", "Right. Right. Right.", "Okay. Okay. Okay. Okay."])
def test_backchannel_inside_one_cue_is_not_a_loop(text):
    assert reasons(text) == []


def test_backchannel_across_cues_and_across_speakers_is_not_a_loop():
    assert tf.scan(vtt("Yeah.", "Yeah.", "Yeah.")) == []
    same_text = "That makes a lot of sense to me."
    assert tf.scan(vtt_speakers(("A Person", same_text), ("B Person", same_text), ("A Person", same_text))) == []


def test_real_loops_still_flag_for_the_same_speaker_and_long_runs_of_short_text_too():
    t = "That makes a lot of sense to me."
    assert [f.reason for f in tf.scan(vtt_speakers(("A Person", t), ("A Person", t), ("A Person", t)))] == [
        "repeated line (3 in a row)"]
    assert reasons(*["Thank you."] * 8) == ["repeated line (3 in a row)"]


@pytest.mark.parametrize("unit,count", [("a", 80_000), ("a.", 40_000), ("a1", 100_000), ("1-", 100_000),
                                        ("a@", 40_000), ("+1", 40_000), ("a://", 20_000), ("1 ", 40_000)])
def test_the_patterns_are_linear_on_their_own_even_with_the_cap_lifted(monkeypatch, unit, count):
    """Why: the cap is the second line of defence. Unbounded quantifiers (the old email/phone patterns) take
    seconds here; kills the mutant that removes the bounds."""
    monkeypatch.setattr(tf, "MAX_CUE_CHARS", 10**8)
    elapsed, _ = _timed(unit * count)
    assert elapsed < 1.0, elapsed
