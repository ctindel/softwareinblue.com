"""Slice a WhisperX-shaped transcript down to one clip.

The sheet gives approximate clip bounds ("00:05:02" … "00:06:36") plus the
first and last words of the clip ("start quote" / "end quote"). We fuzzy-match
those quotes against the transcript words near the sheet time and snap each
bound to the matched word. When a quote cannot be matched the sheet time is
kept and a warning is recorded, so a bad bound is visible instead of silent.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from rapidfuzz import fuzz

from .clips_sheet import ClipDef, format_hms

# Quote match threshold (rapidfuzz ratio 0-100). Lower than the spelling
# correction threshold because transcripts and sheet quotes differ in
# punctuation and in how numbers/contractions are written.
QUOTE_MATCH_THRESHOLD = 80
# Matches scoring within this many points of the best are treated as ties and
# broken by distance from the sheet time.
SNAP_TIE_BAND = 3.0
# How far (seconds) from the sheet time to search for a quote word.
SNAP_WINDOW_S = 90.0


@dataclass(frozen=True)
class Word:
    text: str
    norm: str
    start: float
    end: float
    speaker: str


@dataclass(frozen=True)
class Snap:
    matched: bool
    time: float
    score: float
    index: Optional[int]  # word index of first (start) / last (end) matched word


@dataclass
class ClipSlice:
    number: int
    start_s: float
    end_s: float
    start_matched: bool
    end_matched: bool
    turns: list[tuple[str, float, str]] = field(default_factory=list)  # (speaker, start, text)
    warnings: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n\n".join(f"{spk}: {txt}" for spk, _, txt in self.turns)

    def as_dict(self) -> dict:
        return {
            "number": self.number, "start_s": self.start_s, "end_s": self.end_s,
            "start_matched": self.start_matched, "end_matched": self.end_matched,
            "warnings": self.warnings, "text": self.text,
        }


_NON_WORD = re.compile(r"[^a-z0-9']")


def normalize(text: str) -> str:
    t = text.lower().replace("’", "'").replace("‘", "'")
    return _NON_WORD.sub("", t)


def load_words(transcript: dict, speakers: Optional[dict[str, str]] = None) -> list[Word]:
    """Flatten segments → words. Words without timing inherit the segment's."""
    speakers = speakers or {}
    out: list[Word] = []
    for seg in transcript.get("segments", []):
        seg_speaker = seg.get("speaker") or "UNKNOWN"
        for w in seg.get("words") or []:
            raw_label = w.get("speaker") or seg_speaker
            start = float(w.get("start", seg.get("start", 0.0)))
            end = float(w.get("end", seg.get("end", start)))
            text = str(w.get("word", "")).strip()
            if not normalize(text):
                continue
            out.append(Word(text=text, norm=normalize(text), start=start, end=end,
                            speaker=speakers.get(raw_label, raw_label)))
    return out


def load_transcript_words(transcript_json: Path, speakers_json: Optional[Path]) -> list[Word]:
    speakers = json.loads(speakers_json.read_text()) if speakers_json and speakers_json.exists() else {}
    return load_words(json.loads(transcript_json.read_text()), speakers)


def _quote_tokens(quote: str) -> list[str]:
    return [t for t in (normalize(x) for x in quote.split()) if t]


def snap_quote(words: list[Word], quote: str, *, center_s: float, which: str,
               window_s: float = SNAP_WINDOW_S) -> Snap:
    """Find `quote` among words within `window_s` of `center_s`.

    which='start' → returned time is the first matched word's start.
    which='end'   → returned time is the last matched word's end.
    """
    tokens = _quote_tokens(quote)
    lo_t, hi_t = center_s - window_s, center_s + window_s
    cand = [i for i, w in enumerate(words) if lo_t <= w.start <= hi_t]
    if not tokens or not cand:
        return Snap(False, center_s, 0.0, None)
    target = " ".join(tokens)
    n = len(tokens)
    hits: list[tuple[float, int, int]] = []  # (score, first_idx, last_idx)
    for i in cand:
        for length in (n - 1, n, n + 1):
            if length < 1 or i + length > len(words):
                continue
            window = " ".join(w.norm for w in words[i:i + length])
            hits.append((fuzz.ratio(target, window), i, i + length - 1))
    if not hits:
        return Snap(False, center_s, 0.0, None)
    top = max(score for score, _, _ in hits)
    if top < QUOTE_MATCH_THRESHOLD:
        return Snap(False, center_s, top, None)

    def bound_time(hit: tuple[float, int, int]) -> float:
        _, first, last = hit
        return words[first].start if which == "start" else words[last].end

    floor = max(top - SNAP_TIE_BAND, QUOTE_MATCH_THRESHOLD)
    score, first, last = min((h for h in hits if h[0] >= floor),
                             key=lambda h: abs(bound_time(h) - center_s))
    idx = first if which == "start" else last
    return Snap(True, bound_time((score, first, last)), score, idx)


def transcript_turns(words: list[Word], start_s: float, end_s: float) -> list[tuple[str, float, str]]:
    """Group words with start in [start_s, end_s] into (speaker, start, text) turns."""
    turns: list[tuple[str, float, str]] = []
    for w in words:
        if not (start_s <= w.start <= end_s):
            continue
        if turns and turns[-1][0] == w.speaker:
            spk, t0, txt = turns[-1]
            turns[-1] = (spk, t0, f"{txt} {w.text}")
        else:
            turns.append((w.speaker, w.start, w.text))
    return turns


def render_turns_text(turns: Iterable[tuple[str, float, str]]) -> str:
    return "\n\n".join(f"{spk}: {txt}" for spk, _, txt in turns)


def render_timestamped(turns: Iterable[tuple[str, float, str]]) -> str:
    return "\n\n".join(f"[{format_hms(t)}] {spk}: {txt}" for spk, t, txt in turns)


def slice_clip(words: list[Word], clip: ClipDef) -> ClipSlice:
    warnings: list[str] = []
    s = snap_quote(words, clip.start_quote, center_s=clip.start_s, which="start")
    if not s.matched:
        warnings.append(f"start quote not found near {clip.start_s:.0f}s; using sheet time")
    if clip.end_quote:
        e = snap_quote(words, clip.end_quote, center_s=clip.end_s, which="end")
        if not e.matched:
            warnings.append(f"end quote not found near {clip.end_s:.0f}s; using sheet time")
    else:
        e = Snap(False, clip.end_s, 0.0, None)
        warnings.append("no end quote on sheet; using sheet time")

    start_s = s.time
    end_s = e.time
    matched_flags = {"start_matched": s.matched, "end_matched": e.matched}
    if s.matched and e.matched and e.index is not None and s.index is not None and e.index < s.index:
        warnings.append("end quote matched before the start quote (inverted); using sheet times")
        start_s, end_s = clip.start_s, clip.end_s
        matched_flags = {"start_matched": False, "end_matched": False}
    elif end_s <= start_s:
        warnings.append("snapped end is not after snapped start; using sheet times")
        start_s, end_s = clip.start_s, clip.end_s
        matched_flags = {"start_matched": False, "end_matched": False}

    turns = transcript_turns(words, start_s, end_s)
    if not turns:
        warnings.append("no transcript words inside the clip window")
    return ClipSlice(
        number=clip.number, start_s=start_s, end_s=end_s,
        turns=turns, warnings=warnings, **matched_flags,
    )
