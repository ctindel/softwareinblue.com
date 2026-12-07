"""Upload a new episode to Spotify for Creators with cloakbrowser and the saved login profile.

    python3 -m scripts.podcast_lib.spotify_cloak_upload login                  # owner: visible browser, log in once
    python3 -m scripts.podcast_lib.spotify_cloak_upload check                  # headless: is the profile logged in?
    python3 -m scripts.podcast_lib.spotify_cloak_upload upload 46 --video V --cover C --thumbnail T [--publish-at 2026-12-08T10:00]

`upload` opens the dashboard with the saved profile, clicks New episode, uploads the master video, waits for the
upload and transcode, fills title / description (the YouTube description as HTML) / numbers / explicit / cover /
16:9 video thumbnail, then SCHEDULES at --publish-at
(Eastern wall time unless the value carries an offset) or, without it, SAVES A DRAFT.

Hard rules, enforced in Driver: nothing that deletes or publishes is ever clicked, with one exception (the stored
image in the wizard's thumbnail list and its confirm dialog, so the D2 thumbnail can take its place); the final
button must read exactly "Schedule", or "Save as draft"; every selector must match exactly one element; title, description and
schedule are read back before the final click; a --publish-at in the past or under 10 minutes ahead at the moment
of the final click is refused (a value without an offset must also be unambiguous in Eastern time: a DST gap or
fold is refused, which is stricter than the engine's parser); any unexpected screen stops the run (exit 1, nothing clicked) with the page text
and a screenshot saved under --stop-dir (default ~/.config/sib-spotify/stops, 0700; text scrubbed of emails and
credentials). After the final click the result must be PROVEN (episode URL, or the episode list showing the title as
Scheduled/Draft); otherwise the run exits 1 with 'final click done, result UNPROVEN' and must not be retried blindly.
Title, description and schedule are read back on the screen where they were filled; a flow that moves to another
screen before the final click (Next) is refused, because that screen would not be read back.
Exit codes: 0 done, 1 stopped, 2 bad arguments, 75 profile not logged in (the release engine maps it to a login ask).
"""
from __future__ import annotations

import argparse
import html as html_lib
import json
import os
import re
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional
from zoneinfo import ZoneInfo

import yaml

from scripts.podcast_lib import render_names, youtube_description
from scripts.podcast_lib.release.private import open_private, private_dir
from scripts.podcast_lib.release.redact import redact
from scripts.podcast_lib.release.timeutil import parse_publish_time
from scripts.podcast_lib.spotify_profile_lock import EXIT_NOT_LOGGED_IN, DEFAULT_LOCK, ProfileBusy, profile_lock

REPO = Path(__file__).resolve().parent.parent.parent
PROFILE = Path.home() / ".cloak-profiles" / "spotify-creators"
SHOW_ID = "25r9ckggqIv6rGU8ca0WP2"  # same show as spotify_cloak.SHOW_ID (that module needs cloakbrowser at import)
SHOW_PREFIX = f"https://creators.spotify.com/pod/show/{SHOW_ID}"
LIST_URL = f"{SHOW_PREFIX}/episodes"
LOCK_PATH = DEFAULT_LOCK
EASTERN = ZoneInfo("America/New_York")
MIN_LEAD = timedelta(minutes=10)
UPLOAD_TIMEOUT = timedelta(minutes=90)
POLL_SECONDS = 15
PROGRESS_EVERY = timedelta(minutes=1)

# Seen on the live dashboard / edit page (exploration 2026-12-06).
NEW_EPISODE_ANY = 'main a[href$="/episode/wizard"]'  # not the sidebar Create button, which has the same href
NEW_EPISODE = NEW_EPISODE_ANY + ":visible"  # the live page also has a hidden match of the same href
FILE_INPUT = "input#uploadAreaInput"
TITLE = "input#title-input"
DESC_TEXTAREA = 'textarea[name="description"]'
SEASON = "input#season-number"
EPNUM = "input#episode-number"


def _button(*labels: str) -> str:
    """A visible button by exact label, whether the label is the button's own text or wrapped in a <span> (the
    encore primary buttons are <button><span>Save</span></button>, seen live; :text-is would miss those)."""
    return ", ".join(f'button:has(> span:text-is("{x}")):visible, button:text-is("{x}"):visible' for x in labels)


COVER_CHANGE = _button("Change")  # the wizard has no input#show-art-upload (seen live 2026-12-07)
CROP_FINISH = _button("Save", "Finish")  # live crop dialog: Cancel / Save
# The video thumbnail (Details step, seen live 2026-12-07). The list's upload input reuses the video input's id.
THUMB_LIST = "#thumbnail-list"
THUMB_STORED = f"{THUMB_LIST} img[alt='Uploaded thumbnail']"
THUMB_DELETE = f"{THUMB_LIST} button[aria-label=Delete]"
THUMB_INPUT = f"{THUMB_LIST} input#uploadAreaInput"
THUMB_SELECTED = f"{THUMB_LIST} [aria-checked=true] img[alt='Uploaded thumbnail']"
# the Delete of the Cancel/Delete dialog (its container is NOT seen live: role or the class the edit page uses)
THUMB_CONFIRM = ", ".join(f"{scope} {button}" for scope in
                          ('[role="dialog"]', '[role="alertdialog"]', '[class*="dialog-confirmation"]')
                          for button in _button("Delete").split(", "))
EXPLICIT = 'input[name="podcastEpisodeIsExplicit"]'
EXPLICIT_LABEL = 'label:has(input[name="podcastEpisodeIsExplicit"])'
SCHED_RADIO = "input#publish-date-schedule"
SCHED_LABEL = 'label[for="publish-date-schedule"]'
DRAFT_LABELS = ("Save as draft", "Save draft")
# NOT seen live (the wizard's Details/Review steps need a real upload): modeled guesses, strict on purpose.
DATE_INPUT = 'input[type="date"]'
TIME_INPUT = 'input[type="time"]'
DATETIME_INPUT = 'input[type="datetime-local"]'
NEXT = _button("Next")
SAVE_DRAFT = _button(*DRAFT_LABELS)
FINAL_SCHEDULE = _button("Schedule")

FORBIDDEN = re.compile(r"delet|remov|discard|publish", re.IGNORECASE)
ALERT = '[role="alert"]'
UPLOAD_ERROR = re.compile(r"upload failed|couldn.t upload|upload error|something went wrong|processing failed|"
                          r"transcod\w* failed|file type (isn.t|is not) supported|unsupported file", re.I)
ALERT_BAD = re.compile(r"error|fail|wrong|not supported|try again", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
EPISODE_ID_URL = re.compile(r"/episode/([A-Za-z0-9]{22})(?:/|$)")
HREF_JS = ("(title) => { const a = [...document.querySelectorAll('a[href$=\"/details\"]')]"
           ".find(e => e.innerText.trim() === title); return a ? a.getAttribute('href') : null; }")
UPLOADING = re.compile(r"Uploading\s*\(\d+%\)|(?:seconds?|minutes?|hours?) remaining|Generating preview", re.I)
ART_JS = ("() => { const h = [...document.querySelectorAll('*')].find(e => e.children.length === 0 && "
          "e.textContent.trim() === 'Episode art'); let p = h; "
          "for (let i = 0; p && i < 5; i++) { const img = p.querySelector('img'); "
          "if (img) return img.currentSrc || img.src; p = p.parentElement; } return null; }  /* Episode art */")
DRAFT_ROW_JS = ("(id) => { /*DRAFT_ROW*/ const a = [...document.querySelectorAll('a')].find(e => "
                "(e.getAttribute('href') || '').includes('/episode/' + id + '/')); if (!a) return null; "
                "const row = a.closest('tr,[role=row],li') || a.parentElement.parentElement; return row.innerText; }")
RESUME_ID = re.compile(r"^[A-Za-z0-9]{22}$")
UNPROVEN = "final click done, result UNPROVEN: check Spotify before retrying"
TZ_JS = "Intl.DateTimeFormat().resolvedOptions().timeZone"


class Stop(Exception):
    """An unexpected screen or a broken guard: nothing further was clicked."""


class NotLoggedIn(Stop):
    pass


class CoverFailed(Exception):
    pass


class ThumbnailFailed(Exception):
    pass


def parse_publish_at(value: str) -> datetime:
    """The engine's own parser (so a value it validated means the same here), plus: a value without an offset must
    be unambiguous in Eastern time. A DST gap (2026-03-08T02:30) or fold (2026-11-01T01:30) is refused."""
    dt = parse_publish_time(value)
    s = str(value).strip()
    if not isinstance(value, (int, float)) and not s.replace(".", "", 1).isdigit() and not s.endswith(("Z", "z")):
        wall = datetime.fromisoformat(s)
        if wall.tzinfo is None:
            first, second = wall.replace(tzinfo=EASTERN, fold=0), wall.replace(tzinfo=EASTERN, fold=1)
            if first.astimezone(timezone.utc).astimezone(EASTERN).replace(tzinfo=None) != wall:
                raise ValueError(f"{s} does not exist in America/New_York (the clock skips it); pick another time")
            if first.utcoffset() != second.utcoffset():
                raise ValueError(f"{s} is ambiguous in America/New_York (the clock repeats then); pick another "
                                 "time or give an explicit offset")
    return dt.astimezone(timezone.utc)


def check_schedule_gate(publish_at: datetime, now: datetime) -> None:
    if publish_at <= now:
        raise Stop(f"--publish-at {publish_at.astimezone(EASTERN):%Y-%m-%d %H:%M %Z} is in the past")
    if publish_at - now < MIN_LEAD:
        raise Stop(f"--publish-at {publish_at.astimezone(EASTERN):%Y-%m-%d %H:%M %Z} is less than 10 minutes "
                   f"ahead ({now.astimezone(EASTERN):%H:%M %Z} now); give a later time")


def episode_title(num: int, meta: dict, repo: Optional[Path] = None) -> str:
    """The Hugo page title when the page exists (what spotify_cloak does), else the metadata hugo_title.

    Deliberate difference from spotify_cloak.episode_title, which raises without a page and falls back to
    "Episode N": a new episode has no Hugo page yet (it is built after the Anchor RSS), and a generic title
    would be published.
    """
    md = (repo or REPO) / "hugosite" / "content" / "episode" / f"episode{num}.md"
    if md.exists():
        m = re.search(r'^title\s*=\s*"([^"]+)"', md.read_text(), re.MULTILINE)
        if m:
            return m.group(1).strip()
    return meta["episode"]["hugo_title"]


def build_description(meta: dict) -> str:
    """The YouTube description (same template, same parts) as Spotify HTML."""
    return youtube_description.spotify_html(meta)


def description_problem(description_html: str) -> Optional[str]:
    return youtube_description.spotify_problem(description_html)


def default_stop_dir() -> Path:
    return Path.home() / ".config" / "sib-spotify" / "stops"


def scrub(text: str) -> str:
    """Page text is saved for the owner; keep it free of the account email and anything credential-shaped."""
    return "\n".join(EMAIL.sub("<email>", redact(line)) for line in text.splitlines())


def default_set_description(page, html: str) -> None:
    from scripts.podcast_lib.spotify_cloak import set_description_html  # lazy: needs cloakbrowser
    set_description_html(page, html)


class Driver:
    def __init__(self, page, *, now: Callable[[], datetime], sleep: Callable[[float], None],
                 log: Callable[[str], None], stop_dir: Path,
                 set_description: Optional[Callable] = None):
        self.page, self.now, self.sleep, self.log, self.stop_dir = page, now, sleep, log, Path(stop_dir)
        self.set_description = set_description or default_set_description
        self.deadline: Optional[datetime] = None
        self.last_progress: Optional[datetime] = None
        self.sched: Optional[dict] = None
        self.advanced = False  # a Next was clicked after the details were filled
        self.sched_advanced = False
        self.plan: Optional[tuple] = None
        self.cover_state = "set"
        self.thumbnail_state = "set"

    # ---- primitives -------------------------------------------------------------------------
    def count(self, sel: str) -> int:
        return self.page.locator(sel).count()

    def stop(self, msg: str, slug: str = "stop"):
        where = self._save_page(slug)
        raise Stop(msg + (f" (page text saved to {where})" if where else ""))

    def _save_page(self, slug: str) -> Optional[Path]:
        """Page text (scrubbed) and a screenshot in a private dir: 0700, never through a symlink, files 0600."""
        try:
            if self.stop_dir.is_symlink():
                return None
            d = private_dir(self.stop_dir)
            stamp = self.now().strftime("%Y%m%dT%H%M%S")
            try:
                body = self.page.inner_text("body")
            except Exception as e:
                body = f"(page text unavailable: {type(e).__name__})"
            fd = open_private(d / f"{stamp}-{slug}.txt", os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            with os.fdopen(fd, "w") as f:
                f.write(scrub(f"url: {self.page.url}\n\n{body}\n"))
        except Exception:
            return None
        try:
            png = d / f"{stamp}-{slug}.png"
            self.page.screenshot(path=str(png))
            os.chmod(png, 0o600)
        except Exception:
            pass
        return d

    def one(self, sel: str, what: str):
        n = self.count(sel)
        if n != 1:
            self.stop(f"expected exactly one {what} ({sel}), found {n}", "selector")
        return self.page.locator(sel)

    def click(self, sel: str, what: str) -> None:
        loc = self.one(sel, what)
        label = ""
        for read in (lambda: loc.inner_text(timeout=2000), lambda: loc.get_attribute("aria-label"),
                     lambda: loc.get_attribute("title")):
            try:
                label += " " + (read() or "")
            except Exception:
                pass
        if FORBIDDEN.search(label):
            self.stop(f"refusing to click {what}: its label {label.strip()!r} looks destructive or publishing",
                      "forbidden-click")
        loc.click()

    def type_into(self, sel: str, value: str, what: str) -> None:
        loc = self.one(sel, what)
        loc.click()
        loc.evaluate("el => el.select()")
        self.page.keyboard.press("Backspace")
        self.page.keyboard.type(value, delay=30)
        self.page.keyboard.press("Tab")
        self.sleep(0.3)
        got = loc.input_value()
        if got != value:
            self.stop(f"{what} did not stick: typed {value!r}, the form holds {got!r}", "readback")

    def progress(self, text: str) -> None:
        now = self.now()
        if self.last_progress is None or now - self.last_progress >= PROGRESS_EVERY:
            self.last_progress = now
            m = re.search(r"(\d{1,3})\s?%", text)
            self.log(f"[upload] {m.group(0) if m else 'in progress'} (waiting since "
                     f"{int((now - (self.deadline - UPLOAD_TIMEOUT)).total_seconds() // 60)} min)")

    def check_wait(self) -> str:
        text = self.page.inner_text("body")
        alerts = self.page.locator(ALERT).all_inner_texts()
        if UPLOAD_ERROR.search(text) or any(ALERT_BAD.search(a or "") for a in alerts):
            self.stop("Spotify shows an upload or processing error", "upload-error")
        if self.now() >= self.deadline:
            self.stop("upload and transcode did not finish within 90 minutes", "upload-timeout")
        return text

    # ---- steps -------------------------------------------------------------------------------
    def open_dashboard(self) -> None:
        self.page.goto(LIST_URL)
        for _ in range(10):
            self.sleep(3)
            if str(self.page.url).startswith(SHOW_PREFIX) and self.count(NEW_EPISODE) >= 1:
                return
        raise NotLoggedIn(
            "the saved Spotify profile is not logged in (the dashboard did not load). Run, in a terminal with a "
            "display: python3 podcast.py publish-episode-spotify <N> --login   "
            f"(or python3 -m scripts.podcast_lib.spotify_cloak_upload login; profile {PROFILE}), log in, then run "
            "the upload again")

    def settled_new_episode_link(self) -> None:
        """The link count can briefly read 2 while the page renders (seen live); require exactly one, twice in a row."""
        stable = 0
        for _ in range(15):
            stable = stable + 1 if self.count(NEW_EPISODE) == 1 else 0
            if stable >= 2:
                return
            self.sleep(2)
        self.one(NEW_EPISODE, "New episode link")  # stops loudly with the count and the page text

    def list_lines(self) -> list[str]:
        for _ in range(15):
            lines = [ln.strip() for ln in self.page.inner_text("body").splitlines() if ln.strip()]
            if "Status" in lines and "Title" in lines:
                return lines
            self.sleep(2)
        self.stop("the Episodes list did not render", "list")

    def refuse_existing(self, title: str) -> None:
        """Never create a second episode: an Untitled draft or an episode with this title may already be there."""
        lines = self.list_lines()
        for i, ln in enumerate(lines):
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            if ln == "Untitled" and nxt == "Draft":
                self.stop("an Untitled draft already exists on Spotify; continue it with --resume-draft <episode id> "
                          "(from its wizard URL) instead of creating a second episode", "existing-draft")
            if ln == title:
                self.stop(f"an episode titled {title!r} already exists on Spotify ({nxt}); not creating another",
                          "existing-title")

    def resume(self, episode_id: str) -> bool:
        """Open the wizard of an existing empty Untitled draft, after verifying it is that and nothing else.

        Returns True when media is already attached (the wizard opens at Details with an empty title)."""
        self.list_lines()
        row = self.page.evaluate(DRAFT_ROW_JS, episode_id)
        lines = [ln.strip() for ln in (row or "").splitlines() if ln.strip()]
        if not lines or lines[0] != "Untitled" or "Draft" not in lines:
            self.stop(f"episode {episode_id} is not an Untitled Draft in the list (row: {lines[:3]}); "
                      "refusing to resume it", "resume-refused")
        self.page.goto(f"{SHOW_PREFIX}/episode/{episode_id}/wizard")
        for _ in range(10):
            self.sleep(3)
            if self.count(FILE_INPUT) == 1 or self.count(TITLE) == 1:
                break
        attached = self.count(TITLE) == 1  # the Details page also carries the upload input id (seen live)
        no_media = not attached and self.count(FILE_INPUT) == 1
        if not attached and not no_media:
            self.stop(f"the wizard of draft {episode_id} is not recognised (no upload step, no details form); "
                      "refusing to resume it", "resume-refused")
        if attached and self.page.locator(TITLE).input_value() != "":
            self.stop(f"the wizard of draft {episode_id} is not empty: it already has a title; refusing to resume "
                      "it", "resume-refused")
        self.log(f"[resume] continuing the empty Untitled draft {episode_id} "
                 f"({'media already attached' if attached else 'no media yet'})")
        return attached

    def start_upload(self, video: Path, resume: bool = False) -> None:
        if not resume:
            self.settled_new_episode_link()
            self.click(NEW_EPISODE, "New episode link")
        for _ in range(20):
            self.sleep(3)
            if self.count(FILE_INPUT) == 1:
                break
        loc = self.one(FILE_INPUT, "file input")
        self.deadline = self.now() + UPLOAD_TIMEOUT
        loc.set_input_files(str(video))
        self.log(f"[upload] started {video.name}")

    def wait_for_details(self) -> None:
        while True:
            text = self.check_wait()
            if self.count(TITLE) == 1:
                self.log("[upload] details form is open")
                return
            if self.count(NEXT) == 1 and self.page.locator(NEXT).is_enabled():
                self.click(NEXT, "Next")
            else:
                self.progress(text)
            self.sleep(POLL_SECONDS)

    def _set_cover(self, cover: Path) -> None:
        if self.count(COVER_CHANGE) != 1:
            raise CoverFailed(f"expected exactly one visible Change button for the episode art "
                              f"({self.count(COVER_CHANGE)} found)")
        before = self.page.evaluate(ART_JS)
        try:
            with self.page.expect_file_chooser() as chooser:
                self.click(COVER_CHANGE, "episode art Change button")
            chooser.value.set_files(str(cover))
        except Stop:
            raise
        except Exception as e:
            raise CoverFailed(f"the Change button did not open a file chooser ({type(e).__name__})") from e
        for _ in range(15):
            self.sleep(2)
            if self.count(CROP_FINISH) == 1:
                self.click(CROP_FINISH, "cover crop Finish")
                self.sleep(2)
                break
        for _ in range(10):
            if self.page.evaluate(ART_JS) != before:
                self.log("[cover] new episode art is shown")
                return
            self.sleep(2)
        raise CoverFailed("the episode art did not change after the upload")

    def fill_cover(self, spec: "Spec") -> None:
        try:
            self._set_cover(spec.cover)
            self.cover_state = "set"
        except CoverFailed as e:
            if not spec.allow_no_cover:
                self.stop(f"cover: {e} (run with --allow-no-cover to save the draft without it)", "cover")
            self.cover_state = "NOT SET"
            self.log(f"COVER NOT SET: set it by hand in Spotify for Creators ({e})")

    def _delete_stored_thumbnail(self) -> None:
        """The one permitted delete: the stored image in the thumbnail list, confirmed in its own dialog. It does
        not go through click(), which refuses every label that says delete."""
        if self.count(THUMB_CONFIRM) != 0:
            raise ThumbnailFailed("a Delete dialog is already open before the thumbnail was touched")
        if self.count(THUMB_DELETE) != 1 or self.count(THUMB_STORED) != 1:
            raise ThumbnailFailed(f"expected exactly one stored thumbnail with one Delete button, found "
                                  f"{self.count(THUMB_STORED)} image(s) and {self.count(THUMB_DELETE)} button(s)")
        self.page.locator(THUMB_STORED).hover()  # the Delete button shows on hover
        self.page.locator(THUMB_DELETE).click()
        for _ in range(5):
            self.sleep(1)
            if self.count(THUMB_CONFIRM) == 1:
                break
        else:
            raise ThumbnailFailed("the Delete confirmation dialog did not appear")
        self.page.locator(THUMB_CONFIRM).click()
        self.log("[thumbnail] removed the stored image")

    def _set_thumbnail(self, thumbnail: Path) -> None:
        for _ in range(15):
            if self.count(THUMB_INPUT) + self.count(THUMB_STORED) >= 1:
                break
            self.sleep(2)
        else:
            raise ThumbnailFailed(f"the thumbnail list ({THUMB_LIST}) shows no upload tile and no stored image")
        if self.count(THUMB_STORED) >= 1:
            self._delete_stored_thumbnail()
        for _ in range(10):
            if self.count(THUMB_INPUT) == 1:
                break
            self.sleep(2)
        else:
            raise ThumbnailFailed(f"expected exactly one upload input in the thumbnail list, found "
                                  f"{self.count(THUMB_INPUT)}")
        self.page.locator(THUMB_INPUT).set_input_files(str(thumbnail))
        for _ in range(15):
            self.sleep(2)
            if self.count(THUMB_SELECTED) == 1:
                self.log("[thumbnail] the uploaded image is shown as selected")
                return
        raise ThumbnailFailed("the uploaded image is not shown as selected after the upload")

    def fill_thumbnail(self, spec: "Spec") -> None:
        self.wait_upload_done()  # auto frames can take the first slot while the video is still processing
        try:
            self._set_thumbnail(spec.thumbnail)
        except Stop:
            raise
        except Exception as e:  # ThumbnailFailed, or a Playwright error on one of these controls
            why = str(e) if isinstance(e, ThumbnailFailed) else f"{type(e).__name__}: {redact(str(e))[:200]}"
            if not spec.allow_no_thumbnail:
                self.stop(f"thumbnail: {why} (run with --allow-no-thumbnail to save the draft without it)",
                          "thumbnail")
            self.thumbnail_state = "NOT SET"
            self.log(f"THUMBNAIL NOT SET: set it by hand in Spotify for Creators ({why})")

    def check_thumbnail_kept(self, spec: "Spec") -> None:
        """Positive evidence on the Details step: exactly one thumbnail list, with our image selected in it."""
        if self.thumbnail_state != "set":  # only reachable with --allow-no-thumbnail
            return
        lists, selected = self.count(THUMB_LIST), self.count(THUMB_SELECTED)
        if (lists, selected) == (1, 1):
            return
        why = (f"the uploaded thumbnail is not confirmed as selected ({lists} thumbnail list(s), "
               f"{selected} selected uploaded image(s))")
        if not spec.allow_no_thumbnail:
            self.stop(f"thumbnail: {why}", "thumbnail")
        self.thumbnail_state = "NOT SET"
        self.log(f"THUMBNAIL NOT SET: check it by hand in Spotify for Creators ({why})")

    def fill_details(self, spec: "Spec") -> None:
        self.type_into(TITLE, spec.title, "title")
        self.set_description(self.page, spec.description_html)
        self.sleep(1)
        got = self.one(DESC_TEXTAREA, "description textarea").input_value()
        if got != spec.description_html:
            self.stop("description did not stick: the editor holds different text than was sent", "readback")
        self.type_into(EPNUM, str(spec.number), "episode number")
        if spec.season is not None:
            self.type_into(SEASON, str(spec.season), "season number")
        box = self.one(EXPLICIT, "explicit checkbox")
        if box.is_checked():
            self.click(EXPLICIT_LABEL, "explicit toggle")
            self.sleep(0.5)
            if self.page.locator(EXPLICIT).is_checked():
                self.stop("could not turn the explicit toggle off", "explicit")
        self.fill_cover(spec)
        self.fill_thumbnail(spec)

    def plan_schedule(self, when: datetime) -> None:
        """Before any click: the form's zone, and a local wall time that is unambiguous in it."""
        tz_name = self.page.evaluate(TZ_JS)
        local = when.astimezone(ZoneInfo(tz_name))
        if local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset():
            raise Stop(f"{local:%Y-%m-%d %H:%M} is ambiguous in the form's zone {tz_name} (the clock repeats "
                       "then); pick another time")
        self.plan = (tz_name, local)

    def set_schedule(self, when: datetime) -> None:
        self.click(SCHED_LABEL, "Schedule radio")
        self.sleep(1)
        if not self.page.locator(SCHED_RADIO).is_checked():
            self.stop("the Schedule radio did not select", "schedule")
        tz_name, local = self.plan
        n_dt, n_d, n_t = self.count(DATETIME_INPUT), self.count(DATE_INPUT), self.count(TIME_INPUT)
        if (n_dt, n_d, n_t) == (1, 0, 0):
            want = {DATETIME_INPUT: local.strftime("%Y-%m-%dT%H:%M")}
        elif (n_dt, n_d, n_t) == (0, 1, 1):
            want = {DATE_INPUT: local.strftime("%Y-%m-%d"), TIME_INPUT: local.strftime("%H:%M")}
        else:
            self.stop(f"unknown schedule control: found {n_dt} datetime, {n_d} date, {n_t} time inputs; "
                      "expected one datetime-local or one date plus one time", "schedule")
        for sel, value in want.items():
            self.page.locator(sel).fill(value)
        self.sleep(0.5)
        self.sched = {"want": want, "tz": tz_name}
        self._check_schedule()
        east = when.astimezone(EASTERN)
        self.log(f"SCHEDULED FOR: {east:%Y-%m-%d %H:%M %Z} (= {local:%Y-%m-%d %H:%M} in the form's zone {tz_name})")

    def _check_schedule(self) -> None:
        for sel, value in self.sched["want"].items():
            got = self.one(sel, "schedule input").input_value()
            if got != value:
                self.stop(f"schedule did not stick: {sel} holds {got!r}, expected {value!r}", "readback")

    def final_readback(self, spec: "Spec") -> None:
        """Re-read title, description and schedule just before the final click. An input that is no longer on the
        screen is only acceptable when no Next was clicked since it was verified (single-screen flow)."""
        for sel, what, expected in ((TITLE, "title", spec.title), (DESC_TEXTAREA, "description", spec.description_html)):
            if self.count(sel) == 1:
                if self.page.locator(sel).input_value() != expected:
                    self.stop(f"{what} changed before the final click", "readback")
            elif self.advanced and not self._summary_shows(what, expected):
                self.stop(f"readback refused: the {what} input is not on the final screen and its summary text does "
                          "not show it, so what Spotify holds cannot be checked", "readback")
        if spec.publish_at is not None:
            if self.sched is None:
                self.stop("the schedule was never set", "schedule")
            if self.count(SCHED_RADIO) == 1 and not self.page.locator(SCHED_RADIO).is_checked():
                self.stop("the Schedule radio is no longer selected", "readback")
            if all(self.count(x) == 1 for x in self.sched["want"]):
                self._check_schedule()
            elif self.sched_advanced:
                self.stop("readback refused: the schedule inputs are not on the final screen", "readback")

    def _on_review(self) -> bool:
        return "Review and publish" in self.page.inner_text("body")

    def _summary_shows(self, what: str, expected: str) -> bool:
        """The Review step is a summary (live), not inputs: the title / the start of the description must be shown."""
        if what == "title":
            needle = expected
        else:
            first = expected.split("</p>")[0].replace("<br>", " ")
            needle = html_lib.unescape(re.sub(r"<[^>]+>", "", first))[:60]
        body = " ".join(self.page.inner_text("body").split())
        return bool(needle) and " ".join(needle.split()) in body

    def reach_final(self, spec: "Spec") -> Optional[str]:
        """The final button's selector, or None when a draft was already saved by Next (seen live: the Review step
        is 'Review and publish' with only Back and Publish; the draft exists from the moment Next was clicked)."""
        final = FINAL_SCHEDULE if spec.publish_at is not None else SAVE_DRAFT
        self.wait_upload_done()
        for _ in range(4):
            if spec.publish_at is None and self.count(final) == 0 and self.advanced and self._on_review():
                return None
            if spec.publish_at is not None and self.sched is None and self.count(SCHED_RADIO) == 1:
                self.set_schedule(spec.publish_at)
            if self.count(final) == 1:
                if spec.publish_at is not None and self.sched is None:
                    self.stop("found the Schedule button but no schedule control to fill; refusing to click it",
                              "schedule")
                return final
            if self.count(NEXT) == 1:
                self.wait_enabled(NEXT)
                if not self.advanced:  # leaving Details; this Next saves the draft
                    self.check_thumbnail_kept(spec)
                self.click(NEXT, "Next")
                self.advanced = True
                self.sched_advanced = self.sched is not None
                self.sleep(2)
                continue
            break
        self.stop("could not find the final "
                  f"{'Schedule' if spec.publish_at is not None else 'Save as draft'} button", "no-final-button")

    def wait_upload_done(self) -> None:
        """The wizard shows 'Uploading (NN%)' while media is still going up: nothing is saved before it is gone."""
        while True:
            text = self.check_wait()
            if not UPLOADING.search(text):
                return
            self.progress(text)
            self.sleep(POLL_SECONDS)

    def wait_enabled(self, sel: str) -> None:
        while not self.page.locator(sel).is_enabled():
            self.progress(self.check_wait())
            self.sleep(POLL_SECONDS)

    def submit(self, spec: "Spec", final: Optional[str]) -> dict:
        self.wait_upload_done()
        if final is None:  # draft saved by Next: read the Review summary back, click nothing, prove it from the list
            self.final_readback(spec)
            self.log("[submit] draft saved by Next; Publish was not touched")
            try:
                return self.confirm(spec)
            except Stop:
                raise
            except Exception as e:
                self.stop(f"{UNPROVEN}; {type(e).__name__}: {redact(str(e))[:200]}", "unproven")
        self.wait_enabled(final)
        label = (self.one(final, "final button").inner_text(timeout=2000) or "").strip()
        allowed = ("Schedule",) if spec.publish_at is not None else DRAFT_LABELS
        if label not in allowed:
            self.stop(f"the final button reads {label!r}, not one of {allowed}; refusing to click", "final-label")
        self.final_readback(spec)
        if not self.advanced:  # the final button is on Details; after a Next it was checked there
            self.check_thumbnail_kept(spec)
        if spec.publish_at is not None:
            check_schedule_gate(spec.publish_at, self.now())  # computed now, after the long upload
        self.click(final, "final button")
        self.log(f"[submit] clicked {label!r}")
        try:
            return self.confirm(spec)
        except Stop:
            raise
        except Exception as e:
            self.stop(f"{UNPROVEN}; {type(e).__name__}: {redact(str(e))[:200]}", "unproven")

    def _result(self, spec: "Spec", episode_id: Optional[str]) -> dict:
        result = {"status": "success", "mode": "scheduled" if spec.publish_at is not None else "draft",
                  "title": spec.title, "cover": self.cover_state, "thumbnail": self.thumbnail_state,
                  "episode_url": f"https://open.spotify.com/episode/{episode_id}" if episode_id else None}
        if spec.publish_at is not None:
            result["scheduled_eastern"] = spec.publish_at.astimezone(EASTERN).strftime("%Y-%m-%d %H:%M %Z")
            result["form_timezone"] = self.sched["tz"]
        return result

    def confirm(self, spec: "Spec") -> dict:
        """Success needs positive evidence: an episode id in the URL, or the episode list showing exactly one row
        with the title in the expected state. Leaving the wizard alone proves nothing."""
        for _ in range(6):
            self.sleep(5)
            m = EPISODE_ID_URL.search(str(self.page.url))
            if m and "/wizard" not in str(self.page.url):  # the wizard URL has the id from the first upload byte on
                return self._result(spec, m.group(1))
        self.page.goto(LIST_URL)
        self.sleep(6)
        want = "Scheduled" if spec.publish_at is not None else "Draft"
        lines = [ln.strip() for ln in self.page.inner_text("body").splitlines() if ln.strip()]
        states = [lines[i + 1] if i + 1 < len(lines) else "" for i, ln in enumerate(lines) if ln == spec.title]
        if states != [want]:
            self.stop(f"{UNPROVEN}; the episode list shows the title {len(states)} time(s) with state(s) "
                      f"{states}, expected exactly one {want!r}", "unproven")
        href = self.page.evaluate(HREF_JS, spec.title)
        m = EPISODE_ID_URL.search(str(href or ""))
        return self._result(spec, m.group(1) if m else None)

    def run(self, spec: "Spec") -> dict:
        if spec.publish_at is not None:
            check_schedule_gate(spec.publish_at, self.now())
        if (problem := description_problem(spec.description_html)):
            raise Stop(problem)
        self.open_dashboard()
        attached = self.resume(spec.resume_id) if spec.resume_id else False
        if not spec.resume_id:
            self.refuse_existing(spec.title)
        if spec.publish_at is not None:
            self.plan_schedule(spec.publish_at)
        if attached:
            self.deadline = self.now() + UPLOAD_TIMEOUT
        else:
            self.start_upload(spec.video, resume=bool(spec.resume_id))
        self.wait_for_details()
        self.fill_details(spec)
        final = self.reach_final(spec)
        return self.submit(spec, final)


@dataclass
class Spec:
    title: str
    description_html: str
    number: int
    season: Optional[int]
    video: Path
    cover: Path
    thumbnail: Path
    publish_at: Optional[datetime]
    allow_no_cover: bool = False
    resume_id: Optional[str] = None
    allow_no_thumbnail: bool = False


def upload_episode(page, *, title, description_html, number, season, video, cover, thumbnail, publish_at, now, sleep,
                   log, stop_dir, set_description=None, allow_no_cover=False, resume_id=None,
                   allow_no_thumbnail=False) -> dict:
    spec = Spec(title, description_html, number, season, Path(video), Path(cover), Path(thumbnail), publish_at,
                allow_no_cover, resume_id, allow_no_thumbnail)
    driver = Driver(page, now=now, sleep=sleep, log=log, stop_dir=stop_dir, set_description=set_description)
    try:
        return driver.run(spec)
    except Stop:
        raise
    except Exception as e:  # a Playwright timeout or a bug: still leave the page text for the owner
        driver.stop(f"unexpected {type(e).__name__}: {redact(str(e))[:300]}", "exception")


# ---- CLI ---------------------------------------------------------------------------------------

@contextmanager
def open_profile(headless: bool = True):
    from cloakbrowser import launch_persistent_context  # lazy: heavy, and absent in tests
    ctx = launch_persistent_context(str(PROFILE), headless=headless, humanize=True)
    try:
        yield ctx.pages[0] if ctx.pages else ctx.new_page()
    finally:
        ctx.close()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _cover_default(num: int) -> Path:
    from scripts.podcast_lib.config import generated_dir
    return render_names.blue_cover(generated_dir(num, REPO))


def _thumbnail_default(num: int) -> Path:
    from scripts.podcast_lib.config import generated_dir
    return render_names.blue_thumbnail(generated_dir(num, REPO))  # the same file YouTube gets


def _upload_cmd(args, open_page, now, sleep) -> int:
    def err(m):
        print(m, file=sys.stderr)

    try:
        publish_at = parse_publish_at(args.publish_at) if args.publish_at else None
    except ValueError as e:
        err(f"--publish-at {args.publish_at!r}: {e}")
        return 2
    if args.resume_draft and not RESUME_ID.match(args.resume_draft):
        err("--resume-draft must be the 22-character episode id from the draft's wizard URL")
        return 2
    video = args.video
    cover = args.cover or _cover_default(args.episode)
    thumbnail = args.thumbnail or _thumbnail_default(args.episode)
    if video is None or not all(Path(p).is_file() for p in (video, cover, thumbnail)):
        err(f"video ({video}), cover ({cover}) and thumbnail ({thumbnail}) must all be existing files; "
            "pass --video / --cover / --thumbnail")
        return 2
    meta_path = REPO / "episodes" / f"Episode{args.episode:02d}" / f"SIB_E{args.episode:02d}_metadata.yaml"
    try:  # everything that can fail on the metadata fails here, before a browser exists
        meta = yaml.safe_load(meta_path.read_text())
        title = episode_title(args.episode, meta)
        description = build_description(meta)
        season = meta["episode"].get("season")
    except Exception as e:
        err(f"cannot build the upload from {meta_path}: {type(e).__name__}: {redact(str(e))[:200]}")
        return 2
    try:  # refuse before the shared profile is touched
        if publish_at is not None:
            check_schedule_gate(publish_at, now())
        if (problem := description_problem(description)):
            raise Stop(problem)
    except Stop as e:
        err(f"STOPPED: {e}")
        return 1
    stop_dir = args.stop_dir or default_stop_dir()
    try:
        with profile_lock(LOCK_PATH), open_page(True) as page:
            result = upload_episode(
                page, title=title, description_html=description, number=args.episode, season=season,
                video=video, cover=cover, thumbnail=thumbnail, publish_at=publish_at, now=now, sleep=sleep,
                log=lambda m: print(m, flush=True), stop_dir=stop_dir, set_description=default_set_description,
                allow_no_cover=args.allow_no_cover, resume_id=args.resume_draft,
                allow_no_thumbnail=args.allow_no_thumbnail)
    except NotLoggedIn as e:
        err(str(e))
        return EXIT_NOT_LOGGED_IN
    except (Stop, ProfileBusy) as e:
        err(f"STOPPED: {e}")
        return 1
    except Exception as e:  # browser launch failure and the like: no traceback, nothing was clicked
        err(f"STOPPED: unexpected {type(e).__name__}: {redact(str(e))[:300]}")
        return 1
    print(json.dumps(result), flush=True)
    return 0


def _check_login(open_page, now, sleep, stop_dir) -> bool:
    with profile_lock(LOCK_PATH), open_page(True) as page:
        try:
            Driver(page, now=now, sleep=sleep, log=print, stop_dir=stop_dir).open_dashboard()
        except NotLoggedIn as e:
            print(str(e), file=sys.stderr)
            return False
    print("logged in: the saved profile reaches the dashboard")
    return True


def _login_cmd(open_page, now, sleep, stop_dir) -> int:
    with profile_lock(LOCK_PATH):
        with open_page(False) as page:
            page.goto(LIST_URL)
            input("Log in to Spotify for Creators in the browser window (complete any 2FA), wait until your "
                  "episodes are listed, then press Enter here: ")
    return 0 if _check_login(open_page, now, sleep, stop_dir) else EXIT_NOT_LOGGED_IN


def main(argv, *, open_page=None, now=None, sleep=None) -> int:
    import time
    open_page = open_page or open_profile
    now = now or _now
    sleep = sleep or time.sleep
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("login", "check", "upload"):
        sp = sub.add_parser(name)
        sp.add_argument("--stop-dir", type=Path, default=None)
        if name == "upload":
            sp.add_argument("episode", type=int)
            sp.add_argument("--video", type=Path)
            sp.add_argument("--cover", type=Path)
            sp.add_argument("--publish-at", dest="publish_at")
            sp.add_argument("--resume-draft", dest="resume_draft", help="episode id of an empty Untitled draft")
            sp.add_argument("--allow-no-cover", action="store_true",
                            help="save the draft even if the cover cannot be set (prints COVER NOT SET)")
            sp.add_argument("--thumbnail", type=Path, help="16:9 video thumbnail (default: the d2 render)")
            sp.add_argument("--allow-no-thumbnail", action="store_true",
                            help="save the draft even if the thumbnail cannot be set (prints THUMBNAIL NOT SET)")
    args = p.parse_args(argv)
    stop_dir = args.stop_dir or default_stop_dir()
    try:
        if args.cmd == "login":
            return _login_cmd(open_page, now, sleep, stop_dir)
        if args.cmd == "check":
            return 0 if _check_login(open_page, now, sleep, stop_dir) else EXIT_NOT_LOGGED_IN
        return _upload_cmd(args, open_page, now, sleep)
    except ProfileBusy as e:
        print(f"STOPPED: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
