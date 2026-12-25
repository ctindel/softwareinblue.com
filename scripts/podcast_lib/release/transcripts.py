"""Publish a speaker-labelled WebVTT transcript for the podcast:transcript tag of the Podtrac feed.

Chain: transcript.json + speakers.json (the transcribe run) -> hugosite/static/transcripts/episode<N>.vtt
and one entry in hugosite/static/transcripts/transcripts.xml (keyed by the Anchor item guid) -> the XSL
(hugosite/anchor-podtrac-rss-transform.xsl) adds <podcast:transcript> for each listed guid at build time.

Nothing is published unless every speaker has a real name and the file is under Spotify's 5 MB limit, because
Apple Podcasts silently drops transcripts that fail its quality checks. Writes are atomic and never follow a
symlink: the release commits whatever ends up in the site folder.
"""
from __future__ import annotations

import json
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
from ..speakers import load_speakers

SITE_ROOT = ("hugosite", "static", "transcripts")
MANIFEST_NAME = "transcripts.xml"
# www, not the apex: softwareinblue.com answers 302 to www and many podcast apps do not follow redirects.
URL_BASE = "https://www.softwareinblue.com/transcripts"
MAX_BYTES = 5 * 1024 * 1024  # Spotify for Creators' upload limit; a sane ceiling for every app
MIME = "text/vtt"
LANGUAGE = "en"
_UNNAMED = re.compile(r"^SPEAKER_", re.I)
_ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"


class TranscriptError(RuntimeError):
    """The transcript cannot be published (nothing was written)."""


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


def _text(value: str) -> str:
    return escape(" ".join(str(value).split()))  # & < > only: nothing in the text can open a cue tag


def render_vtt(transcript: dict, speakers: dict[str, str]) -> str:
    """One cue per non-empty segment, `<v Name>` voice tag so Apple shows who speaks."""
    segments = [s for s in transcript.get("segments", []) if str(s.get("text", "")).strip()]
    if not segments:
        raise TranscriptError("the transcript has no text")
    unnamed = sorted({s.get("speaker", "SPEAKER_??") for s in segments
                      if not speakers.get(s.get("speaker", "")) or _UNNAMED.match(speakers[s["speaker"]])})
    if unnamed:
        raise TranscriptError("speakers without a real name: " + ", ".join(unnamed) +
                              "; name them first with `python3 podcast.py label <episode> " +
                              " ".join(f"{u}=Name" for u in unnamed) + "`")
    out = ["WEBVTT", ""]
    for seg in segments:
        start = float(seg["start"])
        end = max(float(seg["end"]), start + 0.001)
        out += [f"{_ts(start)} --> {_ts(end)}", f"<v {_text(speakers[seg['speaker']])}>{_text(seg['text'])}", ""]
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
    return render_vtt(transcript, load_speakers(run_dir / config.SPEAKERS_JSON))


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


def publish(episode: object, repo: Path, run_dir: Path, guid: str) -> str:
    """Write the VTT and the manifest entry. Returns "written" or "unchanged". Gates run before any write."""
    if not guid:
        raise TranscriptError("no Anchor item guid to key the transcript on")
    _no_links(repo)
    vtt = render_from_run(run_dir)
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
