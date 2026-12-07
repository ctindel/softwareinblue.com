"""Upload a new episode to Spotify for Creators with cloakbrowser and the saved login profile.

    python3 -m scripts.podcast_lib.spotify_cloak_upload login                  # owner: visible browser, log in once
    python3 -m scripts.podcast_lib.spotify_cloak_upload check                  # headless: is the profile logged in?
    python3 -m scripts.podcast_lib.spotify_cloak_upload upload 46 --video V --cover C [--publish-at 2026-12-08T10:00]

`upload` opens the dashboard with the saved profile, clicks New episode, uploads the master video, waits for the
upload and transcode, fills title / description / numbers / explicit / cover, then SCHEDULES at --publish-at
(Eastern wall time unless the value carries an offset) or, without it, SAVES A DRAFT.

Hard rules, enforced in Driver: nothing that deletes or publishes is ever clicked (the final button must read
exactly "Schedule", or "Save as draft"); every selector must match exactly one element; title, description and
schedule are read back before the final click; a --publish-at in the past or under 10 minutes ahead at the moment
of the final click is refused; any unexpected screen stops the run (exit 1, nothing clicked) with the page text
and a screenshot saved under --stop-dir. Exit codes: 0 done, 1 stopped, 2 not logged in / bad arguments.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional
from zoneinfo import ZoneInfo

import yaml

REPO = Path(__file__).resolve().parent.parent.parent
PROFILE = Path.home() / ".cloak-profiles" / "spotify-creators"
SHOW_ID = "25r9ckggqIv6rGU8ca0WP2"  # same show as spotify_cloak.SHOW_ID (that module needs cloakbrowser at import)
SHOW_PREFIX = f"https://creators.spotify.com/pod/show/{SHOW_ID}"
LIST_URL = f"{SHOW_PREFIX}/episodes"
EASTERN = ZoneInfo("America/New_York")
MIN_LEAD = timedelta(minutes=10)
UPLOAD_TIMEOUT = timedelta(minutes=90)
POLL_SECONDS = 15
PROGRESS_EVERY = timedelta(minutes=1)

# Seen on the live dashboard / edit page (exploration 2026-12-06).
NEW_EPISODE = 'a[href$="/episode/wizard"]'
FILE_INPUT = "input#uploadAreaInput"
TITLE = "input#title-input"
DESC_TEXTAREA = 'textarea[name="description"]'
SEASON = "input#season-number"
EPNUM = "input#episode-number"
COVER_INPUT = "input#show-art-upload"
CROP_FINISH = '[class*="dialog-confirmation__footer"] button:text-is("Finish")'
EXPLICIT = 'input[name="podcastEpisodeIsExplicit"]'
EXPLICIT_LABEL = 'label:has(input[name="podcastEpisodeIsExplicit"])'
SCHED_RADIO = "input#publish-date-schedule"
SCHED_LABEL = 'label[for="publish-date-schedule"]'
# NOT seen live (the wizard's Details/Review steps need a real upload): modeled guesses, strict on purpose.
DATE_INPUT = 'input[type="date"]'
TIME_INPUT = 'input[type="time"]'
DATETIME_INPUT = 'input[type="datetime-local"]'
NEXT = 'button:text-is("Next")'
SAVE_DRAFT = 'button:text-is("Save as draft"), button:text-is("Save draft")'
FINAL_SCHEDULE = 'button:text-is("Schedule")'
DRAFT_LABELS = ("Save as draft", "Save draft")

FORBIDDEN = re.compile(r"delet|remov|discard|publish", re.IGNORECASE)
UPLOAD_ERROR = re.compile(r"upload failed|something went wrong|couldn.t upload|unsupported|try again|error", re.I)
SUBMITTED_TEXT = re.compile(r"episode (is |has been )?scheduled|has been scheduled|draft saved|saved as (a )?draft", re.I)
TZ_JS = "Intl.DateTimeFormat().resolvedOptions().timeZone"


class Stop(Exception):
    """An unexpected screen or a broken guard: nothing further was clicked."""


class NotLoggedIn(Stop):
    pass


def parse_publish_at(value: str) -> datetime:
    dt = datetime.fromisoformat(value.strip())
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=EASTERN)
    return dt.astimezone(timezone.utc)


def check_schedule_gate(publish_at: datetime, now: datetime) -> None:
    if publish_at <= now:
        raise Stop(f"--publish-at {publish_at.astimezone(EASTERN):%Y-%m-%d %H:%M %Z} is in the past")
    if publish_at - now < MIN_LEAD:
        raise Stop(f"--publish-at {publish_at.astimezone(EASTERN):%Y-%m-%d %H:%M %Z} is less than 10 minutes "
                   f"ahead ({now.astimezone(EASTERN):%H:%M %Z} now); give a later time")


def episode_title(num: int, meta: dict, repo: Optional[Path] = None) -> str:
    """The Hugo page title when the page exists (what spotify_cloak does), else the metadata hugo_title."""
    md = (repo or REPO) / "hugosite" / "content" / "episode" / f"episode{num}.md"
    if md.exists():
        m = re.search(r'^title\s*=\s*"([^"]+)"', md.read_text(), re.MULTILINE)
        if m:
            return m.group(1).strip()
    return meta["episode"]["hugo_title"]


def build_description(meta: dict) -> str:
    from scripts.podcast_lib import spotify_browser  # lazy: it loads the .env at import
    return spotify_browser._episode_description_html(meta)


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

    # ---- primitives -------------------------------------------------------------------------
    def count(self, sel: str) -> int:
        return self.page.locator(sel).count()

    def stop(self, msg: str, slug: str = "stop"):
        where = self._save_page(slug)
        raise Stop(msg + (f" (page text saved to {where})" if where else ""))

    def _save_page(self, slug: str) -> Optional[Path]:
        try:
            self.stop_dir.mkdir(parents=True, exist_ok=True)
            stamp = self.now().strftime("%Y%m%dT%H%M%S")
            txt = self.stop_dir / f"{stamp}-{slug}.txt"
            txt.write_text(f"url: {self.page.url}\n\n{self.page.inner_text('body')}\n")
        except Exception:
            return None
        try:
            self.page.screenshot(path=str(self.stop_dir / f"{stamp}-{slug}.png"))
        except Exception:
            pass
        return self.stop_dir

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
        if UPLOAD_ERROR.search(text):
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
            "display: python3 -m scripts.podcast_lib.spotify_cloak_upload login   "
            f"(profile {PROFILE}), log in, then run the upload again")

    def start_upload(self, video: Path) -> None:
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

    def fill_cover(self, cover: Path) -> None:
        self.one(COVER_INPUT, "cover input on the new-episode form")
        self.page.locator(COVER_INPUT).set_input_files(str(cover))
        for _ in range(30):
            self.sleep(2)
            if self.count(CROP_FINISH) == 1:
                self.click(CROP_FINISH, "cover crop Finish")
                self.sleep(2)
                self.log("[cover] uploaded and confirmed")
                return
        self.stop("the cover crop dialog never appeared after the cover upload", "cover")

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
        self.fill_cover(spec.cover)

    def set_schedule(self, when: datetime) -> None:
        self.click(SCHED_LABEL, "Schedule radio")
        self.sleep(1)
        if not self.page.locator(SCHED_RADIO).is_checked():
            self.stop("the Schedule radio did not select", "schedule")
        tz_name = self.page.evaluate(TZ_JS)
        local = when.astimezone(ZoneInfo(tz_name))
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
        if self.count(TITLE) == 1 and self.page.locator(TITLE).input_value() != spec.title:
            self.stop("title changed before the final click", "readback")
        if self.count(DESC_TEXTAREA) == 1 and self.page.locator(DESC_TEXTAREA).input_value() != spec.description_html:
            self.stop("description changed before the final click", "readback")
        if spec.publish_at is not None:
            if self.sched is None:
                self.stop("the schedule was never set", "schedule")
            if self.count(SCHED_RADIO) == 1 and not self.page.locator(SCHED_RADIO).is_checked():
                self.stop("the Schedule radio is no longer selected", "readback")
            if all(self.count(s) == 1 for s in self.sched["want"]):
                self._check_schedule()

    def reach_final(self, spec: "Spec") -> str:
        final = FINAL_SCHEDULE if spec.publish_at is not None else SAVE_DRAFT
        for _ in range(4):
            if spec.publish_at is not None and self.sched is None and self.count(SCHED_RADIO) == 1:
                self.set_schedule(spec.publish_at)
            if self.count(final) == 1:
                if spec.publish_at is not None and self.sched is None:
                    self.stop("found the Schedule button but no schedule control to fill; refusing to click it",
                              "schedule")
                return final
            if self.count(NEXT) == 1:
                self.wait_enabled(NEXT)
                self.click(NEXT, "Next")
                self.sleep(2)
                continue
            break
        self.stop("could not find the final "
                  f"{'Schedule' if spec.publish_at is not None else 'Save as draft'} button", "no-final-button")

    def wait_enabled(self, sel: str) -> None:
        while not self.page.locator(sel).is_enabled():
            self.progress(self.check_wait())
            self.sleep(POLL_SECONDS)

    def submit(self, spec: "Spec", final: str) -> dict:
        self.wait_enabled(final)
        label = (self.one(final, "final button").inner_text(timeout=2000) or "").strip()
        allowed = ("Schedule",) if spec.publish_at is not None else DRAFT_LABELS
        if label not in allowed:
            self.stop(f"the final button reads {label!r}, not one of {allowed}; refusing to click", "final-label")
        self.final_readback(spec)
        if spec.publish_at is not None:
            check_schedule_gate(spec.publish_at, self.now())  # computed now, after the long upload
        self.click(final, "final button")
        self.log(f"[submit] clicked {label!r}")
        return self.confirm(spec)

    def confirm(self, spec: "Spec") -> dict:
        for _ in range(12):
            self.sleep(5)
            url = str(self.page.url)
            if "/episode/wizard" not in url or SUBMITTED_TEXT.search(self.page.inner_text("body")):
                break
        else:
            self.stop("the final button was clicked but Spotify did not leave the wizard or confirm; do NOT re-run "
                      "blindly: check Spotify for Creators for a draft or scheduled episode first", "unconfirmed")
        m = re.search(r"/episode/([A-Za-z0-9]{22})(?:/|$)", url)
        if m is None:
            try:
                m = re.search(r"open\.spotify\.com/episode/([A-Za-z0-9]{22})", self.page.content())
            except Exception:
                m = None
        result = {"status": "success", "mode": "scheduled" if spec.publish_at is not None else "draft",
                  "title": spec.title,
                  "episode_url": f"https://open.spotify.com/episode/{m.group(1)}" if m else None}
        if spec.publish_at is not None:
            result["scheduled_eastern"] = spec.publish_at.astimezone(EASTERN).strftime("%Y-%m-%d %H:%M %Z")
            result["form_timezone"] = self.sched["tz"]
        return result

    def run(self, spec: "Spec") -> dict:
        if spec.publish_at is not None:
            check_schedule_gate(spec.publish_at, self.now())
        self.open_dashboard()
        self.start_upload(spec.video)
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
    publish_at: Optional[datetime]


def upload_episode(page, *, title, description_html, number, season, video, cover, publish_at, now, sleep, log,
                   stop_dir, set_description=None) -> dict:
    spec = Spec(title, description_html, number, season, Path(video), Path(cover), publish_at)
    return Driver(page, now=now, sleep=sleep, log=log, stop_dir=stop_dir, set_description=set_description).run(spec)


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
    return generated_dir(num, REPO) / "d2" / "podcast-cover-3000x3000.png"


def _upload_cmd(args, open_page, now, sleep) -> int:
    err = lambda m: print(m, file=sys.stderr)  # noqa: E731
    try:
        publish_at = parse_publish_at(args.publish_at) if args.publish_at else None
    except ValueError:
        err(f"--publish-at {args.publish_at!r} is not an ISO datetime, e.g. 2026-12-08T10:00")
        return 2
    video = args.video
    cover = args.cover or _cover_default(args.episode)
    if video is None or not Path(video).is_file() or not Path(cover).is_file():
        err(f"video ({video}) and cover ({cover}) must both be existing files; pass --video / --cover")
        return 2
    meta_path = REPO / "episodes" / f"Episode{args.episode:02d}" / f"SIB_E{args.episode:02d}_metadata.yaml"
    if not meta_path.is_file():
        err(f"metadata not found: {meta_path}")
        return 2
    meta = yaml.safe_load(meta_path.read_text())
    try:
        with open_page(True) as page:
            result = upload_episode(
                page, title=episode_title(args.episode, meta), description_html=build_description(meta),
                number=args.episode, season=meta["episode"].get("season"), video=video, cover=cover,
                publish_at=publish_at, now=now, sleep=sleep, log=lambda m: print(m, flush=True),
                stop_dir=args.stop_dir, set_description=default_set_description)
    except NotLoggedIn as e:
        err(str(e))
        return 2
    except Stop as e:
        err(f"STOPPED: {e}")
        return 1
    print(json.dumps(result), flush=True)
    return 0


def _check_login(open_page, now, sleep, stop_dir) -> bool:
    with open_page(True) as page:
        try:
            Driver(page, now=now, sleep=sleep, log=print, stop_dir=stop_dir).open_dashboard()
        except NotLoggedIn as e:
            print(str(e), file=sys.stderr)
            return False
    print("logged in: the saved profile reaches the dashboard")
    return True


def _login_cmd(open_page, now, sleep, stop_dir) -> int:
    with open_page(False) as page:
        page.goto(LIST_URL)
        input("Log in to Spotify for Creators in the browser window (complete any 2FA), wait until your episodes "
              "are listed, then press Enter here: ")
    return 0 if _check_login(open_page, now, sleep, stop_dir) else 2


def main(argv, *, open_page=None, now=None, sleep=None) -> int:
    import time
    open_page = open_page or open_profile
    now = now or _now
    sleep = sleep or time.sleep
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("login", "check", "upload"):
        sp = sub.add_parser(name)
        sp.add_argument("--stop-dir", type=Path, default=Path("/tmp/spotify_upload_stops"))
        if name == "upload":
            sp.add_argument("episode", type=int)
            sp.add_argument("--video", type=Path)
            sp.add_argument("--cover", type=Path)
            sp.add_argument("--publish-at", dest="publish_at")
    args = p.parse_args(argv)
    if args.cmd == "login":
        return _login_cmd(open_page, now, sleep, args.stop_dir)
    if args.cmd == "check":
        return 0 if _check_login(open_page, now, sleep, args.stop_dir) else 2
    return _upload_cmd(args, open_page, now, sleep)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
