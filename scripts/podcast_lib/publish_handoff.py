"""The DRAFT READY block: what the owner must check and click when a YouTube draft is ready.

Pure: it takes the episode metadata mapping, the settings already resolved from it (episode_schema.youtube_settings),
and the values the run actually used. It returns text. It does no file, network or Studio I/O. Its output is
deterministic: the clock is passed in (`now`), never read. Times are shown in the show's zone (America/New_York).

Width: prose and list items wrap at word boundaries to WIDTH columns. A token that cannot break is split. A line that
holds a URL is never split, even when it is longer than WIDTH, so a link you copy is always whole.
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
URL_RE = re.compile(r"https?://\S+")
WIDTH = 100
HEADER = "DRAFT READY FOR YOUR CLICK"


def _ascii(text: str) -> str:
    """Plain ASCII: accents and fullwidth letters fold to their base letters; anything else with no ASCII form is dropped."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def _aware(iso: str) -> datetime:
    """An ISO time as an aware datetime. A time without an offset is read as New York."""
    when = datetime.fromisoformat(iso)
    return when.replace(tzinfo=SHOW_ZONE) if when.tzinfo is None else when


def show_time(iso: str) -> str:
    """'2031-01-02 07:00 EST' (or EDT in summer): the instant, in the show's zone, DST-aware."""
    local = _aware(iso).astimezone(SHOW_ZONE)
    return f"{local:%Y-%m-%d %H:%M} {local.tzname()}"


def _final_button(target: str, scheduled: bool) -> str:
    if scheduled:
        return "Schedule"
    if target in ("public", "unlisted"):
        return "Publish"
    return "Save"


def _lines(text: str, indent: str = "", hang: Optional[str] = None) -> list[str]:
    """One logical line, wrapped to WIDTH. A line that holds a URL is kept whole; any other over-long token is split."""
    hang = indent if hang is None else hang
    out: list[str] = []
    wrapped = textwrap.wrap(_ascii(text), width=WIDTH, initial_indent=indent, subsequent_indent=hang,
                            break_long_words=False, break_on_hyphens=False) or [indent.rstrip()]
    for line in wrapped:
        if len(line) <= WIDTH or URL_RE.search(line):
            out.append(line)
            continue
        stripped = line.lstrip(" ")
        lead = line[: len(line) - len(stripped)]
        out += textwrap.wrap(stripped, width=WIDTH, initial_indent=lead, subsequent_indent=hang,
                             break_long_words=True, break_on_hyphens=False)
    return out


def _episode_title(meta: Mapping[str, Any], settings: YoutubeSettings) -> str:
    episode = meta.get("episode") or {}
    return settings.title or str(episode.get("hugo_title") or "")


def _final_note(final: str, target: str) -> str:
    if final == "Save":
        return " (a private draft's last button is Save)"
    if target == "unlisted":
        return " (assumed: not verified live for unlisted)"
    return ""


def publish_handoff(meta: Mapping[str, Any], video_id: Optional[str], visibility: str, *,
                    settings: YoutubeSettings, channel: Optional[str], title: Optional[str] = None,
                    thumbnail: Any = None, description: Optional[str] = None, recorded: bool = False,
                    now: Optional[datetime] = None) -> str:
    """The block for one draft.

    `visibility` is what the run left the video at. `settings` is the metadata's resolved target. `title`, `thumbnail`
    and `description` are the values the run used (an override wins over the metadata). `recorded` says whether the
    run already wrote the id. `now` (aware) enables the past-publish-time check; None skips it.
    """
    episode = meta.get("episode") or {}
    number = str(episode.get("number") or "?")
    target = settings.visibility
    scheduled = settings.publish_at is not None
    final = _final_button(target, scheduled)
    known_id = bool(video_id and VIDEO_ID_RE.fullmatch(video_id))
    known_channel = bool(channel and CHANNEL_ID_RE.fullmatch(channel))
    shown_title = title or _episode_title(meta, settings)
    shown_thumbnail = str(thumbnail) if thumbnail is not None else settings.thumbnail
    text = episode.get("long_description") if description is None else description
    body = "" if text is None else str(text)
    desc_line = (f"Description: present, {len(body)} characters (the description the run uses)" if body.strip()
                 else "Description: MISSING: the description is empty (a failed check). Add it before you publish.")
    past = scheduled and now is not None and _aware(settings.publish_at) < now

    out: list[str] = [HEADER, "=" * len(HEADER)]
    out += _lines(f"Episode {number}: {shown_title}")
    out += _lines(f"Video id: {video_id}" if known_id else
                  "Video id: unknown (it is not a valid 11-character Studio id, so no link is shown)")
    out += _lines(f"Studio state now: {visibility} (as the run left it)")
    plan = f"Planned in the metadata: {target}"
    if scheduled:
        plan += f", scheduled for {show_time(settings.publish_at)} (America/New_York)"
    out += _lines(plan)
    out.append("")
    if known_id:
        out += _lines(f"Review link: {STUDIO}/video/{video_id}/edit")
    else:
        out += _lines("Review link: none (find the draft in the Content list below)")
    if known_channel:
        out += _lines(f"Content list: {STUDIO}/channel/{channel}/videos/upload")
    else:
        out += _lines("Content list: not shown (SIB_YOUTUBE_CHANNEL is not a channel id)")
    out.append("")
    out.append("What to do:")
    steps = [
        "Open the review link" if known_id else "Open the Content list and find this draft's row",
        "Click Edit draft (the page says: This video is in a draft state)",
        "Click Next until you reach the Visibility step",
        f"Set Visibility to {target}" + (f" and the time to {show_time(settings.publish_at)}" if scheduled else ""),
        f"Press {final}",
    ]
    for i, step in enumerate(steps, 1):
        out += _lines(f"{i}. {step}", indent="  ", hang="     ")
    out.append("")
    out.append("Checklist (each value is what the metadata says, or what the run used):")
    checks = [
        f"Title: {shown_title}",
        f"Thumbnail: upload {shown_thumbnail}",
        desc_line,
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
        f"Final button: {final}{_final_note(final, target)}",
    ]
    for item in checks:
        out += _lines(f"[ ] {item}", indent="  ", hang="      ")
    out.append("")
    if past:
        out += _lines(f"WARNING: publish_at is in the past: Studio will publish immediately "
                      f"(planned {show_time(settings.publish_at)}). Decide before you press {final}.")
    elif scheduled:
        out += _lines(f"WARNING: scheduled, not now. Studio makes the video public at "
                      f"{show_time(settings.publish_at)} (America/New_York). Check the time.")
    elif target == "public":
        out += _lines("WARNING: public goes live as soon as you press Publish. The planned time is now.")
    out.append("")
    if recorded:
        out += _lines("Recorded: yes. episode.links.youtube_full in the metadata and the episode page's youtube "
                      "field hold this id (the record ran before this block).")
        out += _lines(f"After you press {final}: tell the assistant. It verifies the video read-only.")
    else:
        out += _lines("Recorded: no. A private fill-only run records nothing; the id is recorded once the video is "
                      "public or scheduled.")
        out += _lines(f"After you press {final}: tell the assistant. It verifies the video read-only, then records "
                      "the id in the metadata.")
    out += _lines("Commands (verify-youtube is available once PR 17 is merged):")
    if known_id:
        out += _lines(f"  python3 podcast.py verify-youtube {number} --video-id {video_id}", hang="      ")
    out += _lines(f"  python3 -m scripts.podcast_lib.release advance {number}", hang="      ")
    return "\n".join(out) + "\n"
