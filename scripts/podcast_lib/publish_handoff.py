"""The DRAFT READY block: what the owner must check and click when a YouTube draft is ready.

Pure: it takes the episode metadata mapping and the settings already resolved from it (episode_schema.youtube_settings)
and returns text. It does no file, network or Studio I/O, and its output is deterministic (no clock, no randomness).
Times are shown in the show's zone (America/New_York, DST-aware through zoneinfo).
"""
from __future__ import annotations

import re
import textwrap
import unicodedata
from datetime import datetime
from typing import Any, Mapping, Optional
from zoneinfo import ZoneInfo

from .episode_schema import YoutubeSettings

SHOW_ZONE = ZoneInfo("America/New_York")
STUDIO = "https://studio.youtube.com"
VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")
CHANNEL_ID_RE = re.compile(r"UC[A-Za-z0-9_-]{22}")
WIDTH = 100
HEADER = "DRAFT READY FOR YOUR CLICK"


def _ascii(text: str) -> str:
    """Plain ASCII: accents are folded to their base letters; anything else that has no ASCII form is dropped."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def _when(iso: str) -> str:
    """'2031-01-02 07:00 EST' for an ISO time in the show's zone. A time without an offset is read as New York."""
    when = datetime.fromisoformat(iso)
    if when.tzinfo is None:
        when = when.replace(tzinfo=SHOW_ZONE)
    local = when.astimezone(SHOW_ZONE)
    return f"{local:%Y-%m-%d %H:%M} {local.tzname()}"


def _final_button(target: str, scheduled: bool) -> str:
    if scheduled:
        return "Schedule"
    if target in ("public", "unlisted"):
        return "Publish"
    return "Save"


def _lines(text: str, indent: str = "", hang: str = "") -> list[str]:
    """Wrap one logical line to WIDTH. `hang` is the continuation indent (defaults to `indent`)."""
    return textwrap.wrap(text, width=WIDTH, initial_indent=indent, subsequent_indent=hang or indent,
                         break_long_words=False, break_on_hyphens=False) or [indent.rstrip()]


def _episode_title(meta: Mapping[str, Any], settings: YoutubeSettings) -> str:
    episode = meta.get("episode") or {}
    return settings.title or str(episode.get("hugo_title") or "")


def publish_handoff(meta: Mapping[str, Any], video_id: Optional[str], visibility: str, *,
                    settings: YoutubeSettings, channel: Optional[str]) -> str:
    """The block for one draft. `visibility` is the visibility the run left the video at (private, for a draft);
    `settings` is the metadata's resolved target. Plain ASCII, at most WIDTH columns, deterministic."""
    episode = meta.get("episode") or {}
    number = str(episode.get("number") or "?")
    target = settings.visibility
    scheduled = settings.publish_at is not None
    final = _final_button(target, scheduled)
    known_id = bool(video_id and VIDEO_ID_RE.fullmatch(video_id))
    known_channel = bool(channel and CHANNEL_ID_RE.fullmatch(channel))
    out: list[str] = [HEADER, "=" * len(HEADER)]
    out += _lines(f"Episode {number}: {_episode_title(meta, settings)}")
    out += _lines(f"Video id: {video_id}" if known_id else
                  "Video id: unknown (it is not a valid 11-character Studio id, so no link is shown)")
    out += _lines(f"Studio state now: {visibility} (the upload or the resume left it there)")
    plan = f"Planned in the metadata: {target}"
    if scheduled:
        plan += f", scheduled for {_when(settings.publish_at)} (America/New_York)"
    out += _lines(plan)
    out.append("")
    if known_id:
        out += _lines(f"Review link: {STUDIO}/video/{video_id}/edit", hang="    ")
    else:
        out += _lines("Review link: none (find the draft in the Content list below)")
    if known_channel:
        out += _lines(f"Content list: {STUDIO}/channel/{channel}/videos/upload", hang="    ")
    else:
        out += _lines("Content list: not shown (SIB_YOUTUBE_CHANNEL is not a channel id)")
    out.append("")
    out.append("What to do:")
    steps = ["Open the review link" if known_id else "Open the Content list and find this draft",
             "Check every line of the checklist below",
             f"Set Visibility to {target}" + (f" and the time to {_when(settings.publish_at)}" if scheduled else ""),
             f"Press {final}"]
    for i, step in enumerate(steps, 1):
        out += _lines(f"{i}. {step}", indent="  ", hang="     ")
    out.append("")
    out.append("Checklist (each value is what the metadata says):")
    checks = [
        f"Title: {_episode_title(meta, settings)}",
        f"Thumbnail: upload {settings.thumbnail}",
        f"Description: present, {len(str(episode.get('long_description') or ''))} characters"
        f" (the metadata's long_description)",
        "Audience: " + ("made for kids" if settings.made_for_kids else "NOT made for kids"),
        f"Age restriction: {'on' if settings.age_restricted else 'off'}",
        f"Comments: {settings.comments}",
        f"Recording date: {settings.recorded_on or 'NOT SET: answer it in the metadata before publishing'}",
        f"Language: {settings.language}; Category: {settings.category}",
        f"Paid promotion: {'on' if settings.paid_promotion else 'off'}; "
        f"AI disclosure (altered content): {'on' if settings.altered_content else 'off'}",
        f"License: {settings.license}; embedding: {'on' if settings.allow_embedding else 'off'}; "
        f"notify subscribers: {'on' if settings.notify_subscribers else 'off'}",
        ("Tags: " + ", ".join(settings.tags) + " (the upload does not set tags: type them by hand)")
        if settings.tags else "Tags: none",
        f"Visibility: {target}; "
        + ("no Premiere; Schedule at the time above" if scheduled else "no Premiere, no Schedule"),
        f"Final button: {final}",
    ]
    for item in checks:
        out += _lines(f"[ ] {item}", indent="  ", hang="      ")
    out.append("")
    if scheduled:
        out += _lines(f"WARNING: scheduled, not now. Studio makes the video public at "
                      f"{_when(settings.publish_at)} (America/New_York). Check the time.")
    elif target == "public":
        out += _lines("WARNING: public goes live as soon as you press Publish. The planned time is now.")
    out.append("")
    out += _lines("After you press " + final + ": tell the assistant. It verifies the video read-only, then records "
                  "the id in the metadata.")
    out += _lines("Commands (verify-youtube is available once PR 17 is merged):", indent="")
    if known_id:
        out += _lines(f"  python3 podcast.py verify-youtube {number} --video-id {video_id}", hang="      ")
    out += _lines(f"  python3 -m scripts.podcast_lib.release advance {number}", hang="      ")
    return "\n".join(_ascii(line) for line in out) + "\n"
