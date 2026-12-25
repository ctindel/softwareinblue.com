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
from dataclasses import dataclass

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<![\d.])(?:\(\d{3}\)\s*|\d{3}[\s.-])\d{3}[\s.-]\d{4}(?!\d)|\+\d[\d\s().-]{8,}\d")
_CRED_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s/@]+@", re.I)
_KNOWN_KEY = re.compile(r"\bsk-[A-Za-z0-9_-]{16,}|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{20,}|\bxox[abprs]-[A-Za-z0-9-]{10,}")
_LONG_TOKEN = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{32,}={0,2}(?![A-Za-z0-9+/_-])")
_HALLUCINATION = re.compile(r"thank(?:s| you) for watching|subtitles by|amara\.org|captions by|transcription by", re.I)
_OFF_RECORD = re.compile(r"off[\s-]+the[\s-]+record", re.I)
_CUE = re.compile(r"^(\d\d:\d\d:\d\d\.\d{3}) --> ")
_VOICE = re.compile(r"^<v [^>]*>")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_WORD = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class Flag:
    timestamp: str
    reason: str
    excerpt: str  # the cue text with the matched part masked


def _mask(match: re.Match) -> str:
    return match.group(0)[:2] + "***"


_SENSITIVE = (_CRED_URL, _EMAIL, _PHONE, _KNOWN_KEY, _LONG_TOKEN)


def _excerpt(text: str) -> str:
    """The cue text with EVERY secret-looking part masked, not only the one this flag is about."""
    shown = text
    for pattern in _SENSITIVE:
        shown = pattern.sub(_mask, shown)
    return shown if len(shown) <= 100 else shown[:97] + "..."


def _is_token(s: str) -> bool:
    return any(c.isdigit() for c in s) and any(c.isalpha() for c in s)


def _norm(text: str) -> str:
    return _WORD.sub(" ", text.lower()).strip()


def _cues(vtt: str) -> list[tuple[str, str]]:
    """(start timestamp, text) per cue; the voice tag is dropped and the escaping undone."""
    out: list[tuple[str, str]] = []
    start, body = "", []
    for line in vtt.splitlines() + [""]:
        m = _CUE.match(line)
        if m:
            start, body = m.group(1), []
        elif line.strip() == "":
            if start and body:
                out.append((start, html.unescape(" ".join(body))))
            start, body = "", []
        elif start:
            body.append(_VOICE.sub("", line))
    return out


def scan(vtt: str) -> list[Flag]:
    flags: list[Flag] = []
    cues = _cues(vtt)

    def add(ts: str, reason: str, text: str) -> None:
        flags.append(Flag(ts, reason, _excerpt(text)))

    for ts, text in cues:
        stripped = _CRED_URL.sub("", text)  # the user:pass@ part is one finding, not also an email or a token
        if _EMAIL.search(stripped):
            add(ts, "email address", text)
        if _PHONE.search(stripped):
            add(ts, "phone number", text)
        if _CRED_URL.search(text):
            add(ts, "URL with credentials", text)
        tokens = [m for m in _LONG_TOKEN.finditer(stripped) if _is_token(m.group(0))]
        if _KNOWN_KEY.search(stripped) or tokens:
            add(ts, "key or token", text)
        if _HALLUCINATION.search(text):
            add(ts, "whisper hallucination phrase", text)
        if _OFF_RECORD.search(text):
            add(ts, "off the record marker", text)
        sentences = [_norm(s) for s in _SENTENCE.split(text) if _norm(s)]
        if any(sentences[i] == sentences[i + 1] == sentences[i + 2] for i in range(len(sentences) - 2)):
            add(ts, "repeated line (3 in a row)", text)
    norms = [_norm(t) for _, t in cues]
    i = 0
    while i < len(cues):
        j = i
        while j + 1 < len(cues) and norms[j + 1] == norms[i] and norms[i]:
            j += 1
        if j - i + 1 >= 3:
            flags.append(Flag(cues[i][0], "repeated line (3 in a row)", _excerpt(cues[i][1])))
        i = j + 1
    return sorted(flags, key=lambda f: f.timestamp)


def format_flags(flags: list[Flag]) -> str:
    return "\n".join(f"  {f.timestamp}  {f.reason}: {f.excerpt}" for f in flags)
