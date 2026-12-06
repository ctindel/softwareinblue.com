"""Clip slicing: snap start/end to quote words, speaker-labelled text."""
from __future__ import annotations

from scripts.podcast_lib.clip_transcript import (
    load_words,
    normalize,
    render_timestamped,
    slice_clip,
    snap_quote,
    transcript_turns,
)
from scripts.podcast_lib.clips_sheet import ClipDef


def _segment(start: float, sentence: str, speaker: str) -> dict:
    words = []
    t = start
    for tok in sentence.split():
        words.append({"word": tok, "start": round(t, 2), "end": round(t + 0.4, 2), "speaker": speaker})
        t += 0.5
    return {"start": start, "end": t, "text": sentence, "speaker": speaker, "words": words}


def _transcript() -> dict:
    return {"language": "en", "segments": [
        _segment(299.0, "Introducing the company today.", "SPEAKER_00"),
        _segment(302.0, "If you don't mind could you tell us about the program?", "SPEAKER_01"),
        _segment(330.0, "Sure, it started in the department of corrections.", "SPEAKER_01"),
        _segment(380.0, "Inside of the department of corrections for women for both locations.", "SPEAKER_01"),
        _segment(398.0, "Thanks for having me.", "SPEAKER_00"),
    ]}


def _words():
    return load_words(_transcript(), {"SPEAKER_00": "Chad", "SPEAKER_01": "Jenny White"})


def test_normalize_drops_punctuation_and_curly_quotes() -> None:
    assert normalize("“Don’t,”") == "don't"


def test_load_words_maps_speaker_names() -> None:
    words = _words()
    assert words[0].speaker == "Chad"
    assert any(w.speaker == "Jenny White" for w in words)


def test_snap_start_exact_match_uses_word_time() -> None:
    snap = snap_quote(_words(), "If you don't mind could you tell us", center_s=300.0, which="start")
    assert snap.matched
    assert snap.time == 302.0
    assert snap.score >= 95


def test_snap_start_tolerates_fuzzy_wording() -> None:
    # Transcripts drop apostrophes and punctuation; the sheet quote may too.
    snap = snap_quote(_words(), "If you dont mind could you tell us", center_s=300.0, which="start")
    assert snap.matched


def test_snap_prefers_occurrence_nearest_the_sheet_time() -> None:
    # Both copies are inside the 90 s window around 480 s and match equally well.
    # The first copy (460 s) comes earlier in the transcript; the sheet time
    # points at the second (490 s), which must win.
    words = load_words({"segments": [
        _segment(460.0, "we like to refer to as graduation dates", "SPEAKER_00"),
        _segment(490.0, "we like to refer to as graduation dates", "SPEAKER_00"),
    ]}, {})
    snap = snap_quote(words, "we like to refer to as graduation dates", center_s=480.0, which="start")
    assert snap.matched
    assert snap.time == 490.0


def test_unmatched_quote_keeps_sheet_time_and_reports() -> None:
    snap = snap_quote(_words(), "a completely unrelated sentence about rockets", center_s=330.0, which="start")
    assert not snap.matched
    assert snap.time == 330.0


def test_slice_clip_snaps_both_bounds_and_labels_speakers() -> None:
    clip = ClipDef(number=1, start_s=302.0, end_s=396.0,
                   start_quote="If you don't mind could you tell us",
                   end_quote="Inside of the department of corrections for women for both locations",
                   description="", overlay="")
    s = slice_clip(_words(), clip)
    assert s.start_matched and s.end_matched
    assert s.warnings == []
    assert s.turns[0][0] == "Jenny White"
    assert "If you don't mind" in s.text
    assert s.text.endswith("both locations.")
    assert "Thanks for having me" not in s.text


def test_slice_clip_warns_when_end_quote_not_found() -> None:
    clip = ClipDef(number=2, start_s=302.0, end_s=396.0,
                   start_quote="If you don't mind could you tell us",
                   end_quote="quantum entanglement of tax forms",
                   description="", overlay="")
    s = slice_clip(_words(), clip)
    assert s.start_matched and not s.end_matched
    assert any("end quote" in w for w in s.warnings)
    assert s.end_s == 396.0  # falls back to the sheet timestamp


def test_slice_clip_falls_back_when_quotes_are_inverted() -> None:
    clip = ClipDef(number=3, start_s=380.0, end_s=320.0,
                   start_quote="Inside of the department of corrections",
                   end_quote="If you don't mind could you tell us",
                   description="", overlay="")
    s = slice_clip(_words(), clip)
    assert any("inverted" in w or "before" in w for w in s.warnings)
    assert (s.start_s, s.end_s) == (380.0, 320.0)  # sheet times, as documented
    assert not s.start_matched and not s.end_matched  # the snapped matches were discarded


def test_turns_merge_consecutive_same_speaker_and_render_timestamps() -> None:
    turns = transcript_turns(_words(), start_s=302.0, end_s=500.0)
    assert [t[0] for t in turns] == ["Jenny White", "Chad"]
    assert turns[0][2].startswith("If you don't mind")
    rendered = render_timestamped(turns)
    assert rendered.startswith("[00:05:02] Jenny White:")
