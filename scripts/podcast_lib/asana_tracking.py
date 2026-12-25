"""Asana tracking for SIB clip posts and full-episode releases.

    python3 -m scripts.podcast_lib.asana_tracking {plan|apply|record-url|complete-step|verify|status}

Every write command is a dry run unless --apply is given. `plan` and `status` only read.

Model (free Asana plan: no custom fields, no search):
- one parent task per clip ("Post Episode 42 clip 11") with subtasks per post and a
  final verify subtask; one parent per full-episode release with one subtask per step of
  the owner's release order (RELEASE_SUBTASKS), each with done criteria, who does it, and
  the subtasks that must be complete first (`requires`). record-url (URL subtasks) and complete-step (non-URL
  steps 3-9, after a machine check in asana_step_checks) enforce `requires`; verify needs every subtask complete.
  A subtask ticked by hand in Asana, out of order, is not detected by this tool.
- identity is the marker line `[sib-key: <key>]` as the first line of the notes.
  Remote tasks are found by listing the project's tasks and each parent's subtasks,
  then matching markers. Nothing is searched with the search API.
- a URL is recorded as a `URL: <https url>` line in the subtask notes, with the host
  checked against that subtask's platform (record-url). Recording completes the subtask.
- a parent is completed ONLY by `verify`, after every other subtask is complete and every
  URL-bearing subtask has a valid URL. apply never completes anything.
- due datetimes are America/New_York aware (release/timeutil.SHOW_ZONE) and sent to Asana
  as UTC `due_at`. The clip time of day is a DEFAULT (07:00) until the user confirms it.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence, TextIO
from urllib.parse import urlsplit

from scripts.podcast_lib.asana_client import (
    API_BASE, AsanaClient, AsanaError, load_token,
)
from scripts.podcast_lib import asana_step_checks
from scripts.podcast_lib.asana_step_checks import ANCHOR_RSS_URL, PODTRAC_FEED_URL, CheckFailed
from scripts.podcast_lib.clips_sheet import _gws_json
from scripts.podcast_lib.release.timeutil import SHOW_ZONE

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
EPISODES_DIR = REPO_ROOT / "episodes"

PROJECT_GID = "1221196209514380"   # SIB, workspace "My workspace" (1214822446712280)
REQUIRED_SECTIONS = ("Episodes", "Needs approval", "Scheduled", "Posted")
VA_SHEET_ID = "1A5mXoXKfxlliQhq_H0cU3YRJDUigS-Blwi_XIobCM2M"
VA_RANGE = "'2026'!A1:O200"
VA_HEADER = {0: "Episode", 1: "Clip", 2: "Posting Date", 3: "Full YouTube Episode Link",
             4: "Guest Name", 5: "Guest Title and Company", 7: "Clip Description",
             8: "YouTube / TikTok / LinkedIn Text"}
VA_DATE_FMT = "%m/%d/%Y"

CLIP_WEEKDAYS = (0, 2)                   # Monday, Wednesday
DEFAULT_TIME = "07:00"                   # policy default until the user confirms; marked DEFAULT
TIME_RE = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
ZONE_LABEL = "America/New_York"

LINKEDIN_HOSTS = ("linkedin.com",)
X_HOSTS = ("x.com", "twitter.com")
INSTAGRAM_HOSTS = ("instagram.com",)
FACEBOOK_HOSTS = ("facebook.com", "fb.watch")
YOUTUBE_HOSTS = ("youtube.com", "youtu.be")
DRIVE_HOSTS = ("drive.google.com",)
SPOTIFY_HOSTS = ("open.spotify.com",)
X_HOSTS = ("x.com", "twitter.com")
INSTAGRAM_HOSTS = ("instagram.com",)
FACEBOOK_HOSTS = ("facebook.com", "fb.watch")

FORBIDDEN_IN_SHEET = ("<sib-manifest", "</sib-manifest>",   # would forge a manifest block
                      "=== POSTING INFO", "=== END POSTING INFO")   # would forge a posting block
URL_LINE_RE = re.compile(r"^URL: (\S+)\s*$", re.M)
# lines other tools write on a subtask and apply keeps: Evidence (complete-step), Scheduled / ALERT (youtube_clips)
EVIDENCE_LINE_RE = re.compile(r"^(?:Evidence|Scheduled(?: for| at)?|ALERT): .*$", re.M)
# written by the Mac (arm-clip) into the parent notes; apply must never remove it
MANIFEST_RE = re.compile(r"<sib-manifest v1>.*?</sib-manifest>", re.S)
# added to the notes in Asana (per-channel posting details); apply must never remove it
POSTING_RE = re.compile(r"^=== POSTING INFO\b.*?^=== END POSTING INFO ===[ \t\r]*$", re.M | re.S)
CLIP_PARENT_RE = re.compile(r"ep(\d+)/clip(\d+)")
RELEASE_PARENT_RE = re.compile(r"ep(\d+)/release")
SUB_RE = re.compile(r"ep\d+/(?:clip\d+|release)/([a-z0-9-]+)")


class TrackingError(Exception):
    """A refusal or a bad input. The message is for the user and names what to do."""


@dataclass(frozen=True)
class SubSpec:
    slug: str
    name: str                       # str.format fields: ep, n, guest
    step: Optional[str]             # release STEP name (release/steps.py), None for clip posts
    needs_url: bool
    hosts: tuple[str, ...] = ()
    verify: bool = False
    who: str = ""                   # release only: HUMAN ... or Maggie or automation ...
    done: str = ""                  # release only: done criteria; str.format fields: ep, guest
    requires: tuple[str, ...] = ()  # release only: slugs that must be complete before this one starts


CLIP_SUBTASKS: tuple[SubSpec, ...] = (
    SubSpec("drive", "Make SIB_E{ep}_clip{n}H and clip{n}V world-readable "
            "(files already in Drive Software_in_Blue/Episode{ep})", None, True, DRIVE_HOSTS),
    SubSpec("li-co-h", "Schedule horizontal LinkedIn post (company page) for E{ep} clip {n}",
            None, True, LINKEDIN_HOSTS),
    SubSpec("li-co-v", "Schedule vertical LinkedIn post (company page) for E{ep} clip {n}",
            None, True, LINKEDIN_HOSTS),
    SubSpec("yt-h", "Schedule horizontal YouTube video for E{ep} clip {n}", None, True, YOUTUBE_HOSTS),
    SubSpec("yt-v", "Schedule vertical YouTube video for E{ep} clip {n} (Short if 3 min or under)",
            None, True, YOUTUBE_HOSTS),
    SubSpec("x-v", "Schedule vertical X post for E{ep} clip {n}", None, True, X_HOSTS),
    SubSpec("ig-v", "Schedule vertical Instagram Reel for E{ep} clip {n}", None, True, INSTAGRAM_HOSTS),
    SubSpec("fb-v", "Schedule vertical Facebook Reel for E{ep} clip {n}", None, True, FACEBOOK_HOSTS),
    SubSpec("verify", "Verify every post URL is recorded on its subtask", None, False, (), verify=True),
    # LAST: completed only by `youtube_studio verify-public` once the scheduled YouTube video is publicly watchable
    SubSpec("yt-verify", "Verify YouTube clip for E{ep} clip {n} is public", None, False),
)
YT_SLUGS = ("yt-v", "yt-h")
SCHEDULED_NOTE_RE = re.compile(r"Scheduled: \d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})")


def check_note(note: str) -> str:
    """A note is ONE plain line. A `Scheduled:` note must be `Scheduled: <ISO 8601 with an offset>`. Nothing that could
    forge a URL, evidence, alert, key, manifest or posting block is accepted."""
    if (not note or note != note.strip() or len(note.splitlines()) != 1
            or any(c in LINE_BREAKS for c in note)):
        raise TrackingError("a note must be one non-empty line without surrounding whitespace")
    if note.startswith(("URL:", "Evidence:", "ALERT:")) or any(
            m in note for m in ("[sib-", "<sib-manifest", "</sib-manifest", "=== POSTING", "=== END POSTING")):
        raise TrackingError("a note may not look like a URL, Evidence, ALERT, [sib-key] or manifest line")
    if note.startswith("Scheduled:"):
        if not SCHEDULED_NOTE_RE.fullmatch(note):
            raise TrackingError("a Scheduled note must be `Scheduled: <ISO 8601 date-time with offset>`")
        try:
            datetime.fromisoformat(note.split(": ", 1)[1].replace("Z", "+00:00"))
        except ValueError:
            raise TrackingError("the Scheduled note is not a valid date-time") from None
    return note
YT_VERIFY = "yt-verify"
LINE_BREAKS = frozenset("\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")   # every character str.splitlines splits on

# Required by verify only when the subtask exists: clips tracked before these were added have none (and apply adds
# none under an approved parent), and a clip over a platform's limit gets none from clip_manifest.
OPTIONAL_IF_ABSENT = ("x-v", "ig-v", "fb-v")

HUMAN = "HUMAN"
MAGGIE = "Maggie or automation"
# Owner rule: the YouTube video public, Spotify published and the Anchor RSS carrying the episode come before any
# Hugo work, push or announcement. Every subtask after 3 requires all three. Enforced by record-url and tested in
# tests/test_asana_tracking.py::test_youtube_live_and_anchor_rss_come_before_any_hugo_push_or_publication
# (and ::test_linkedin_post_waits_for_the_public_podtrac_feed for the announcement).
_A = ("youtube-public", "spotify", "anchor-feed")

# The owner's release order (2026-12-08). Names are numbered so the order reads right in Asana even when a
# subtask was appended to a task created with an older template.
RELEASE_SUBTASKS: tuple[SubSpec, ...] = (
    SubSpec("youtube-public", "1. YouTube video for Episode {ep} is public (URL recorded)",
            "youtube_wait_public", True, YOUTUBE_HOSTS,
            who=f"{HUMAN} publishes the video in YouTube Studio. {MAGGIE} may check that it is public and record "
                "the URL.",
            done="the video is public and its youtube.com or youtu.be URL is recorded with record-url."),
    SubSpec("spotify", "2. Spotify episode for Episode {ep} is published (URL recorded)",
            "spotify_publish", True, SPOTIFY_HOSTS,
            who=f"{HUMAN} publishes the episode in Spotify for Creators. {MAGGIE} may record the URL.",
            done="the episode is published and its open.spotify.com URL is recorded with record-url."),
    SubSpec("anchor-feed", "3. Anchor RSS contains Episode {ep} (gate for everything below)",
            "wait_anchor_feed", False,
            who=f"{MAGGIE}.",
            done=f"polling the PLAIN {ANCHOR_RSS_URL} (exactly what amplify.yml curls; no cache-busting query, "
                 "which can show the item minutes before Amplify does) returns a feed with the Episode {ep} item. "
                 "GATE: no subtask below may start before this one is complete."),
    SubSpec("guest-page", "4. Guest page (only if a new guest) and guest photo",
            "guest_page", False, requires=_A,
            who=f"{MAGGIE}.",
            done="a returning guest needs no new page (say so in a comment, then complete). A new guest has a "
                 "Hugo guest page and the photo hugosite/static/img/guest/<firstlast>.jpg, a real JPEG: convert "
                 "a PNG, never rename it."),
    SubSpec("episode-page", "5. Episode {ep} page written and checked on a local Hugo server",
            "episode_page", False, requires=_A,
            who=f"{MAGGIE}.",
            done="the episode page exists; a local Hugo 0.161.1 build succeeds; on `hugo server`: /{ep} redirects "
                 "(alias) to the episode page, the text is correct, the guest link(s) work, the right YouTube id "
                 "is embedded and the episode image loads. Then stop the local server."),
    SubSpec("site-deploy", "6. Commit and push the Episode {ep} site changes to main",
            "site_deploy", False, requires=(*_A, "guest-page", "episode-page"),
            who=f"{MAGGIE}.",
            done="the guest and episode page changes are committed and pushed to main, and only after "
                 "subtasks 1, 2, 3, 4 and 5 are complete (a returning guest closes 4 with a comment)."),
    SubSpec("amplify-build", "7. Amplify deploy done and live page checks pass for Episode {ep}",
            "wait_amplify_build", False, requires=(*_A, "site-deploy"),
            who=f"{MAGGIE}.",
            done="the Amplify build for the pushed commit succeeded, and the step 5 page checks pass again on "
                 "https://softwareinblue.com (redirect, text, guest links, YouTube id, episode image)."),
    SubSpec("podtrac-feed", "8. Public Podtrac feed has Episode {ep}",
            "verify_podtrac_feed", False, requires=(*_A, "amplify-build"),
            who=f"{MAGGIE}.",
            done=f"{PODTRAC_FEED_URL} (the feed Apple Podcasts and every player reads) has the Episode {{ep}} "
                 "item with a dts.podtrac.com enclosure."),
    SubSpec("linkedin-text", "9. LinkedIn post text for Episode {ep} checked in and approved",
            None, False, requires=_A,
            who=f"{HUMAN} approves the text before subtask 10; {MAGGIE} drafts and checks in the file.",
            done="episodes/Episode{ep}/LINKEDIN-POST-TEXT.md is committed, in the layout of the carousel files "
                 "(see episodes/Episode46/LINKEDIN-POST-TEXT.md), and the owner approved the text."),
    SubSpec("linkedin-post", "10. LinkedIn post for Episode {ep} published (URL recorded)",
            None, True, LINKEDIN_HOSTS, requires=(*_A, "site-deploy", "amplify-build", "podtrac-feed", "linkedin-text"),
            who=f"{MAGGIE} may schedule or publish only the approved text from subtask 9; otherwise {HUMAN}.",
            done="the post is live and its linkedin.com URL is recorded with record-url."),
    SubSpec("verify", "11. Verify every release step is done and every URL recorded", None, False, (),
            verify=True, requires=(*_A, "guest-page", "episode-page", "site-deploy", "amplify-build",
                                   "podtrac-feed", "linkedin-text", "linkedin-post"),
            who=f"{MAGGIE} runs `asana_tracking verify --key ep{{ep}}/release --apply`.",
            done="verify passes; only verify completes this subtask and the parent and moves it to Posted."),
)

# Subtasks an older template created. Recognized (status, record-url refusals) but never created, updated or
# required by verify: they are left as they are in Asana.
LEGACY_RELEASE_SUBTASKS: tuple[SubSpec, ...] = tuple(
    SubSpec(slug, slug, step, False) for slug, step in (
        ("transcribe", "transcribe"), ("clips", "clips"), ("social-drafts", "social_drafts"),
        ("thumbnails", "thumbnails"), ("youtube-publish", "youtube_publish"),
        ("site-images", "publish_site_assets"), ("live-page", "verify_podtrac_feed"),
        ("sync-assets", "sync_assets")))

# a parent carrying any of these is a legacy-template clip task: verify keeps requiring the whole legacy set
LEGACY_ONLY_CLIP_SLUGS = frozenset({"li-me-h", "li-me-v", "li-co-h"})   # yt-h is now part of every clip

CLIP_BY_SLUG = {s.slug: s for s in CLIP_SUBTASKS}
RELEASE_BY_SLUG = {s.slug: s for s in RELEASE_SUBTASKS}
LEGACY_RELEASE_BY_SLUG = {s.slug: s for s in LEGACY_RELEASE_SUBTASKS}


def clip_parent_key(ep: int, n: int) -> str:
    return f"ep{ep}/clip{n}"


def release_parent_key(ep: int) -> str:
    return f"ep{ep}/release"


def spec_for_key(key: str) -> Optional[SubSpec]:
    """The template for a subtask key, or None for a parent or unknown key."""
    m = re.fullmatch(r"ep\d+/clip\d+/([a-z0-9-]+)", key)
    if m:
        return CLIP_BY_SLUG.get(m.group(1))
    m = re.fullmatch(r"ep\d+/release/([a-z0-9-]+)", key)
    if m:
        return RELEASE_BY_SLUG.get(m.group(1)) or LEGACY_RELEASE_BY_SLUG.get(m.group(1))
    return None


def templates_for_parent(parent_key: str) -> Optional[tuple[SubSpec, ...]]:
    if CLIP_PARENT_RE.fullmatch(parent_key):
        return CLIP_SUBTASKS
    if RELEASE_PARENT_RE.fullmatch(parent_key):
        return RELEASE_SUBTASKS
    return None


# ---- schedule (pure) --------------------------------------------------------

def clip_post_dates(numbers: Sequence[int], *, start: date, skip_from: date, skip_to: date,
                    weekdays: tuple[int, ...] = CLIP_WEEKDAYS) -> dict[int, date]:
    """Assign Mon/Wed dates, in clip-number order, from `start`, skipping [skip_from, skip_to] inclusive."""
    if skip_to < skip_from:
        raise TrackingError(f"skip window is empty: {skip_from} > {skip_to}")
    if len(set(numbers)) != len(numbers):
        raise TrackingError("duplicate clip numbers in the schedule request")
    if not weekdays:
        raise TrackingError("no weekdays to post on")
    pending = sorted(numbers)
    out: dict[int, date] = {}
    day = start
    while pending:
        if day.weekday() in weekdays and not (skip_from <= day <= skip_to):
            out[pending.pop(0)] = day
        day += timedelta(days=1)
    return out


def local_instant(day: date, hhmm: str) -> datetime:
    """`day` at HH:MM in America/New_York as an aware instant. Refuses a wall time that does not exist
    (spring-forward gap) or occurs twice (fall-back overlap): the user must pick another time."""
    m = TIME_RE.fullmatch(hhmm or "")
    if not m:
        raise TrackingError(f"time {hhmm!r} must be HH:MM (24h)")
    wall = datetime.combine(day, time(int(m.group(1)), int(m.group(2))))
    early = wall.replace(tzinfo=SHOW_ZONE, fold=0)
    late = wall.replace(tzinfo=SHOW_ZONE, fold=1)
    def back(dt: datetime) -> datetime:
        return dt.astimezone(timezone.utc).astimezone(SHOW_ZONE).replace(tzinfo=None)

    early_ok, late_ok = back(early) == wall, back(late) == wall
    if not early_ok and not late_ok:
        raise TrackingError(f"{day} {hhmm} does not exist in America/New_York (DST change); pick another time")
    if early_ok and late_ok and early.utcoffset() != late.utcoffset():
        raise TrackingError(f"{day} {hhmm} happens twice in America/New_York (DST change); pick another time")
    return early


def due_at(day: date, hhmm: str) -> datetime:
    """Alias kept for readability at call sites: an aware America/New_York instant."""
    return local_instant(day, hhmm)


_ISO_AWARE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})")


def parse_asana_datetime(value: Any) -> datetime:
    """A timestamp Asana returned: ISO 8601 with Z or an offset. Digits-only strings are NOT epochs here."""
    if not isinstance(value, str) or not _ISO_AWARE.fullmatch(value):
        raise TrackingError(f"unexpected Asana timestamp {value!r}; expected ISO 8601 with Z or an offset")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


_NAIVE_MINUTE = re.compile(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}:\d{2})")


def parse_local_minute(value: str) -> datetime:
    """A naive 'YYYY-MM-DDTHH:MM' stored in the release state, read as America/New_York."""
    m = _NAIVE_MINUTE.fullmatch(value or "")
    if not m:
        raise TrackingError(f"publish time {value!r} must look like YYYY-MM-DDTHH:MM (America/New_York)")
    day = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return local_instant(day, m.group(4))


def to_wire(dt: datetime) -> str:
    """Asana due_at: UTC with a Z suffix."""
    if dt.tzinfo is None:
        raise TrackingError("refusing to send a naive datetime to Asana")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


# ---- VA sheet ---------------------------------------------------------------

@dataclass(frozen=True)
class VaRow:
    row: int
    episode: str
    clip: str
    posting_date: Optional[date]
    full_link: str
    guest: str
    title: str
    description: str
    text: str


def fetch_va_values() -> list[list[str]]:
    data = _gws_json(["sheets", "spreadsheets", "values", "get", "--params", json.dumps({
        "spreadsheetId": VA_SHEET_ID, "range": VA_RANGE})])
    return data.get("values", [])


def _cell(row: list[str], idx: int) -> str:
    return (row[idx] if idx < len(row) else "").strip()


def parse_va_rows(values: list[list[str]]) -> list[VaRow]:
    if not values:
        raise TrackingError("the VA 2026 tab is empty")
    header = values[0]
    for idx, name in VA_HEADER.items():
        if _cell(header, idx) != name:
            raise TrackingError(f"VA header column {idx + 1} is {_cell(header, idx)!r}, expected {name!r}")
    rows = []
    for i, raw in enumerate(values[1:], start=2):
        raw_date = _cell(raw, 2)
        try:
            d = datetime.strptime(raw_date, VA_DATE_FMT).date() if raw_date else None
        except ValueError as e:
            raise TrackingError(f"VA row {i}: posting date {raw_date!r} is not M/D/YYYY") from e
        rows.append(VaRow(row=i, episode=_cell(raw, 0), clip=_cell(raw, 1), posting_date=d,
                          full_link=_cell(raw, 3), guest=_cell(raw, 4), title=_cell(raw, 5),
                          description=_cell(raw, 7),
                          text=raw[8] if len(raw) > 8 and raw[8].strip() else ""))
    return rows


def check_sheet_text_safe(row: VaRow) -> None:
    """Sheet text is copied into task notes. Refuse anything that could forge a manifest block,
    a marker line or a URL line."""
    for value in (row.text, row.description, row.guest, row.title, row.full_link):
        if any(tok in value for tok in FORBIDDEN_IN_SHEET):
            raise TrackingError(f"VA row {row.row} contains manifest markup; refusing to copy it into Asana")
        for line in value.splitlines():
            if line.startswith("URL:") or line.startswith("[sib-key:"):
                raise TrackingError(f"VA row {row.row} has a line starting {line.split(':')[0]!r}; "
                                    "refusing to copy it into Asana")


def select_clip_rows(rows: list[VaRow], episode: int, numbers: Sequence[int],
                     today: date) -> tuple[dict[int, VaRow], list[str]]:
    """The one VA row per requested clip number, plus a note for each future row that was not used."""
    chosen: dict[int, VaRow] = {}
    for n in numbers:
        matches = [r for r in rows if r.episode == str(episode) and r.clip == str(n)]
        if not matches:
            raise TrackingError(f"VA sheet has no row for episode {episode} clip {n}")
        if len(matches) > 1:
            raise TrackingError(f"VA sheet has {len(matches)} rows for episode {episode} clip {n}: "
                                f"rows {', '.join(str(m.row) for m in matches)}")
        r = matches[0]
        if not r.text or not r.description:
            raise TrackingError(f"VA row {r.row} (episode {episode} clip {n}) has no text or description")
        check_sheet_text_safe(r)
        chosen[n] = r
    guests = {(r.guest, r.title) for r in chosen.values()}
    if len(guests) != 1:
        raise TrackingError(f"selected clips name different guests: {sorted(guests)}")
    skipped = []
    for r in rows:
        if r.posting_date and r.posting_date >= today and r not in chosen.values():
            skipped.append(f"VA row {r.row} (episode {r.episode}, clip {r.clip!r}, VA date "
                           f"{r.posting_date.isoformat()}) not used: "
                           + ("placeholder, not a clip" if r.clip.lower().startswith("full") or
                              r.text.upper().startswith("HOLD") else "outside the batch"))
    return chosen, skipped


# ---- desired tree -----------------------------------------------------------

@dataclass(frozen=True)
class Task:
    key: str
    name: str
    notes: str
    due: Optional[datetime]
    section: Optional[str] = None
    spec: Optional[SubSpec] = None
    children: tuple["Task", ...] = ()


def _marker(key: str) -> str:
    return f"[sib-key: {key}]"


def clip_task(ep: int, n: int, row: VaRow, day: date, hhmm: str) -> Task:
    key = clip_parent_key(ep, n)
    due = due_at(day, hhmm)
    notes = "\n".join([
        _marker(key),
        f"Episode {ep} clip {n}: {row.guest}, {row.title}",
        f"Clip description: {row.description}",
        f"Full episode: {row.full_link}",
        f"Scheduled Mon/Wed rule: {due.isoformat()} ({ZONE_LABEL}"
        + (", default time, adjust before approving)" if hhmm == DEFAULT_TIME else ")"),
        f"VA sheet 2026 row {row.row} (its posting date {row.posting_date} is ignored)",
        "Post text (verbatim, VA sheet column I):",
        "---",
        row.text,
        "---",
    ])
    children = tuple(
        Task(key=f"{key}/{s.slug}", name=s.name.format(ep=ep, n=n, guest=row.guest),
             notes=_marker(f"{key}/{s.slug}"), due=due, spec=s)
        for s in CLIP_SUBTASKS)
    return Task(key=key, name=f"Post Episode {ep} clip {n}", notes=notes, due=due,
                section="Needs approval", children=children)


@dataclass(frozen=True)
class ReleaseInputs:
    guest: str
    title: str
    publish_at: datetime                      # Spotify publish, America/New_York
    youtube_publish_at: Optional[datetime]    # YouTube publish, when the release state sets one
    default_time: bool = False                # publish_at came from --release-date without --release-time


def release_sub_notes(parent_key: str, spec: SubSpec, ep: int, guest: str) -> str:
    lines = [_marker(f"{parent_key}/{spec.slug}"),
             f"Done when: {spec.done.format(ep=ep, guest=guest)}",
             f"Who: {spec.who.format(ep=ep, guest=guest)}"]
    if spec.requires:
        lines.append("Requires complete first: " + ", ".join(f"{parent_key}/{r}" for r in spec.requires))
    return "\n".join(lines)


def release_task(ep: int, inputs: ReleaseInputs) -> Task:
    key = release_parent_key(ep)
    lines = [
        _marker(key),
        f"Episode {ep}: {inputs.title}",
        f"Spotify publish at {inputs.publish_at.isoformat()} ({ZONE_LABEL}"
        + (f", DEFAULT time, adjust before approving)" if inputs.default_time else ")"),
    ]
    if inputs.youtube_publish_at is not None:
        lines.append(f"YouTube publish at {inputs.youtube_publish_at.isoformat()} ({ZONE_LABEL})")
    lines.append("Subtasks follow the owner's release order (1-11). Each subtask's notes say when it is done, "
                 "who does it (HUMAN or Maggie or automation) and what must be complete first.")
    children = tuple(
        Task(key=f"{key}/{s.slug}", name=s.name.format(ep=ep, guest=inputs.guest),
             notes=release_sub_notes(key, s, ep, inputs.guest), due=None, spec=s)
        for s in RELEASE_SUBTASKS)
    return Task(key=key, name=f"Release Episode {ep} | {inputs.guest}", notes="\n".join(lines),
                due=inputs.publish_at, section="Episodes", children=children)


def release_inputs(ep: int, episodes_dir: Path, *, release_date: Optional[date] = None,
                   release_time: Optional[str] = None) -> ReleaseInputs:
    """Guest, title and publish times from the episode metadata and release state (read-only).

    `release_date` (with `release_time`, default 07:00 and marked DEFAULT) sets the Spotify publish instant for an
    episode whose folder or release state does not exist yet; the guest is then "Guest TBD" until the metadata
    exists. A release date that contradicts the release state's publish_at is refused."""
    from scripts.podcast_lib.clip_yaml import load_metadata
    folder = episodes_dir / f"Episode{ep}"
    meta_path = folder / f"SIB_E{ep}_metadata.yaml"
    given = local_instant(release_date, release_time or DEFAULT_TIME) if release_date else None
    if meta_path.is_file():
        episode = load_metadata(meta_path).get("episode") or {}
        guest = ((episode.get("guest") or {}).get("full_name") or "").strip()
        title = (episode.get("hugo_title") or "").strip()
        if not guest or not title:
            raise TrackingError(f"episode {ep} metadata has no guest full_name or hugo_title")
    elif given is not None:
        guest, title = "Guest TBD", f"Episode {ep} (metadata not created yet)"
    else:
        raise TrackingError(f"episode {ep} has no metadata (episodes/Episode{ep}/{meta_path.name}); create the "
                            "episode first, pass --release-date, or pass another --release-episode")
    state_path = folder / f"SIB_E{ep}_release_state.json"
    facts: dict[str, Any] = {}
    if state_path.is_file() or given is None:
        try:
            facts = json.loads(state_path.read_text())["facts"]
        except (OSError, KeyError, ValueError) as e:
            raise TrackingError(f"cannot read facts (publish_at) from the release state of episode {ep}") from e
    state_at = parse_local_minute(facts["publish_at"]) if facts.get("publish_at") else None
    if given is not None and state_at is not None:
        # without --release-time only the day is compared, and the state's (confirmed) time is used
        clash = given != state_at if release_time else release_date != state_at.date()
        if clash:
            raise TrackingError(f"--release-date {given.isoformat() if release_time else release_date} contradicts "
                                f"publish_at {state_at.isoformat()} in the release state of episode {ep}; "
                                "fix one of them")
        given = state_at
    if given is None and state_at is None:
        raise TrackingError(f"release state of episode {ep} has no publish_at")
    yt = facts.get("youtube_publish_at")
    return ReleaseInputs(
        guest=guest, title=title, publish_at=given or state_at,
        youtube_publish_at=parse_local_minute(yt) if yt and yt != "now" else None,
        default_time=state_at is None and release_time is None)


# ---- remote state -----------------------------------------------------------

@dataclass(frozen=True)
class RemoteTask:
    gid: str
    key: str
    name: str
    notes: str
    completed: bool
    due: Optional[datetime]
    parent_gid: Optional[str]
    section_gid: Optional[str]


@dataclass
class Remote:
    me_gid: str
    sections: dict[str, str]
    by_key: dict[str, RemoteTask]
    open_unmarked: list[RemoteTask]


TASK_FIELDS = ("name,notes,completed,due_at,parent.gid,memberships.project.gid,"
               "memberships.section.gid")


def marker_key(notes: str) -> Optional[str]:
    """The key from the FIRST line only. A marker-looking line further down is not identity."""
    first = (notes or "").split("\n", 1)[0].strip()
    m = re.fullmatch(r"\[sib-key: ([^\]\s]+)\]", first)
    return m.group(1) if m else None


def _parse_task(d: dict[str, Any], project_gid: str) -> RemoteTask:
    section = None
    for mem in d.get("memberships") or []:
        if (mem.get("project") or {}).get("gid") == project_gid:
            section = (mem.get("section") or {}).get("gid")
    due_raw = d.get("due_at")
    return RemoteTask(
        gid=d["gid"], key=marker_key(d.get("notes") or "") or "", name=d.get("name") or "",
        notes=d.get("notes") or "", completed=bool(d.get("completed")),
        due=parse_asana_datetime(due_raw) if due_raw else None,
        parent_gid=(d.get("parent") or {}).get("gid"), section_gid=section)


def load_remote(client: AsanaClient, project_gid: str = PROJECT_GID) -> Remote:
    """Read-only snapshot: sections, every project task, and every top-level task's subtasks.
    Subtasks are fetched per parent because they are not reliably project members."""
    me = client.get("/users/me", {"opt_fields": "gid"})
    sections = {s["name"]: s["gid"] for s in client.get_all(f"/projects/{project_gid}/sections",
                                                             {"opt_fields": "name"})}
    raw = client.get_all(f"/projects/{project_gid}/tasks", {
        "opt_fields": TASK_FIELDS, "completed_since": "1970-01-01T00:00:00.000Z"})
    tasks = {d["gid"]: d for d in raw}
    for d in raw:
        if d.get("parent"):
            continue
        for sub in client.get_all(f"/tasks/{d['gid']}/subtasks", {"opt_fields": TASK_FIELDS}):
            tasks.setdefault(sub["gid"], sub)
    by_key: dict[str, RemoteTask] = {}
    open_unmarked: list[RemoteTask] = []
    for d in tasks.values():
        rt = _parse_task(d, project_gid)
        if not rt.key:
            if not rt.completed:
                open_unmarked.append(rt)
            continue
        if rt.key in by_key:
            other = by_key[rt.key]
            raise TrackingError(f"two Asana tasks carry marker {rt.key!r} ({other.gid}, {rt.gid}); "
                                "resolve by hand before running")
        by_key[rt.key] = rt
    return Remote(me_gid=me["gid"], sections=sections, by_key=by_key, open_unmarked=open_unmarked)


# ---- URL handling -----------------------------------------------------------

def check_url(url: str, hosts: tuple[str, ...]) -> str:
    """https only, no credentials, host equal to or under one of `hosts`. Messages name the host only."""
    if not url or any(c.isspace() for c in url):
        raise TrackingError("URL is empty or contains whitespace")
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise TrackingError("URL must be https")
    if parts.username or parts.password:
        raise TrackingError("URL must not contain credentials")
    host = (parts.hostname or "").lower()
    if not host:
        raise TrackingError("URL has no host")
    if not any(host == h or host.endswith("." + h) for h in hosts):
        raise TrackingError(f"host {host!r} is not an allowed host for this subtask "
                            f"(allowed: {', '.join(hosts)})")
    return url


def recorded_urls(notes: str) -> list[str]:
    return URL_LINE_RE.findall(notes or "")


def _norm(text: str) -> str:
    """Canonical notes text: trailing whitespace per line removed, surrounding blank lines removed,
    CRLF treated as LF. Applied to both sides of every comparison, so Asana's round trip is not a change."""
    return "\n".join(line.rstrip() for line in (text or "").strip().splitlines())


def _body(notes: str) -> str:
    """The part of the notes apply owns: no URL lines, no Evidence lines, no manifest or posting block."""
    stripped = MANIFEST_RE.sub("", POSTING_RE.sub("", notes or ""))
    return _norm("\n".join(ln for ln in stripped.splitlines()
                           if not URL_LINE_RE.match(ln) and not EVIDENCE_LINE_RE.match(ln)))


def _refuse_malformed(raw: str) -> None:
    if raw.count("<sib-manifest") > 1:
        raise TrackingError("the task notes hold more than one <sib-manifest> block; refusing to rewrite them")
    outside = POSTING_RE.sub("", raw)
    if "=== POSTING INFO" in outside or "=== END POSTING INFO" in outside:
        raise TrackingError("the task notes hold a POSTING INFO block without both its start and end lines; "
                            "fix it in Asana before rewriting them")


def _with_kept(new_body: str, old_notes: str) -> str:
    """New body plus what apply must not drop: exactly one manifest block and every POSTING INFO block (verbatim),
    and URL and Evidence lines. A second manifest block or a half posting block is refused rather than guessed at."""
    raw = old_notes or ""
    _refuse_malformed(raw)
    posting = [b.rstrip() for b in POSTING_RE.findall(raw)]
    outside = POSTING_RE.sub("", raw)    # lines inside a block are kept with the block, not twice
    kept = (MANIFEST_RE.findall(outside) + posting + [f"URL: {u}" for u in recorded_urls(outside)]
            + EVIDENCE_LINE_RE.findall(outside))
    return "\n".join([new_body, *kept]) if kept else new_body


# ---- plan and execute ------------------------------------------------------

@dataclass(frozen=True)
class Action:
    op: str                       # create | update | noop
    task: Task
    kind: str                     # parent | subtask
    gid: Optional[str] = None     # existing gid (update / noop)
    changes: Optional[dict[str, Any]] = None
    parent_key: Optional[str] = None
    place: Optional[str] = None   # section name to add an existing task to, only if it has none
    reason: Optional[str] = None  # why a noop was chosen, e.g. "approved; not touched (in Scheduled)"


FROZEN_SECTIONS = ("Scheduled", "Posted")   # approved by the user, or done: apply never touches them


def frozen_reason(existing: RemoteTask, gid_to_name: dict[str, str]) -> Optional[str]:
    """Why apply must leave this task alone entirely, or None. The user's approval is the section."""
    if existing.completed:
        return "completed"
    name = gid_to_name.get(existing.section_gid or "")
    if name in FROZEN_SECTIONS:
        return f"in {name}"
    return None


def _diff_action(task: Task, existing: Optional[RemoteTask], kind: str,
                 parent_key: Optional[str], gid_to_name: dict[str, str]) -> Action:
    if existing is None:
        return Action("create", task, kind, parent_key=parent_key)
    frozen = frozen_reason(existing, gid_to_name)
    if frozen:
        return Action("noop", task, kind, gid=existing.gid, parent_key=parent_key,
                      reason=f"approved; not touched ({frozen})")
    changes: dict[str, Any] = {}
    if existing.name != task.name:
        changes["name"] = task.name
    if POSTING_RE.search(task.notes or ""):
        # The caller (schedule-clips) writes the whole notes, its own POSTING INFO block included, and copies
        # the text around the old block, so the manifest, URL and Evidence lines are already in task.notes.
        if _norm(existing.notes) != _norm(task.notes):
            _refuse_malformed(existing.notes or "")
            changes["notes"] = _norm(task.notes)
    elif _body(existing.notes) != _norm(task.notes):
        changes["notes"] = _with_kept(_norm(task.notes), existing.notes)
    if existing.due != task.due:
        changes["due_at"] = to_wire(task.due) if task.due else None
    place = task.section if (kind == "parent" and existing.section_gid is None and task.section) else None
    if not changes and not place:
        return Action("noop", task, kind, gid=existing.gid, parent_key=parent_key)
    return Action("update", task, kind, gid=existing.gid, changes=changes or None,
                  parent_key=parent_key, place=place)


def plan_actions(tasks: Sequence[Task], remote: Remote) -> tuple[list[str], list[Action]]:
    """Create, update or noop for every task and subtask. A parent in Scheduled or Posted, or completed,
    is frozen: it and all its subtasks are noops, and no subtask is created under it."""
    missing = [s for s in REQUIRED_SECTIONS if s not in remote.sections]
    gid_to_name = {gid: name for name, gid in remote.sections.items()}
    actions: list[Action] = []
    for t in tasks:
        existing = remote.by_key.get(t.key)
        frozen = frozen_reason(existing, gid_to_name) if existing is not None else None
        actions.append(_diff_action(t, existing, "parent", None, gid_to_name))
        for c in t.children:
            ce = remote.by_key.get(c.key)
            if (frozen == "in Scheduled" and ce is None and c.key.rsplit("/", 1)[-1] in (*YT_SLUGS, YT_VERIFY)
                    and any(f"{t.key}/{y}" in remote.by_key for y in YT_SLUGS)):
                # approved before yt-h / yt-verify existed: only these NEW subtasks are added; nothing existing is
                # touched, and a completed or Posted parent gets nothing
                actions.append(_diff_action(c, None, "subtask", t.key, gid_to_name))
            elif frozen:
                actions.append(Action("noop", c, "subtask", gid=ce.gid if ce else None, parent_key=t.key,
                                      reason=f"approved; not touched (parent {frozen})"))
            else:
                actions.append(_diff_action(c, ce, "subtask", t.key, gid_to_name))
    return missing, actions


def create_body(task: Task, me_gid: str) -> dict[str, Any]:
    """POST body for a task. Asana requires `projects` (or `parent`) on create; the section is set
    afterwards with POST /sections/{gid}/addTask, which is a separate, logged write."""
    body: dict[str, Any] = {"name": task.name, "notes": task.notes, "assignee": me_gid}
    if task.due:
        body["due_at"] = to_wire(task.due)
    if task.section is not None:
        body["projects"] = [PROJECT_GID]
    return body


@dataclass
class Counts:
    sections_created: int = 0
    created: int = 0
    updated: int = 0
    skipped: int = 0


CHECK_FIELDS = "name,notes,due_at,completed,parent.gid,memberships.project.gid,memberships.section.name"


def checkpoint_problems(parent: Task, parent_json: dict[str, Any], sub: Task,
                        sub_json: dict[str, Any], parent_gid: str) -> list[str]:
    """Mismatches between what was asked for and what Asana returned for the first task and its
    first subtask. Empty means they agree. Pure: the caller fetched the JSON."""
    problems: list[str] = []
    sections = [(m.get("section") or {}).get("name") for m in parent_json.get("memberships") or []
                if (m.get("project") or {}).get("gid") == PROJECT_GID]
    if sections != [parent.section]:
        problems.append(f"parent section is {sections}, expected [{parent.section!r}]")
    parent_due = parse_asana_datetime(parent_json["due_at"]) if parent_json.get("due_at") else None
    if parent_due != parent.due:
        problems.append(f"parent due_at {parent_json.get('due_at')!r} is not the expected instant {parent.due}")
    if marker_key(parent_json.get("notes") or "") != parent.key:
        problems.append("parent notes do not carry the expected marker")
    if parent_json.get("completed"):
        problems.append("parent is already completed (apply must never complete a parent)")
    if (sub_json.get("parent") or {}).get("gid") != parent_gid:
        problems.append("subtask is not linked to the parent")
    if marker_key(sub_json.get("notes") or "") != sub.key:
        problems.append("subtask notes do not carry the expected marker")
    sub_due = parse_asana_datetime(sub_json["due_at"]) if sub_json.get("due_at") else None
    if sub_due != sub.due:
        problems.append("subtask due_at is not the expected instant")
    if sub_json.get("completed"):
        problems.append("subtask is completed right after creation")
    return problems


def first_task_checkpoint(client: AsanaClient, out: TextIO) -> Callable[..., None]:
    """Called once, after the first parent and its first subtask exist. Prints evidence; raises on mismatch."""
    def check(parent: Task, parent_gid: str, sub: Task, sub_gid: str) -> None:
        p = client.get(f"/tasks/{parent_gid}", {"opt_fields": CHECK_FIELDS})
        s = client.get(f"/tasks/{sub_gid}", {"opt_fields": CHECK_FIELDS})
        problems = checkpoint_problems(parent, p, sub, s, parent_gid)
        sections = [(m.get("section") or {}).get("name") for m in p.get("memberships") or []
                    if (m.get("project") or {}).get("gid") == PROJECT_GID]
        print("CHECKPOINT first task + first subtask", file=out)
        print(f"  parent gid: {parent_gid}  name: {p.get('name')!r}", file=out)
        print(f"  parent section (from Asana): {sections}", file=out)
        print(f"  parent due_at (as returned): {p.get('due_at')}  expected: {parent.due.isoformat()}", file=out)
        print(f"  parent notes first line: {(p.get('notes') or '').splitlines()[:1]}", file=out)
        print(f"  subtask gid: {sub_gid}  name: {s.get('name')!r}", file=out)
        print(f"  subtask parent link: {(s.get('parent') or {}).get('gid')}", file=out)
        print(f"  subtask due_at (as returned): {s.get('due_at')}", file=out)
        print(f"  subtask notes first line: {(s.get('notes') or '').splitlines()[:1]}", file=out)
        if problems:
            raise TrackingError("checkpoint mismatch, stopping: " + "; ".join(problems))
        print("  checkpoint OK", file=out)
    return check


def execute(client: AsanaClient, missing_sections: list[str], actions: list[Action],
            remote: Remote, checkpoint: Optional[Callable[..., None]] = None) -> Counts:
    """Perform the planned actions in order. The checkpoint runs once: after the first subtask of the
    first parent CREATED in this run. A rerun that only fills in subtasks does not trigger it."""
    counts = Counts()
    section_gids = dict(remote.sections)
    for name in missing_sections:
        resp = client.post(f"/projects/{PROJECT_GID}/sections", {"name": name},
                           op="create_section", key=name)
        section_gids[name] = resp["gid"]
        counts.sections_created += 1
    gids: dict[str, str] = {}
    created_parents = {a.task.key for a in actions if a.kind == "parent" and a.op == "create"}
    parents_with_sub: set[Optional[str]] = set()
    for a in actions:
        t = a.task
        if a.op == "noop":
            counts.skipped += 1
            if a.gid:
                gids[t.key] = a.gid
        elif a.op == "update":
            if a.changes:
                client.put(f"/tasks/{a.gid}", a.changes, op="update_task", key=t.key)
            if a.place:
                client.post(f"/sections/{section_gids[a.place]}/addTask", {"task": a.gid},
                            op="place_in_section", key=t.key)
            counts.updated += 1
            gids[t.key] = a.gid or ""
        elif a.kind == "parent":
            section_gid = section_gids.get(t.section or "")
            resp = client.post("/tasks", create_body(t, remote.me_gid), op="create_task", key=t.key)
            gids[t.key] = resp["gid"]
            client.post(f"/sections/{section_gid}/addTask", {"task": resp["gid"]},
                        op="move_to_section", key=t.key)
            counts.created += 1
        else:
            parent_gid = gids.get(a.parent_key or "")
            if not parent_gid:
                raise TrackingError(f"no parent gid for {t.key}; refusing to create an orphan subtask")
            resp = client.post(f"/tasks/{parent_gid}/subtasks", create_body(t, remote.me_gid),
                               op="create_subtask", key=t.key)
            gids[t.key] = resp["gid"]
            counts.created += 1
            first_for_parent = a.parent_key not in parents_with_sub
            parents_with_sub.add(a.parent_key)
            if checkpoint is not None and first_for_parent and a.parent_key in created_parents:
                parent_task = next(x.task for x in actions if x.kind == "parent" and x.task.key == a.parent_key)
                checkpoint(parent_task, parent_gid, t, resp["gid"])
                checkpoint = None
    return counts


def record_url(client: Optional[AsanaClient], remote: Remote, key: str, url: str, *,
               apply: bool, complete: bool = True, note: Optional[str] = None) -> str:
    """Write the `URL:` line and complete the subtask. `complete=False` (a video that is only SCHEDULED) records the URL
    and an optional one-line `note` (e.g. `Scheduled: ...`) and leaves the subtask open. Idempotent."""
    spec = spec_for_key(key)
    if spec is None or not spec.needs_url:
        raise TrackingError(f"{key} is not a URL-bearing subtask (parents and non-post steps take no URL)")
    task = remote.by_key.get(key)
    if task is None:
        raise TrackingError(f"no Asana subtask with marker {key}; run apply first")
    check_url(url, spec.hosts)
    parent_key = key.rsplit("/", 1)[0]
    open_gates = [f"{parent_key}/{r}" for r in spec.requires
                  if not (remote.by_key.get(f"{parent_key}/{r}") and remote.by_key[f"{parent_key}/{r}"].completed)]
    if open_gates:
        raise TrackingError(f"{key} may not be done yet; complete first: {', '.join(open_gates)}")
    existing = recorded_urls(task.notes)
    if existing and url not in existing:
        raise TrackingError(f"{key} already has a different URL recorded (host "
                            f"{urlsplit(existing[-1]).hostname}); edit the notes by hand if it is wrong")
    changes: dict[str, Any] = {}
    if note is not None:
        check_note(note)
    lines = task.notes.rstrip().split("\n")
    if not existing:
        lines.append(f"URL: {url}")
    if note is not None:
        prefix = note.split(":", 1)[0] + ":" if ":" in note else None
        same = [ln for ln in lines if (prefix and ln.startswith(prefix)) or ln == note]
        if same != [note]:      # a new value REPLACES the old line (a resume or replace), never a second one
            lines = [ln for ln in lines if ln not in same] + [note]
    if "\n".join(lines) != task.notes.rstrip():
        changes["notes"] = "\n".join(lines)
    if complete and not task.completed:
        changes["completed"] = True
    if not changes:
        return f"{key}: URL already recorded" + (" and subtask complete" if complete else "") + "; nothing to do"
    if not apply:
        return f"{key}: DRY RUN would set {sorted(changes)} (host {urlsplit(url).hostname}); re-run with --apply"
    assert client is not None
    client.put(f"/tasks/{task.gid}", changes, op="record_url", key=key)
    return f"{key}: recorded URL (host {urlsplit(url).hostname})" + (" and completed the subtask" if complete else "")


LEGACY_EVIDENCE = "superseded by the 11-step release order"
RELEASE_SUB_RE = re.compile(r"ep(\d+)/release/([a-z0-9-]+)")


def complete_step(client: Optional[AsanaClient], remote: Remote, key: str, *,
                  sources: Optional[Callable[[], Any]], apply: bool, approved_by: Optional[str] = None,
                  legacy_obsolete: bool = False) -> str:
    """Complete a non-URL release subtask after its gates are complete in Asana and the machine check for the step
    passes; the check's evidence is written as an `Evidence:` line. `--legacy-obsolete` closes a subtask of the old
    template (release tasks only) with fixed evidence and no check. `sources` is called only when a check runs."""
    m = RELEASE_SUB_RE.fullmatch(key)
    if not m:
        raise TrackingError(f"{key} is not a release subtask key (ep<N>/release/<step>); clip subtasks take record-url")
    ep, slug = int(m.group(1)), m.group(2)
    parent_key = release_parent_key(ep)
    task = remote.by_key.get(key)
    parent = remote.by_key.get(parent_key)
    if task is None or parent is None:
        raise TrackingError(f"no Asana task with marker {key if task is None else parent_key}; run apply first")
    frozen = frozen_reason(parent, {gid: name for name, gid in remote.sections.items()})
    if frozen:
        raise TrackingError(f"{parent_key} is frozen ({frozen}); complete-step does not touch it")
    if legacy_obsolete:
        if slug not in LEGACY_RELEASE_BY_SLUG:
            raise TrackingError(f"{key} is not a legacy subtask of the old release template; --legacy-obsolete "
                                "closes only those")
        if approved_by:
            raise TrackingError("--approved-by applies only to linkedin-text")
    else:
        if slug in LEGACY_RELEASE_BY_SLUG:
            raise TrackingError(f"{key} is a legacy subtask of the old template; close it with --legacy-obsolete")
        spec = RELEASE_BY_SLUG.get(slug)
        if spec is None:
            raise TrackingError(f"{key}: unknown release step {slug!r}")
        if spec.verify:
            raise TrackingError(f"{key} is completed only by `verify --key {parent_key} --apply`")
        if spec.needs_url:
            raise TrackingError(f"{key} takes a URL; complete it with record-url")
        if (slug == "linkedin-text") != (approved_by is not None):
            raise TrackingError("linkedin-text needs --approved-by owner (owner approval is not machine-checkable)"
                                if slug == "linkedin-text" else "--approved-by applies only to linkedin-text")
        if slug == "linkedin-text" and approved_by != "owner":
            raise TrackingError("linkedin-text needs --approved-by owner, stated only after the owner approved "
                                "the text")
    if task.completed:
        return f"{key}: already complete; nothing to do"
    if legacy_obsolete:
        evidence = LEGACY_EVIDENCE
    else:
        open_gates = [f"{parent_key}/{r}" for r in spec.requires
                      if not (remote.by_key.get(f"{parent_key}/{r}") and remote.by_key[f"{parent_key}/{r}"].completed)]
        if open_gates:
            raise TrackingError(f"{key} may not be done yet; complete first: {', '.join(open_gates)}")
        assert sources is not None
        try:
            evidence = asana_step_checks.CHECKS[slug](sources(), ep)
        except CheckFailed as e:
            raise TrackingError(f"{key}: check failed, nothing written: {e}") from None
    line = "Evidence: " + " ".join(evidence.split())
    if not apply:
        return f"{key}: check passed. DRY RUN would add `{line}` and complete the subtask; re-run with --apply"
    assert client is not None
    client.put(f"/tasks/{task.gid}", {"notes": task.notes.rstrip() + "\n" + line, "completed": True},
               op="complete_step", key=key)
    return f"{key}: completed. {line}"


PARENT_KEY_RE = re.compile(r"ep\d+/(?:clip\d+|release)")


def verify_problems(remote: Remote, parent_key: str) -> list[str]:
    """Why `parent_key` cannot be verified yet. Empty means it can."""
    templates = templates_for_parent(parent_key)
    parent = remote.by_key.get(parent_key)
    if templates is None or not PARENT_KEY_RE.fullmatch(parent_key):
        return [f"{parent_key} is not a clip or release parent key"]
    if parent is None:
        return [f"no Asana parent task with marker {parent_key}"]
    problems: list[str] = []
    required = list(templates)
    # a clip already Posted (or completed) was done before yt-h / yt-verify existed: it is history, not held to them
    done_before = (parent.completed or ("Posted" in remote.sections and parent.section_gid == remote.sections["Posted"])
                   ) and CLIP_PARENT_RE.fullmatch(parent_key) is not None
    if CLIP_PARENT_RE.fullmatch(parent_key):
        has = lambda slug: f"{parent_key}/{slug}" in remote.by_key  # noqa: E731
        legacy = any(has(slug) for slug in LEGACY_ONLY_CLIP_SLUGS)
        if not legacy:
            # V-only template: a platform that was already posted before tracking has no subtask, so only the
            # subtasks that exist are required (plus the verify subtask, checked below)
            required = [s for s in CLIP_SUBTASKS if s.verify or has(s.slug)]
            if not done_before and any(has(y) for y in YT_SLUGS):   # a clip with any YouTube subtask has V, H and the final yt-verify
                problems += [f"{parent_key}/{x}: subtask missing (run apply)" for x in (*YT_SLUGS, YT_VERIFY) if not has(x)]
    for s in required:
        if s.verify:
            continue
        key = f"{parent_key}/{s.slug}"
        child = remote.by_key.get(key)
        if child is None:
            if s.slug not in OPTIONAL_IF_ABSENT and not (done_before and s.slug in (*YT_SLUGS, YT_VERIFY)):
                problems.append(f"{key}: subtask missing (run apply)")
            continue
        if not child.completed:
            problems.append(f"{key}: not complete")
        if s.needs_url:
            urls = recorded_urls(child.notes)
            if not urls:
                problems.append(f"{key}: no URL recorded")
            else:
                try:
                    check_url(urls[-1], s.hosts)
                except TrackingError as e:
                    problems.append(f"{key}: recorded URL fails validation ({e})")
    if remote.by_key.get(f"{parent_key}/verify") is None:
        problems.append(f"{parent_key}/verify: subtask missing (run apply)")
    return problems


def verify_parent(client: Optional[AsanaClient], remote: Remote, parent_key: str, *, apply: bool) -> list[str]:
    problems = verify_problems(remote, parent_key)
    if problems:
        raise TrackingError(f"{parent_key} is NOT verified; no change made:\n  - " + "\n  - ".join(problems))
    parent = remote.by_key[parent_key]
    verify_task = remote.by_key[f"{parent_key}/verify"]
    absent = [s.slug for s in templates_for_parent(parent_key) or ()
              if s.slug in OPTIONAL_IF_ABSENT and f"{parent_key}/{s.slug}" not in remote.by_key]
    note = [f"{parent_key}: no subtask, not checked: {', '.join(absent)}"] if absent else []
    steps: list[str] = []
    if not verify_task.completed:
        steps.append("complete the verify subtask")
    if not parent.completed:
        steps.append("complete the parent")
    if "Posted" not in remote.sections:
        steps.append("move the parent to section Posted (section missing: run apply first)")
    elif parent.section_gid != remote.sections["Posted"]:
        steps.append("move the parent to section Posted")
    if not steps:
        return [f"{parent_key}: already verified; nothing to do", *note]
    if not apply:
        return [f"{parent_key}: DRY RUN would {', '.join(steps)}; re-run with --apply", *note]
    assert client is not None
    out = []
    if not verify_task.completed:
        client.put(f"/tasks/{verify_task.gid}", {"completed": True}, op="verify_subtask", key=verify_task.key)
        out.append("completed the verify subtask")
    if not parent.completed:
        client.put(f"/tasks/{parent.gid}", {"completed": True}, op="complete_parent", key=parent_key)
        out.append("completed the parent")
    if "Posted" in remote.sections and parent.section_gid != remote.sections["Posted"]:
        client.post(f"/sections/{remote.sections['Posted']}/addTask", {"task": parent.gid},
                    op="move_to_section", key=parent_key)
        out.append("moved the parent to Posted")
    return [f"{parent_key}: verified; " + ", ".join(out), *note]


# ---- rendering --------------------------------------------------------------

def _fmt_due(dt: Optional[datetime]) -> str:
    return dt.isoformat(timespec="minutes") if dt else "-"


def _render_plan(out: TextIO, tasks: list[Task], missing: list[str], actions: list[Action],
                 remote: Remote, me_gid: str, time_label: str, window_label: str, skipped: list[str],
                 va_count: int) -> None:
    print(f"Project {PROJECT_GID} (SIB). Time of day: {time_label}.", file=out)
    print(window_label, file=out)
    print(f"Sections to create: {', '.join(missing) if missing else 'none'}", file=out)
    print("", file=out)
    print(f"{'#':>2}  {'due (Eastern)':<25}  {'subs':>4}  {'text':>5}  {'action':<7}  task", file=out)
    parent_actions = {a.task.key: a for a in actions if a.kind == "parent"}
    for i, t in enumerate(tasks, start=1):
        a = parent_actions[t.key]
        text_len = len(t.notes.split("---\n", 1)[1].rsplit("\n---", 1)[0]) if "---\n" in t.notes else 0
        print(f"{i:>2}  {_fmt_due(t.due):<25}  {len(t.children):>4}  {text_len:>5}  {a.op:<7}  {t.name}", file=out)
    print("", file=out)

    def _tally(kind: str) -> str:
        ops = [a for a in actions if a.kind == kind]
        frozen = sum(1 for a in ops if a.reason)
        return (f"create {sum(a.op == 'create' for a in ops)}, update {sum(a.op == 'update' for a in ops)}, "
                f"already present {sum(a.op == 'noop' and not a.reason for a in ops)}, "
                f"approved or completed (not touched) {frozen}")

    for t in tasks:
        if not RELEASE_PARENT_RE.fullmatch(t.key):
            continue
        print(f"{t.name} subtasks:", file=out)
        for a in actions:
            if a.kind == "subtask" and a.parent_key == t.key:
                change = f" ({', '.join(sorted(a.changes))})" if a.changes else ""
                print(f"    {a.op:<7} {a.task.name}{change}{f'  [{a.reason}]' if a.reason else ''}", file=out)
        print("", file=out)

    print(f"Totals: tasks: {len(tasks)} ({_tally('parent')}); "
          f"subtasks: {sum(len(t.children) for t in tasks)} ({_tally('subtask')}); "
          f"sections to create: {len(missing)}", file=out)
    print(f"VA rows used: {va_count}", file=out)
    for s in skipped:
        print(f"Skipped: {s}", file=out)
    print("", file=out)
    print("First task (exact create body for the parent; subtasks are POSTed under it):", file=out)
    first = tasks[0]
    print(json.dumps(create_body(first, me_gid), indent=2, ensure_ascii=False), file=out)
    print(f"then POST /sections/<gid of {first.section!r}>/addTask with the new task's gid", file=out)


def _load_tasks(args: argparse.Namespace, va_values: Optional[list[list[str]]],
                episodes_dir: Path, today: date) -> tuple[list[Task], int, list[str], str, str]:
    numbers = _parse_clips(args.clips)
    if args.start < today:
        raise TrackingError(f"--start {args.start} is in the past (today {today}); pass a current start date")
    dates = clip_post_dates(numbers, start=args.start, skip_from=args.skip_from, skip_to=args.skip_to)
    stale = [d for d in dates.values() if d < today]
    if stale:
        raise TrackingError(f"clip date {stale[0]} is in the past; pass a later --start")
    if args.release_date and args.release_date < today:
        raise TrackingError(f"--release-date {args.release_date} is in the past (today {today})")
    if args.release_time and not args.release_date:
        raise TrackingError("--release-time needs --release-date")
    values = va_values if va_values is not None else fetch_va_values()
    rows = parse_va_rows(values)
    chosen, skipped = select_clip_rows(rows, args.episode, numbers, today)
    tasks = [clip_task(args.episode, n, chosen[n], dates[n], args.time) for n in numbers]
    if args.release_episode:
        tasks.append(release_task(args.release_episode,
                                  release_inputs(args.release_episode, episodes_dir,
                                                 release_date=args.release_date,
                                                 release_time=args.release_time)))
    tasks.sort(key=lambda t: (t.due is None, t.due or datetime.min.replace(tzinfo=timezone.utc)))
    time_label = f"{args.time} {ZONE_LABEL}" + (" (DEFAULT, not confirmed)" if args.time_is_default else "")
    window = (f"Clip posts: Mon/Wed from {args.start} with skip {args.skip_from}..{args.skip_to} "
              "(inclusive).")
    return tasks, len(chosen), skipped, time_label, window


def _parse_clips(spec: str) -> list[int]:
    m = re.fullmatch(r"(\d+)-(\d+)", spec or "")
    if not m or int(m.group(2)) < int(m.group(1)):
        raise TrackingError(f"--clips {spec!r} must look like 11-20")
    return list(range(int(m.group(1)), int(m.group(2)) + 1))


PLAN_REQUIRED = ("episode", "clips", "start", "skip_from", "skip_to", "release_episode")
ONLY_MISSING_REFUSES = ("start", "skip_from", "skip_to", "time", "release_episode", "release_date", "release_time")


def _add_plan_args(p: argparse.ArgumentParser, required: bool = True) -> None:
    """Every date and episode is explicit: nothing about the schedule is hardcoded in this tool.
    `required=False` (apply, which may run --only-missing-subtasks) defers the check to _require_plan_args."""
    p.add_argument("--episode", type=int, required=required, help="clip episode number, e.g. 42")
    p.add_argument("--clips", required=required, help="clip range, e.g. 11-20")
    p.add_argument("--start", type=date.fromisoformat, required=required, help="first slot, YYYY-MM-DD (must be today or later)")
    p.add_argument("--skip-from", type=date.fromisoformat, required=required, help="skip window start, inclusive")
    p.add_argument("--skip-to", type=date.fromisoformat, required=required, help="skip window end, inclusive")
    p.add_argument("--time", default=None, help=f"clip post time, HH:MM {ZONE_LABEL} (default {DEFAULT_TIME}, marked DEFAULT)")
    p.add_argument("--release-episode", type=int, required=required,
                   help="full-episode release task to include; 0 to omit")
    p.add_argument("--release-date", type=date.fromisoformat, default=None,
                   help="release (Spotify publish) day YYYY-MM-DD, for an episode with no release state yet; "
                        "must agree with the state's publish_at when there is one")
    p.add_argument("--release-time", default=None,
                   help=f"release time HH:MM {ZONE_LABEL} with --release-date (default {DEFAULT_TIME}, marked DEFAULT)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="asana_tracking", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "apply"):
        p = sub.add_parser(name, help=("dry-run table of tasks to create (reads only)" if name == "plan"
                                       else "create tasks and subtasks (dry run unless --apply)"))
        _add_plan_args(p, required=name == "plan")
        if name == "apply":
            p.add_argument("--apply", action="store_true", help="perform the writes")
            p.add_argument("--only-missing-subtasks", default=None, metavar="yt-h,yt-v,yt-verify",
                           help="instead of the full apply: add ONLY these missing subtasks (allowlist: "
                                f"{', '.join(MISSING_SUBTASK_ALLOWLIST)}) to existing open clip parents; --episode and "
                                "--clips only narrow it; nothing existing is updated")
    p = sub.add_parser("record-url", help="record a post URL on its subtask and complete it")
    p.add_argument("--key", required=True)
    p.add_argument("--url", required=True)
    p.add_argument("--no-complete", action="store_true",
                   help="record the URL (and --note) but leave the subtask open: a video that is only scheduled")
    p.add_argument("--note", help="one line appended to the subtask notes once, e.g. 'Scheduled: 2026-12-28T09:00:00-05:00'")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("verify", help="complete a parent only if every subtask is done and has its URL")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--key")
    group.add_argument("--all", action="store_true")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("complete-step", help="complete a non-URL release step after its gates and a machine check pass")
    p.add_argument("--key", required=True, help="ep<N>/release/<step>")
    p.add_argument("--approved-by", default=None, help="linkedin-text only: 'owner', after the owner approved the text")
    p.add_argument("--legacy-obsolete", action="store_true",
                   help="close a subtask of the old release template as superseded (no check)")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("schedule-clips", help="one task per clip for every platform, one clip per weekday, oldest "
                                              "first, in Needs approval (dry run unless --apply)")
    p.add_argument("--start", type=date.fromisoformat, required=True, help="first slot, YYYY-MM-DD (today or later)")
    p.add_argument("--time", default=None, help=f"post time HH:MM {ZONE_LABEL} (default {DEFAULT_TIME}, marked DEFAULT)")
    p.add_argument("--inventory", default="~/Downloads/sib-work/short_versions_inventory/inventory_nas.csv")
    p.add_argument("--shorts-root", default="~/Documents/Business/Software_in_Blue",
                   help="folder holding Episode<N>/short/manifest.csv")
    p.add_argument("--keep-dates", action="append", default=[], metavar="EP:FROM-TO",
                   help="clips that keep their existing due date and occupy that day, e.g. 42:11-20")
    p.add_argument("--last-episodes", default="", metavar="EP,EP",
                   help="episodes scheduled after every other clip, in episode order, e.g. 33,34")
    p.add_argument("--reslot", action="append", default=[], metavar="EP:N",
                   help="one clip leaves the sequence and takes the next free weekday after its own date, e.g. 30:3")
    p.add_argument("--allow-missing-quote", action="store_true",
                   help="schedule although clips have no approved quote and cards (legacy bypass; lists them)")
    p.add_argument("--apply", action="store_true")
    sub.add_parser("status", help="open tasks and subtasks with due dates (reads only)")
    return parser


def main(argv: Optional[Sequence[str]] = None, *, client: Optional[AsanaClient] = None,
         va_values: Optional[list[list[str]]] = None, episodes_dir: Path = EPISODES_DIR,
         today: Optional[date] = None, out: Optional[TextIO] = None, sources: Any = None) -> int:
    out = out or sys.stdout
    today = today or datetime.now(SHOW_ZONE).date()
    parser = build_parser()
    args = parser.parse_args(argv)
    apply = bool(getattr(args, "apply", False))
    if args.command == "apply" and args.only_missing_subtasks is None:
        missing_args = [f"--{n.replace('_', '-')}" for n in PLAN_REQUIRED if getattr(args, n) is None]
        if missing_args:
            parser.error("the following arguments are required: " + ", ".join(missing_args))
    if args.command in ("plan", "apply") and getattr(args, "only_missing_subtasks", None) is None:
        args.time_is_default = args.time is None
        args.time = args.time or DEFAULT_TIME
    try:
        if args.command == "apply" and args.only_missing_subtasks is not None:
            args.only_slugs = _parse_only_missing(args)
        if client is None:
            if args.command == "schedule-clips":
                from scripts.podcast_lib.asana_clip_schedule import PacedClient as _Client
            else:
                _Client = AsanaClient
            client = _Client(load_token(), writes_enabled=apply)
        if args.command == "apply" and args.only_missing_subtasks is not None:
            return _run_only_missing(args, client, out, apply)
        if args.command == "schedule-clips":
            from scripts.podcast_lib import asana_clip_schedule
            return asana_clip_schedule.run(args, client, out, sources=sources, today=today, apply=apply)
        if args.command == "plan" or args.command == "apply":
            tasks, va_count, skipped, time_label, window = _load_tasks(args, va_values, episodes_dir, today)
            remote = load_remote(client)
            missing, actions = plan_actions(tasks, remote)
            _render_plan(out, tasks, missing, actions, remote, remote.me_gid, time_label, window,
                         skipped, va_count)
            if args.command == "plan":
                return 0
            if not apply:
                print("\nDRY RUN: no writes. Re-run `apply --apply` to create these.", file=out)
                return 0
            counts = execute(client, missing, actions, remote, checkpoint=first_task_checkpoint(client, out))
            print(f"\nApplied: sections created {counts.sections_created}, created {counts.created}, "
                  f"updated {counts.updated}, skipped {counts.skipped}.", file=out)
            return 0
        if args.command == "record-url":
            remote = load_remote(client)
            print(record_url(client, remote, args.key, args.url, apply=apply, complete=not args.no_complete,
                             note=args.note), file=out)
            return 0
        if args.command == "complete-step":
            remote = load_remote(client)
            made: list[Any] = []

            def get_sources() -> Any:
                if not made:
                    made.append(sources if sources is not None
                                else asana_step_checks.GitSources(REPO_ROOT))
                return made[0]
            print(complete_step(client, remote, args.key, sources=get_sources, apply=apply,
                                approved_by=args.approved_by, legacy_obsolete=args.legacy_obsolete), file=out)
            return 0
        if args.command == "verify":
            remote = load_remote(client)
            keys = [args.key] if args.key else sorted(
                k for k in remote.by_key if PARENT_KEY_RE.fullmatch(k))
            if not keys:
                raise TrackingError("no clip or release parent tasks found in Asana")
            failed = 0
            for key in keys:
                try:
                    for line in verify_parent(client, remote, key, apply=apply):
                        print(line, file=out)
                except TrackingError as e:
                    failed += 1
                    print(str(e), file=out)
            return 1 if failed else 0
        if args.command == "status":
            remote = load_remote(client)
            _render_status(out, remote)
            return 0
    except AsanaError as e:
        print(f"asana error: {e}", file=sys.stderr)
        return 1
    except TrackingError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    raise AssertionError(args.command)


# ---- apply --only-missing-subtasks ------------------------------------------

MISSING_SUBTASK_ALLOWLIST = ("yt-h", "yt-v", YT_VERIFY)    # in template order: yt-verify is created last
EPISODE_REQUIRED_SLUGS = ("yt-v",)   # a slug that may only be added one episode at a time


def _parse_only_missing(args: argparse.Namespace) -> list[str]:
    """The allowlisted slugs in template order, or a refusal. Checked before anything is read or written."""
    wanted = (args.only_missing_subtasks or "").split(",")
    bad = [w for w in wanted if w not in MISSING_SUBTASK_ALLOWLIST]
    if bad:
        raise TrackingError(f"--only-missing-subtasks takes only {', '.join(MISSING_SUBTASK_ALLOWLIST)} "
                            f"(comma separated); refused: {', '.join(repr(b) for b in bad)}")
    given = [a for a in ONLY_MISSING_REFUSES if getattr(args, a) is not None]
    if given:
        raise TrackingError("--only-missing-subtasks changes no dates or parents; remove "
                            + ", ".join("--" + g.replace("_", "-") for g in given))
    if args.clips and not args.episode:
        raise TrackingError("--clips needs --episode")
    if not args.episode and any(w in EPISODE_REQUIRED_SLUGS for w in wanted):
        raise TrackingError(f"--only-missing-subtasks {', '.join(EPISODE_REQUIRED_SLUGS)} needs --episode N "
                            "(it adds subtasks to one episode's parents only)")
    if args.clips:
        _parse_clips(args.clips)
    return [s for s in MISSING_SUBTASK_ALLOWLIST if s in wanted]


@dataclass(frozen=True)
class MissingCreate:
    parent: RemoteTask
    task: Task


def plan_missing_subtasks(remote: Remote, slugs: Sequence[str], episode: Optional[int] = None,
                          clips: Optional[Sequence[int]] = None) -> tuple[list[MissingCreate], list[str]]:
    """Creates for the listed slugs under every open clip parent that lacks them, and a line for each parent that
    is skipped. Nothing existing is ever changed. Name and notes are the schedule-clips templates; the due date is
    the clip's yt-v sibling's, else the parent's, never a new one."""
    from scripts.podcast_lib import asana_clip_schedule as cs      # lazy: it imports this module
    gid_to_name = {gid: name for name, gid in remote.sections.items()}
    creates: list[MissingCreate] = []
    notes: list[str] = []
    for key, parent in sorted(remote.by_key.items(), key=lambda kv: kv[1].due or datetime.max.replace(tzinfo=timezone.utc)):
        m = CLIP_PARENT_RE.fullmatch(key)
        if not m:
            continue
        ep, n = int(m.group(1)), int(m.group(2))
        if (episode is not None and ep != episode) or (clips is not None and n not in clips):
            continue
        if parent.completed:
            notes.append(f"{key}: skipped (completed)")
            continue
        if gid_to_name.get(parent.section_gid or "") == "Posted":
            notes.append(f"{key}: skipped (Posted)")
            continue
        if "yt-v" not in slugs and not any(f"{key}/{y}" in remote.by_key for y in YT_SLUGS):   # yt-v starts the set
            notes.append(f"{key}: skipped (no YouTube subtask)")
            continue
        yt_v = remote.by_key.get(f"{key}/yt-v")
        due = yt_v.due if yt_v is not None and yt_v.due else parent.due
        for slug in slugs:
            ckey = f"{key}/{slug}"
            if ckey in remote.by_key:
                continue
            creates.append(MissingCreate(parent, Task(
                key=ckey, name=CLIP_BY_SLUG[slug].name.format(ep=ep, n=n, guest=""),
                notes=cs._sub_notes(ckey, None, None), due=due, spec=CLIP_BY_SLUG[slug])))
    return creates, notes


def _run_only_missing(args: argparse.Namespace, client: AsanaClient, out: TextIO, apply: bool) -> int:
    clips = _parse_clips(args.clips) if args.clips else None
    remote = load_remote(client)
    creates, notes = plan_missing_subtasks(remote, args.only_slugs, args.episode, clips)
    for line in notes:
        print(line, file=out)
    for c in creates:
        print(f"CREATE {c.task.key} under {c.parent.key} (due {_fmt_due(c.task.due)})", file=out)
    if not creates:
        print("Nothing to create: every open clip parent already has these subtasks.", file=out)
        return 0
    if not apply:
        print(f"\nDRY RUN: no writes, {len(creates)} subtask(s) planned. Re-run with --apply to create them. "
              "Each is appended to the end of its parent's subtask list (yt-h before yt-verify, so yt-verify is "
              "last unless the parent already had a yt-verify); nothing existing is updated.", file=out)
        return 0
    for c in creates:       # one POST per subtask, in plan order; never a PUT, never a parent write
        client.post(f"/tasks/{c.parent.gid}/subtasks", create_body(c.task, remote.me_gid),
                    op="create_subtask", key=c.task.key)
    print(f"\nApplied: created {len(creates)} subtask(s); nothing existing was changed.", file=out)
    return 0


def _render_status(out: TextIO, remote: Remote) -> None:
    parents = sorted((t for t in remote.by_key.values() if PARENT_KEY_RE.fullmatch(t.key) and not t.completed),
                     key=lambda t: (t.due is None, t.due or datetime.max.replace(tzinfo=timezone.utc)))
    if not parents and not remote.open_unmarked:
        print("no open tasks in the project", file=out)
        return
    for p in parents:
        subs = [s for s in remote.by_key.values() if s.parent_gid == p.gid]
        open_subs = sorted((s for s in subs if not s.completed), key=lambda s: s.key)
        print(f"{_fmt_due(p.due):<25}  {p.name}  [{len(open_subs)}/{len(subs)} subtasks open]", file=out)
        for s in open_subs:
            spec = spec_for_key(s.key)
            url = "URL recorded" if recorded_urls(s.notes) else ("URL missing" if spec and spec.needs_url else "")
            print(f"    {_fmt_due(s.due):<25}  {s.name}  {url}".rstrip(), file=out)
    for t in remote.open_unmarked:
        print(f"unmarked (no sib-key): {t.name} ({t.gid})", file=out)


if __name__ == "__main__":
    raise SystemExit(main())


# ---- due-date moves for clip tasks (top-up) -----------------------------------------------------

@dataclass(frozen=True)
class DueMove:
    key: str
    name: str
    old: Optional[datetime]
    new: datetime
    action: Optional[Action]   # None: nothing to do
    reason: str                # why nothing is done; "" when the task moves


def clip_keys_for(ep: int, n: int) -> list[str]:
    """The clip task key and its subtask keys (the ones the tracking plan creates)."""
    key = clip_parent_key(ep, n)
    return [key] + [f"{key}/{s.slug}" for s in CLIP_SUBTASKS]


def plan_due_moves(remote: Remote, new_due: dict[str, datetime]) -> list[DueMove]:
    """Due-date moves for clip tasks this tool created: keys ep<N>/clip<n> and their subtasks only. A task in
    Scheduled or Posted, or completed, is never moved (the owner approved it, or it is done). A key with no task is
    reported, never created: creating tasks is the tracking plan's job."""
    gid_to_name = {gid: name for name, gid in remote.sections.items()}
    out: list[DueMove] = []
    for key, due in sorted(new_due.items()):
        if not CLIP_KEY_RE.fullmatch(key):
            raise TrackingError(f"{key!r} is not a clip task key (ep<N>/clip<n>[/<subtask>])")
        existing = remote.by_key.get(key)
        if existing is None:
            out.append(DueMove(key, "", None, due, None, "no task in Asana for this key"))
            continue
        frozen = frozen_reason(existing, gid_to_name)
        if frozen:
            out.append(DueMove(key, existing.name, existing.due, due, None, f"not moved ({frozen})"))
            continue
        if existing.due == due:
            out.append(DueMove(key, existing.name, existing.due, due, None, "already due then"))
            continue
        kind = "parent" if "/" not in key.split("/clip", 1)[1] else "subtask"
        action = Action("update", Task(key=key, name=existing.name, notes="", due=due), kind, gid=existing.gid,
                        changes={"due_at": to_wire(due)})
        out.append(DueMove(key, existing.name, existing.due, due, action, ""))
    return out


CLIP_KEY_RE = re.compile(r"ep\d+/clip\d+(?:/[a-z0-9-]+)?")
