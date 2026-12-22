"""Who is speaking when, for one clip, from each person's own audio track. Never guesses.

Owner rules: the name tab always shows FIRST AND LAST name; the per-person StreamYard source file names
(SIB_E<N>_sy_local_<first-name>_audio.wav) say who is who; tooling must never be unsure who is speaking, so an
unknown speaker or an unknown full name raises SpeakerError.

A person is active when their own track is the loudest and at least MARGIN_DB above every other track for at least
MIN_SPEECH_S (every mic hears the others a little, and a cough is not a turn). Local energy analysis only: ffmpeg
decodes, no cloud ASR, no LLM. The audio files must be aligned with the clip (same time zero, cuts applied).
"""
from __future__ import annotations

import array
import math
import subprocess
import unicodedata
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from scripts.podcast_lib.secrets_env import subprocess_env

HOP_S = 0.1
MARGIN_DB = 6.0
MIN_SPEECH_S = 0.8
FLOOR_DB = -50.0          # below this a track is silence
MAX_UNKNOWN_S = 1.5       # speech nobody can be attributed to for longer than this is an error
SAMPLE_RATE = 16000
DECODE_TIMEOUT_S = 600
TITLES = {"dr", "prof", "mr", "mrs", "ms", "mx"}              # dropped from the tab (compared without dots)
SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}                    # generational: kept after the surname
CREDENTIALS = {"phd", "md", "esq", "mba", "cpa", "jd", "dds", "dvm", "rn"}   # dropped like titles (first and last name only)
PARTICLES = {"de", "del", "della", "di", "da", "dos", "das", "do", "du", "la", "le", "van", "von", "der", "den",
             "ter", "bin", "ibn", "al", "el", "st"}            # kept: part of the surname (Maria de la Cruz)


class SpeakerError(Exception):
    """A speaker or a person's full name is unknown, or the audio cannot be read."""


def _bare(word: str) -> str:
    return word.lower().strip(",").replace(".", "")


def norm_name(text: str) -> str:
    """Comparison form of a name: NFKC, casefolded, accents and combining marks, apostrophes, hyphens, spaces and
    all other punctuation removed, so José NFC/NFD, O'Neil/ONeil and Krihely-Price/Krihely Price are equal."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    plain = "".join(c for c in unicodedata.normalize("NFD", folded) if not unicodedata.combining(c))
    return "".join(c for c in plain if c.isalnum())


def tab_name(full_name: str, override: Optional[str] = None) -> str:
    """What the tab shows: first and last name. Drops titles, credentials and middle initials, keeps particles and suffixes.

    Owner rule: the tab shows first and last name. Dropped: titles (Dr., Prof., ...), credentials (PhD, M.D., MBA, CPA,
    Esq., ... compared without dots) and single-letter middle initials. Kept after the surname: Jr., Sr., II, III, IV.
    A surname may carry particles ("Maria de la Cruz", kept). Any other token between the first name and the surname
    (a middle name: "Roberta Lenger Kang", "Jo Ann Smith"), a first name that is itself a particle ("La Toya Jackson"),
    or a last token that is not a plausible surname (a digit, a dot inside it, or two or more capitals only, e.g. "XYZ")
    cannot be shortened without guessing, so it raises SpeakerError and needs an explicit `tab_name` in the metadata.
    That per-person override is the explicit list of middle names: tooling never decides which token to drop.

    `override` is an explicit tab name from the metadata; it must still have a first and a last name.
    """
    if override is not None:
        if not isinstance(override, str):
            raise SpeakerError(f"tab_name for {full_name!r} must be text, got {override!r}")
        words = override.split()
        if len(words) < 2:
            raise SpeakerError(f"tab name {override!r} for {full_name!r} has no first and last name; the tab needs both")
        return " ".join(words)
    words = [w.strip(",") for w in full_name.split()]
    words = [w for w in words if w and _bare(w) not in TITLES]
    suffix: list[str] = []
    while len(words) > 2 and _bare(words[-1]) in SUFFIXES | CREDENTIALS:
        word = words.pop()
        if _bare(word) in SUFFIXES:
            suffix.insert(0, word)
    if len(words) < 2:
        raise SpeakerError(f"{full_name!r} has no first and last name; the tab needs both")
    last = words[-1]
    core = last.rstrip(".")
    letters = [c for c in core if c.isalpha()]
    if any(c.isdigit() for c in last) or "." in core or (len(letters) >= 2 and core.isupper()):
        raise SpeakerError(f"{last!r} in {full_name!r} does not look like a surname; set tab_name for this person in "
                           f"the episode metadata, tooling does not guess")
    start = len(words) - 1
    while start > 1 and _bare(words[start - 1]) in PARTICLES:
        start -= 1
    middle = [w for w in words[1:start] if len(_bare(w)) > 1]   # a single letter is an initial: dropped
    if middle or (start > 1 and _bare(words[0]) in PARTICLES):
        raise SpeakerError(f"cannot tell which part of {full_name!r} the tab should show (first and last name); "
                           f"set tab_name for this person in the episode metadata, tooling does not guess")
    return " ".join([words[0], *words[start:], *suffix])


def _people(meta: Mapping[str, Any]) -> list[tuple[str, Optional[str]]]:
    """(full name, explicit tab name or None) for the hosts, then the guest."""
    ep = meta.get("episode") or {}
    overrides = ep.get("tab_names") or {}
    people = [(str(h), overrides.get(str(h))) for h in (ep.get("hosts") or [])]
    guest = ep.get("guest") or {}
    full = (guest.get("full_name") or "").strip()
    if full:
        people.append((full, guest.get("tab_name") or overrides.get(full)))
    return people


def _first(full: str) -> str:
    words = [w for w in full.split() if _bare(w) not in TITLES]
    return words[0].lower() if words else ""


def tab_names(meta: Mapping[str, Any]) -> dict[str, str]:
    """Full name -> the name its tab must show, for every host and the guest."""
    tabs = {full: tab_name(full, override) for full, override in _people(meta)}
    seen: dict[str, str] = {}
    for full, tab in tabs.items():
        other = seen.setdefault(norm_name(tab), full)
        if other != full:
            raise SpeakerError(f"{other!r} and {full!r} would show the same tab {tab!r}; two people with one tab "
                               f"cannot be told apart, set a different tab_name")
    return tabs


def resolve_full_names(first_names: Sequence[str], meta: Mapping[str, Any]) -> dict[str, str]:
    """Expand file-name first names to full names from the episode metadata (hosts, then the guest)."""
    people = _people(meta)
    by_first: dict[str, list[tuple[str, Optional[str]]]] = {}
    for person in people:
        if _first(person[0]):
            by_first.setdefault(_first(person[0]), []).append(person)
    out: dict[str, str] = {}
    for first in first_names:
        matches = by_first.get(first.lower())
        if not matches:
            raise SpeakerError(f"no full name for {first!r}: not a host or the guest in the episode metadata "
                               f"(known: {', '.join(sorted(by_first)) or 'none'}); fix the metadata, do not guess")
        if len(matches) > 1:
            raise SpeakerError(f"first name {first!r} is ambiguous in the episode metadata "
                               f"({' and '.join(m[0] for m in matches)}); the file names cannot say who is who")
        full, override = matches[0]
        tab_name(full, override)   # refuses a one-word name
        out[first] = full
    return out


def require_all_tracks(first_names: Sequence[str], meta: Mapping[str, Any]) -> None:
    """Every host and guest named in the metadata needs an audio track, else their bleed is credited to someone else."""
    have = {f.lower() for f in first_names}
    missing = [full for full, _ in _people(meta) if _first(full) not in have]
    if missing:
        raise SpeakerError(f"no audio track for {', '.join(missing)}: one track per host and guest named in the "
                           f"metadata is required, otherwise their voice is credited to another speaker")


def levels_from_audio(path: Path, hop_s: float = HOP_S, *,
                      run: Optional[Callable[..., subprocess.CompletedProcess]] = None) -> list[float]:
    """RMS level in dB per hop_s window of the file, decoded by ffmpeg to 16 kHz mono."""
    runner = run or subprocess.run
    argv = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(SAMPLE_RATE),
            "-f", "s16le", "-"]
    try:
        proc = runner(argv, capture_output=True, env=subprocess_env(), timeout=DECODE_TIMEOUT_S,
                      stdin=subprocess.DEVNULL)
    except FileNotFoundError as e:
        raise SpeakerError("ffmpeg is not installed (brew install ffmpeg); cannot analyse the speakers") from e
    except subprocess.TimeoutExpired as e:
        raise SpeakerError(f"ffmpeg timed out reading {path.name}") from e
    if proc.returncode != 0 or not proc.stdout:
        err = (proc.stderr or b"").decode(errors="replace").strip()[-200:]
        raise SpeakerError(f"ffmpeg could not read audio from {path.name}: {err or 'no samples'}")
    samples = array.array("h")
    samples.frombytes(proc.stdout[: len(proc.stdout) // 2 * 2])
    win = max(1, round(hop_s * SAMPLE_RATE))
    out: list[float] = []
    for i in range(0, len(samples) - win + 1, win):
        chunk = samples[i:i + win]
        rms = math.sqrt(sum(s * s for s in chunk) / win) / 32768.0
        out.append(20 * math.log10(rms) if rms > 0 else -120.0)
    return out


def _runs(labels: Sequence[Optional[str]]) -> list[tuple[int, int, Optional[str]]]:
    runs: list[tuple[int, int, Optional[str]]] = []
    for i, lab in enumerate(labels):
        if runs and runs[-1][2] == lab:
            runs[-1] = (runs[-1][0], i + 1, lab)
        else:
            runs.append((i, i + 1, lab))
    return runs


def _labels(levels: Mapping[str, Sequence[float]], margin_db: float, floor_db: float) -> tuple[list[Optional[str]], list[bool]]:
    n = min(len(v) for v in levels.values())
    labels: list[Optional[str]] = []
    loud: list[bool] = []
    for i in range(n):
        ranked = sorted(((levels[p][i], p) for p in levels), reverse=True)
        top_db, top = ranked[0]
        second_db = ranked[1][0] if len(ranked) > 1 else -math.inf
        loud.append(top_db > floor_db)
        labels.append(top if top_db > floor_db and top_db - second_db >= margin_db else None)
    return labels, loud


def activity_timeline(levels: Mapping[str, Sequence[float]], hop_s: float = HOP_S, *, margin_db: float = MARGIN_DB,
                      min_s: float = MIN_SPEECH_S, floor_db: float = FLOOR_DB) -> list[dict[str, Any]]:
    """[{start, end, speaker}] keyed by the level names; nobody-clearly-speaking is a gap, never the last speaker."""
    if not levels:
        raise SpeakerError("no audio tracks given")
    labels, _ = _labels(levels, margin_db, floor_db)
    min_n = max(1, round(min_s / hop_s))
    # A run too short to be a turn (a cough, bleed) is dropped; its neighbours then join if they are the same person.
    kept = [lab if lab is not None and e - s >= min_n else None for s, e, lab in _runs(labels) for _ in range(e - s)]
    runs = _runs(kept)
    for k in range(1, len(runs) - 1):   # a short hole between two stretches of the same person is not a change
        s, e, lab = runs[k]
        if lab is None and e - s < min_n and runs[k - 1][2] == runs[k + 1][2]:
            runs[k] = (s, e, runs[k - 1][2])
    return [{"start": round(s * hop_s, 3), "end": round(e * hop_s, 3), "speaker": lab}
            for s, e, lab in _runs([lab for s, e, lab in runs for _ in range(e - s)]) if lab is not None]


def speaker_timeline_from_levels(levels: Mapping[str, Sequence[float]], hop_s: float, meta: Mapping[str, Any], *,
                                 max_unknown_s: float = MAX_UNKNOWN_S) -> list[dict[str, Any]]:
    """The timeline with full names. Raises when a speaker has no full name or speech cannot be attributed."""
    names = resolve_full_names(list(levels), meta)
    require_all_tracks(list(levels), meta)
    tabs = tab_names(meta)
    labels, loud = _labels(levels, MARGIN_DB, FLOOR_DB)
    tl = activity_timeline(levels, hop_s)
    attributed = [False] * len(labels)
    for seg in tl:
        for i in range(round(seg["start"] / hop_s), round(seg["end"] / hop_s)):
            attributed[i] = True
    run = 0
    for i, (is_loud, ok) in enumerate(zip(loud, attributed)):
        run = run + 1 if is_loud and not ok else 0
        if run * hop_s > max_unknown_s:
            t = (i + 1 - run) * hop_s
            raise SpeakerError(f"cannot tell who is speaking from {t:.1f} s (tracks too close, within {MARGIN_DB:g} dB); "
                               f"resolve it by hand, the tab must not be left to chance")
    return [{**seg, "speaker": names[seg["speaker"]], "tab": tabs[names[seg["speaker"]]]} for seg in tl]


def speaker_timeline(audio: Mapping[str, Path], meta: Mapping[str, Any], *, hop_s: float = HOP_S,
                     run: Optional[Callable[..., subprocess.CompletedProcess]] = None) -> list[dict[str, Any]]:
    """Per-person audio files keyed by first name (from the file names) -> timeline of full names."""
    resolve_full_names(list(audio), meta)   # fail on an unknown name or a missing track before decoding anything
    require_all_tracks(list(audio), meta)
    levels = {first: levels_from_audio(p, hop_s, run=run) for first, p in audio.items()}
    return speaker_timeline_from_levels(levels, hop_s, meta)
