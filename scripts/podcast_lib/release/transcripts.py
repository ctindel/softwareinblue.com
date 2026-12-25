"""Publish a speaker-labeled WebVTT transcript for the podcast:transcript tag of the Podtrac feed.

Chain: transcript.json + speakers.json (the transcribe run) -> hugosite/static/transcripts/episode<N>.vtt
and one entry in hugosite/static/transcripts/transcripts.xml (keyed by the Anchor item guid) -> the XSL
(hugosite/anchor-podtrac-rss-transform.xsl) adds <podcast:transcript> for each listed guid at build time.

Nothing is published unless every speaker has a real name and the file is under Spotify's 5 MB limit, because
Apple Podcasts silently drops transcripts that fail its quality checks. Writes are atomic (mkstemp + os.replace)
and never follow a symlink: the release commits whatever ends up in the site folder. Enforced by
tests/test_release_transcripts.py::test_publishing_refuses_to_write_through_a_symlinked_site_folder (symlinks),
::test_a_failed_gate_writes_nothing (gates before any write) and
::test_a_write_that_fails_midway_leaves_the_old_file_and_no_temp_file (atomic replace).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape, quoteattr

from .. import config
from . import transcript_flags
from ..speakers import load_speakers

SITE_ROOT = ("hugosite", "static", "transcripts")
MANIFEST_NAME = "transcripts.xml"
# www, not the apex: softwareinblue.com answers 302 to www and many podcast apps do not follow redirects.
URL_BASE = "https://www.softwareinblue.com/transcripts"
MAX_BYTES = 5 * 1024 * 1024  # Spotify for Creators' upload limit; a sane ceiling for every app
MIME = "text/vtt"
LANGUAGE = "en"
# A name that is still a placeholder: the generic whisperx label, "Unknown", "Speaker 2/A", "Host", "SPK_1", "Narrator",
# "Person 1", "Interviewer/Interviewee", "Guest 2". Case-insensitive; real names that merely start alike pass.
_UNNAMED = re.compile(
    r"^(?:speaker_.*|(?:speaker|spk|host|co[\s_-]?host|narrator|interviewer|interviewee|guest|person|participant|"
    r"unknown(?:[\s_-]*speaker)?|anonymous|moderator|presenter|panelist|caller|announcer)(?:[\s_-]*\d+|[\s_-]+[a-z])?)$",
    re.I)
_ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"


class TranscriptError(RuntimeError):
    """The transcript cannot be published (nothing was written)."""


class TranscriptFlagged(TranscriptError):
    """The content scan found something (nothing was written). `sha256` is what an explicit ack must name."""

    def __init__(self, flags: list, sha256: str):
        self.flags, self.sha256 = flags, sha256
        super().__init__(f"the content scan flagged {len(flags)} line(s) of the transcript:\n"
                         + transcript_flags.format_flags(flags)
                         + "\nIf they are fine to publish, a human records the ack for exactly this file: "
                           f"transcript_flags_ack={sha256} (any change to the transcript voids it); "
                           "otherwise fix the transcript and re-run the transcribe step")


def file_name(episode: object) -> str:
    """episode46.vtt, like the page hugosite/content/episode/episode46.md; only whole episode numbers."""
    n = str(episode).strip()
    if not re.fullmatch(r"[0-9]+", n):
        raise ValueError(f"episode id {n[:20]!r} must be a whole number like 46")
    return f"episode{int(n)}.vtt"


def transcript_url(episode: object) -> str:
    return f"{URL_BASE}/{file_name(episode)}"


def site_paths(episode: object) -> list[str]:
    root = "/".join(SITE_ROOT)
    return [f"{root}/{file_name(episode)}", f"{root}/{MANIFEST_NAME}"]


# ---- rendering ---------------------------------------------------------------------------------

def _ts(seconds: float) -> str:
    ms = round(max(seconds, 0.0) * 1000)  # whole milliseconds first: 59.9996 s must carry into the minute
    h, rest = divmod(ms, 3_600_000)
    m, rest = divmod(rest, 60_000)
    s, milli = divmod(rest, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{milli:03d}"


def _unnamed(name: object) -> bool:
    """True when a speaker has no real name. Enforced by tests/test_release_transcripts.py (placeholder names)."""
    return not isinstance(name, str) or not name.strip() or bool(_UNNAMED.match(name.strip()))


def _text(value: str) -> str:
    return escape(" ".join(str(value).split()))  # & < > only: nothing in the text can open a cue tag


_FIX = "; re-run the transcribe step to regenerate transcript.json"


def _bad(msg: str) -> TranscriptError:
    return TranscriptError(msg + _FIX)


def _number(value: object, where: str, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise _bad(f"transcript.json {where}: {field} must be a finite number, found {str(value)[:30]!r}")
    return float(value)


def _label(value: object, where: str) -> Optional[str]:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise _bad(f"transcript.json {where}: speaker must be text, found {str(value)[:30]!r}")
    return value


@dataclass(frozen=True)
class _Cue:
    start: float
    end: float
    label: str
    text: str


def _cues(transcript: object) -> list[_Cue]:
    """Validate transcript.json and turn it into cues. Every malformed shape raises TranscriptError."""
    if not isinstance(transcript, dict):
        raise _bad("transcript.json must be a JSON object with a `segments` list")
    segments = transcript.get("segments", [])
    if not isinstance(segments, list):
        raise _bad("transcript.json: `segments` must be a list")
    cues: list[_Cue] = []
    prev_start = -math.inf
    for i, seg in enumerate(segments):
        where = f"segment {i}"
        if not isinstance(seg, dict):
            raise _bad(f"transcript.json {where} is not an object")
        start, end = _number(seg.get("start"), where, "start"), _number(seg.get("end"), where, "end")
        if start < prev_start:
            raise _bad(f"transcript.json {where} starts at {start:g} s, earlier than the segment before it "
                       f"({prev_start:g} s)")
        prev_start = start
        raw_text = seg.get("text", "")
        if not isinstance(raw_text, str):
            raise _bad(f"transcript.json {where}: text must be a string")
        seg_label = _label(seg.get("speaker"), where) or "SPEAKER_??"
        words = seg.get("words")
        if words is not None and not isinstance(words, list):
            raise _bad(f"transcript.json {where}: words must be a list")
        runs: list[list] = []  # [label, start, end, [word texts]]: consecutive words of one speaker
        for j, w in enumerate(words or []):
            if not isinstance(w, dict) or not isinstance(w.get("word", ""), str):
                raise _bad(f"transcript.json {where} word {j} is malformed")
            ws = _number(w["start"], f"{where} word {j}", "start") if w.get("start") is not None else start
            we = _number(w["end"], f"{where} word {j}", "end") if w.get("end") is not None else end
            label = _label(w.get("speaker"), f"{where} word {j}") or seg_label
            token = w.get("word", "").strip()
            if not token:
                continue
            if runs and runs[-1][0] == label:
                runs[-1][2] = we
                runs[-1][3].append(token)
            else:
                runs.append([label, ws, we, [token]])
        if not raw_text.strip():
            continue
        if len(runs) > 1:  # another speaker inside the segment: one cue per run, never a mislabeled whole
            for label, ws, we, tokens in runs:
                ws = max(ws, cues[-1].start if cues else 0.0)
                cues.append(_Cue(ws, max(we, ws + 0.001), label, " ".join(tokens)))
        else:
            label = runs[0][0] if runs else seg_label
            cues.append(_Cue(start, max(end, start + 0.001), label, raw_text))
    return cues


def render_vtt(transcript: dict, speakers: dict[str, str]) -> str:
    """One cue per non-empty segment (more when words inside it carry another speaker); `<v Name>` so Apple shows who speaks."""
    cues = _cues(transcript)
    if not cues:
        raise TranscriptError("the transcript has no text")
    unnamed = sorted({c.label for c in cues if _unnamed(speakers.get(c.label))})
    if unnamed:
        raise TranscriptError("speakers without a real name: " + ", ".join(unnamed) +
                              "; name them first with `python3 podcast.py label <episode> " +
                              " ".join(f"{u}=Name" for u in unnamed) + "`")
    out = ["WEBVTT", ""]
    for c in cues:
        out += [f"{_ts(c.start)} --> {_ts(c.end)}", f"<v {_text(speakers[c.label])}>{_text(c.text)}", ""]
    vtt = "\n".join(out)
    if len(vtt.encode("utf-8")) > MAX_BYTES:
        raise TranscriptError("the VTT is over 5 MB (Spotify's upload limit); not publishing it")
    return vtt


def render_from_run(run_dir: Path) -> str:
    tj = run_dir / config.TRANSCRIPT_JSON
    try:
        transcript = json.loads(tj.read_text())
    except FileNotFoundError:
        raise TranscriptError(f"{tj} does not exist; run the transcribe step first") from None
    except ValueError as e:
        raise TranscriptError(f"{tj} is not valid JSON: {e}") from None
    try:
        speakers = load_speakers(run_dir / config.SPEAKERS_JSON)
    except ValueError as e:
        raise TranscriptError(f"speakers.json is not valid JSON: {e}; fix it with `python3 podcast.py label`") from None
    if not isinstance(speakers, dict):
        raise TranscriptError("speakers.json must be an object like {\"SPEAKER_00\": \"Name\"}; "
                              "fix it with `python3 podcast.py label <episode> SPEAKER_00=Name`")
    return render_vtt(transcript, speakers)


# ---- manifest ----------------------------------------------------------------------------------

def _no_links(repo: Path) -> None:
    p = repo
    for part in SITE_ROOT:
        p = p / part
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            return
        if stat.S_ISLNK(st.st_mode):
            raise TranscriptError(f"{p} is a symlink; refusing to read or write through it")
        if not stat.S_ISDIR(st.st_mode):
            raise TranscriptError(f"{p} is not a directory")


def _manifest_path(repo: Path) -> Path:
    return repo.joinpath(*SITE_ROOT, MANIFEST_NAME)


def read_manifest(repo: Path) -> list[dict]:
    _no_links(repo)
    path = _manifest_path(repo)
    if not path.exists():
        return []
    text = path.read_text()
    if re.search(r"<!(DOCTYPE|ENTITY)", text, re.I):
        raise TranscriptError(f"{path} contains a DOCTYPE/ENTITY declaration; refusing to parse it")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise TranscriptError(f"{path} is not valid XML: {e}") from None
    return [dict(t.attrib) for t in root.findall("transcript")]


def _sort_key(entry: dict) -> tuple:
    ep = entry.get("episode", "")
    return (0, int(ep), entry["guid"]) if ep.isdigit() else (1, 0, entry["guid"])


def render_manifest(entries: list[dict]) -> str:
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', "<transcripts>"]
    for e in sorted(entries, key=_sort_key):
        attrs = " ".join(f"{k}={quoteattr(e[k])}" for k in ("guid", "episode", "file", "type", "language"))
        lines.append(f"  <transcript {attrs}/>")
    lines += ["</transcripts>", ""]
    return "\n".join(lines)


def _entry(episode: object, guid: str) -> dict:
    return {"guid": guid, "episode": str(episode), "file": file_name(episode), "type": MIME, "language": LANGUAGE}


def _upsert(entries: list[dict], new: dict) -> list[dict]:
    kept = [e for e in entries if e.get("guid") != new["guid"] and e.get("file") != new["file"]]
    return kept + [new]


# ---- writing -----------------------------------------------------------------------------------

def _write_atomic(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read_if_file(path: Path) -> Optional[str]:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise TranscriptError(f"{path} is not a regular file; refusing to replace it")
    return path.read_text(encoding="utf-8")


def publish(episode: object, repo: Path, run_dir: Path, guid: str, ack: str = "") -> str:
    """Write the VTT and the manifest entry. Returns "written" or "unchanged". Gates (speakers, size, the content
    scan unless `ack` is the sha256 of exactly this VTT) run before any write."""
    if not guid:
        raise TranscriptError("no Anchor item guid to key the transcript on")
    _no_links(repo)
    vtt = render_from_run(run_dir)
    sha = hashlib.sha256(vtt.encode("utf-8")).hexdigest()
    flags = transcript_flags.scan(vtt)
    if flags and ack != sha:
        raise TranscriptFlagged(flags, sha)
    manifest = render_manifest(_upsert(read_manifest(repo), _entry(episode, guid)))
    targets = [(repo / p, data) for p, data in zip(site_paths(episode), (vtt, manifest))]
    changed = [(p, d) for p, d in targets if _read_if_file(p) != d]
    for p, d in changed:
        _write_atomic(p, d)
    return "written" if changed else "unchanged"


def published_vtt(episode: object, repo: Path, guid: str) -> Optional[str]:
    """The committed VTT text when its manifest entry exists for this guid, else None."""
    try:
        entries = read_manifest(repo)
        text = _read_if_file(repo / site_paths(episode)[0])
    except TranscriptError:
        return None
    if text is None or not any(e.get("guid") == guid and e.get("file") == file_name(episode) for e in entries):
        return None
    return text


def is_published(episode: object, repo: Path, guid: str, run_dir: Optional[Path] = None) -> bool:
    """Committed and consistent; when the run folder still exists it must also match a fresh render."""
    text = published_vtt(episode, repo, guid)
    if text is None:
        return False
    if run_dir is not None and (run_dir / config.TRANSCRIPT_JSON).exists():
        try:
            return render_from_run(run_dir) == text
        except TranscriptError:
            return False
    return True


# ---- backfill list -----------------------------------------------------------------------------

@dataclass(frozen=True)
class PlanItem:
    guid: str
    episode: Optional[str]
    title: str
    duration_s: int
    audio_url: str


def _seconds(value: str) -> int:
    parts = [int(p) for p in value.strip().split(":") if p.strip().isdigit()]
    return sum(p * 60 ** i for i, p in enumerate(reversed(parts)))


def plan_items(feed_xml: str) -> list[PlanItem]:
    if re.search(r"<!(DOCTYPE|ENTITY)", feed_xml, re.I):
        raise TranscriptError("feed contains a DOCTYPE/ENTITY declaration; refusing to parse it")
    channel = ET.fromstring(feed_xml).find("channel")
    items = []
    for it in channel.findall("item") if channel is not None else []:
        enc = it.find("enclosure")
        items.append(PlanItem(guid=(it.findtext("guid") or "").strip(), title=(it.findtext("title") or "").strip(),
                              episode=(it.findtext(_ITUNES + "episode") or "").strip() or None,
                              duration_s=_seconds(it.findtext(_ITUNES + "duration") or ""),
                              audio_url=enc.get("url", "") if enc is not None else ""))
    return items


def backfill_todo(items: list[PlanItem], repo: Path) -> list[PlanItem]:
    done = {e.get("guid") for e in read_manifest(repo)}
    return [i for i in items if i.guid not in done]


def main(argv: list[str]) -> int:
    """`backfill-list [FEED_FILE]`: feed items without a published transcript. Reads only; transcribes nothing."""
    if not argv or argv[0] != "backfill-list":
        print("usage: python3 -m scripts.podcast_lib.release.transcripts backfill-list [FEED_FILE]", file=sys.stderr)
        return 2
    if len(argv) > 1:
        xml = Path(argv[1]).read_text()
    else:
        from .feed import ANCHOR_RSS_URL
        with urllib.request.urlopen(ANCHOR_RSS_URL, timeout=30) as r:  # noqa: S310 - fixed https URL
            xml = r.read().decode("utf-8")
    repo = Path(__file__).resolve().parents[3]
    todo = backfill_todo(plan_items(xml), repo)
    for i in todo:
        print(f"E{i.episode or '-':<4} {i.duration_s / 3600:5.2f}h  {i.guid}  {i.title[:60]}  {i.audio_url}")
    print(f"{len(todo)} items need a transcript, {sum(i.duration_s for i in todo) / 3600:.1f} h of audio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
