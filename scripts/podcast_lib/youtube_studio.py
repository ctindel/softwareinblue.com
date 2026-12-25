"""YouTube Studio browser automation: the upload path of `publish-episode-youtube`.

Drives https://studio.youtube.com with the same stealth Chromium the Spotify
pipeline uses (cloakbrowser's `launch_persistent_context`, the Playwright API;
see spotify_cloak.py). It has its OWN persistent profile, PROFILE_DIR, which
nothing else shares.

Times: a publish time without an offset means America/New_York (SHOW_ZONE).
The browser is launched in that zone too, so Studio's date and time fields are
read in the same zone. After Done the saved video is read back and its
"Scheduled for ..." text must match.

Login is a human step, done once, by hand:

    python3 -m scripts.podcast_lib.youtube_studio login

That opens a headed window at studio.youtube.com and waits while you sign in.
This module never types, fills or stores Google credentials, and it never
reads cookies or storage out of the profile. It only looks at the page URL
and at a few visible elements.

    python3 -m scripts.podcast_lib.youtube_studio check-login

is headless and read-only. Exit codes:

    0   signed in, and the channel to use (if one is set) is the one open
    75  not signed in: run the `login` command above
    76  signed in, but the channel is not chosen: the account has several
        channels and SIB_YOUTUBE_CHANNEL is not set, or it is not the channel
        Studio opened
    1   anything else (profile busy, page did not settle, bad setting)

Failures on an open page save a screenshot and a text snapshot under
SNAPSHOT_ROOT/<label>/ (0700; snapshots older than 14 days are deleted on each
run) and name the step that failed. Nothing is retried with a different selector.
Exception text is redacted before it is printed or saved.

During an upload, an announcement dialog (1 to 3 buttons, all of "Got it", "Dismiss", "No thanks",
"Not now", "Close"; no upload, draft, visibility, discard or publish word in its text) is closed and logged.
Any other dialog stops the run without a click. The upload wizard (the dialog that appears once
the file is accepted, titled with the file name) is recognised by its contents and left alone.
The file is chosen again at most once, and only when a dialog was closed and no wizard is up.
If the run stops or is interrupted after an upload has started, the message names the video
link (if the page shows one) and says to check Studio drafts before retrying.

Risk: YouTube's Terms of Service and Google's sign-in policies restrict
automated access. This drives one show's own channel, from one machine, at
human pace where it can, but the UI can change without notice and the account
can be restricted. Read the sib-youtube-publish skill before relying on it.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import unicodedata
import re
import stat
import struct
import sys
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from scripts.podcast_lib import text_limits
from scripts.podcast_lib.secrets_env import load_nonsecret_env

from scripts.podcast_lib.release.private import open_private, private_dir
from scripts.podcast_lib.release.redact import redact

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = REPO_ROOT / "scripts" / "podcast_lib" / ".env"
CONFIG_ROOT = Path.home() / ".config" / "sib-youtube"
PROFILE_DIR = CONFIG_ROOT / "profile"
SNAPSHOT_ROOT = CONFIG_ROOT / "snapshots"
SNAPSHOT_KEEP_DAYS = 14
STUDIO_URL = "https://studio.youtube.com"
LOGIN_COMMAND = "python3 -m scripts.podcast_lib.youtube_studio login"
RELEASE_CHILD_ENV = "SIB_RELEASE_CHILD"  # set by the release engine (steps._detached) for the one approved start
# "1" shows the browser window during an upload so the owner can watch. Launch mode only: never a different click.
# The release engine never passes it on (secrets_env.NOT_INHERITED).
HEADED_ENV = "SIB_YOUTUBE_HEADED"
HEADED_LOG = "[youtube] headed mode: the browser window is visible; do not click in it while the upload runs"
EXIT_NOT_SIGNED_IN = 75
EXIT_CHANNEL_CHOICE = 76

SHOW_ZONE_NAME = "America/New_York"
SHOW_ZONE = ZoneInfo(SHOW_ZONE_NAME)
BROWSER_LOCALE = "en-US"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

TITLE_MAX = 100
DESCRIPTION_MAX = text_limits.YOUTUBE_DESCRIPTION_MAX
# Thumbnail rules, from Studio's own hover text on the edit page of a Short (live 2026-12-23): "Make your thumbnail up
# to 2160 by 3840 pixels (9:16 ratio). Ensure that your thumbnail is less than 50MB. Use a JPG or PNG file format."
# Studio's 1280x720 (16:9) size for a horizontal video was not re-read live: a 16:9 image from 640 to 3840 pixels wide
# is accepted (the repo's own horizontal card is 1920x1080), anything else is refused by name.
THUMBNAIL_MAX_BYTES = 50 * 1024 * 1024
THUMBNAIL_SUFFIXES = (".png", ".jpg")
THUMBNAIL_V_MAX = (2160, 3840)  # width, height of a 9:16 thumbnail
SAVE_DEBOUNCE_S = 3  # Studio autosaves typed text after a pause; 'Saving...' may not show for a moment after typing
SAVE_GRACE_S = 30  # on a failure, how long the browser is kept open for a running save to finish
SAVE_POLL_S = 2
KEY_DELAY_MS = 40  # between key events when a token is typed (the mention check ran on typing at this speed)
THUMBNAIL_V_MIN = (360, 640)  # width, height of the smallest 9:16 thumbnail (the 16:9 minimum, turned)
THUMBNAIL_H_WIDTH = (640, 3840)  # smallest and largest width of a 16:9 thumbnail
THUMBNAIL_LIMIT_RE = re.compile(r"daily custom thumbnail limit reached", re.IGNORECASE)
# --video-root (or SIB_VIDEO_ROOT): one extra folder the master video may come from, outside the repo.
VIDEO_ROOT_ENV = "SIB_VIDEO_ROOT"
VIDEO_ROOT_SUFFIXES = (".mp4", ".mov")
VIDEO_ROOT_DENIED = ("/", "/Users", "/tmp", "/private/tmp")  # also refused by the depth rule; listed for clarity
VIDEO_ROOT_MIN_PARTS = 3  # named path components, not counting the leading /
VISIBILITIES = ("public", "unlisted", "private")
CHANNEL_ID_RE = re.compile(r"UC[A-Za-z0-9_-]{22}")
VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")
LINK_ID_RE = re.compile(r"(?:youtu\.be/|youtube\.com/(?:watch\?(?:[^\s#]*&)?v=|video/|shorts/))([A-Za-z0-9_-]{11})")
SIGN_IN_HOSTS = frozenset({"accounts.google.com", "accounts.youtube.com"})
# "Scheduled for Dec 8, 2026 at 7:00 AM" (Studio's wording on the edit page is unverified; the match is the check).
# Tolerant of the other layouts it may use: a line break after "Scheduled", "Dec 8, 2026, 7:00 AM", a narrow no-break
# space before AM/PM (\s covers it). A date or time in any other shape does not match, and that is a failure.
SCHEDULE_RE = re.compile(r"Scheduled(?:\s+for)?[:\s]+([A-Za-z]{3})\s+(\d{1,2}),\s*(\d{4}),?\s+(?:at\s+)?"
                         r"(1[0-2]|0?[1-9]):([0-5]\d)\s*(AM|PM)", re.IGNORECASE)
DRAFT_TEXT_RE = re.compile(r"this video is in a draft state", re.IGNORECASE)  # the edit page's banner (live 2026-12-23)
SAVED_AS_PRIVATE_RE = re.compile(r"\bsaved as private\b", re.IGNORECASE)  # the Edit draft dialog's mark (live)
SCHEDULED_WORD_RE = re.compile(r"\bscheduled\b", re.IGNORECASE)
# A scheduled video's edit page shows only "Visibility\nScheduled" in the sidebar, with no date or time (live
# 2026-12-23, video yH0cFRw0Y-M); the date is in its Content-list row and the exact time only in the Visibility dialog.
SIDEBAR_SCHEDULED_RE = re.compile(r"Visibility\s*\n\s*Scheduled\b", re.IGNORECASE)
LIST_DATE_RE = re.compile(r"\b([A-Za-z]{3}) (\d{1,2}), (\d{4})\b")
ROW_NOT_SCHEDULED_RE = re.compile(r"\b(?:public|unlisted|private|draft)\b", re.IGNORECASE)
THUMBNAIL_LABEL_TIMEOUT_S = 60  # 'Uploaded thumbnail' renders a moment after the page loads (live 2026-12-23)
THUMBNAIL_PROPAGATION_S = 120  # sync-thumbnails: how long a saved replacement may take to show as a new header image v=
THUMBNAIL_PROPAGATION_POLL_S = 15
ROW_READBACK_TIMEOUT_S = 60  # the scheduled video's Content-list row may lag the edit page
ROW_READBACK_POLL_S = 10
ROW_READBACK_MIN_PASSES = 3  # a pass is a full reload of the lists; a slow walk must not use up the wait in one pass
ZONE_NOTE_RE = re.compile(r"\(GMT([+-]\d{4})\)")  # "Default set to local time zone (GMT-0500)" (live)
# The dialog Studio shows after Schedule (live 2026-12-23): heading "Video scheduled", text "Your video will be set to
# public on December 28, 2026 at 9:00 AM", a header and a footer Close button. The Visibility dialog stays in the DOM
# behind it with Back and Schedule greyed out.
SCHEDULED_HEADING = "video scheduled"
SCHEDULED_AT_RE = re.compile(r"will be set to public on\s+([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4})\s+at\s+"
                             r"(1[0-2]|0?[1-9]):([0-5]\d)\s*(AM|PM)(?![A-Za-z])", re.IGNORECASE)
SCHEDULED_CLOSE_TIMEOUT_S = 10
SCHEDULED_CLOSE_BUTTONS = ("close", "done")  # the only buttons pressed on it: never schedule, publish or save
FULL_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December")
VISIBILITY_RE = re.compile(r"Visibility\s*\n\s*(Private|Unlisted|Public)\b", re.IGNORECASE)

SETTLE_TIMEOUT_S = 60
UI_TIMEOUT_S = 120
UPLOAD_TIMEOUT_S = 2 * 3600  # Studio's checks on a long video can take a long time; the release step caps at 3 h
LOGIN_TIMEOUT_S = 15 * 60
POLL_S = 15
# The Edit draft dialog opens before it has rendered (live 2026-12-23: blank panel, progress bar, empty tab list, Next
# disabled), so the lookups that follow wait this long, polling this often, for what they need to exist.
DIALOG_LOAD_TIMEOUT_S = 60
DIALOG_POLL_S = 1
LIST_TIMEOUT_S = 60  # resume: the Content list must show its rows within this
LIST_POLL_S = 2
ID_LOOKUP_TIMEOUT_S = 120  # after Finish: how long the new video's row may take to show in the Content list
ID_LOOKUP_POLL_S = 10
UDVID_RE = re.compile(r"[?&]udvid=([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])")  # the 'Edit draft' link carries the new id
CONTENT_TABS = ("upload", "short")  # the Content list's Videos tab and Shorts tab (URL segments; live-verified 2026-12-22)
NEXT_RETRY_S = 20  # a Next click that changed nothing for this long is repeated (while the footer range is unchanged)
NEXT_RETRIES = 2
PAGE_RANGE_RE = re.compile(r"(\d+)\s*[\u2013-]\s*(\d+)\s+of\s+(?:about\s+)?\d+")  # the footer: "31\u201360 of about 214"
MAX_LIST_PAGES = 100  # the title lookup gives up (a failure) after this many Content-list pages
PROGRESS_EVERY_S = 60
FORM_SLICE_S = 5  # the details-form wait looks for announcement dialogs this often
FILE_RECHECK_S = 10  # a dialog was closed and the form is still missing this long after the file: choose it once more

# ---------------------------------------------------------------------------
# Dialogs over the upload. Text is compared folded (_fold). A dialog is closed only if it is a STRICT announcement
# (_announcement_button). The upload itself is never closed and never an error (_is_upload_dialog): the Upload
# dialog, the wizard titled with the file name, and any progress, complete, discard or publish dialog.
# ---------------------------------------------------------------------------
INTERSTITIAL_BUTTONS = ("got it", "dismiss", "no thanks", "not now", "close")  # folded names
MAX_BUTTONS_IN_ANNOUNCEMENT = 3
MAX_DISMISSALS_PER_CHECK = 3
UPLOAD_HEADING = "upload videos"  # folded
# A word here, in an announcement's text, means it is about the upload, a draft, visibility, a discard, a publish
# or a terms notice. Such a dialog is never closed; it stops the run.
ANNOUNCEMENT_BLOCK_WORDS = (
    "upload", "uploading", "uploaded", "video", "videos", "draft", "drafts", "visibility", "public", "private",
    "unlisted", "publish", "published", "schedule", "scheduled", "discard", "cancel", "remove", "leave", "delete",
    "replace", "abort", "save", "saved", "done", "confirm", "copyright", "terms", "processing", "checks", "complete",
    "progress", "file", "thumbnail", "details", "next")
ANNOUNCEMENT_BLOCK_RE = re.compile(r"\b(?:" + "|".join(ANNOUNCEMENT_BLOCK_WORDS) + r")\b|\.(?:mp4|mov|mkv|webm)\b")
# Cues that the upload itself is on the page (folded text). Any one of them makes a dialog the upload.
UPLOAD_WIZARD_TEXT_RE = re.compile(
    r"\b(?:uploading|saving\.\.\.|upload complete|checks complete|processing)\b|youtu\.be/")
DIALOG_PERCENT_RE = re.compile(r"\b\d{1,3}(?:\.\d+)?\s?%")  # a progress percent inside a dialog
BODY_PROGRESS_RE = re.compile(r"\b\d{1,3}\s?% \.\.\.")  # the footer's "3% ... 4 minutes left" (not a dashboard 4.8%)
STEPPER_RE = re.compile(r"\b(?:details|video elements|checks|visibility)\b")  # 2+ labels = the stepper
UPLOAD_WIZARD_BUTTON_TEXT = ("select from video", "upload file")  # with a visible 'Next', these mark the wizard
UPLOAD_WARNING = ("an upload may be in progress or half-created in Studio (video link {link}); "
                  "check Studio drafts before retrying")

# Module-level indirections so tests can replace the browser and the clock.
_launch: Optional[Callable[..., Any]] = None  # None means cloakbrowser (imported lazily)
_sleep: Callable[[float], None] = time.sleep
_now: Callable[[], float] = time.monotonic


# ---------------------------------------------------------------------------
# Selectors. ONE place to fix a label change. Each entry is one lookup, by ARIA
# role and accessible name (a case-insensitive regex). "file_input" is the only
# CSS: a file input has no role. A missing element is a failure with a
# screenshot, never a cue to try a different selector.
#
# These labels were written from memory of Studio's English UI in 2026-12; the ones
# noted `Live` were read from a real page, the others are still unchecked.
# ---------------------------------------------------------------------------

LANGUAGE_BOX_HEADING = r"^\s*title (?:and|&) description language"

SELECTORS: dict[str, tuple[str, str]] = {
    "create_button": ("button", r"^create$"),  # top bar; also the signed-in marker
    "upload_menu_item": ("menuitem", r"^upload videos$"),  # Create menu
    "upload_dialog": ("dialog", r"."),  # every share link is looked up inside this dialog
    "file_input": ("css", "input[type=file]"),  # the upload dialog's file input (no ARIA role)
    "title_box": ("textbox", r"title"),  # "Add a title that describes your video"
    "description_box": ("textbox", r"description|tell viewers"),
    # Live (2026-12-23), the edit page's thumbnail section: `Upload file`, `Auto-generated thumbnail N Select from
    # video`, `Get suggestions`; once a custom thumbnail is SAVED: `Uploaded thumbnail` and `Options` (no `Upload file`).
    # Between the chosen file and Save the section shows the new image, `Undo changes` and `Save` are enabled and the
    # label `Uploaded thumbnail` is NOT there (9th test): the label is the proof after Save, never before. The
    # anchored name cannot match another upload control; the driver also requires exactly one match (_unique).
    "thumbnail_button": ("button", r"^upload file$"),  # opens a file chooser
    "thumbnail_uploaded": ("button", r"^uploaded thumbnail$"),  # the section after a custom thumbnail is set
    # Live (2026-12-24, sync-thumbnails): hovering the `Uploaded thumbnail` tile shows an `Options` icon button; its menu
    # has the item `Change`, which opens a file chooser. The new image is a preview until the edit page's Save.
    "thumbnail_change": ("menuitem", r"^\s*change\s*$"),
    "not_made_for_kids": ("radio", r"no, it.?s not made for kids"),
    # Live (2026-12-23), read from the draft's edit page: the button's TEXT is "Show more" but its aria-label, which is
    # its accessible name, is "Show advanced settings" (`<button aria-label="Show advanced settings">Show more`).
    # Playwright matches the accessible name, so "^show more$" found 0 elements while the button was on screen.
    "show_more": ("button", r"^show advanced settings$"),  # Details step: reveals the advanced fields (language, ...)
    # Live (2026-12-23, the edit page with the advanced section open): the language fields are NOT comboboxes. Each is
    # <ytcp-dropdown-trigger role="button"> wrapping <div role="button">, so a role lookup finds TWO elements per field
    # (and a combobox lookup none). Its text is the heading, then the shown value ("Select" while unset):
    # "Title and description language\nSelect". "Video language" is the field next to it and must not match. The
    # upload dialog uses the same component (inferred, not observed). Kind "dropdown_trigger": the trigger element
    # itself, found by its heading text. Options are by exact label.
    "language_box": ("dropdown_trigger", LANGUAGE_BOX_HEADING),
    "category_box": ("combobox", r"^category"),  # under Show more (clips only); UNVERIFIED, skipped loudly if absent
    # Live (2026-12-24/25, the edit page with the advanced section open): the stored category is
    # <ytcp-form-select id="category"> whose text is the label ("Science & Technology"); the upload dialog has no box.
    "category_stored": ("css", "ytcp-form-select#category"),
    # The Content list's paginator (title lookup). Live (2026-12-22): ytcp-icon-button named "Navigate to the next page",
    # below the first screen (the list is ~2800 px tall), next to "...first page", "...previous page", "...last page".
    # The alternatives also take "Go to next page" / "Next page"; "Next" alone (the wizard's button) is not matched.
    "next_page": ("button", r"^(?:navigate to the|navigate to|go to the|go to)?\s*next page$"),
    "next_button": ("button", r"^next$"),
    "visibility_private": ("radio", r"^private$"),
    "visibility_unlisted": ("radio", r"^unlisted$"),
    "visibility_public": ("radio", r"^public$"),
    "visibility_schedule": ("radio", r"^schedule$"),
    "schedule_date": ("textbox", r"^date"),  # UNVERIFIED and used only by the episode resume(); see schedule_* below
    "schedule_time": ("combobox", r"^time"),
    # Live (2026-12-23), the Visibility step of a draft's `Edit draft` dialog. There is NO Schedule radio: the dialog
    # opens with the Save or publish radios (Private / Unlisted / Public, PUBLIC SELECTED BY DEFAULT) and, below them,
    # a collapsed `Schedule` section with a `Click to expand` button (the only one while Save or publish is open).
    # Expanding it folds the radios away and shows `Schedule as public`: the date is a picker button (`Dec 24, 2026`,
    # an outer ytcp-text-dropdown-trigger#datepicker-trigger wrapping an inner button of the same name, so a role
    # lookup finds two), the time is a plain text input in #time-of-day-container (`12:00 AM`, the space is U+202F),
    # then a `Time zone` button and the note `Default set to local time zone (GMT-0500)`. The picker is a nested dialog
    # `Select date` with a textbox `Enter date`. The final button is `Schedule` (it is `Publish` while the section is
    # collapsed, which goes live at once, so only an exact `Schedule` is ever pressed).
    "edit_draft_button": ("button", r"^edit draft$"),  # the edit page of a draft; opens the upload wizard
    "visibility_tab": ("tab", r"^visibility$"),
    "schedule_expander": ("button", r"^click to expand$"),
    "schedule_date_trigger": ("css", "ytcp-datetime-picker #datepicker-trigger"),
    "schedule_date_input": ("textbox", r"^enter date$"),
    "schedule_time_input": ("css", "#time-of-day-container input"),
    "schedule_zone": ("button", r"^default set to local time zone \(gmt[+-]\d{4}\)$"),
    "schedule_button": ("button", r"^schedule$"),
    "final_button": ("button", r"^(done|publish|save|schedule)$"),  # last button of the dialog
    "edit_save": ("button", r"^save$"),  # the edit page's Save (resume mode); not a publish
    "video_link": ("link", r"youtu\.be\/|youtube\.com\/(watch|video|shorts)"),  # "Video link", inside upload_dialog; \/ not /: a raw slash ends Playwright's regex literal
    # inside upload_dialog: its href has udvid=<the new video's id>. UNVERIFIED selector (seen in earlier live runs only)
    "edit_draft_link": ("link", r"edit draft"),
    "channel_chooser": ("heading", r"choose a channel|select a channel|channel chooser"),
}


# Studio's option label for each language tag the metadata may carry. Explicit and small on purpose: a tag that is
# not here stops the run (studio_language_label), it is never guessed. The labels are UNVERIFIED against a live page.
STUDIO_LANGUAGE_LABELS: dict[str, str] = {
    "en-US": "English (United States)",
    "en-GB": "English (United Kingdom)",
    "en": "English",
}


class SpecError(ValueError):
    """The upload cannot be done as asked. Nothing was opened."""


class NotSignedIn(Exception):
    """The profile is not signed in to YouTube Studio. Nothing was uploaded."""


class ChannelChoice(Exception):
    """Studio needs a channel chosen (several channels, or the wrong one). Nothing was uploaded."""


class TitleExists(Exception):
    """A video with exactly this title is already on the channel. Nothing was uploaded."""

    def __init__(self, title: str, video_ids: list[str]) -> None:
        self.title = title
        self.video_ids = video_ids
        super().__init__(f"the channel already has a video titled {title!r} (video id {', '.join(video_ids)})")


class StudioError(Exception):
    """A step on the page did not do what it should. `snapshot` is the folder with the evidence.

    `upload_started` is False only when it is known that no file was given to the browser, so nothing can exist in
    Studio. Any error that does not say so counts as started: unknown is the safe state."""

    upload_started = True

    def __init__(self, step: str, detail: str, snapshot: Optional[Path] = None) -> None:
        self.step = step
        self.detail = redact(detail)
        self.snapshot = snapshot
        where = f" Snapshot: {snapshot}" if snapshot else ""
        super().__init__(f"YouTube Studio step '{step}' failed: {self.detail}.{where}")


@dataclass(frozen=True)
class UploadSpec:
    episode: int
    video: Path
    thumbnail: Path
    title: str
    description: str
    visibility: str  # public | unlisted | private
    publish_at: Optional[datetime]  # aware, in SHOW_ZONE; None to publish now
    channel: Optional[str]  # channel id (UC...), or None for the account's default channel
    video_root: Optional[Path] = None  # --video-root: the one extra folder the video may come from
    language: Optional[str] = "en-US"  # the metadata's youtube language tag; None: none resolved, the step is skipped
    # Clip uploads (upload-clip). All default to the episode behaviour.
    clip_roots: tuple[Path, ...] = ()  # approved clip roots (approved_clip_roots): a clip file may come from one
    category: Optional[str] = None  # Studio's category label (under Show more); None leaves it alone
    on_video_id: Optional[Callable[[str], None]] = None  # called with the id the moment it is read, before the read-back
    refuse_if_title_exists: bool = False  # list the channel's videos first; an exact title match raises TitleExists
    video_sha256: Optional[str] = None  # the expected content hash; checked again just before the file is chosen
    title_tabs: tuple[str, ...] = CONTENT_TABS  # which Content tabs the title check and the id lookup read; a clip reads the tabs its orientation and length can be on
    # Ids that may share the title: the same clip's OTHER orientation, registered in the ledger or known-videos.json.
    # A V and an H of one clip share one title on purpose; any other same-title row is still a duplicate.
    title_ok_video_ids: frozenset[str] = frozenset()


@dataclass(frozen=True)
class UploadResult:
    video_id: str  # returned only after the saved video was read back on its Studio page
    skipped: tuple[str, ...] = ()  # optional steps the page did not offer (reported, never guessed), e.g. "category"


# ---------------------------------------------------------------------------
# Pure helpers (no browser)
# ---------------------------------------------------------------------------

def studio_language_label(tag: str) -> str:
    """Studio's option label for a language tag, or SpecError naming the tag. Never a guess."""
    label = STUDIO_LANGUAGE_LABELS.get(tag) if isinstance(tag, str) else None
    if label is None:
        raise SpecError(f"language tag {tag!r} has no known Studio option label; add it to STUDIO_LANGUAGE_LABELS "
                        f"(known: {', '.join(sorted(STUDIO_LANGUAGE_LABELS))})")
    return label


def parse_publish_at(value: str) -> datetime:
    """An ISO time as an aware datetime in SHOW_ZONE. Naive means SHOW_ZONE; an offset is converted to it."""
    when = datetime.fromisoformat(value.strip())
    if when.tzinfo is None:
        return eastern_wall(when)
    return when.astimezone(SHOW_ZONE)


def eastern_wall(naive: datetime) -> datetime:
    """A wall-clock time in SHOW_ZONE as an aware datetime. A time that does not exist (the spring DST gap) or happens
    twice (the fall fold) is a SpecError: pass an explicit offset to mean one of them."""
    first = naive.replace(tzinfo=SHOW_ZONE, fold=0)
    second = naive.replace(tzinfo=SHOW_ZONE, fold=1)
    if first.utcoffset() != second.utcoffset():
        # both folds differ: in a gap fold=0 and fold=1 round-trip to different wall times; in a fold they do not
        if first.astimezone(timezone.utc).astimezone(SHOW_ZONE).replace(tzinfo=None) != naive:
            raise SpecError(f"{naive:%Y-%m-%d %H:%M} does not exist in {SHOW_ZONE_NAME} (the clocks skip it)")
        raise SpecError(f"{naive:%Y-%m-%d %H:%M} is ambiguous in {SHOW_ZONE_NAME} (the clocks repeat it); "
                        f"give an explicit UTC offset")
    return first


def _current_uid() -> int:
    return os.getuid()


def video_root_from_env() -> Optional[str]:
    """SIB_VIDEO_ROOT as given, or None. Used only when --video-root is not passed (the option wins)."""
    return os.environ.get(VIDEO_ROOT_ENV, "").strip() or None


def _same_file(a: Path, b: Path) -> bool:
    """True when a and b are one object on disk (the same device and inode). Unlike comparing strings, this sees
    APFS case aliases and the /System/Volumes/Data firmlink spellings of a folder. False when either is missing."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _within_by_identity(inner: Path, outer: Path) -> bool:
    """inner is outer or lies under it: some ancestor-or-self of inner is the same object as outer."""
    return any(_same_file(q, outer) for q in [inner, *inner.parents])


def _within_by_string(inner: Path, outer: Path) -> bool:
    """The second layer: the same test on the resolved path strings."""
    return os.path.commonpath([str(inner), str(outer)]) == str(outer)


def _depth(real: Path) -> int:
    """Named components of a resolved path, not counting the leading /. The data-volume firmlink prefix is not counted
    (/System/Volumes/Data/Users is as shallow as /Users; the identity checks catch the aliases themselves)."""
    parts = real.parts
    if parts[1:4] == ("System", "Volumes", "Data"):
        parts = ("/", *parts[4:])
    return len(parts) - 1


def check_video_root(raw: str, repo: Optional[Path] = None) -> Path:
    """Validate the one extra root a master video may come from. Returns its real path.

    Refused: a relative path, a path with '..', a missing path, a non-directory, a symlink (the path given), a
    folder not owned by the current user, `/`, the home directory, the denied system folders, or fewer than
    VIDEO_ROOT_MIN_PARTS named components (so /Users/x is refused and /Users/x/Documents is not). Those folder
    rules compare by identity (device and inode), so a case alias or a /System/Volumes/Data spelling is the same
    folder. Also refused: a folder that is the repo or contains it (the repo, its parent, ~/src), a folder inside
    the repo other than the repo's episodes/ folder (which needs no option), and a folder that group or others can
    write (any group- or world-writable mode; owner-only such as 0o755 or 0o700 is fine). `repo` defaults to REPO_ROOT.
    """
    p = Path(raw)
    if not p.is_absolute():
        raise SpecError(f"video root must be an absolute path: {raw!r}")
    if ".." in p.parts:
        raise SpecError(f"video root must not contain '..': {raw!r}")
    if p.is_symlink():
        raise SpecError(f"video root must not be a symlink: {p}")
    if not p.is_dir():
        raise SpecError(f"video root is not an existing directory: {p}")
    real = p.resolve()
    st = real.stat()
    home = Path.home()
    if str(real) in VIDEO_ROOT_DENIED or any(_same_file(real, Path(d)) for d in VIDEO_ROOT_DENIED):
        raise SpecError(f"video root {real} is not allowed")
    if _same_file(real, home) or real == home.resolve():
        raise SpecError(f"video root is the home directory, which is not allowed: {real}")
    if _depth(real) < VIDEO_ROOT_MIN_PARTS:
        raise SpecError(f"video root {real} is too shallow: it needs at least {VIDEO_ROOT_MIN_PARTS} path components")
    if st.st_uid != _current_uid():
        raise SpecError(f"video root {real} is not owned by the current user")
    repo_real = (REPO_ROOT if repo is None else repo).resolve()
    if _within_by_identity(repo_real, real) or _within_by_string(repo_real, real):
        raise SpecError(f"video root {real} is or contains the repo {repo_real}: not allowed")
    if _within_by_identity(real, repo_real) or _within_by_string(real, repo_real):
        if not _same_file(real, repo_real / "episodes"):
            raise SpecError(f"video root {real} is inside the repo {repo_real}: not allowed (the repo's episodes/ "
                            "folder needs no option; any other folder inside the repo is refused)")
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise SpecError(f"video root {real} is writable by its group or by others (mode {stat.S_IMODE(st.st_mode):o}); "
                        "make it owner-only, for example chmod 755")
    return real


def _check_no_symlink_below(video: Path, base: Path, arg: str) -> None:
    """Walk the video's path from the root (as the user spelled it) down to the file. Refuse a symlink at ANY component
    between them, and any '..' that climbs out of the root. Nothing is followed: each component is lstat'ed first."""
    given = arg if os.path.isabs(arg) else os.path.join(os.getcwd(), arg)
    base_s = str(base)
    if not given.startswith(base_s + os.sep):
        raise SpecError(f"video must be under --video-root: the path given ({arg}) is not spelled under it")
    cur = base
    for part in Path(given[len(base_s) + 1:]).parts:
        cur = cur.parent if part == ".." else cur / part
        if cur != base and base not in cur.parents:
            raise SpecError(f"video must be under --video-root: the path given ({arg}) leaves it")
        try:
            mode = os.lstat(cur).st_mode
        except FileNotFoundError:
            raise SpecError(f"video is not a file: {arg}") from None
        if stat.S_ISLNK(mode):
            raise SpecError(f"video path goes through a symlink below --video-root: {arg}; give the real path")


def _check_video_in_root(video: Path, root: Path, base: Path) -> Path:
    """A master video inside the --video-root: .mp4 or .mov, 'Final' in the name, a regular file, no symlink at any
    component below the root, and inside the root by identity and by resolved string. Returns the resolved path."""
    arg = str(video)
    if video.suffix.lower() not in VIDEO_ROOT_SUFFIXES:
        raise SpecError(f"video must be an .mp4 or .mov file: {video.name}")
    if "final" not in video.name.lower():
        raise SpecError(f"video name must contain 'Final' (the master video rule): {video.name}")
    _check_no_symlink_below(video, base, arg)
    real = video.resolve()
    if not real.is_file():
        raise SpecError(f"video is not a file: {arg}")
    if not _within_by_identity(real, root) or not _within_by_string(real, root) or real == root:
        raise SpecError(f"video must be under --video-root: the path given ({arg}) leaves it")
    return real


def _in_episodes(video: Path) -> bool:
    episodes = (REPO_ROOT / "episodes").resolve()
    return _within_by_identity(video.resolve(), episodes) or _within_by_string(video.resolve(), episodes)


def _check_video_path(video: Path, video_root: Optional[Path] = None, base: Optional[Path] = None) -> Path:
    """An .mp4 that is a regular file under episodes/, reached with no symlink in any component. Returns the resolved
    path.

    With video_root (already checked by check_video_root) and base (the root as spelled), a video outside episodes/
    may come from that root instead.
    """
    arg = str(video)
    episodes = (REPO_ROOT / "episodes").resolve()
    in_episodes = _within_by_identity(video.resolve(), episodes) or _within_by_string(video.resolve(), episodes)
    if video_root is not None and not in_episodes:
        return _check_video_in_root(video, video_root, base)
    if video.suffix.lower() != ".mp4":
        raise SpecError(f"video must be an .mp4 file: {video.name}")
    real = video.resolve()
    if os.path.abspath(video) != str(real):
        raise SpecError(f"video path goes through a symlink; give the real path: {arg}")
    if not real.is_file():
        raise SpecError(f"video is not a file: {arg}")
    if not in_episodes:
        raise SpecError(f"video must be under the repo's episodes/ folder (or --video-root): {arg}")
    return real


# ---------------------------------------------------------------------------
# Clip files: an explicit allowlist of roots, no symlink at any component, a regular video file of sane size.
# ---------------------------------------------------------------------------

CLIP_ROOTS_ENV = "SIB_CLIP_ROOTS"  # colon-separated absolute folders: the only source of approved clip roots
CLIP_SUFFIXES = (".mp4", ".m4v", ".mov")
CLIP_MIN_BYTES = 1024 * 1024
CLIP_MAX_BYTES = 2 * 1024 ** 3


def check_clip_root(raw: str) -> Path:
    """One approved clip root: absolute, no '..', not a symlink, an existing directory, deep enough, not the home
    directory. Ownership and mode are not required (a NAS mount has its own). Returns the real path."""
    p = Path(raw)
    if not p.is_absolute():
        raise SpecError(f"clip root must be an absolute path: {raw!r}")
    if ".." in p.parts:
        raise SpecError(f"clip root must not contain '..': {raw!r}")
    if p.is_symlink():
        raise SpecError(f"clip root must not be a symlink: {p}")
    if not p.is_dir():
        raise SpecError(f"clip root is not an existing directory: {p}")
    real = p.resolve()
    if str(real) in VIDEO_ROOT_DENIED or any(_same_file(real, Path(d)) for d in VIDEO_ROOT_DENIED):
        raise SpecError(f"clip root {real} is not allowed")
    if _same_file(real, Path.home()):
        raise SpecError(f"clip root is the home directory, which is not allowed: {real}")
    if _depth(real) < VIDEO_ROOT_MIN_PARTS:
        raise SpecError(f"clip root {real} is too shallow: it needs at least {VIDEO_ROOT_MIN_PARTS} path components")
    return real


def approved_clip_roots(environ: Optional[Mapping[str, str]] = None) -> list[Path]:
    """The allowlist: SIB_CLIP_ROOTS only (each folder must be valid, else SpecError). Unset means no root, so every
    clip file is refused; no folder is built into the repo."""
    env = os.environ if environ is None else environ
    configured = env.get(CLIP_ROOTS_ENV, "").strip()
    return [check_clip_root(part) for part in configured.split(":") if part.strip()]


def check_clip_file(video: Path, roots: Any) -> Path:
    """A clip file under one of the approved roots. Returns the resolved path.

    Refused: a relative path or '..', an extension other than .mp4, .m4v or .mov, a symlink at any component below the
    root (nothing is followed), anything that is not a regular file, a size outside CLIP_MIN_BYTES..CLIP_MAX_BYTES,
    and a path that does not lie under a root by identity and by resolved string.
    """
    roots = [Path(r) for r in roots]
    if not roots:
        raise SpecError("no approved clip root is available (set SIB_CLIP_ROOTS to the folder holding the Episode<N> clip "
                        "folders: a line in scripts/podcast_lib/.env, or export SIB_CLIP_ROOTS=/path/to/Software_in_Blue)")
    video = Path(video)
    if not video.is_absolute():
        raise SpecError(f"clip file must be an absolute path: {video}")
    if ".." in video.parts:
        raise SpecError(f"clip file must not contain '..': {video}")
    if video.suffix.lower() not in CLIP_SUFFIXES:
        raise SpecError(f"clip file must be an .mp4, .m4v or .mov file: {video.name}")
    base = next((r for r in roots if str(video).startswith(str(r) + os.sep)), None)
    if base is None:  # spelled under a root, as the plan builds it (root/Episode<N>/<name>); aliases are not guessed
        raise SpecError(f"clip file is not under an approved clip root ({', '.join(map(str, roots))}): {video}")
    cur = base
    for part in video.relative_to(base).parts:
        cur = cur / part
        try:
            mode = os.lstat(cur).st_mode
        except FileNotFoundError:
            raise SpecError(f"clip file is not a regular file (missing): {video}") from None
        if stat.S_ISLNK(mode):
            raise SpecError(f"clip file path goes through a symlink: {cur}")
    st = os.lstat(video)
    if not stat.S_ISREG(st.st_mode):
        raise SpecError(f"clip file is not a regular file: {video}")
    real = video.resolve()
    if not _within_by_identity(real, base.resolve()) or not _within_by_string(real, base.resolve()):
        raise SpecError(f"clip file is not under an approved clip root: {video}")
    if st.st_size < CLIP_MIN_BYTES:
        raise SpecError(f"clip file is {st.st_size:,} bytes, smaller than {CLIP_MIN_BYTES:,}: {video.name}")
    if st.st_size > CLIP_MAX_BYTES:
        raise SpecError(f"clip file is {st.st_size:,} bytes, larger than {CLIP_MAX_BYTES:,}: {video.name}")
    return real


@dataclass(frozen=True)
class CheckedVideo:
    """The master video as validate() checked it: the resolved path the upload is given, and the file identity then."""
    path: Path
    dev: int
    ino: int
    size: int
    sha256: Optional[str] = None  # when set, the content is hashed again just before the browser gets the path


def _checked(path: Path) -> CheckedVideo:
    st = os.lstat(path)
    return CheckedVideo(path, st.st_dev, st.st_ino, st.st_size)


def recheck_video(checked: CheckedVideo) -> None:
    """Refuse the upload if the file at the checked path is no longer the one that was checked.

    Called immediately before the path is handed to the browser. The check compares device, inode and size (not the
    content), and it cannot close the gap between this call and the browser opening the file: that window is bounded
    and documented, and the owner-only root is what limits who could use it.
    """
    try:
        st = os.lstat(checked.path)
    except OSError:
        raise StudioError("recheck-video", "the master video is gone; nothing was uploaded") from None
    if not stat.S_ISREG(st.st_mode) or (st.st_dev, st.st_ino, st.st_size) != (checked.dev, checked.ino, checked.size):
        raise StudioError("recheck-video", "the master video changed after it was checked; nothing was uploaded. "
                                           "Run the plan again")
    if checked.sha256 is not None:
        _rehash(checked)


def _rehash(checked: CheckedVideo) -> None:
    """Hash the clip through ONE descriptor opened with O_NOFOLLOW, and compare that descriptor's identity (device,
    inode, size, regular file) with the checked one before and after hashing. A swap of the path during the hash is
    caught; the browser's own later read of the path cannot be closed from here (the owner-controlled clip root is what
    limits that window)."""
    def same(fd: int) -> bool:
        st = os.fstat(fd)
        return stat.S_ISREG(st.st_mode) and (st.st_dev, st.st_ino, st.st_size) == (checked.dev, checked.ino, checked.size)

    try:
        fd = os.open(checked.path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        raise StudioError("recheck-video", "the clip file could not be opened without following a symlink; nothing "
                                           "was uploaded") from None
    try:
        if not same(fd):
            raise StudioError("recheck-video", "the clip file changed after it was checked; nothing was uploaded")
        digest = hashlib.sha256()
        with os.fdopen(os.dup(fd), "rb") as fh:
            for block in iter(lambda: fh.read(8 * 1024 * 1024), b""):
                digest.update(block)
        if not same(fd):
            raise StudioError("recheck-video", "the clip file changed while it was being hashed; nothing was uploaded")
    finally:
        os.close(fd)
    if digest.hexdigest() != checked.sha256:
        raise StudioError("recheck-video", "the clip file's sha256 changed after it was checked; nothing was uploaded")


def image_size(path: Path) -> Optional[tuple[int, int]]:
    """(width, height) of a PNG or JPEG from its header, or None if the header cannot be read. No image library."""
    with open(path, "rb") as fh:
        head = fh.read(1 << 20)
    if head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
        if len(head) < 24:  # cut off inside the width/height fields
            return None
        w, h = struct.unpack(">II", head[16:24])
        return w, h
    if head[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(head):
            if head[i] != 0xFF:
                return None
            marker = head[i + 1]
            if marker == 0xFF:
                i += 1
            elif marker in (0x01, *range(0xD0, 0xD9)):  # standalone markers
                i += 2
            elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # a start-of-frame header
                h, w = struct.unpack(">HH", head[i + 5:i + 9])
                return w, h
            else:
                i += 2 + struct.unpack(">H", head[i + 2:i + 4])[0]
    return None


def thumbnail_shape_problem(size: Optional[tuple[int, int]]) -> Optional[str]:
    """None if the pixel size fits Studio's rules (see THUMBNAIL_*), else what is wrong."""
    if size is None or min(size) <= 0:
        return "could not read the thumbnail's pixel size from its header"
    w, h = size
    if abs(w * 16 - h * 9) <= 16:  # 9:16, to the pixel
        if w > THUMBNAIL_V_MAX[0] or h > THUMBNAIL_V_MAX[1]:
            return f"thumbnail is {w}x{h}; the largest 9:16 thumbnail is {THUMBNAIL_V_MAX[0]}x{THUMBNAIL_V_MAX[1]}"
        if w < THUMBNAIL_V_MIN[0] or h < THUMBNAIL_V_MIN[1]:  # the 16-unit tolerance alone lets 1x1 through
            return f"thumbnail is {w}x{h}; a 9:16 thumbnail must be at least {THUMBNAIL_V_MIN[0]}x{THUMBNAIL_V_MIN[1]}"
        return None
    if abs(w * 9 - h * 16) <= 16:  # 16:9
        lo, hi = THUMBNAIL_H_WIDTH
        if not lo <= w <= hi:
            return f"thumbnail is {w}x{h}; a 16:9 thumbnail must be {lo} to {hi} pixels wide"
        return None
    return f"thumbnail is {w}x{h}; Studio wants 9:16 or 16:9"


def _check_plan(title: str, description: str, thumbnail: Path, visibility: str,
                publish_at: Optional[datetime]) -> None:
    """The checks an upload and a resume share, on the plan itself (no browser, no file)."""
    if thumbnail.is_symlink() or not thumbnail.is_file():
        raise SpecError(f"thumbnail not found or a symlink: {thumbnail}")
    if thumbnail.suffix.lower() not in THUMBNAIL_SUFFIXES:
        raise SpecError(f"thumbnail must be a .png or .jpg file: {thumbnail.name}")
    size = thumbnail.stat().st_size
    if size > THUMBNAIL_MAX_BYTES:
        raise SpecError(f"thumbnail is {size:,} bytes; Studio allows under 50 MB")
    if (shape := thumbnail_shape_problem(image_size(thumbnail))):
        raise SpecError(shape)
    if not title.strip() or len(title) > TITLE_MAX:
        raise SpecError(f"title must be 1 to {TITLE_MAX} characters (got {len(title)})")
    if (problem := text_limits.description_problem(description)):  # UTF-16 units and UTF-8 bytes, as the renderer
        raise SpecError(problem)
    if visibility not in VISIBILITIES:
        raise SpecError(f"visibility {visibility!r} must be one of {', '.join(VISIBILITIES)}")
    if publish_at is not None:
        if publish_at.tzinfo is None:
            raise SpecError("publish time must carry the zone (parse_publish_at does this)")
        if publish_at.second or publish_at.microsecond:
            raise SpecError("publish time must be to the minute (Studio's schedule has no seconds)")
        if visibility != "public":
            raise SpecError("--publish-at needs --visibility public: a scheduled video goes public at its time "
                            "(this is an assumption; Studio's schedule was not checked against a live page)")
        if publish_at <= datetime.now(SHOW_ZONE):
            raise SpecError(f"publish time {publish_at.isoformat()} is in the past")


def validate(spec: UploadSpec) -> CheckedVideo:
    """Raise SpecError for anything that would fail later, before a browser is opened. Returns what was checked."""
    if spec.language is not None:
        studio_language_label(spec.language)
    root = base = None
    if spec.video_root is not None:
        root = check_video_root(str(spec.video_root))
        base = Path(spec.video_root)
    if spec.clip_roots and not _in_episodes(spec.video):
        real = check_clip_file(spec.video, spec.clip_roots)
    else:
        real = _check_video_path(spec.video, root, base)
    if not spec.title_tabs or any(t not in CONTENT_TABS for t in spec.title_tabs):
        raise SpecError(f"title_tabs must be some of {CONTENT_TABS}, got {spec.title_tabs!r}: unknown Content tab")
    if spec.refuse_if_title_exists and spec.channel is None:
        raise SpecError("the title check needs the channel: set SIB_YOUTUBE_CHANNEL")
    _check_plan(spec.title, spec.description, spec.thumbnail, spec.visibility, spec.publish_at)
    if spec.channel is not None and not CHANNEL_ID_RE.fullmatch(spec.channel):
        raise SpecError("SIB_YOUTUBE_CHANNEL must be a channel id: UC followed by 22 characters")
    return _checked(real)


# ---------------------------------------------------------------------------
# --resume-video-id: finish an EXISTING Studio draft. Nothing is uploaded and no file is chosen. A Public, Unlisted
# or Scheduled video is refused before anything changes. The clicks are the fixed list below and nothing else.
# ---------------------------------------------------------------------------

RESUME_FIXED_CLICKS = frozenset({"edit_save", "thumbnail_button", "not_made_for_kids", "visibility_private",
                                 "visibility_unlisted", "visibility_public", "visibility_schedule", "visibility_done",
                                 "show_more", "language_box", "language_option"})


@dataclass(frozen=True)
class ResumeSpec:
    video_id: str  # the 11-character id from the Studio URL
    episode: int
    thumbnail: Path
    title: str
    description: str
    visibility: str  # public | unlisted | private (the value to set)
    publish_at: Optional[datetime]  # as for UploadSpec
    channel: Optional[str]  # the channel the page must be on: required in resume mode
    language: Optional[str] = "en-US"  # as for UploadSpec


def check_resume_id(raw: str) -> str:
    """The id, if it is exactly the 11 characters a Studio video id has. Only then may a URL be built from it."""
    if not isinstance(raw, str) or not VIDEO_ID_RE.fullmatch(raw):
        raise SpecError("--resume-video-id must be the 11-character id from the Studio URL (letters, digits, - and _)")
    return raw


def validate_resume(spec: ResumeSpec) -> None:
    """Raise SpecError for anything that would fail later, before a browser is opened."""
    check_resume_id(spec.video_id)
    if spec.language is not None:
        studio_language_label(spec.language)
    _check_plan(spec.title, spec.description, spec.thumbnail, spec.visibility, spec.publish_at)
    if spec.channel is None:
        raise SpecError("resume needs SIB_YOUTUBE_CHANNEL set to the channel id (UC...), so the page can be checked "
                        "against it")
    if not CHANNEL_ID_RE.fullmatch(spec.channel):
        raise SpecError("SIB_YOUTUBE_CHANNEL must be a channel id: UC followed by 22 characters")


def video_id_from_link(text: str) -> Optional[str]:
    m = LINK_ID_RE.search(text or "")
    return m.group(1) if m else None


def channel_from_env() -> Optional[str]:
    """SIB_YOUTUBE_CHANNEL, validated. Empty means the account's default channel."""
    raw = os.environ.get("SIB_YOUTUBE_CHANNEL", "").strip()
    if not raw:
        return None
    if not CHANNEL_ID_RE.fullmatch(raw):
        raise SpecError("SIB_YOUTUBE_CHANNEL must be a channel id: UC followed by 22 characters (not a name or a URL)")
    return raw


def configured_channel() -> Optional[str]:
    """channel_from_env after reading scripts/podcast_lib/.env (the engine and the child both need it)."""
    load_nonsecret_env(ENV_PATH)
    return channel_from_env()


def classify(url: str, *, ready: bool, chooser: bool) -> str:
    """signed_out | chooser | ready | loading, from the page URL and two visible markers."""
    host = urlsplit(url).hostname or ""
    if host in SIGN_IN_HOSTS:
        return "signed_out"
    if host != "studio.youtube.com":
        return "loading"
    if chooser:
        return "chooser"
    if ready:
        return "ready"
    return "loading"


def _row_title(cell_texts: list[str]) -> str:
    """The title of a Content-list row. Live shape: cell 0 is the empty checkbox cell and cell 1 reads
    '<duration>\n<title>\n<description>'. So: the first cell with text, minus a leading duration line, first line.
    Only that line is ever compared; the description (which may repeat a title) is not."""
    for text in cell_texts:
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        while lines and DURATION_CELL_RE.match(lines[0]):
            lines.pop(0)
        if lines:
            return lines[0]
    return ""


def _language_shown(box: Any) -> str:
    """The value the language trigger shows: its text with the heading ("Title and description language") removed
    and whitespace collapsed. "Select" while unset."""
    return re.sub(LANGUAGE_BOX_HEADING + r"\s*", "", _squash(box.inner_text()), count=1, flags=re.IGNORECASE)


def _squash(text: str) -> str:
    """The text as the driver compares it: NFKC, zero-width and bidi characters removed, every whitespace run one space."""
    t = unicodedata.normalize("NFKC", text or "")
    return " ".join("".join(ch for ch in t if unicodedata.category(ch) != "Cf").split())


MENTION_SPACE_RE = re.compile(r"\s*@\s*")


def _comparable(text: str) -> str:
    """_squash, then the one benign Studio change: it turns `@handle` into a mention chip and may add a space before
    it ("tiktok.com/@softwareinblue" reads back "tiktok.com/ @softwareinblue"). Whitespace touching an `@` is
    dropped on both sides. Any other difference, whitespace elsewhere included, stays a difference."""
    return MENTION_SPACE_RE.sub("@", _squash(text))


def _comparable_lines(text: str) -> str:
    """The text as its non-blank lines, each as _comparable. Studio may drop a blank line (live 2026-12-23: the line
    after an @ mention was saved directly under it), but the words and the line each word is on must be the same."""
    t = unicodedata.normalize("NFKC", text or "")
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Cf")
    return "\n".join(c for c in (_comparable(ln) for ln in t.splitlines()) if c)


def _same_text(typed: str, read: str) -> bool:
    return _comparable_lines(typed) == _comparable_lines(read)


def _first_difference(typed: str, read: str, width: int = 40) -> str:
    """Where two texts first part (as _same_text compares them), with context from each side, not the whole texts."""
    a, b = _comparable_lines(typed), _comparable_lines(read)
    i = next((k for k in range(min(len(a), len(b))) if a[k] != b[k]), min(len(a), len(b)))
    start = max(0, i - 10)
    return f"at character {i}: expected {a[start:start + width]!r}, read {b[start:start + width]!r}"


def _not_persisted(field: str, typed: str, stored: str) -> str:
    """The problem text for a field whose stored value is not the typed one: both values, then the first difference."""
    return (f"{field} differs, it did not persist: Studio stored {field} {_squash(stored)[:100]!r} but "
            f"{_squash(typed)[:100]!r} was typed ({_first_difference(typed, stored)})")


def _saved_mismatch(video_id: str, results: list[tuple[str, Optional[str]]], saved: str) -> str:
    """The failure text for a video that exists but reads back wrong. A wrong description is named as such: the video
    is already saved, so the owner must fix it by hand in Studio before its publish time."""
    problems = [prob for _, prob in results if prob]
    if any(field == "description" and prob for field, prob in results):
        head = f"video {video_id} saved with a wrong description; fix by hand in Studio before its publish time: "
    else:
        head = f"video {video_id} {saved} but does not match the plan: "
    return head + "; ".join(problems)


def _say(msg: str, *, err: bool = False) -> None:
    print(msg, file=sys.stderr if err else sys.stdout, flush=True)


def _studio_date(when: datetime) -> str:
    """'Dec 8, 2026' from a fixed English table: independent of the machine's locale."""
    return f"{MONTHS[when.month - 1]} {when.day}, {when.year}"


def _studio_time(when: datetime) -> str:
    return f"{when.hour % 12 or 12}:{when.minute:02d} {'AM' if when.hour < 12 else 'PM'}"


def _scheduled_dialog_time(text: str) -> Optional[datetime]:
    """The instant a 'Video scheduled' dialog names ('... public on December 28, 2026 at 9:00 AM'), or None."""
    m = SCHEDULED_AT_RE.search(_squash(text))
    if not m:
        return None
    mon, day, year, hour, minute, ampm = m.groups()
    names = [x.lower() for x in FULL_MONTHS]
    if mon.lower() not in names:
        return None
    try:
        return datetime(int(year), names.index(mon.lower()) + 1, int(day),
                        int(hour) % 12 + (12 if ampm.upper() == "PM" else 0), int(minute))
    except ValueError:
        return None


def _parse_schedule_text(match: re.Match) -> datetime:
    mon, day, year, hour, minute, ampm = match.groups()
    if not 1 <= int(hour) <= 12:
        raise ValueError(f"not a 12-hour clock hour: {hour!r}")
    month = [m.lower() for m in MONTHS].index(mon.lower()) + 1
    h = int(hour) % 12 + (12 if ampm.upper() == "PM" else 0)
    return datetime(int(year), month, int(day), h, int(minute))


# ---------------------------------------------------------------------------
# Private files and snapshot retention
# ---------------------------------------------------------------------------

def _private_dir(path: Path) -> Path:
    """0700, owned by us, not a symlink (release.private does the lstat/owner/mode checks)."""
    if path.is_symlink():
        raise OSError(f"{path} is a symlink; refusing to use it")
    return private_dir(path)


def prune_snapshots(root: Path, *, keep_days: int = SNAPSHOT_KEEP_DAYS, now: Optional[float] = None) -> int:
    """Delete snapshot files older than keep_days, then empty label folders. Returns the number removed."""
    if not root.is_dir() or root.is_symlink():
        return 0
    cutoff = (time.time() if now is None else now) - keep_days * 86400
    removed = 0
    for label in root.iterdir():
        if label.is_symlink() or not label.is_dir():
            continue
        for f in label.iterdir():
            if f.is_file() and not f.is_symlink() and f.stat().st_mtime < cutoff:
                f.unlink()
                removed += 1
        if not any(label.iterdir()):
            label.rmdir()
    return removed


# ---------------------------------------------------------------------------
# Browser plumbing
# ---------------------------------------------------------------------------

def _cloak_launch(profile: Path, *, headless: bool) -> Any:
    """The stealth Chromium, with the profile dir, in the show's zone. Imported here so the module loads without it."""
    from cloakbrowser import launch_persistent_context

    return launch_persistent_context(str(profile), headless=headless, humanize=True,
                                     timezone=SHOW_ZONE_NAME, locale=BROWSER_LOCALE)  # kwargs verified against 0.3.27


def _open_context(*, headless: bool, launch: Optional[Callable[..., Any]] = None) -> Any:
    _private_dir(PROFILE_DIR.parent)
    _private_dir(PROFILE_DIR)
    try:
        prune_snapshots(SNAPSHOT_ROOT)
    except OSError:
        pass  # retention is housekeeping; it must not stop the run
    open_ = launch or _launch or _cloak_launch
    try:
        return open_(PROFILE_DIR, headless=headless)
    except Exception as e:  # BaseException (Ctrl-C, the test guard) is deliberately not caught
        raise StudioError("launch-browser", f"could not open the browser profile {PROFILE_DIR} "
                                            f"({type(e).__name__}: {e}); is a login or upload window still using it?"
                          ) from e


def _first_page(ctx: Any) -> Any:
    return ctx.pages[0] if ctx.pages else ctx.new_page()


def save_artifacts(page: Any, label: str, step: str) -> Path:
    """Screenshot and redacted text snapshot under SNAPSHOT_ROOT/<label>/ (0700). Raises OSError if the folder fails."""
    _private_dir(SNAPSHOT_ROOT)
    folder = _private_dir(SNAPSHOT_ROOT / label)
    base = folder / f"{datetime.now():%Y%m%dT%H%M%S}-{step}"
    notes: list[str] = []
    try:
        page.screenshot(path=str(base.with_suffix(".png")), full_page=True)
    except Exception as e:  # the text snapshot is still worth keeping
        notes.append(f"screenshot failed: {type(e).__name__}: {e}")
    try:
        body = page.inner_text("body")
    except Exception as e:
        body = f"(no body text: {type(e).__name__}: {e})"
    head = f"step: {step}\nurl: {page.url}\n" + "".join(f"{n}\n" for n in notes)
    fd = open_private(base.with_suffix(".txt"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(redact(head + "\n" + body[:20000]))
    fd = open_private(base.with_suffix(".aria.txt"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(redact(f"step: {step}\nurl: {page.url}\n") + "\n" + _dialog_outline(page))
    return folder


# Every element (shadow roots included) whose own text, aria-label or title mentions language: its tag, role, label,
# the text it shows and its ancestors' tags. This is what a role/name selector for the field has to be written from.
# The header image of the edit page: alt `Video thumbnail: <title>`, src `.../vi/<id>/mq2.jpg?...` while the thumbnail is
# automatic and `.../vi/<id>/mqdefault.jpg?v=<hash>&...` once a custom one is saved (live 2026-12-23, UABMVybkfpo vs
# wF10RDKVTRw). Used only to see that the image CHANGED, never as the proof by itself.
THUMBNAIL_IDENTITY_JS = """() => {
  const i = document.querySelector('img[alt^="Video thumbnail"]');
  return i ? i.src : null;
}"""

# sync-thumbnails: the tile of a saved custom thumbnail, scrolled into view; a point inside it to hover (the `Options`
# button only exists while the pointer is over the tile), then the tile's Options button (the left column, below the
# page header). None when there is not exactly one tile / no such button.
THUMBNAIL_TILE_JS = """() => {
  const t = [...document.querySelectorAll('button[aria-label="Uploaded thumbnail"]')];
  if (t.length !== 1) return null;
  t[0].scrollIntoView({block: 'center'});
  const r = t[0].getBoundingClientRect();
  return [r.left + 40, r.top + 40];
}"""
THUMBNAIL_OPTIONS_JS = """() => {
  const b = [...document.querySelectorAll('button[aria-label="Options"]')]
    .find(x => x.getBoundingClientRect().left < 700 && x.getBoundingClientRect().top > 300);
  if (!b) return null;
  const r = b.getBoundingClientRect();
  return [r.left + r.width / 2, r.top + r.height / 2];
}"""


@dataclass(frozen=True)
class ThumbnailJob:
    """One thumbnail replacement: the clip's ledger key, the existing video and the card file to put on it."""
    key: str
    video_id: str
    thumbnail: Path


def edit_page_visibility(body: str) -> Optional[str]:
    """'Scheduled', 'Public', 'Unlisted' or 'Private' as the edit page's sidebar shows it, else None."""
    if SIDEBAR_SCHEDULED_RE.search(body) or SCHEDULE_RE.search(body):
        return "Scheduled"
    m = VISIBILITY_RE.search(body)
    return m.group(1).capitalize() if m else None


def _thumbnail_version(src: str) -> tuple[Optional[str], Optional[str]]:
    """(video id, v= value) of a header image src like .../vi/<id>/mqdefault.jpg?v=<hash>&sqp=...; the signed sqp= and
    rs= parameters and the host change between loads and are not part of the identity."""
    parts = urlsplit(src)
    m = re.search(r"/vi(?:_webp)?/([^/]+)/", parts.path)
    v = parse_qs(parts.query).get("v")
    return (m.group(1) if m else None), (v[0] if v else None)


LANGUAGE_DOM_JS = """() => {
  const out = [], seen = new Set();
  const walk = (root) => {
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) walk(el.shadowRoot);
      const own = Array.from(el.childNodes).filter(n => n.nodeType === 3).map(n => n.textContent).join(' ').trim();
      const label = el.getAttribute('aria-label') || el.getAttribute('title') || '';
      if (!/language/i.test(own + ' ' + label) || seen.has(el)) continue;
      seen.add(el);
      const chain = []; let p = el.parentElement;
      for (let i = 0; i < 5 && p; i++, p = p.parentElement) chain.push(p.tagName.toLowerCase());
      const r = el.getBoundingClientRect();
      out.push(el.tagName.toLowerCase() + ' role=' + (el.getAttribute('role') || '-') + ' label=' + JSON.stringify(label)
               + ' text=' + JSON.stringify(own.slice(0, 80)) + ' visible=' + (r.width > 0 && r.height > 0)
               + ' in=' + chain.join('<'));
    }
  };
  walk(document);
  return out.slice(0, 60);
}"""


MAX_TREE_CHARS = 30000


def _redacted_part(text: str) -> str:
    """One part of the aria file, cut to MAX_TREE_CHARS (marked) and then redacted line by line: redact() itself
    cuts at 4096 characters, which would drop whatever follows a large tree."""
    if len(text) > MAX_TREE_CHARS:
        text = text[:MAX_TREE_CHARS] + "\n...[tree truncated]"
    return "\n".join(redact(line) for line in text.splitlines())


def _dialog_outline(page: Any) -> str:
    """The failure snapshot's second file: the accessibility tree of each open dialog (the page's body text may not
    include the dialog and is cut at 20000 characters), then the language-related DOM elements. Every part is
    best effort and names its own failure; it never raises."""
    parts: list[str] = []
    try:
        dialogs = page.get_by_role("dialog")
        n = dialogs.count()
        parts.append(f"dialogs on the page: {n}")
        for i in range(n):
            node = dialogs.nth(i)
            try:
                visible = node.is_visible()
                tree = node.aria_snapshot() if visible else "(not visible)"
            except Exception as e:
                tree = f"(no accessibility tree: {type(e).__name__}: {e})"
            parts.append(f"--- dialog {i + 1} ---\n" + _redacted_part(tree))
    except Exception as e:
        parts.append(f"(dialogs not read: {type(e).__name__}: {e})")
    try:
        hits = page.evaluate(LANGUAGE_DOM_JS)
        parts.append("--- elements mentioning language ---\n" + _redacted_part("\n".join(hits) if hits else "(none)"))
    except Exception as e:
        parts.append(f"(language elements not read: {type(e).__name__}: {e})")
    return "\n".join(parts) + "\n"


def _loc(page: Any, key: str) -> Any:
    kind, pattern = SELECTORS[key]
    if kind == "css":
        return page.locator(pattern)
    if kind == "dropdown_trigger":  # Studio's dropdown element itself, by its text (the role lookup also finds its inner div)
        return page.locator("ytcp-dropdown-trigger").filter(has_text=re.compile(pattern, re.IGNORECASE))
    return page.get_by_role(kind, name=re.compile(pattern, re.IGNORECASE))


def _dialog_link_by_key(page: Any, key: str) -> Any:
    kind, pattern = SELECTORS[key]
    dialog = _loc(page, "upload_dialog").first
    return dialog.get_by_role(kind, name=re.compile(pattern, re.IGNORECASE)).first


def _share_link(page: Any) -> Any:
    """The video link, looked up INSIDE the upload dialog only: an older link elsewhere on the page is ignored."""
    return _dialog_link_by_key(page, "video_link")


def _visible(page: Any, key: str) -> bool:
    loc = _loc(page, key).first
    return loc.count() > 0 and loc.is_visible()


def _read(loc: Any) -> str:
    """What the element shows: the text of a contenteditable, the value of an input."""
    return loc.evaluate("el => el.isContentEditable ? el.innerText : el.value")


def _wait_visible(page: Any, key: str, timeout_s: int) -> None:
    _loc(page, key).first.wait_for(state="visible", timeout=timeout_s * 1000)


class UnknownDialog(Exception):
    """A visible dialog the driver will not click. `heading` is its first line ('' if it has none)."""

    def __init__(self, heading: str) -> None:
        super().__init__(heading)
        self.heading = heading


def _fold(text: str) -> str:
    return _squash(text).casefold()


def _button_key(text: str) -> str:
    return re.sub(r"[^\w]+$", "", _fold(text))  # 'Got it!' is 'got it'


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return _squash(line)
    return ""


@dataclass
class _Dialog:
    node: Any
    text: str
    heading: str
    shown: list  # visible button locators, in DOM order
    keys: list  # their folded names


def _dialogs(page: Any) -> list[_Dialog]:
    """Every visible dialog and alertdialog, read in full. Reading them all before any click lets an unknown one
    stop the run before anything is clicked."""
    found: list[_Dialog] = []
    for role in ("dialog", "alertdialog"):
        listed = page.get_by_role(role)
        for i in range(listed.count()):
            node = listed.nth(i)
            if not node.is_visible():
                continue
            text = node.inner_text()
            buttons = node.get_by_role("button")
            shown = [b for b in (buttons.nth(j) for j in range(buttons.count())) if b.is_visible()]
            found.append(_Dialog(node, text, _first_line(text), shown, [_button_key(b.inner_text()) for b in shown]))
    return found


def _is_upload_dialog(d: _Dialog) -> bool:
    """True if the dialog is the upload: the Upload dialog, the wizard titled with the file name, or any progress cue.
    Never clicked and never an error."""
    folded = _fold(d.text)
    if _fold(d.heading) == UPLOAD_HEADING:
        return True
    if d.node.get_by_role("textbox", name=re.compile(r"title", re.IGNORECASE)).count() > 0:
        return True
    if UPLOAD_WIZARD_TEXT_RE.search(folded) or DIALOG_PERCENT_RE.search(folded):
        return True
    if len(set(STEPPER_RE.findall(folded))) >= 2:
        return True
    return "next" in d.keys and any(t in folded for t in UPLOAD_WIZARD_BUTTON_TEXT)


def _is_visibility_dialog(d: _Dialog) -> bool:
    """The upload wizard, or its Visibility step left behind (live: it has Back and Schedule buttons and the word
    Visibility). A dialog that merely contains the word 'visibility' is not it."""
    return _is_upload_dialog(d) or ("back" in d.keys and "visibility" in _fold(d.text))


def _announcement_button(d: _Dialog) -> Optional[Any]:
    """The button to click if the dialog is a strict announcement: 1 to 3 buttons, all allowlisted, and no upload,
    progress, draft, visibility, discard or publish word anywhere in its text. None otherwise (the dialog is unknown)."""
    if not 1 <= len(d.keys) <= MAX_BUTTONS_IN_ANNOUNCEMENT:
        return None
    if any(k not in INTERSTITIAL_BUTTONS for k in d.keys):
        return None
    if ANNOUNCEMENT_BLOCK_RE.search(_fold(d.text)):
        return None
    return d.shown[0]


def dismiss_interstitials(page: Any, log: Callable[[str], None]) -> int:
    """Close strict announcement dialogs. Returns how many were closed.

    The upload is never touched. Any other visible dialog raises UnknownDialog before anything is clicked.
    Closes at most MAX_DISMISSALS_PER_CHECK per call. Each close is logged as `[youtube] dismissed-interstitial: <heading>`.
    """
    closed = 0
    while True:
        target: Optional[tuple[str, Any]] = None
        for d in _dialogs(page):
            if _is_upload_dialog(d):
                continue
            button = _announcement_button(d)
            if button is None:
                raise UnknownDialog(d.heading)
            if target is None:
                target = (d.heading, button)
        if target is None:
            return closed
        heading, button = target
        if closed >= MAX_DISMISSALS_PER_CHECK:
            log(f"[youtube] {MAX_DISMISSALS_PER_CHECK} dialogs closed in this check; not closing {heading!r}")
            return closed
        log(f"[youtube] dismissed-interstitial: {heading}")
        button.click()
        closed += 1


class StudioPage:
    """One signed-in Studio page. Each method that acts names its phase, so a failure says where it stopped."""

    def __init__(self, page: Any, label: str) -> None:
        self.page = page
        self.label = label
        self.phase = "start"
        self.file_chosen = False  # set once a file has been given to the browser
        self.skipped: list[str] = []  # optional steps this page did not offer; reported with the result
        self.on_video_id: Optional[Callable[[str], None]] = None  # the upload's id hook (set by _upload)
        self.recorded_id: Optional[str] = None  # the id the hook has been given from the dialog's Video link
        self.stop_after_page = False  # _iter_list_rows: set by the caller to end the walk after the current page
        self.thumb_chosen = False  # a thumbnail file was chosen on this page: the read-back must see a changed image
        self.thumb_before: Optional[str] = None  # the header image's src just before the file was chosen

    def phase_to(self, name: str) -> None:
        self.phase = name
        _say(f"[youtube] {name}")
        self._note_video_id()  # the dialog's Video link may appear at any step after the file was given

    def _note_video_id(self) -> None:
        """Give the id hook the dialog's Video link as soon as it is readable (once). The link is not always on the page
        at the first look (live 2026-12-23: the ledger said 'video id not read' for a draft that existed), and the dialog
        may be gone when a later step fails, so every step and every failure looks again. Never an error here."""
        if not self.file_chosen or self.recorded_id:
            return
        vid = video_id_from_link(self._dialog_link() or "")
        if vid:
            self.recorded_id = vid
            if self.on_video_id is not None:
                self.on_video_id(vid)

    def upload_warning(self) -> Optional[str]:
        """The warning for an upload that may be running in Studio, or None. Names the video link if the page shows one.
        None until a file has been given to the browser: before that nothing can have been created, and the Content
        list's own text (descriptions with youtu.be links) must not be mistaken for an upload."""
        if not self.file_chosen:
            return None
        try:
            body = self.page.inner_text("body")
            wizard = self._wizard_present()
        except Exception:  # the page is unreadable: a file that was chosen may still be transferring
            body, wizard = "", self.file_chosen
        if not wizard:
            return None
        return UPLOAD_WARNING.format(link=self._dialog_link() or "not visible")

    def _dialog_link(self) -> Optional[str]:
        """The video link of the upload dialog (its own Video link control), or None. Never the page text: behind the
        dialog the Content list shows other videos' links (the live failure named the full episode's, not the draft)."""
        try:
            link = _share_link(self.page)
            if link.count() > 0 and link.is_visible():
                vid = video_id_from_link(link.get_attribute("href") or link.inner_text())
                if vid:
                    return f"https://youtu.be/{vid}"
            draft = _dialog_link_by_key(self.page, "edit_draft_link")
            if draft.count() > 0 and draft.is_visible():
                m = UDVID_RE.search(draft.get_attribute("href") or "")
                if m:
                    return f"https://youtu.be/{m.group(1)}"
            return None
        except Exception:
            return None

    def fail(self, detail: str) -> StudioError:
        self._note_video_id()
        warning = self.upload_warning()
        if warning:
            detail = f"{detail}; {warning}"
        snap: Optional[Path] = None
        try:
            snap = save_artifacts(self.page, self.label, self.phase)
        except Exception as e:
            detail += f" (snapshot not saved: {type(e).__name__}: {e})"
        err = StudioError(self.phase, detail, snap)
        err.upload_started = self.file_chosen
        return err

    def state(self) -> str:
        return classify(self.page.url, ready=_visible(self.page, "create_button"),
                        chooser=_visible(self.page, "channel_chooser"))

    def open(self, channel: Optional[str]) -> None:
        self.phase_to("open-studio")
        self.page.goto(f"{STUDIO_URL}/channel/{channel}" if channel else STUDIO_URL, wait_until="domcontentloaded")
        deadline = _now() + SETTLE_TIMEOUT_S
        state = self.state()
        while state == "loading" and _now() < deadline:
            _sleep(2)
            state = self.state()
        if state == "signed_out":
            raise NotSignedIn(f"YouTube Studio redirected to sign-in ({self.page.url})")
        if state == "chooser":
            raise ChannelChoice("YouTube Studio is asking which channel to use. Set SIB_YOUTUBE_CHANNEL in "
                                "scripts/podcast_lib/.env to the channel id (UC...)")
        if state != "ready":
            raise self.fail(f"the page did not settle (last URL {self.page.url})")
        if channel and channel not in self.page.url:
            raise ChannelChoice(f"Studio opened {self.page.url}, not channel {channel}; check SIB_YOUTUBE_CHANNEL")

    def _fill_checked(self, key: str, value: str, what: str, *, unique: bool = False,
                      typed_at_urls: bool = False) -> None:
        loc = self._unique(key, f"the {what} field") if unique else _loc(self.page, key).first
        if typed_at_urls and "@" in value:
            self._enter_with_typed_at_tokens(loc, value)
        else:
            loc.fill(value)
        got = _read(loc)
        if not _same_text(got, value):
            raise RuntimeError(f"{what} does not read back as typed; {_first_difference(value, got)}")

    def _enter_with_typed_at_tokens(self, loc: Any, value: str) -> None:
        """Enter a description that holds `@` tokens (a TikTok URL). fill() puts text in with one insertion, and Studio
        turns `@softwareinblue` in it into a channel mention that it saves as `@UC8qfPUKO_...`, a broken link (live
        2026-12-23). Typing the token with key events keeps it plain text, so only the tokens are typed; the rest is
        filled and inserted, which is fast. The read-back that follows still has to match the text, @ tokens included."""
        parts = re.split(r"(\S*@\S*)", value)
        loc.fill(parts[0])  # the caret is then at the end of the text
        for i, part in enumerate(parts[1:], start=1):
            if not part:
                continue
            self._require_focus(loc)  # the keyboard writes wherever focus is
            if i % 2:
                self.page.keyboard.type(part, delay=KEY_DELAY_MS)
            else:
                self.page.keyboard.insert_text(part)

    def _require_focus(self, loc: Any, what: str = "description box") -> None:
        if not loc.evaluate("el => el === document.activeElement || el.contains(document.activeElement)"):
            raise RuntimeError(f"the {what} does not have focus; no key was sent")

    def _settle_saved(self) -> None:
        """Let the dialog's autosave run and finish. Typed text is stored by a debounced save, so the wait starts with
        a pause (the 'Saving...' mark may not be up yet) and ends when 'Saving...' is gone. The fresh read-back of the
        edit page stays the authority on what was stored; this only stops the driver from moving on or closing mid-save."""
        _sleep(SAVE_DEBOUNCE_S)
        self._wait_saved(UI_TIMEOUT_S)

    def settle_quietly(self) -> None:
        """After a failure: give a running save up to SAVE_GRACE_S to finish before the browser is closed. Never raises."""
        if not self.file_chosen:
            return
        try:
            deadline = _now() + SAVE_GRACE_S
            while re.search(r"\bSaving\.\.\.", self.page.inner_text("body")) and _now() < deadline:
                _sleep(SAVE_POLL_S)
        except Exception:
            pass

    def _click_checked(self, key: str, what: str) -> None:
        loc = _loc(self.page, key).first
        loc.click()
        if not loc.is_checked():
            raise RuntimeError(f"{what} did not become selected")

    def _set_language(self, language: Optional[str], *, intentional: bool = False) -> None:
        """Title and description language: open Show more if the box is hidden, then (unless the box already shows
        the label) choose the option whose label is exactly the map's, then read the box back: its whole displayed
        text, whitespace collapsed, must EQUAL the label. Each lookup must match exactly one element; nothing is
        guessed. No visibility, publish or Save control is touched here. No language (None) skips the step, loudly."""
        if language is None and intentional:
            _say("[youtube] language not set for clips: left as Studio's default (unset is intentional)", err=True)
            return
        if language is None:
            _say("[youtube] language NOT set: no language was resolved for this run; set Title and description "
                 "language by hand", err=True)
            return
        p = self.page
        label = studio_language_label(language)
        if not _visible(p, "language_box"):
            self._unique("show_more", "the 'Show advanced settings' button").click()
        box = self._unique("language_box", "the language box")
        if _language_shown(box) != label:
            box.click()
            options = p.get_by_role("option", name=re.compile(rf"^{re.escape(label)}$", re.IGNORECASE))
            n = options.count()
            if n != 1:
                raise RuntimeError(f"the language option {label!r} matches {n} elements, not exactly one; "
                                   f"nothing was chosen")
            options.first.click()
        shown = _language_shown(box)
        if shown != label:
            raise RuntimeError(f"the language box does not read back {label!r}; it shows {shown[:80]!r}")

    def _set_category(self, category: Optional[str]) -> None:
        """Category (clips): under Show more. No Category box on the page means the step is skipped LOUDLY (and listed in
        the result); a box that is there must offer exactly one option with this label and read it back."""
        if category is None:
            return
        p = self.page
        if not _visible(p, "category_box") and _visible(p, "show_more"):
            self._unique("show_more", "the 'Show advanced settings' button").click()
        if not _visible(p, "category_box"):
            _say(f"[youtube] category NOT set: Studio shows no Category box; set it to {category!r} by hand", err=True)
            self.skipped.append("category")
            return
        box = self._unique("category_box", "the category box")
        if _squash(box.inner_text()) != category:
            box.click()
            options = p.get_by_role("option", name=re.compile(rf"^{re.escape(category)}$", re.IGNORECASE))
            n = options.count()
            if n != 1:
                raise RuntimeError(f"the category option {category!r} matches {n} elements, not exactly one; "
                                   f"nothing was chosen")
            options.first.click()
        shown = _squash(box.inner_text())
        if shown != category:
            raise RuntimeError(f"the category box does not read back {category!r}; it shows {shown[:80]!r}")

    def _row_signature(self, rows: Any) -> tuple:
        """What the visible page of the list shows: each row's title and the ids of the videos it links with /edit.
        Hover links (analytics, comments, share) appear on the row under the mouse and are not part of it."""
        out = []
        for i in range(rows.count()):
            row = rows.nth(i)
            cells = row.get_by_role("cell")
            title = _row_title([cells.nth(j).inner_text() for j in range(cells.count())])
            hrefs = row.locator("a[href]").evaluate_all("els => els.map(e => e.getAttribute('href') || '')")
            ids = sorted({m.group(1) for h in hrefs
                          if (m := re.fullmatch(r"/video/([A-Za-z0-9_-]{11})/edit", _video_path(h)))})
            out.append((_squash(title), tuple(ids)))
        return tuple(out)

    def _page_range(self) -> Optional[tuple[int, int]]:
        """The Content list footer's '31-60 of about 214' as (31, 60), or None if the page shows none. The range is
        what says which page of the list is on screen."""
        try:
            m = PAGE_RANGE_RE.search(self.page.inner_text("body"))
        except Exception:
            return None
        return (int(m.group(1)), int(m.group(2))) if m else None

    def _await_page_change(self, before: tuple, before_range: Optional[tuple[int, int]] = None,
                           again: Optional[Callable[[], None]] = None) -> Any:
        """After Next page: wait until the list shows something other than `before`. Never read stale rows.

        Live, Studio sometimes ignores a Next click (no change within 60 s; the next click works). If the footer
        still shows the same range after NEXT_RETRY_S, `again` clicks once more (at most NEXT_RETRIES times). When the
        range is readable, the new page must start right after the old one: a gap means a page was never read."""
        started = _now()
        deadline = started + LIST_TIMEOUT_S
        retries = 0
        while True:
            rows = self.page.get_by_role("row")
            now = self._page_range()
            moved = before_range is None or now is None or now != before_range  # the footer says another page
            if moved and _list_state(rows)[1] > 0 and self._row_signature(rows) != before:
                rows = self._await_list_rows()
                now = self._page_range() or now
                if before_range and now and now[0] != before_range[1] + 1:
                    raise self.fail(f"the Content list went from items {before_range[0]}-{before_range[1]} to "
                                    f"{now[0]}-{now[1]}: skipped a page of the list; the title lookup was not "
                                    f"completed")
                return rows
            if _now() >= deadline:
                raise self.fail(f"the Content list did not change within {LIST_TIMEOUT_S}s after Next page; the "
                                f"title lookup was not completed")
            if (again is not None and retries < NEXT_RETRIES
                    and _now() - started >= NEXT_RETRY_S * (retries + 1) and now == before_range):
                retries += 1
                _say(f"[youtube] Next page was ignored; clicking it again ({retries} of {NEXT_RETRIES})", err=True)
                again()
            _sleep(LIST_POLL_S)

    def _iter_list_rows(self, channel: str, tabs: tuple[str, ...], phase_prefix: Optional[str] = "title-lookup",
                        purpose: str = "the title lookup") -> Any:
        """Yields every data-capable row of every page of each tab's Content list, in order (the caller reads the row
        before asking for the next one). A tab that cannot be read (wrong channel, no rows, a page that does not
        change, no paginator) is a failure. phase_prefix None leaves the driver's phase alone."""
        p = self.page
        self.stop_after_page = False
        for tab in tabs:
            if phase_prefix:
                self.phase_to(f"{phase_prefix}-{tab}")
            p.goto(f"{STUDIO_URL}/channel/{channel}/videos/{tab}", wait_until="domcontentloaded")
            problem = _list_problem(p.url, channel)
            if problem:
                raise self.fail(f"{problem}; nothing was changed")
            self._dismiss()
            rows = self._await_list_rows()
            for _page in range(MAX_LIST_PAGES):
                for i in range(rows.count()):
                    yield tab, rows.nth(i)
                if self.stop_after_page:  # the caller has what it wanted on this page: no more tabs or pages
                    return
                nxt = _loc(p, "next_page").first
                if nxt.count() == 0:  # no paginator at all is NOT the last page: the selector may be wrong
                    raise self.fail(_paginator_problem(tab, rows))
                if not nxt.is_enabled():  # present but disabled is the last page
                    break
                before, before_range = self._row_signature(rows), self._page_range()
                nxt.click()
                rows = self._await_page_change(before, before_range, again=nxt.click)
            else:
                raise self.fail(f"the {tab} tab has more than {MAX_LIST_PAGES} pages; {purpose} was not "
                                f"completed")

    def title_video_ids(self, channel: str, title: str, tabs: tuple[str, ...] = CONTENT_TABS) -> list[str]:
        """Ids of the channel's videos whose title is exactly `title`, from every page of each tab in `tabs` (default:
        the Videos tab AND the Shorts tab). A clip passes only its own orientation's tab. Read-only. A tab that cannot be read
        (wrong channel, no rows, a page that does not change) is a failure: the title is never assumed to be free.
        UNVERIFIED against a live page until the private test run."""
        found: list[str] = []
        for _tab, row in self._iter_list_rows(channel, tabs):
            cells = row.get_by_role("cell")
            if cells.count() == 0:
                continue
            if _squash(_row_title([cells.nth(j).inner_text() for j in range(cells.count())])) != _squash(title):
                continue
            hrefs = row.locator("a[href]").evaluate_all("els => els.map(e => e.getAttribute('href') || '')")
            ids = [m.group(1) for h in hrefs
                   if (m := re.fullmatch(r"/video/([A-Za-z0-9_-]{11})(?:/edit)?", _video_path(h)))]
            vid = ids[0] if ids else "unknown-id"
            if vid not in found:
                found.append(vid)
        return found

    def _wait_enabled(self, key: str, timeout_s: int) -> None:
        deadline = _now() + timeout_s
        next_progress = _now() + PROGRESS_EVERY_S
        while True:
            loc = _loc(self.page, key).first
            if loc.count() > 0 and loc.is_enabled():
                return
            if _now() >= deadline:
                raise RuntimeError(f"{key} was still disabled after {timeout_s}s")
            if _now() >= next_progress:
                body = self.page.inner_text("body")
                hint = re.search(r"(?:Uploading|Processing|Checking)[^\n]{0,80}", body)
                _say(f"[youtube] still working: {hint.group(0) if hint else 'no progress text on the page'}")
                next_progress = _now() + PROGRESS_EVERY_S
            _sleep(POLL_S)

    def upload(self, spec: UploadSpec, checked: CheckedVideo) -> UploadResult:
        try:
            return self._upload(spec, checked)
        except (StudioError, NotSignedIn, ChannelChoice):
            raise
        except Exception as e:
            raise self.fail(f"{type(e).__name__}: {e}") from e

    def _dismiss(self) -> int:
        """Close allowlisted announcements over the page. An unknown dialog is a StudioError naming this step."""
        try:
            return dismiss_interstitials(self.page, lambda m: _say(m, err=True))
        except UnknownDialog as e:
            raise self.fail(f"an unexpected dialog {e.heading or '(no heading)'!r} is over the upload; it was not "
                            f"clicked") from e

    def _choose_file(self, checked: CheckedVideo) -> None:
        recheck_video(checked)  # immediately before the path goes to the browser
        self.file_chosen = True
        _loc(self.page, "file_input").first.set_input_files(str(checked.path))

    def _wizard_present(self) -> bool:
        """True if the upload is on the page: the title box, progress or stepper text, the video link, or a dialog
        that is the upload itself. Choosing the file again is then unsafe."""
        if _visible(self.page, "title_box"):
            return True
        body = _fold(self.page.inner_text("body"))
        if UPLOAD_WIZARD_TEXT_RE.search(body) or BODY_PROGRESS_RE.search(body):
            return True
        if len(set(STEPPER_RE.findall(body))) >= 2:
            return True
        return any(_is_upload_dialog(d) for d in _dialogs(self.page))

    def _await_details_form(self, checked: CheckedVideo) -> None:
        """Wait up to UI_TIMEOUT_S for the details form, in FORM_SLICE_S slices, closing announcements between them.

        If a dialog was closed and the form is still missing FILE_RECHECK_S after the file was chosen, and no upload
        has started, the file is chosen once more. That happens at most once.
        """
        p = self.page
        started = _now()
        deadline = started + UI_TIMEOUT_S
        closed = 0
        chosen_again = False
        while True:
            if _visible(p, "title_box"):  # the form is up: dialogs are no longer this step's concern
                return
            closed += self._dismiss()
            if _visible(p, "title_box"):
                return
            if (not chosen_again and closed and _now() - started >= FILE_RECHECK_S
                    and not self._wizard_present()):
                _say("[youtube] a dialog was closed and the details form has not appeared; "
                     "choosing the file again (once)")
                self._choose_file(checked)
                chosen_again = True
            if _now() >= deadline:
                raise self.fail(f"the details form (title box) did not appear within {UI_TIMEOUT_S}s"
                                + ("; a dialog was closed and the file was chosen again once" if chosen_again else ""))
            _sleep(FORM_SLICE_S)

    def _upload(self, spec: UploadSpec, checked: CheckedVideo) -> UploadResult:
        p = self.page
        self.on_video_id = spec.on_video_id
        self._dismiss()  # the open-studio step may have left an announcement over the page
        self.phase_to("create-menu")
        _loc(p, "create_button").first.click()
        _loc(p, "upload_menu_item").first.click()
        self._dismiss()  # the Create menu and upload dialog may have brought one up

        self.phase_to("select-file")
        self._choose_file(checked)

        self.phase_to("details-form")
        self._await_details_form(checked)
        self._note_video_id()

        self.phase_to("title")
        self._fill_checked("title_box", spec.title, "title")

        self.phase_to("description")
        self._fill_checked("description_box", spec.description, "description", typed_at_urls=True)
        self._settle_saved()

        self.phase_to("audience")
        self._click_checked("not_made_for_kids", "'not made for kids'")

        self.phase_to("language")
        self._set_language(spec.language, intentional=bool(spec.clip_roots))

        self.phase_to("category")
        self._set_category(spec.category)

        self.phase_to("details-next")
        self._settle_saved()  # never leave the Details step while the dialog is still saving what was typed
        for _ in range(3):  # details -> video elements -> checks -> visibility
            _loc(p, "next_button").first.click()

        self.phase_to("processing")
        self._wait_enabled("final_button", UPLOAD_TIMEOUT_S)

        if spec.publish_at is not None:
            self.phase_to("schedule")
            self._set_schedule(spec.publish_at)
        else:
            self.phase_to(f"visibility-{spec.visibility}")
            self._click_checked(f"visibility_{spec.visibility}", f"visibility {spec.visibility}")

        self.phase_to("finish")
        if spec.publish_at is not None:
            self._press_schedule()
        else:
            _loc(p, "final_button").first.click()

        scheduled_dialog = self._await_scheduled_dialog(spec.publish_at) if spec.publish_at is not None else None

        self.phase_to("read-video-id")
        video_id = self._read_new_video_id(spec)
        self._record_video_id(video_id, spec.on_video_id)  # before the thumbnail step: a later failure still names it
        self._close_scheduled_dialog(scheduled_dialog)  # after the id: its Video link is the id's source

        self._set_thumbnail_on_edit_page(video_id, spec.thumbnail)
        self.verify_saved(video_id, spec)
        return UploadResult(video_id=video_id, skipped=tuple(self.skipped))

    def _record_video_id(self, video_id: str, hook: Optional[Callable[[str], None]]) -> None:
        if self.recorded_id and self.recorded_id != video_id:
            raise self.fail(f"the video id read now ({video_id}) is not the one read from the dialog "
                            f"({self.recorded_id}); neither was verified")
        if self.recorded_id != video_id:
            self.recorded_id = video_id
            if hook is not None:
                hook(video_id)  # recorded before the read-back, so a failed read-back still knows the id

    def _dialog_open(self) -> bool:
        dialog = _loc(self.page, "upload_dialog").first
        return dialog.count() > 0 and dialog.is_visible()

    def _read_new_video_id(self, spec: UploadSpec) -> str:
        """After Finish: the new video's id. A Public or Scheduled finish shows the share dialog with the Video link.
        A Private finish closes the dialog with no link (live 2026-12-23), so then the id is the one the dialog's
        'Edit draft' link gave earlier, or else the id on the Content-list row with exactly this title. That lookup
        is only trusted when the title check ran before the upload (refuse_if_title_exists): it proved no video had
        this title, so one row with it now is the new one."""
        p = self.page
        deadline = _now() + UI_TIMEOUT_S
        while True:
            link = _share_link(p)
            if link.count() > 0 and link.is_visible():
                href = link.get_attribute("href") or link.inner_text()
                video_id = video_id_from_link(href)
                if not video_id:
                    raise self.fail(f"no YouTube video id in the share link {redact(href)[:80]!r}")
                return video_id
            if self.recorded_id and not self._dialog_open():
                return self.recorded_id  # the dialog gave the id before Finish and has closed
            if not self._dialog_open():
                return self._id_from_list_row(spec)
            if _now() >= deadline:
                break
            _sleep(LIST_POLL_S)
        detail = f"the upload dialog is still open after {UI_TIMEOUT_S}s and shows no video link"
        try:  # a failure still records whatever id the list can give, so the ledger need not be read from logs
            found = self._id_from_list_row(spec)
        except StudioError as e:
            raise self.fail(f"{detail}; the Content list gave no id either ({e.detail})") from e
        self._record_video_id(found, spec.on_video_id)
        raise self.fail(f"{detail}; the Content list has exactly one video with this title, id {found} "
                        f"(recorded); it was not verified")

    def _id_from_list_row(self, spec: UploadSpec) -> str:
        """The id of the one Content-list row (in the clip's own tab) whose title is exactly the upload's. Waits for the
        row to appear; zero rows at the deadline or more than one row is a failure that names what was seen."""
        if not (spec.refuse_if_title_exists and spec.channel):
            raise self.fail("the upload dialog closed without a video link, and the title was not checked before the "
                            "upload, so no list row can be taken as the new video; find it in Studio Content")
        deadline = _now() + ID_LOOKUP_TIMEOUT_S
        while True:
            ids = [i for i in self.title_video_ids(spec.channel, spec.title, spec.title_tabs)
                   if i not in spec.title_ok_video_ids]
            self.phase = "read-video-id"
            if len(ids) > 1:
                raise self.fail(f"the Content list now has {len(ids)} videos titled exactly {spec.title!r} "
                                f"({', '.join(ids)}); cannot tell which is the new upload")
            if ids:
                if not VIDEO_ID_RE.fullmatch(ids[0]):
                    raise self.fail(f"the Content-list row titled {spec.title!r} has no /video/<id>/edit link")
                return ids[0]
            if _now() >= deadline:
                raise self.fail(f"the upload dialog closed without a video link and no row titled exactly "
                                f"{spec.title!r} showed in the Content list within {ID_LOOKUP_TIMEOUT_S}s")
            _sleep(ID_LOOKUP_POLL_S)

    def _readback(self, video_id: str, spec: Any) -> list[tuple[str, Optional[str]]]:
        """A fresh load of the video's Studio edit page: (field, problem or None) for the title, the description,
        the visibility or schedule, and the thumbnail. A problem is the message that says what differs."""
        p = self.page
        try:
            p.goto(f"{STUDIO_URL}/video/{video_id}/edit", wait_until="domcontentloaded")
            _wait_visible(p, "title_box", UI_TIMEOUT_S)
        except Exception as e:
            raise self.fail(f"video {video_id} could not be opened on its Studio page "
                            f"({type(e).__name__}: {e})") from e
        results: list[tuple[str, Optional[str]]] = []
        title = _read(_loc(p, "title_box").first)
        results.append(("title", None if _squash(title) == _squash(spec.title)
                        else _not_persisted("title", spec.title, title)))
        description = _read(_loc(p, "description_box").first)
        results.append(("description", None if _same_text(description, spec.description)
                        else _not_persisted("description", spec.description, description)))
        body = p.inner_text("body")
        schedule_at = -1
        exact_time_seen = False
        if spec.publish_at is not None:
            m = SCHEDULE_RE.search(body)
            if m:  # the page states the date and time (older wording): it must be the requested one
                exact_time_seen = True
                problem = (None if _parse_schedule_text(m) == spec.publish_at.replace(tzinfo=None)
                           else f"scheduled for {m.group(0)!r}, expected {spec.publish_at:%b %d %Y %I:%M %p} "
                                f"{SHOW_ZONE_NAME}")
            elif SIDEBAR_SCHEDULED_RE.search(body):
                problem = None  # the sidebar names no date; the Content-list row is checked below
            else:
                shown = VISIBILITY_RE.search(body)
                problem = (f"the sidebar shows Visibility {shown.group(1)!r}, not Scheduled" if shown
                           else "no 'Scheduled for' text and no 'Visibility / Scheduled' in the sidebar")
            schedule_at = len(results)
            results.append(("schedule", problem))
        else:
            m = VISIBILITY_RE.search(body)
            results.append(("visibility", None if m and m.group(1).lower() == spec.visibility
                            else f"visibility text is missing or is not {spec.visibility}"))
        results.append(("thumbnail", self._thumbnail_problem()))
        self._confirm_stored_category(getattr(spec, "category", None))
        if spec.language is not None:  # no language: _set_language already said so; nothing is stored to check
            results.append(("language", self._stored_language_problem(studio_language_label(spec.language))))
        if schedule_at >= 0 and results[schedule_at][1] is None:
            # last: it leaves the edit page. The exact time was confirmed by the 'Video scheduled' dialog (strict).
            row = self._scheduled_row_problem(video_id, spec, need_row=bool(spec.channel) or not exact_time_seen)
            results[schedule_at] = ("schedule", row)
        return results

    def _scheduled_row_problem(self, video_id: str, spec: Any, need_row: bool) -> Optional[str]:
        """The Content-list row of exactly this video (its id, its exact title) must read Scheduled with the requested
        date (Eastern, as 'Dec 28, 2026'). Public, Private, Unlisted or Draft in the row, a different date, or no
        date is a failure. A row that is not there yet is polled for ROW_READBACK_TIMEOUT_S, then it is a failure."""
        if not spec.channel:
            return ("no channel id, so the Content list cannot be read to confirm the date" if need_row else None)
        want = _studio_date(spec.publish_at)
        deadline = _now() + ROW_READBACK_TIMEOUT_S
        passes = 0
        while True:
            problem, found = self._scheduled_row_once(video_id, spec, want)
            passes += 1
            if found or (passes >= ROW_READBACK_MIN_PASSES and _now() >= deadline):
                return problem
            _sleep(ROW_READBACK_POLL_S)

    def _scheduled_row_once(self, video_id: str, spec: Any, want: str) -> tuple[Optional[str], bool]:
        """One fresh pass over the Content lists. BOTH tabs are searched for the exact id, whatever orientation the
        clip is: Studio files a video by its length, so a vertical clip over 3 minutes is on the Videos tab, not on
        Shorts (E42 clip 17 V, 5:16). The spec's own tabs go first. The walk stops after the page that has the row."""
        own = tuple(getattr(spec, "title_tabs", CONTENT_TABS))
        tabs = own + tuple(t for t in CONTENT_TABS if t not in own)
        linking = []
        unreadable = []
        for tab in tabs:
            try:  # one tab that fails to load on this pass (empty, no paginator, a page that does not change) is no match
                for _tab, row in self._iter_list_rows(spec.channel, (tab,), phase_prefix=None,
                                                      purpose="the schedule read-back"):
                    hrefs = row.locator("a[href]").evaluate_all("els => els.map(e => e.getAttribute('href') || '')")
                    if any(_is_target_href(h, video_id) for h in hrefs):
                        cells = row.get_by_role("cell")
                        linking.append([cells.nth(j).inner_text() for j in range(cells.count())])
                        self.stop_after_page = True  # finish this page (a second link would be refused), read no more
            except StudioError as e:
                unreadable.append(f"the {tab} tab: {e.detail}")
            if linking:
                break
        if not linking:
            seen = f" ({'; '.join(unreadable)})" if unreadable else ""
            return f"no Content-list row links to video {video_id}{seen}", False
        if len(linking) > 1:
            return f"{len(linking)} Content-list rows link to video {video_id}; refusing to guess", True
        texts = linking[0]
        if _squash(_row_title(texts)) != _squash(spec.title):
            return f"the Content-list row for video {video_id} is titled {_row_title(texts)[:80]!r}, not {spec.title!r}", True
        title_cell = next(i for i, t in enumerate(texts) if _row_title([t]))
        rest = " ".join(_squash(t) for t in texts[title_cell + 1:])
        if ROW_NOT_SCHEDULED_RE.search(rest):
            return f"the Content-list row for video {video_id} shows {_squash(rest)[:80]!r}, not Scheduled", True
        if not SCHEDULED_WORD_RE.search(rest):
            return f"the Content-list row for video {video_id} does not read Scheduled ({_squash(rest)[:80]!r})", True
        dates = [f"{m.group(1).capitalize()} {int(m.group(2))}, {m.group(3)}" for m in LIST_DATE_RE.finditer(rest)]
        if not dates:
            return f"the Content-list row for video {video_id} shows no date (expected {want})", True
        if any(d != want for d in dates):
            return f"the Content-list row for video {video_id} shows {dates}, expected {want} ({SHOW_ZONE_NAME})", True
        return None, True

    def _thumbnail_problem(self) -> Optional[str]:
        """On the freshly loaded edit page: the section shows `Uploaded thumbnail` and, if a file was chosen in this run,
        the header image is not the one from before (so an older custom thumbnail's label cannot pass)."""
        deadline = _now() + THUMBNAIL_LABEL_TIMEOUT_S
        while _loc(self.page, "thumbnail_uploaded").count() != 1:
            if _now() >= deadline:
                return (f"the thumbnail section does not show 'Uploaded thumbnail' "
                        f"(waited {THUMBNAIL_LABEL_TIMEOUT_S}s)")
            _sleep(LIST_POLL_S)
        if self.thumb_chosen:
            now = self._wait_thumbnail_identity()
            if now is None:
                return "the video's header image could not be read to see that the thumbnail changed"
            before_id, before_v = _thumbnail_version(self.thumb_before or "")
            now_id, now_v = _thumbnail_version(now)
            if now_id != before_id:
                return f"the header image is for video id {now_id!r}, not {before_id!r}"
            if now_v is None or now_v == before_v:
                return (f"the thumbnail image did not change (header image v= is {now_v!r}, was {before_v!r}; "
                        f"only a new v= counts)")
        return None

    def _confirm_stored_category(self, label: Optional[str]) -> None:
        """The dialog may offer no Category box (it is then listed in self.skipped as 'not set'), yet Studio stores the
        channel's default category. On the fresh edit page, with the advanced section open (a toggle, not a save), read
        the stored value: when it equals the label the note was wrong and is dropped. Any other value, or a page that
        shows no single category control, leaves the note in place. Never a failure, never a click on the control
        (enforced by tests/test_youtube_studio_clips.py::test_confirming_the_stored_category_never_fails_or_clicks_it_when_no_note_was_added
        and ::test_a_stored_category_that_cannot_be_read_as_one_value_keeps_the_note)."""
        if label is None or "category" not in self.skipped:
            return
        p = self.page
        if not _visible(p, "category_stored") and _visible(p, "show_more"):
            self._unique("show_more", "the 'Show advanced settings' button").click()
        loc = _loc(p, "category_stored")
        if loc.count() != 1 or _squash(loc.first.inner_text()) != label:
            return
        self.skipped.remove("category")
        _say(f"[youtube] category is {label!r} (read back on the edit page); the earlier 'NOT set' note does not apply", err=True)

    def _stored_language_problem(self, label: str) -> Optional[str]:
        """On the freshly loaded edit page the advanced section is collapsed: open it (a toggle, not a save), read the
        language trigger and compare its value with the label. None when equal, else the message."""
        p = self.page
        if not _visible(p, "language_box"):
            if not _visible(p, "show_more"):
                return "the language box and the 'Show advanced settings' button are both missing on the edit page"
            self._unique("show_more", "the 'Show advanced settings' button").click()
        loc = _loc(p, "language_box")
        if loc.count() != 1:
            return f"the language box matches {loc.count()} elements on the edit page, not exactly one"
        stored = _language_shown(loc.first)
        return None if stored == label else _not_persisted("language", label, stored)

    def _thumbnail_identity(self) -> Optional[str]:
        try:
            src = self.page.evaluate(THUMBNAIL_IDENTITY_JS)
        except Exception:
            return None
        return src if isinstance(src, str) and src else None

    def _wait_thumbnail_identity(self) -> Optional[str]:
        """The header image's src, waiting up to UI_TIMEOUT_S for it to render; None if it never does."""
        deadline = _now() + UI_TIMEOUT_S
        while True:
            src = self._thumbnail_identity()
            if src is not None or _now() >= deadline:
                return src
            _sleep(POLL_S)

    def _choose_thumbnail(self, thumbnail: Path) -> None:
        """On a video's edit page: click the one `Upload file` control of the thumbnail section, give the chooser the
        file, then wait for the PREVIEW: the `Upload file` control is gone (the new image takes its place) and Save is
        enabled. The label `Uploaded thumbnail` is NOT waited for here: Studio shows it only after Save (the caller
        saves, then _readback checks it on a fresh load). Studio's daily limit is a named failure."""
        p = self.page
        control = self._unique("thumbnail_button", "the thumbnail 'Upload file' control")
        self.thumb_before = self._wait_thumbnail_identity()
        if self.thumb_before is None:  # without it the read-back could not tell a new image from the old one
            raise self.fail(f"the video's header image could not be read within {UI_TIMEOUT_S}s, so a changed "
                            f"thumbnail could not be told from the old one; nothing was chosen")
        self.thumb_chosen = True
        with p.expect_file_chooser() as chooser:
            control.click()
        chooser.value.set_files(str(thumbnail))
        deadline = _now() + UI_TIMEOUT_S
        while True:
            if THUMBNAIL_LIMIT_RE.search(p.inner_text("body")):
                raise self.fail("Studio refused the thumbnail: Daily custom thumbnail limit reached; the video exists "
                                "without it. Set the thumbnail by hand, or retry after the limit resets")
            if _loc(p, "thumbnail_button").count() == 0:
                if _loc(p, "edit_save").first.is_enabled():
                    return
                what = "Save is still disabled"
            else:
                what = "the section still shows 'Upload file'"
            if _now() >= deadline:
                raise self.fail(f"Studio did not accept the thumbnail: {what} {UI_TIMEOUT_S}s after the file was "
                                f"chosen (nothing was saved)")
            _sleep(POLL_S)

    def _save_edit_page(self) -> None:
        """Click the edit page's one Save and wait until it is done: 'Saving...' gone and Save disabled again (a page
        with no unsaved change has Save disabled, live 2026-12-23). The caller then loads the page afresh; leaving
        while Save is pending could drop the change."""
        self._wait_enabled("edit_save", UI_TIMEOUT_S)
        self._unique("edit_save", "the edit page's Save").click()
        self._wait_saved(UI_TIMEOUT_S)
        deadline = _now() + UI_TIMEOUT_S
        while _loc(self.page, "edit_save").first.is_enabled():
            if _now() >= deadline:
                raise self.fail(f"Save is still enabled {UI_TIMEOUT_S}s after it was clicked: the change was not "
                                f"saved")
            _sleep(POLL_S)

    def _set_thumbnail_on_edit_page(self, video_id: str, thumbnail: Path) -> None:
        """Open the saved video's edit page, set the thumbnail there and Save. (The upload dialog's Details step for a
        Short has no thumbnail control that was verified live; the edit page has one.)"""
        p = self.page
        self.phase_to("thumbnail")
        try:
            p.goto(f"{STUDIO_URL}/video/{video_id}/edit", wait_until="domcontentloaded")
            _wait_visible(p, "title_box", UI_TIMEOUT_S)
        except Exception as e:
            raise self.fail(f"video {video_id} could not be opened on its Studio page to set the thumbnail "
                            f"({type(e).__name__}: {e})") from e
        self._choose_thumbnail(thumbnail)
        self._save_edit_page()

    def replace_thumbnail(self, job: ThumbnailJob, before: Optional[Callable[[ThumbnailJob], None]] = None) -> str:
        """Replace the thumbnail of an existing Scheduled or Public video, and nothing else. Opens the edit page, refuses
        any other visibility before a click, calls `before(job)` (the caller's crash-safe record of the attempt), gives
        the new card to the thumbnail section (Options > Change when a custom thumbnail exists, `Upload file` when none
        does), clicks Save, then reloads until the header image's v= differs from the one seen before. Returns the new
        v=. A change that never shows is a StudioError: the caller must not record the new hash then."""
        p, vid = self.page, job.video_id
        self.phase_to("open-video")
        try:
            p.goto(f"{STUDIO_URL}/video/{vid}/edit", wait_until="domcontentloaded")
            _wait_visible(p, "title_box", UI_TIMEOUT_S)
        except Exception as e:
            raise self.fail(f"video {vid} could not be opened on its Studio page ({type(e).__name__}: {e})") from e
        shown = edit_page_visibility(p.inner_text("body"))
        if shown not in ("Scheduled", "Public"):
            raise self.fail(f"video {vid} is shown as {shown or 'an unreadable visibility'}; only a Scheduled or Public "
                            f"video's thumbnail is replaced here; nothing was changed")
        self.thumb_before = self._wait_thumbnail_identity()
        if self.thumb_before is None:
            raise self.fail(f"the header image of video {vid} could not be read, so a changed thumbnail could not be "
                            f"told from the old one; nothing was changed")
        before_id, before_v = _thumbnail_version(self.thumb_before)
        if before_id != vid:
            raise self.fail(f"the header image is for video id {before_id!r}, not {vid!r}; nothing was changed")
        if before_v is None:  # no v= to compare with: any later v= would pass as a change, so nothing is proven
            raise self.fail(f"the header image of video {vid} has no v= before the change, so a changed thumbnail "
                            f"could not be told from the old one; nothing was changed")
        if before is not None:
            before(job)
        self.phase_to("thumbnail")
        if _loc(p, "thumbnail_uploaded").count() == 1:
            self._change_uploaded_thumbnail(job.thumbnail)
        elif _loc(p, "thumbnail_button").count() == 1:
            self._choose_thumbnail(job.thumbnail)
        else:
            raise self.fail("the thumbnail section shows neither an 'Uploaded thumbnail' tile nor an 'Upload file' "
                            "control exactly once; nothing was changed")
        self.thumb_chosen = True
        self._save_edit_page()
        return self._await_new_thumbnail(vid, before_v)

    def _change_uploaded_thumbnail(self, thumbnail: Path) -> None:
        """Hover the saved tile, open its Options menu, Change > file chooser; wait for the preview (Save enabled)."""
        p = self.page
        tile = p.evaluate(THUMBNAIL_TILE_JS)
        if not tile:
            raise self.fail("the 'Uploaded thumbnail' tile was not found exactly once; nothing was changed")
        p.mouse.move(tile[0], tile[1])
        _sleep(1)
        options = p.evaluate(THUMBNAIL_OPTIONS_JS)
        if not options:
            raise self.fail("the thumbnail tile's Options button did not appear on hover; nothing was changed")
        p.mouse.move(options[0], options[1])
        p.mouse.click(options[0], options[1])
        _sleep(1)
        item = self._unique("thumbnail_change", "the thumbnail menu's 'Change' item")
        self.file_chosen = True
        with p.expect_file_chooser() as chooser:
            item.click()
        chooser.value.set_files(str(thumbnail))
        deadline = _now() + UI_TIMEOUT_S
        while True:
            if THUMBNAIL_LIMIT_RE.search(p.inner_text("body")):
                raise self.fail("Studio refused the thumbnail: Daily custom thumbnail limit reached; the video keeps "
                                "its old thumbnail. Retry after the limit resets")
            if _loc(p, "edit_save").first.is_enabled():
                return
            if _now() >= deadline:
                raise self.fail(f"Studio did not accept the thumbnail: Save is still disabled {UI_TIMEOUT_S}s after the "
                                f"file was chosen (nothing was saved)")
            _sleep(POLL_S)

    def _await_new_thumbnail(self, video_id: str, before_v: Optional[str]) -> str:
        """After Save: reload the edit page until the header image of THIS video has a v= other than `before_v`.
        YouTube may serve the old image for a minute or more, so an unchanged read is not a verdict until the wait
        (THUMBNAIL_PROPAGATION_S) is spent."""
        p = self.page
        self.phase_to("verify-thumbnail")
        deadline = _now() + THUMBNAIL_PROPAGATION_S
        seen: Optional[str] = None
        while True:
            try:
                p.goto(f"{STUDIO_URL}/video/{video_id}/edit", wait_until="domcontentloaded")
                _wait_visible(p, "title_box", UI_TIMEOUT_S)
            except Exception as e:
                raise self.fail(f"video {video_id} could not be reloaded to check its thumbnail "
                                f"({type(e).__name__}: {e})") from e
            src = self._wait_thumbnail_identity()
            if src is not None:
                now_id, now_v = _thumbnail_version(src)
                if now_id != video_id:
                    raise self.fail(f"the header image is for video id {now_id!r}, not {video_id!r}")
                seen = now_v
                if now_v is not None and now_v != before_v:
                    return now_v
            if _now() >= deadline:
                raise self.fail(f"the thumbnail image did not change (header image v= is {seen!r}, was {before_v!r}) "
                                f"{THUMBNAIL_PROPAGATION_S}s after Save; the new hash is not recorded")
            _sleep(THUMBNAIL_PROPAGATION_POLL_S)

    def _type_over(self, loc: Any, text: str, what: str) -> None:
        """Replace what a schedule input holds with `text` and press Enter. The input is clicked, then the KEYBOARD does
        the rest: select all, Backspace, the text, Enter (live 2026-12-23: Playwright's per-locator press did nothing in
        the time input, and typing without clearing APPENDS to the old value)."""
        kb = self.page.keyboard
        loc.click()
        self._require_focus(loc, what)
        kb.press("ControlOrMeta+A")
        kb.press("Backspace")
        kb.type(text, delay=KEY_DELAY_MS)
        kb.press("Enter")

    def _set_schedule(self, when: datetime) -> None:
        """On the Visibility step: open the Schedule section, enter the date and time by typing, and check by reading the
        dialog back that it shows the requested instant in Eastern. Raises before the final button is touched on any
        mismatch. Pressing Schedule is the caller's step (_press_schedule). No visibility radio is ever clicked."""
        p = self.page
        if not _visible(p, "schedule_date_trigger"):
            self._wait_unique("schedule_expander", "the Schedule section's 'Click to expand' button").click()
            try:
                _wait_visible(p, "schedule_date_trigger", UI_TIMEOUT_S)
            except Exception as e:
                raise RuntimeError(f"the Schedule section did not open: no date shown after the click "
                                   f"({type(e).__name__})") from e
        date_text, time_text = _studio_date(when), _studio_time(when)
        trigger = self._unique("schedule_date_trigger", "the schedule date button")
        trigger.click()
        self._type_over(self._unique("schedule_date_input", "the 'Enter date' box"), date_text, "schedule date")
        if _loc(p, "schedule_date_input").count():  # Studio keeps the picker open on a date it does not accept
            raise RuntimeError(f"schedule date {date_text!r} was not accepted: the date picker is still open")
        shown = _squash(trigger.inner_text())
        if shown != date_text:
            raise RuntimeError(f"schedule date reads {shown!r}, expected {date_text!r}")
        box = self._unique("schedule_time_input", "the schedule time box")
        self._type_over(box, time_text, "schedule time")
        got = _squash(box.input_value())
        if got != time_text:
            raise RuntimeError(f"schedule time reads {got!r}, expected {time_text!r}")
        # the note is an icon: its text is empty and the zone is in its aria-label (live 2026-12-23)
        m = ZONE_NOTE_RE.search(self._unique("schedule_zone", "the time zone note").get_attribute("aria-label") or "")
        off = when.utcoffset() or timedelta(0)
        minutes = int(off.total_seconds() // 60)
        want = f"{'+' if minutes >= 0 else '-'}{abs(minutes) // 60:02d}{abs(minutes) % 60:02d}"
        if not m or m.group(1) != want:
            raise RuntimeError(f"the time zone note reads {m.group(0) if m else 'nothing readable'}, expected "
                               f"(GMT{want}) = {SHOW_ZONE_NAME} on {when:%Y-%m-%d}")
        if _squash(trigger.inner_text()) != date_text or _squash(box.input_value()) != time_text:
            raise RuntimeError("the schedule date or time changed after it was entered")  # the final look, before Schedule

    def _press_schedule(self) -> None:
        """Press the dialog's one `Schedule` button. Anything else (Publish, Save, Done) is never pressed here."""
        loc = _loc(self.page, "schedule_button")
        n = loc.count()
        if n != 1:
            raise RuntimeError(f"the dialog shows {n} Schedule buttons, not exactly one; nothing was pressed "
                               f"(a Publish button would go live at once)")
        if not loc.first.is_enabled():
            raise RuntimeError("the Schedule button is disabled; nothing was pressed")
        loc.first.click()

    def _await_scheduled_dialog(self, when: datetime, video_id: str = "") -> Optional[_Dialog]:
        """After Schedule: success is the 'Video scheduled' dialog whose text names exactly the requested instant (Eastern
        wall clock). The Visibility dialog stays in the DOM behind it (live 2026-12-23), so that is not a failure.
        Returns that dialog, not yet closed (a new upload still reads its Video link), or None if every dialog is gone.
        A 'Video scheduled' dialog with another date or time fails at once; any other dialog that stays is waited for
        and then fails with the 'still open' message."""
        want = when.replace(tzinfo=None)
        named = f" (video {video_id})" if video_id else ""
        deadline = _now() + UI_TIMEOUT_S
        while True:
            open_ = _dialogs(self.page)
            if not open_:
                return None
            done = [d for d in open_ if _fold(d.heading) == SCHEDULED_HEADING]
            if len(done) > 1:
                raise self.fail(f"{len(done)} 'Video scheduled' dialogs are shown; nothing was clicked{named}")
            if done and all(d is done[0] or _is_visibility_dialog(d) for d in open_):
                if _scheduled_dialog_time(done[0].text) != want:
                    raise self.fail(f"the 'Video scheduled' dialog says {redact(_squash(done[0].text))[:120]!r}, not "
                                    f"{_studio_date(when)} at {_studio_time(when)} (Eastern); the video may be "
                                    f"scheduled wrongly: check it in Studio{named}")
                return done[0]
            if _now() >= deadline:
                raise self.fail(f"the Visibility dialog is still open {UI_TIMEOUT_S}s after Schedule was pressed "
                                f"(dialogs: {', '.join(repr(_first_line(d.text)[:60]) for d in open_)})")
            _sleep(POLL_S)

    def _close_scheduled_dialog(self, d: Optional[_Dialog]) -> None:
        """Close the 'Video scheduled' dialog with its Close (or Done) button, then check (bounded) that it is gone.
        Nothing else is ever pressed. The video is already scheduled and is read back next, so a dialog that cannot
        be closed is a note on the result (self.skipped), not a failure."""
        if d is None:
            return
        hits = [i for i, k in enumerate(d.keys) if k in SCHEDULED_CLOSE_BUTTONS]
        if not hits:
            self._note_unclosed("no Close or Done button on the 'Video scheduled' dialog; nothing was clicked")
            return
        d.shown[hits[0]].click()
        deadline = _now() + SCHEDULED_CLOSE_TIMEOUT_S
        while any(_fold(x.heading) == SCHEDULED_HEADING for x in _dialogs(self.page)):
            if _now() >= deadline:
                self._note_unclosed(f"the 'Video scheduled' dialog did not close within {SCHEDULED_CLOSE_TIMEOUT_S}s")
                return
            _sleep(POLL_S)

    def _note_unclosed(self, note: str) -> None:
        _say(f"[youtube] NOTE: {note}", err=True)
        self.skipped.append(note)

    def _finish_schedule_dialog(self, when: datetime, video_id: str = "") -> None:
        self._close_scheduled_dialog(self._await_scheduled_dialog(when, video_id))

    def schedule_draft(self, video_id: str, spec: UploadSpec) -> None:
        """Schedule an EXISTING private draft: open its edit page, check the id, the exact title and that it is a draft,
        make sure its custom thumbnail is saved, open the Visibility dialog, check it says it is private and not
        scheduled, enter the schedule, press Schedule and read the saved video back. Nothing is uploaded."""
        p = self.page
        self.phase_to("open-video")
        edit_url = f"{STUDIO_URL}/video/{video_id}/edit"
        try:
            p.goto(edit_url, wait_until="domcontentloaded")
            _wait_visible(p, "title_box", UI_TIMEOUT_S)
        except Exception as e:
            raise self.fail(f"video {video_id} could not be opened on its Studio page ({type(e).__name__}: {e})") from e
        if _video_path(p.url) != f"/video/{video_id}/edit":
            raise self.fail(f"the edit page opened {_video_path(p.url)}, not /video/{video_id}/edit; nothing was changed")
        title = _read(_loc(p, "title_box").first)
        if _squash(title) != _squash(spec.title):
            raise self.fail(f"video {video_id} is titled {redact(title)[:80]!r}, not {spec.title!r}; nothing was changed")
        body = p.inner_text("body")
        if not DRAFT_TEXT_RE.search(body) or SCHEDULED_WORD_RE.search(body):
            raise self.fail(f"video {video_id} is not shown as an unscheduled draft ('This video is in a draft state'); "
                            f"only a private draft is scheduled this way; nothing was changed")

        self.phase_to("thumbnail-check")
        if _loc(p, "thumbnail_uploaded").count() == 1:
            _say("[youtube] the custom thumbnail is already saved")
        else:
            _say("[youtube] the draft has no custom thumbnail yet (the first run stopped before that step): setting it")
            self._set_thumbnail_on_edit_page(video_id, spec.thumbnail)
            p.goto(edit_url, wait_until="domcontentloaded")
            _wait_visible(p, "title_box", UI_TIMEOUT_S)
            problem = self._thumbnail_problem()
            if problem:
                raise self.fail(f"video {video_id}: {problem}; nothing was scheduled")

        self.phase_to("schedule")
        self._wait_unique("edit_draft_button", "the 'Edit draft' button").click()
        self._wait_unique("visibility_tab", "the dialog's Visibility tab").click()
        deadline = _now() + DIALOG_LOAD_TIMEOUT_S  # the dialog's text loads too: wait for the mark, never for a bad one
        while True:
            dialogs = _dialogs(p)
            text = " ".join(d.text for d in dialogs)
            if (len(dialogs) == 1 and SAVED_AS_PRIVATE_RE.search(text)) or SCHEDULED_WORD_RE.search(text) \
                    or _now() >= deadline:
                break
            _sleep(DIALOG_POLL_S)
        if len(dialogs) != 1 or not SAVED_AS_PRIVATE_RE.search(text) or SCHEDULED_WORD_RE.search(text):
            raise self.fail(f"the dialog of video {video_id} does not read 'Saved as private' and unscheduled "
                            f"({len(dialogs)} dialog(s)); nothing was changed")
        self._set_schedule(spec.publish_at)
        self.phase_to("finish")
        self._press_schedule()
        self._finish_schedule_dialog(spec.publish_at, video_id)
        self.verify_saved(video_id, spec)

    def adopt_private(self, video_id: str, spec: UploadSpec) -> None:
        """Finish an existing PRIVATE video whose id is known (a test upload that stopped before its thumbnail): open
        its edit page, refuse unless its title is exactly the plan's and its visibility reads Private, then set the
        thumbnail and read everything back. Nothing is uploaded; no file is chosen."""
        p = self.page
        self.phase_to("open-video")
        try:
            p.goto(f"{STUDIO_URL}/video/{video_id}/edit", wait_until="domcontentloaded")
            _wait_visible(p, "title_box", UI_TIMEOUT_S)
        except Exception as e:
            raise self.fail(f"video {video_id} could not be opened on its Studio page ({type(e).__name__}: {e})") from e
        title = _read(_loc(p, "title_box").first)
        if _squash(title) != _squash(spec.title):
            raise self.fail(f"video {video_id} is titled {redact(title)[:80]!r}, not {spec.title!r}; "
                            f"nothing was changed")
        m = VISIBILITY_RE.search(p.inner_text("body"))
        if spec.visibility != "private" or not m or m.group(1).lower() != "private":
            raise self.fail(f"video {video_id} is not shown as Private (or the plan is not private); only a private "
                            f"test video is finished this way; nothing was changed")
        self._set_thumbnail_on_edit_page(video_id, spec.thumbnail)
        self.verify_saved(video_id, spec)

    def verify_saved(self, video_id: str, spec: UploadSpec) -> None:
        """Read the saved video back on its Studio page: title, description, visibility or schedule, thumbnail.

        Runs for every upload, public ones included, before the id is accepted. Any difference is a failure.
        The visibility and schedule wording and the thumbnail element are unverified selectors (see SELECTORS).
        """
        self.phase_to("verify-in-studio")
        results = self._readback(video_id, spec)
        problems = [prob for _, prob in results if prob]
        if problems:
            raise self.fail(_saved_mismatch(video_id, results, "is saved"))

    def _wait_saved(self, timeout_s: int) -> None:
        deadline = _now() + timeout_s
        while re.search(r"\bSaving\.\.\.", self.page.inner_text("body")):
            if _now() >= deadline:
                raise self.fail(f"Studio still shows 'Saving...' after {timeout_s}s")
            _sleep(POLL_S)

    def _unique(self, key: str, what: str) -> Any:
        """The one element for `key`. Zero or several is refused: a duplicate name is never guessed at."""
        loc = _loc(self.page, key)
        n = loc.count()
        if n != 1:
            raise self.fail(f"{what} matches {n} elements on the page, not exactly one; nothing was changed for it")
        return loc.first

    def _wait_unique(self, key: str, what: str, timeout_s: int = DIALOG_LOAD_TIMEOUT_S) -> Any:
        """Like _unique, for an element of a dialog that may still be loading: zero matches are polled for up to
        timeout_s, then refused; more than one match is refused at once (never `.first`)."""
        deadline = _now() + timeout_s
        while _loc(self.page, key).count() == 0 and _now() < deadline:
            _sleep(DIALOG_POLL_S)
        return self._unique(key, what)

    def _unique_checked(self, key: str, what: str) -> None:
        loc = self._unique(key, what)
        loc.click()
        if not loc.is_checked():
            raise RuntimeError(f"{what} did not become selected")

    def _click_visibility_done(self) -> None:
        """Done inside the visibility editor, if one is open: exactly one editor with exactly one Done."""
        editors = [d for d in _dialogs(self.page) if "visibility" in _fold(d.text) and "done" in d.keys]
        if not editors:
            return
        done_count = sum(d.keys.count("done") for d in editors)
        if len(editors) != 1 or done_count != 1:
            raise self.fail(f"the visibility editor shows {done_count} Done buttons; refusing to choose one")
        d = editors[0]
        d.shown[d.keys.index("done")].click()

    def _await_list_rows(self) -> Any:
        """The Content list's rows, once its DATA rows are all there. The table's header row (columnheader elements,
        no cells) and placeholder rows with no title are never counted. Loaded means data rows > 0, unchanged
        between two polls, and, when the footer range ('1-30 of 214') is readable, exactly as many as that range
        (a short last page passes). At LIST_TIMEOUT_S anything else is a refusal by name: unsettled or mismatched
        rows are never returned, and no rows is never 'the title is free'. No empty-state text of Studio has been
        observed, so an empty list is not recognised as such."""
        rows = self.page.get_by_role("row")
        deadline = _now() + LIST_TIMEOUT_S
        last = -1
        while True:
            n, data = _list_state(rows)
            footer = self._page_range()
            want = footer[1] - footer[0] + 1 if footer else None
            if data > 0 and data == last and (want is None or data == want):
                return rows
            if _now() >= deadline:
                if data == 0:
                    seen = "only the table header" if n else "no rows"
                    raise self.fail(f"the Content list did not load: {seen} and no video rows after "
                                    f"{LIST_TIMEOUT_S}s (still loading, or empty); nothing was changed")
                if want is not None and data != want:
                    raise self.fail(f"the Content list did not load: {data} data rows but the footer says items "
                                    f"{footer[0]}-{footer[1]} ({want} rows) after {LIST_TIMEOUT_S}s; "
                                    f"nothing was changed")
                raise self.fail(f"the Content list did not settle: its row count was still changing after "
                                f"{LIST_TIMEOUT_S}s; nothing was changed")
            last = data
            _sleep(LIST_POLL_S)

    def resume(self, spec: ResumeSpec) -> None:
        """Finish an existing draft: fill, set thumbnail, audience and visibility, Save, then read back. No file input.

        The proof is structural and comes first: the standard open (signed-out, chooser), then the Content list at the
        exact channel's path, with exactly one row linking this video whose status cell reads exactly 'Draft'. Only
        then the edit page, whose path must be exactly this video's. Before the proof the only click allowed is a
        strict announcement (_dismiss refuses anything else before clicking).
        """
        p = self.page
        self.phase_to("open-draft")
        self.open(spec.channel)  # the dashboard: signed-out and channel-chooser handling, reads only
        self.phase_to("prove-draft")
        p.goto(f"{STUDIO_URL}/channel/{spec.channel}/videos/upload", wait_until="domcontentloaded")
        problem = _list_problem(p.url, spec.channel)
        if problem:
            raise self.fail(f"{problem}; nothing was changed")
        self._dismiss()  # strict announcements only, and only after the channel check; nothing else is clicked
        problem = _draft_row_problem(self._await_list_rows(), spec.video_id)
        if problem:
            raise self.fail(f"{problem}; nothing was changed")

        self.phase_to("open-draft")
        p.goto(f"{STUDIO_URL}/video/{spec.video_id}/edit", wait_until="domcontentloaded")
        if _video_path(p.url) != f"/video/{spec.video_id}/edit":
            raise self.fail(f"the edit page opened {_video_path(p.url)}, not /video/{spec.video_id}/edit; "
                            f"nothing was changed")
        windows = _status_windows(p.inner_text("body"))
        for status in windows:
            if re.search(r"\b(?:public|unlisted|scheduled|premieres?|published)\b", status):
                raise self.fail(f"the edit page's Visibility line reads {status!r}: video {spec.video_id} is not a "
                                f"draft on the page any more; nothing was changed")
        if not windows:
            _say("[youtube] WARNING: the edit page's Visibility control could not be read; the Content list's Draft "
                 "row is the only proof of the draft", err=True)
        self._dismiss()
        try:
            _wait_visible(p, "title_box", UI_TIMEOUT_S)
        except Exception as e:
            raise self.fail(f"the edit page of {spec.video_id} did not show its title box ({type(e).__name__})") from e

        self.phase_to("resume-title")
        self._fill_checked("title_box", spec.title, "title", unique=True)
        self.phase_to("resume-description")
        self._fill_checked("description_box", spec.description, "description", unique=True,
                           typed_at_urls=True)
        self.phase_to("resume-thumbnail")
        self._choose_thumbnail(spec.thumbnail)
        self.phase_to("resume-audience")
        self._unique_checked("not_made_for_kids", "'not made for kids'")
        self.phase_to("resume-language")
        self._set_language(spec.language)
        self.phase_to(f"resume-visibility-{spec.visibility}")
        if spec.publish_at is not None:
            self._unique_checked("visibility_schedule", "'Schedule'")
            self._fill_checked("schedule_date", _studio_date(spec.publish_at), "schedule date", unique=True)
            self._fill_checked("schedule_time", _studio_time(spec.publish_at), "schedule time", unique=True)
        else:
            self._unique_checked(f"visibility_{spec.visibility}", f"visibility {spec.visibility}")
        self._click_visibility_done()
        self._dismiss()

        self.phase_to("resume-save")
        self._save_edit_page()

        self.phase_to("resume-readback")
        results = self._readback(spec.video_id, spec)
        for field, problem in results:
            _say(f"[youtube] OK {field}" if problem is None else f"[youtube] FAIL {field} ({problem})")
        problems = [prob for _, prob in results if prob]
        if problems:
            raise self.fail(_saved_mismatch(spec.video_id, results, "was saved"))

    def resume_checked(self, spec: ResumeSpec) -> None:
        try:
            self.resume(spec)
        except (StudioError, NotSignedIn, ChannelChoice):
            raise
        except Exception as e:
            raise self.fail(f"{type(e).__name__}: {e}") from e


def _status_windows(body: str) -> list[str]:
    """Warning only: the text after each 'Visibility' label on the edit page. Never a proof of anything."""
    out = []
    for m in re.finditer(r"\bvisibility\b", body, re.IGNORECASE):
        lines = [ln for ln in body[m.start():].splitlines() if ln.strip()]
        out.append(_fold(" ".join(lines[:3])))
    return out


PUBLISHED_ROW_WORD_RE = re.compile(r"\b(?:public|unlisted|scheduled|premieres?|published|views?)\b")


def _video_path(href: str) -> str:
    return urlsplit(href).path


def _list_problem(url: str, channel: str) -> Optional[str]:
    """None if the Content list's final URL path is on `channel`: the exact id as a whole path segment."""
    path = urlsplit(url).path
    if not path.startswith(f"/channel/{channel}/"):
        return f"the Content list is at {path or '/'}, not on channel {channel} (exact path segment)"
    return None


EMPTY_CELL_TEXTS = frozenset({"", "-", "\u2014", "\u2013"})
DATE_CELL_RE = re.compile(r"^(?:[A-Za-z]{3,9}\.? \d{1,2}, \d{4}|\d{1,2}/\d{1,2}/\d{2,4}|\d{4}-\d{2}-\d{2})$")
DURATION_CELL_RE = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")
ROW_BLOCK_WORDS_RE = re.compile(
    r"\b(?:public|unlisted|private|scheduled|premieres?|published|views?|subscribers?)\b", re.IGNORECASE)


def _is_target_href(href: str, video_id: str) -> bool:
    return _video_path(href) in (f"/video/{video_id}/edit", f"/video/{video_id}")


def _host_ok(href: str) -> bool:
    """A relative link or studio.youtube.com over https. Anything else (another host, http, user info) is not ours."""
    parts = urlsplit(href)
    return parts.scheme in ("", "https") and parts.netloc.lower() in ("", "studio.youtube.com")


def _list_state(rows: Any) -> tuple[int, int]:
    """(all rows, data rows) of the Content list. A data row has cells and a title; the header row has only
    columnheaders and a placeholder (skeleton) row has no text."""
    n = rows.count()
    data = 0
    for i in range(n):
        cells = rows.nth(i).get_by_role("cell")
        if _row_title([cells.nth(j).inner_text() for j in range(cells.count())]):
            data += 1
    return n, data


def _paginator_problem(tab: str, rows: Any) -> str:
    n, data = _list_state(rows)
    note = (" (the list shows only its table header: it looked still loading)" if n and data == 0 else "")
    return (f"the {tab} tab shows no paginator (Next page button) with {data} data rows{note}; "
            f"the title lookup cannot tell whether this is the last page")


def _draft_row_problem(rows: Any, video_id: str) -> Optional[str]:
    """None if exactly one Content-list row links to this video and that row is a draft.

    The row links the video through its anchors: every /video/ anchor in the row must be this video, on a trusted
    host, and there must be at least one. The title (the first cell) is never evidence. Exactly one other cell must
    read exactly 'Draft'; every other cell must be empty, a date, or a duration, and carry no public, unlisted,
    private, scheduled, premiere, published, view or subscriber word. Any other text refuses.
    """
    n = rows.count()
    if n == 0:
        return "the Content list shows no rows (its structure is not as expected)"
    linking = []
    for i in range(n):
        row = rows.nth(i)
        hrefs = row.locator("a[href]").evaluate_all("els => els.map(e => e.getAttribute('href') || '')")
        if any(_is_target_href(h, video_id) for h in hrefs):
            linking.append((row, hrefs))
    if not linking:
        return f"no Content-list row links to video {video_id}"
    if len(linking) > 1:
        return f"{len(linking)} Content-list rows link to video {video_id}; refusing to guess"
    row, hrefs = linking[0]
    video_hrefs = [h for h in hrefs if _video_path(h).startswith("/video/")]
    for h in video_hrefs:
        if not _host_ok(h):
            return f"the row for video {video_id} links to an untrusted host ({h!r}); refusing"
    others = [h for h in video_hrefs if not _is_target_href(h, video_id)]
    if others:
        return f"the row for video {video_id} also links to other videos ({others}); refusing to guess"
    cells = row.get_by_role("cell")
    texts = [_squash(cells.nth(j).inner_text()) for j in range(cells.count())]
    if len(texts) < 2:
        return f"the row for video {video_id} has no status cell besides its title (cells: {texts})"
    rest = texts[1:]
    if rest.count("Draft") != 1:
        return f"the row for video {video_id} has no single status cell reading exactly 'Draft' (cells: {texts})"
    for text in rest:
        if text == "Draft":
            continue
        if ROW_BLOCK_WORDS_RE.search(text):
            return f"the row for video {video_id} shows a published-like word ({text!r}); it is not a draft"
        if text in EMPTY_CELL_TEXTS or DATE_CELL_RE.match(text) or DURATION_CELL_RE.match(text):
            continue
        return f"the row for video {video_id} has an unexpected cell text ({text!r}); refusing to guess"
    return None


def _wait_visible_locator(loc: Any, timeout_s: int) -> None:
    loc.wait_for(state="visible", timeout=timeout_s * 1000)


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------

def check_login(channel: Optional[str] = None, *, launch: Optional[Callable[..., Any]] = None) -> int:
    """Headless and read-only: opens Studio, reads where it went, and returns the exit code."""
    try:
        ctx = _open_context(headless=True, launch=launch)
    except StudioError as e:
        _say(str(e), err=True)
        return 1
    try:
        StudioPage(_first_page(ctx), "check-login").open(channel)
    except NotSignedIn as e:
        _say(redact(f"not signed in: {e}. Run: {LOGIN_COMMAND}"), err=True)
        return EXIT_NOT_SIGNED_IN
    except ChannelChoice as e:
        _say(redact(str(e)), err=True)
        return EXIT_CHANNEL_CHOICE
    except StudioError as e:
        _say(str(e), err=True)
        return 1
    finally:
        ctx.close()
    _say("signed in to YouTube Studio")
    return 0


def login(*, timeout_s: int = LOGIN_TIMEOUT_S, launch: Optional[Callable[..., Any]] = None) -> int:
    """Headed: a human signs in by hand. This never types, fills or reads credentials or cookies."""
    ctx = _open_context(headless=False, launch=launch)
    try:
        page = _first_page(ctx)
        studio = StudioPage(page, "login")
        studio.phase_to("login-window")
        page.goto(STUDIO_URL, wait_until="domcontentloaded")
        _say(f"A browser window is open at YouTube Studio. Sign in there yourself. This script does not type "
             f"or read credentials, and it does not read cookies. Waiting up to {timeout_s // 60} minutes.")
        deadline = _now() + timeout_s
        while _now() < deadline:
            try:
                st = studio.state()
            except Exception:  # the page is mid-redirect; look again
                st = "loading"
            if st in ("ready", "chooser"):
                _say(f"signed in. The profile is kept at {PROFILE_DIR}")
                return 0
            _sleep(3)
        _say("not signed in before the timeout; nothing was saved", err=True)
        return 1
    finally:
        ctx.close()


def resolve_headed(option: bool, environ: Optional[Mapping[str, str]] = None) -> bool:
    """--headed wins. Without it, SIB_YOUTUBE_HEADED=1 shows the window; any other value (or none) is headless."""
    if option:
        return True
    env = os.environ if environ is None else environ
    return env.get(HEADED_ENV, "") == "1"


def upload_video(spec: UploadSpec, *, launch: Optional[Callable[..., Any]] = None, headed: bool = False) -> UploadResult:
    """Upload and publish per `spec`. Raises NotSignedIn / ChannelChoice before any side effect, StudioError after.

    `headed` changes only the launch mode: the same steps, clicks and checks run in a visible window.
    """
    checked = validate(spec)
    if spec.video_sha256:
        checked = replace(checked, sha256=spec.video_sha256)
    if headed:
        _say(HEADED_LOG, err=True)
    try:
        ctx = _open_context(headless=not headed, launch=launch)
    except StudioError as e:
        e.upload_started = False  # no page was opened, so nothing was sent
        raise
    studio: Optional[StudioPage] = None
    try:
        studio = StudioPage(_first_page(ctx), f"Episode{spec.episode:02d}")
        studio.open(spec.channel)
        if spec.refuse_if_title_exists:
            ids = [i for i in studio.title_video_ids(spec.channel, spec.title, spec.title_tabs)
                   if i not in spec.title_ok_video_ids]
            if ids:
                raise TitleExists(spec.title, ids)
        return studio.upload(spec, checked)
    except BaseException as e:  # Ctrl-C and the like close the browser, and a transfer may be running with it
        # the caller (upload-clip's ledger) reads this: False only if no file was ever given to the browser
        e.upload_started = studio.file_chosen if studio is not None else False  # type: ignore[attr-defined]
        if studio is not None and not isinstance(e, StudioError):
            warning = studio.upload_warning()
            if warning:
                _say(f"[youtube] {warning}.", err=True)
        if studio is not None:
            studio.settle_quietly()  # closing the browser mid-save loses the typed title and description
        raise
    finally:
        ctx.close()


def adopt_video(spec: UploadSpec, video_id: str, *, launch: Optional[Callable[..., Any]] = None,
                headed: bool = False) -> UploadResult:
    """Set the thumbnail on, and read back, an existing private video (see StudioPage.adopt_private). No upload."""
    check_resume_id(video_id)
    if headed:
        _say(HEADED_LOG, err=True)
    ctx = _open_context(headless=not headed, launch=launch)
    try:
        studio = StudioPage(_first_page(ctx), f"Episode{spec.episode:02d}")
        studio.open(spec.channel)
        try:
            studio.adopt_private(video_id, spec)
        except (StudioError, NotSignedIn, ChannelChoice):
            raise
        except Exception as e:
            raise studio.fail(f"{type(e).__name__}: {e}") from e
        return UploadResult(video_id=video_id, skipped=tuple(studio.skipped))
    finally:
        ctx.close()


def schedule_existing(spec: UploadSpec, video_id: str, *, launch: Optional[Callable[..., Any]] = None,
                      headed: bool = False) -> UploadResult:
    """Schedule an existing private draft (see StudioPage.schedule_draft) and read it back. No upload, no file chosen.

    Raises SpecError before a browser is opened; NotSignedIn / ChannelChoice / StudioError after."""
    check_resume_id(video_id)
    if spec.publish_at is None:
        raise SpecError("scheduling an existing draft needs a schedule time")
    _check_plan(spec.title, spec.description, spec.thumbnail, spec.visibility, spec.publish_at)
    if headed:
        _say(HEADED_LOG, err=True)
    ctx = _open_context(headless=not headed, launch=launch)
    try:
        studio = StudioPage(_first_page(ctx), f"Episode{spec.episode:02d}")
        studio.open(spec.channel)
        try:
            studio.schedule_draft(video_id, spec)
        except (StudioError, NotSignedIn, ChannelChoice):
            raise
        except Exception as e:
            raise studio.fail(f"{type(e).__name__}: {e}") from e
        return UploadResult(video_id=video_id, skipped=tuple(studio.skipped))
    finally:
        ctx.close()


def replace_thumbnails(jobs: list[ThumbnailJob], *, channel: Optional[str],
                       before: Optional[Callable[[ThumbnailJob], None]] = None,
                       after: Optional[Callable[[ThumbnailJob, str], None]] = None,
                       launch: Optional[Callable[..., Any]] = None, headed: bool = False) -> None:
    """Replace the thumbnail of each existing Scheduled or Public video, one after another, in one browser.

    `before(job)` runs once the video is confirmed Scheduled or Public and before anything is clicked; `after(job, v)`
    only after the new image was seen on a fresh load. The first failure stops the run (the remaining videos are not
    touched): SpecError before a browser is opened; NotSignedIn / ChannelChoice / StudioError after."""
    for job in jobs:
        check_resume_id(job.video_id)
        _check_plan("x", "x", job.thumbnail, "private", None)
    if headed:
        _say(HEADED_LOG, err=True)
    ctx = _open_context(headless=not headed, launch=launch)
    try:
        studio = StudioPage(_first_page(ctx), "thumbnail-sync")
        studio.open(channel)
        for job in jobs:
            studio.thumb_chosen = False
            try:
                v = studio.replace_thumbnail(job, before)
            except (StudioError, NotSignedIn, ChannelChoice):
                raise
            except Exception as e:
                raise studio.fail(f"{type(e).__name__}: {e}") from e
            if after is not None:
                after(job, v)
    finally:
        ctx.close()


def resume_draft(spec: ResumeSpec, *, launch: Optional[Callable[..., Any]] = None, headed: bool = False) -> str:
    """Finish the existing draft `spec.video_id`. Returns the id after the saved page was read back.

    Raises SpecError before any browser is opened; NotSignedIn / ChannelChoice / StudioError after.
    """
    validate_resume(spec)
    if headed:
        _say(HEADED_LOG, err=True)
    ctx = _open_context(headless=not headed, launch=launch)
    studio: Optional[StudioPage] = None
    try:
        studio = StudioPage(_first_page(ctx), f"Episode{spec.episode:02d}")
        studio.resume_checked(spec)
        return spec.video_id
    except BaseException as e:
        if studio is not None and not isinstance(e, StudioError):
            warning = studio.upload_warning()
            if warning:
                _say(f"[youtube] {warning}.", err=True)
        raise
    finally:
        ctx.close()


def main(argv: Optional[list[str]] = None) -> int:
    load_nonsecret_env(ENV_PATH)
    parser = argparse.ArgumentParser(prog="python3 -m scripts.podcast_lib.youtube_studio",
                                     description="YouTube Studio sign-in for the SIB upload")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help="open a headed browser; sign in to YouTube Studio by hand")
    sub.add_parser("check-login", help="headless check: exit 0 signed in, 75 not signed in, 76 channel choice")
    from scripts.podcast_lib import youtube_clips  # imports this module, so it is loaded here, not at the top
    youtube_clips.register(sub)
    args = parser.parse_args(argv)
    try:
        if args.command in youtube_clips.COMMANDS:
            return youtube_clips.run(args)
        if args.command == "login":
            return login()
        return check_login(channel_from_env())
    except SpecError as e:
        _say(str(e), err=True)
        return 1
    except StudioError as e:
        _say(str(e), err=True)
        return 1


if __name__ == "__main__":
    # run the importable module, so youtube_clips (which imports it by name) shares this module's classes and state
    from scripts.podcast_lib.youtube_studio import main as _main
    sys.exit(_main())
