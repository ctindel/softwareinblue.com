"""Deterministic content scan of a rendered transcript VTT, run before anything is written to the site folder.

The transcript is public and the release is automated, so this scan is the only gate between the spoken word and
the open web. It flags: email addresses, phone numbers, key/token-like strings, URLs carrying credentials,
Whisper hallucination loops and sign-offs, and "off the record" markers. A clean file passes with no human step;
a flagged one blocks with each line named (cue timestamp + reason, the matched text masked). Behavior is pinned
by tests/test_release_transcript_flags.py (one test per category, masking, and the false-positive guards).
"""
from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass

# Longest cue text that is scanned (characters). A real cue is one speech segment (a few hundred characters). A
# longer one is NOT skipped: it is itself flagged ("suspicious very long unbroken run"), so it fails closed and
# a person decides, and no regex ever runs on adversarial input of unbounded length. Every pattern below also uses
# bounded quantifiers, so the scan is linear in the transcript size even under the cap (PR #98 N2, ReDoS).
MAX_CUE_CHARS = 5000
_TOO_LONG = "suspicious very long unbroken run"

_EMAIL = re.compile(r"(?<![\w.%+-])[\w.%+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){0,8}\.[^\W\d_]{2,24}")
_PHONE = re.compile(r"(?<![\d.])(?:\(\d{3}\)\s{0,3}|\d{3}[\s.-])\d{3}[\s.-]\d{4}(?!\d)|\+\d[\d\s().-]{8,20}\d"
                    r"|(?<![\d.,$/-])(?:1[\s.-]?)?[2-9]\d{2}[2-9]\d{6}(?![\d,.-]?\d)")
_SSN = re.compile(r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])")
_CARD = re.compile(r"(?<![\d-])\d(?:[ -]?\d){12,18}(?!\d)")
_CRED_URL = re.compile(r"\b[a-z][a-z0-9+.-]{0,31}://[^\s/@]{1,256}@", re.I)
_KNOWN_KEY = re.compile(r"\bsk-[A-Za-z0-9_-]{16,}|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{20,}|\bxox[abprs]-[A-Za-z0-9-]{10,}"
                        r"|\b[sp]k_(?:live|test)_[A-Za-z0-9]{8,}|\bwhsec_[A-Za-z0-9]{8,}")
_JWT = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{8,512}\.[A-Za-z0-9_-]{8,512}\.[A-Za-z0-9_-]{8,512}(?![A-Za-z0-9_-])")
_LONG_TOKEN = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{32,}={0,2}(?![A-Za-z0-9+/_-])")
_HALLUCINATION = re.compile(r"thank(?:s| you) for watching|subtitles by|amara\.org|captions by|transcription by", re.I)
_OFF_RECORD = re.compile(r"off[\s-]+the[\s-]+record", re.I)
_CUE = re.compile(r"^(\d\d:\d\d:\d\d\.\d{3}) --> ")
_VOICE = re.compile(r"^<v ([^>]*)>")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_WORD = re.compile(r"[^a-z0-9]+")
_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"), "-")

# Repetition rule (C-N1): a repeated line only counts as a Whisper loop when it is 4+ words (backchannel such as
# "Yeah. Yeah. Yeah." is a person listening), spoken by one speaker, repeated 3 times in a row; shorter text needs
# _SHORT_LOOP repeats in a row before it is a loop.
_MIN_LOOP_WORDS = 4
_SHORT_LOOP = 8


@dataclass(frozen=True)
class Flag:
    """Where and why only: the cue text is never copied into the flag, because the message ends up in state/logs."""
    timestamp: str
    reason: str


def _is_token(s: str) -> bool:
    return any(c.isdigit() for c in s) and any(c.isalpha() for c in s)


def _norm(text: str) -> str:
    return _WORD.sub(" ", text.lower()).strip()


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _has_card(text: str) -> bool:
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return True
    return False


def _fold(text: str) -> str:
    """Fullwidth/compat forms to ASCII (NFKC: the fullwidth at-sign becomes @) and every dash look-alike to '-'."""
    return unicodedata.normalize("NFKC", text).translate(_DASHES)


def _cues(vtt: str) -> list[tuple[str, str, str | None]]:
    """(start timestamp, speaker, text) per cue; the voice tag is dropped and the escaping undone. text is None
    for a cue over MAX_CUE_CHARS (never unescaped or scanned)."""
    out: list[tuple[str, str, str | None]] = []
    start, body, speaker = "", [], ""
    for line in vtt.splitlines() + [""]:
        m = _CUE.match(line)
        if m:
            start, body, speaker = m.group(1), [], ""
        elif line.strip() == "":
            if start and body:
                joined = " ".join(body)
                out.append((start, speaker, None if len(joined) > MAX_CUE_CHARS else html.unescape(joined)))
            start, body = "", []
        elif start:
            v = _VOICE.match(line)
            if v and not body:
                speaker = v.group(1)
            body.append(_VOICE.sub("", line))
    return out


def scan(vtt: str) -> list[Flag]:
    flags: list[Flag] = []
    cues = _cues(vtt)

    for ts, _speaker, raw in cues:
        if raw is None:
            flags.append(Flag(ts, _TOO_LONG))
            continue
        text = _fold(raw)
        if len(text) > MAX_CUE_CHARS:  # folding can lengthen text (ligatures); the cap holds for what is scanned
            flags.append(Flag(ts, _TOO_LONG))
            continue
        stripped = _CRED_URL.sub("", text)  # the user:pass@ part is one finding, not also an email or a token

        def add(reason: str) -> None:
            flags.append(Flag(ts, reason))

        if _EMAIL.search(stripped):
            add("email address")
        if _PHONE.search(stripped):
            add("phone number")
        if _SSN.search(stripped):
            add("social security number shape")
        if _has_card(stripped):
            add("card number")
        if _CRED_URL.search(text):
            add("URL with credentials")
        tokens = [m for m in _LONG_TOKEN.finditer(stripped) if _is_token(m.group(0))]
        if _KNOWN_KEY.search(stripped) or _JWT.search(stripped) or tokens:
            add("key or token")
        if _HALLUCINATION.search(text):
            add("whisper hallucination phrase")
        if _OFF_RECORD.search(text):
            add("off the record marker")
        sentences = [_norm(s) for s in _SENTENCE.split(text) if _norm(s)]
        if _loops(sentences):
            add("repeated line (3 in a row)")
    # consecutive cues with the same text by the same speaker
    keys = [(_norm(raw) if raw is not None else "", sp) for _, sp, raw in cues]
    i = 0
    while i < len(cues):
        j = i
        while j + 1 < len(cues) and keys[j + 1] == keys[i] and keys[i][0]:
            j += 1
        if _is_loop(keys[i][0], j - i + 1):
            flags.append(Flag(cues[i][0], "repeated line (3 in a row)"))
        i = j + 1
    return sorted(flags, key=lambda f: f.timestamp)


def _is_loop(norm: str, run: int) -> bool:
    """A normalized line repeated `run` times in a row by one speaker: a loop when 3+ and 4+ words, or 8+ at any length."""
    return bool(norm) and (run >= _SHORT_LOOP or (run >= 3 and len(norm.split()) >= _MIN_LOOP_WORDS))


def _loops(sentences: list[str]) -> bool:
    i = 0
    while i < len(sentences):
        j = i
        while j + 1 < len(sentences) and sentences[j + 1] == sentences[i]:
            j += 1
        if _is_loop(sentences[i], j - i + 1):
            return True
        i = j + 1
    return False


def format_flags(flags: list[Flag]) -> str:
    return "\n".join(f"  {f.timestamp}  {f.reason}" for f in flags)
