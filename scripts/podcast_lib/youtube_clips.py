"""Every podcast clip, V and H, goes to YouTube through the Studio driver (youtube_studio.py).

    python3 -m scripts.podcast_lib.youtube_studio plan --start 2026-12-28
    python3 -m scripts.podcast_lib.youtube_studio upload-clip --episode 42 --clip 14 --orientation V \\
        --thumbnail hugosite/static/img/episode/Episode42/Clip14/d2/short-tiktok-1080x1920-blue.png \\
        --schedule 2026-12-28T09:00 --yes [--visibility private] [--dry-run] [--replace] [--headed]

`plan` opens no browser and writes nothing. It reads the clip manifests (the `clip-manifests` branch), the ledger and
the known-videos file (required; --allow-no-known if no clip is on the channel yet), lists every (episode, clip, orientation) that is not on YouTube, and gives each episode ONE day
with distinct times (all clips of one episode on that day; the next episode the next day).

`upload-clip` uploads one video: title and description from the manifest's YouTube copy, the clip file from an approved
clip root (hash checked against the manifest), the clip's d2 card as the custom thumbnail (vertical card for V,
horizontal for H), not made for kids, category Science & Technology if Studio offers the box, schedule in Eastern
time, read-back of title, description, schedule or visibility and thumbnail, and the video id recorded.

Checks and records, in this order:
  1. everything that can be checked offline (plan, file, hash, card, schedule, known videos, ledger); --dry-run stops here
  2. a scheduled upload needs the explicit flag --yes (no terminal is needed, so it runs from cron or an agent);
     without it the plan is printed and the run is refused. At most SIB_YT_MAX_UPLOADS_PER_DAY (default 25)
     distinct clips are scheduled per UTC day of the action. A private test needs neither.
  3. `check-login` first: exit 75 (signed out) or 76 (channel choice) uploads nothing
  4. the ledger entry is written as `pending` BEFORE anything is clicked
  5. the driver lists the channel and refuses when a video with this exact title is already there
  6. upload; the id is written to the ledger the moment it is read; then the read-back
  7. `scheduled` (or `private`) is written. Any failure after step 4 leaves `unknown` for a human to reconcile in
     Studio. Nothing is retried, and the next run is refused until the entry is fixed by hand.

To schedule a private draft that a failed upload left behind (ledger entry 'unknown'), add --resume-video-id ID to the
same command: nothing is uploaded; the draft's id, exact title, draft state and thumbnail are checked, the schedule is
entered and read back before it is confirmed, and the entry becomes `scheduled` with the id. --yes, the quote gate,
known-videos and the daily cap apply unchanged.

Asana is the record of what is scheduled, and a clip is done only when it is PUBLIC: once a clip is `scheduled` (also by
--resume-video-id), `URL: https://www.youtube.com/watch?v=<id>` and `Scheduled: <ISO with offset>` are written on the Asana
YouTube subtask (ep42/clip14/yt-v|yt-h) with asana_tracking.record_url(complete=False): the subtask stays OPEN. `verify-public
[--apply] [--grace-hours 2]` follows behind: an anonymous oEmbed check (200 = public, which includes unlisted; 401/403/404 = not;
anything else unknown, never completes; not before its Scheduled: time) completes the subtask and, once BOTH yt-v and yt-h were found
public (a hand-completed subtask is re-checked, never trusted), the final ep42/clip14/yt-verify; overdue and not public prints ALERT, notes it once in Asana, exit 1. An Asana failure never fails or undoes
the upload: a loud warning with the exact record-url command, exit 0, `asana_pending: true` in the ledger entry; `reconcile
[--apply]` writes every scheduled entry not yet in Asana. A URL already recorded in Asana for the clip refuses the upload (even
with --replace; resuming that same video id is fine); --dry-run makes no Asana request; Asana unreachable skips the guard with a
note. The ledger stays the in-progress lock.

Run long uploads under `caffeinate -i` (the command also starts one for itself on macOS) so the Mac does not sleep.

Files (0600 / 0700, under ~/.config/sib-youtube/):
  clips-ledger.json   {"version": 1, "entries": {"E42/C14/V": {status, video_id, scheduled_at, title, ...}}}
  known-videos.json   {"E42/C14/V": "<11-character video id>", ...} videos that already exist on the channel
                      (from the thumbnail-upload records). A known video is refused even with --replace.
  thumbnail-hashes.json  same layout; thumbnail hashes of known videos that have no ledger entry (sync-thumbnails)
A private test upload is keyed "E42/C14/V#test" and its title starts "[TEST] ", so it never blocks the real clip.

`sync-thumbnails [--episode N] [--dry-run] [--baseline]` puts a card that changed in the repo after upload on the video
already on YouTube (thumbnail only; Scheduled or Public videos only; no --yes). See the sib-publish-clips skill.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
from time import monotonic
import sys
from argparse import Namespace
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence

import httpx

from scripts.podcast_lib import asana_tracking, clip_quote_gate, human_gate, outbound
from scripts.podcast_lib.asana_client import AsanaClient, AsanaError, load_token
from scripts.podcast_lib import youtube_studio as ys
from scripts.podcast_lib.clip_manifest import ManifestError, read_manifests
from scripts.podcast_lib.release.private import PrivateFileError, open_private, private_dir
from scripts.podcast_lib.release.redact import redact

CONFIG_ROOT = ys.CONFIG_ROOT
REPO_ROOT = ys.REPO_ROOT
LEDGER_NAME = "clips-ledger.json"
KNOWN_NAME = "known-videos.json"
THUMB_STATE_NAME = "thumbnail-hashes.json"  # thumbnail hashes of videos that have no ledger entry (known-videos.json)
COMMANDS = ("upload-clip", "plan", "ledger-forget", "reconcile", "verify-public", "sync-thumbnails",
            "thumbnail-mark-synced")
ORIENTATIONS = ("V", "H")
CATEGORY = "Science & Technology"
TEST_PREFIX = "[TEST] "
MIN_LEAD = timedelta(minutes=30)  # Studio refuses a schedule too close to now
DEFAULT_FIRST_TIME = "09:00"
DEFAULT_SPACING_MIN = 15
KEY_RE = re.compile(r"E\d+/C\d+/[VH]")
LEDGER_KEY_RE = re.compile(r"E\d+/C\d+/[VH](?:#test)?")  # a ledger key; a private test run adds #test
FORGETTABLE = ("unknown", "pending")
EXIT_REFUSED = 2


class ClipError(Exception):
    """The clip cannot be planned as asked (not in the manifest, bad orientation). Nothing was touched."""


class PlanError(Exception):
    """The schedule cannot be built as asked."""


class LedgerError(Exception):
    """The ledger cannot be read or written safely."""


class LedgerConflict(Exception):
    def __init__(self, key: str, entry: dict) -> None:
        self.key, self.entry = key, entry
        super().__init__(f"{key} already has a ledger entry (status {entry.get('status')}, video id "
                         f"{entry.get('video_id') or 'none'})")


class KnownError(Exception):
    """The known-videos file is malformed."""


# ---------------------------------------------------------------------------
# One clip
# ---------------------------------------------------------------------------

def clip_key(episode: int, clip: int, orientation: str) -> str:
    return f"E{episode}/C{clip}/{orientation}"


@dataclass(frozen=True)
class ClipPlan:
    episode: int
    clip: int
    orientation: str
    title: str
    description: str
    video_name: str
    video_bytes: int
    video_sha256: str
    video_duration_s: Optional[float] = None  # the manifest's duration_s of this file; None = not known

    @property
    def key(self) -> str:
        return clip_key(self.episode, self.clip, self.orientation)


def find_manifest(manifests: Sequence[dict], episode: int) -> dict:
    for m in manifests:
        if m["episode"] == episode:
            return m
    raise ClipError(f"Episode {episode} has no clip manifest on the clip-manifests branch")


def build_plan(manifest: dict, clip: int, orientation: str) -> ClipPlan:
    if orientation not in ORIENTATIONS:
        raise ClipError(f"orientation must be V or H, not {orientation!r}")
    entry = next((c for c in manifest["clips"] if c["clip"] == clip), None)
    if entry is None:
        raise ClipError(f"clip {clip} is not in the Episode {manifest['episode']} manifest")
    f = entry["files"][orientation]
    copy = entry["copy"]["youtube"]
    return ClipPlan(manifest["episode"], clip, orientation, copy["title"], copy["text"], f["name"], f["bytes"],
                    f["sha256"], f.get("duration_s"))


SHORTS_MAX_S = 180  # Studio lists a video of 3 minutes or more on the Videos tab, whatever its shape


def title_tabs_for(plan: ClipPlan) -> tuple[str, ...]:
    """The Content tabs the duplicate-title check and the new-id lookup read. H is a regular video. V is a Short only
    while it is under 3 minutes; from the manifest's duration_s on (or when that is unknown) it can be on either tab,
    so both are read (fail closed)."""
    if plan.orientation != "V":
        return ("upload",)
    d = plan.video_duration_s
    if isinstance(d, (int, float)) and not isinstance(d, bool) and d < SHORTS_MAX_S:
        return ("short",)
    return ("short", "upload")


def thumbnail_relpath(episode: int, clip: int, orientation: str) -> str:
    card = "short-tiktok-1080x1920-blue.png" if orientation == "V" else "thumbnail-youtube-1920x1080-blue.png"
    return f"hugosite/static/img/episode/Episode{episode}/Clip{clip}/d2/{card}"


def check_thumbnail(thumb: Path, repo: Path, episode: int, clip: int, orientation: str) -> Path:
    """The thumbnail must be THIS clip's d2 card for THIS orientation in the repo. A symlink is refused."""
    rel = thumbnail_relpath(episode, clip, orientation)
    kind = "vertical" if orientation == "V" else "horizontal"
    thumb = Path(thumb)
    expected = (Path(repo) / rel)
    if thumb.is_symlink() or not thumb.is_file() or thumb.resolve() != expected.resolve():
        raise ys.SpecError(f"thumbnail must be the {kind} card {rel} (got {thumb})")
    return thumb.resolve()


def clip_video_path(plan: ClipPlan, roots: Sequence[Path]) -> Path:
    """<root>/Episode<N>/<name from the manifest>, through the path guard, then checked against the manifest's size and
    sha256 so a file that is not the one that was cut is never uploaded."""
    for root in roots:
        candidate = Path(root) / f"Episode{plan.episode}" / plan.video_name
        if os.path.lexists(candidate):
            real = ys.check_clip_file(candidate, roots)
            size = real.stat().st_size
            if size != plan.video_bytes:
                raise ys.SpecError(f"{plan.video_name} is {size:,} bytes but the manifest says {plan.video_bytes:,} bytes")
            digest = hashlib.sha256()
            with open(real, "rb") as fh:
                for block in iter(lambda: fh.read(8 * 1024 * 1024), b""):
                    digest.update(block)
            if digest.hexdigest() != plan.video_sha256:
                raise ys.SpecError(f"{plan.video_name} does not match the manifest's sha256")
            return real
    if not roots:
        raise ys.SpecError(f"no approved clip root is set: put the folder that holds the Episode<N> clip folders in "
                           f"SIB_CLIP_ROOTS (colon-separated, absolute), either as a line in "
                           f"scripts/podcast_lib/.env or with: export SIB_CLIP_ROOTS=/path/to/Software_in_Blue")
    raise ys.SpecError(f"{plan.video_name} (Episode{plan.episode}) was not found under the approved clip roots "
                       f"({', '.join(map(str, roots))}); check SIB_CLIP_ROOTS")


# ---------------------------------------------------------------------------
# Ledger and known videos
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Ledger:
    """clips-ledger.json: one entry per key, 0600 in a 0700 folder, written atomically under a lock."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = path

    @property
    def path(self) -> Path:
        return self._path or (CONFIG_ROOT / LEDGER_NAME)

    def _read(self) -> dict[str, dict]:
        if not os.path.lexists(self.path):
            return {}
        try:
            private_dir(self.path.parent, create=False)
            fd = open_private(self.path, os.O_RDONLY)
        except (PrivateFileError, OSError) as e:
            raise LedgerError(f"{self.path} cannot be read safely: {e}") from None
        with os.fdopen(fd, "r") as fh:
            text = fh.read()
        try:
            data = json.loads(text)
        except ValueError:
            raise LedgerError(f"{self.path} is not valid JSON; fix it by hand, it was not replaced") from None
        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("entries"), dict):
            raise LedgerError(f"{self.path} is not a version 1 ledger; fix it by hand")
        return data["entries"]

    def _write(self, entries: dict[str, dict]) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = open_private(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        with os.fdopen(fd, "w") as fh:
            json.dump({"version": 1, "entries": entries}, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[dict[str, dict]]:
        private_dir(self.path.parent)  # created 0700, verified
        lock = os.open(self.path.parent / (self.path.name + ".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            entries = self._read()
            yield entries
            self._write(entries)
        finally:
            os.close(lock)

    def entries(self) -> dict[str, dict]:
        return self._read()

    def get(self, key: str) -> Optional[dict]:
        return self._read().get(key)

    def reserve(self, key: str, fields: dict[str, Any], *, replace: bool = False) -> None:
        """Write `pending` for `key`. An existing entry is refused unless replace, which keeps it under `previous`."""
        with self._locked() as entries:
            old = entries.get(key)
            if old is not None and not replace:
                raise LedgerConflict(key, old)
            entry = {"status": "pending", "created": _now_iso(), **fields}
            if old is not None:
                entry["previous"] = [*old.get("previous", []), {k: v for k, v in old.items() if k != "previous"}]
            entries[key] = entry

    def update(self, key: str, **fields: Any) -> None:
        with self._locked() as entries:
            if key not in entries:
                raise LedgerError(f"{key} has no ledger entry to update")
            entries[key].update(fields, updated=_now_iso())

    def upsert(self, key: str, **fields: Any) -> None:
        """Create the entry if it is missing, then set the fields (the thumbnail-hash file has no `pending` step)."""
        with self._locked() as entries:
            entries.setdefault(key, {}).update(fields, updated=_now_iso())

    def release(self, key: str) -> None:
        """Undo a reservation: nothing was created. Restores the entry --replace had set aside, if any."""
        with self._locked() as entries:
            entry = entries.pop(key, None)
            if entry and entry.get("previous"):
                restored = dict(entry["previous"][-1])
                if entry["previous"][:-1]:
                    restored["previous"] = entry["previous"][:-1]
                entries[key] = restored


    def forget(self, key: str) -> dict:
        """Remove an entry a human has reconciled and return it. Only `unknown` and `pending` entries can go: an
        entry that records a scheduled or private video is the evidence that the video exists."""
        with self._locked() as entries:
            entry = entries.get(key)
            if entry is None:
                raise LedgerError(f"{key} has no ledger entry")
            if entry.get("status") not in FORGETTABLE:
                raise LedgerError(f"{key} is {entry.get('status')} (video id {entry.get('video_id') or 'none'}): it "
                                  f"records a video that exists, so it is not forgotten here")
            return entries.pop(key)


def load_known(path: Optional[Path] = None, *, allow_missing: bool = False) -> dict[str, str]:
    """known-videos.json through the same private-file checks as the ledger (0600 file, 0700 folder, no symlink).
    A missing file is an error (a missing list would make every clip look new) unless allow_missing."""
    path = path or (CONFIG_ROOT / KNOWN_NAME)
    if not os.path.lexists(path):
        if allow_missing:
            return {}
        raise KnownError(f"{path} does not exist. Create it ({{\"E42/C14/V\": \"<video id>\"}}), or pass "
                         f"--allow-no-known to say that no clip is on the channel yet")
    try:
        private_dir(path.parent, create=False)
        fd = open_private(path, os.O_RDONLY)
    except (PrivateFileError, OSError) as e:
        raise KnownError(f"{path} cannot be read safely: {e}") from None
    with os.fdopen(fd, "r") as fh:
        text = fh.read()
    try:
        data = json.loads(text)
    except ValueError:
        raise KnownError(f"{path} is not valid JSON") from None
    if not isinstance(data, dict):
        raise KnownError(f"{path} must be an object of 'E42/C14/V': '<video id>'")
    for key, vid in data.items():
        if not KEY_RE.fullmatch(key) or not isinstance(vid, str) or not ys.VIDEO_ID_RE.fullmatch(vid):
            raise KnownError(f"{path}: bad entry {key!r}: {vid!r} (a key like E42/C14/V and an 11-character video id)")
    return data


def _sibling_video_ids(plan: ClipPlan, ledger: Ledger, known: dict[str, str]) -> frozenset[str]:
    """Video ids of this clip's OTHER orientation (same title on purpose), from the ledger (scheduled/private) and
    known-videos.json. An id that is also registered to any other key is left out. Unreadable files raise (refuse)."""
    other = clip_key(plan.episode, plan.clip, "H" if plan.orientation == "V" else "V")
    entries = ledger.entries()
    ids = {known[other]} if other in known else set()
    entry = entries.get(other)
    if entry and entry.get("status") in ("scheduled", "private") and isinstance(entry.get("video_id"), str):
        ids.add(entry["video_id"])
    elsewhere = {v for k, v in known.items() if k != other}
    elsewhere |= {e.get("video_id") for k, e in entries.items() if k != other and isinstance(e, dict)}
    return frozenset(ids - elsewhere)


@contextlib.contextmanager
def keep_awake() -> Iterator[None]:
    """`caffeinate -i -w <this pid>` for as long as the block runs, so an idle Mac does not sleep mid-upload."""
    proc = None
    exe = shutil.which("caffeinate") if sys.platform == "darwin" else None
    if exe:
        proc = subprocess.Popen([exe, "-i", "-w", str(os.getpid())])
    else:
        print("[youtube] caffeinate is not available: keep the Mac awake yourself (caffeinate -i)", file=sys.stderr)
    try:
        yield
    finally:
        if proc is not None:
            proc.terminate()


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PlanRow:
    episode: int
    clip: int
    orientation: str
    action: str  # schedule | skip | blocked
    reason: str
    when: Optional[datetime]

    @property
    def key(self) -> str:
        return clip_key(self.episode, self.clip, self.orientation)


def max_per_day(first_time: time, spacing_min: int) -> int:
    """How many slots fit on one day: first_time, then every spacing_min minutes, all before midnight."""
    return (24 * 60 - 1 - (first_time.hour * 60 + first_time.minute)) // spacing_min + 1


def _scheduled_at(entry: dict) -> Optional[datetime]:
    raw = entry.get("scheduled_at")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw).astimezone(ys.SHOW_ZONE)
    except ValueError:
        return None


def plan_rows(manifests: Sequence[dict], *, known: dict[str, str], ledger: dict[str, dict], start: date,
              first_time: time, spacing_min: int, episodes: Optional[set[int]], today: date,
              now: Optional[datetime] = None) -> list[PlanRow]:
    """Every (clip, orientation) of the chosen episodes with what happens to it.

    Missing ones get a day per episode: all of the episode's clips on that day, `spacing_min` apart from `first_time`
    (Eastern). An episode that already has a scheduled video keeps ITS day and never takes a time already used; a new
    episode never takes a day another episode uses. A slot that is past or under 30 minutes away is flagged `past` and
    not scheduled. The rest are listed with why they are skipped or blocked."""
    if spacing_min <= 0:
        raise PlanError(f"spacing must be a positive number of minutes (got {spacing_min})")
    if start < today:
        raise PlanError(f"start date {start} is before today {today}")
    now = now or datetime.now(ys.SHOW_ZONE)
    limit = max_per_day(first_time, spacing_min)
    booked: dict[int, list[datetime]] = {}  # episode -> times already scheduled (ledger entries with a real key)
    for key, entry in ledger.items():
        when = _scheduled_at(entry) if KEY_RE.fullmatch(key) else None
        if when is not None:
            booked.setdefault(int(key[1:].split("/")[0]), []).append(when)
    rows: list[PlanRow] = []
    day = start
    for m in sorted(manifests, key=lambda m: m["episode"]):
        ep = m["episode"]
        if episodes is not None and ep not in episodes:
            continue
        pending: list[tuple[int, str]] = []
        out: list[PlanRow] = []
        for c in sorted(m["clips"], key=lambda c: c["clip"]):
            for o in ORIENTATIONS:
                key = clip_key(ep, c["clip"], o)
                entry = ledger.get(key)
                if key in known:
                    out.append(PlanRow(ep, c["clip"], o, "skip", f"known video {known[key]}", None))
                elif entry and entry.get("status") in ("pending", "unknown"):
                    out.append(PlanRow(ep, c["clip"], o, "blocked",
                                       f"ledger says {entry['status']}: reconcile in Studio, then fix the entry", None))
                elif entry:
                    out.append(PlanRow(ep, c["clip"], o, "skip",
                                       f"ledger {entry.get('status')} (video {entry.get('video_id') or 'none'})", None))
                else:
                    pending.append((c["clip"], o))
                    out.append(PlanRow(ep, c["clip"], o, "schedule", "", None))
        if pending:
            mine = booked.get(ep, [])
            if mine:
                ep_day = min(mine).date()
            else:
                other_days = {w.date() for e, ws in booked.items() if e != ep for w in ws}
                while day in other_days:
                    day += timedelta(days=1)
                ep_day = day
                day += timedelta(days=1)
            used = {w.replace(tzinfo=None) for w in mine if w.date() == ep_day}
            booked_here = len(used)
            naive = datetime.combine(ep_day, first_time)
            slots: list[datetime] = []
            for _ in pending:
                while naive in used:
                    naive += timedelta(minutes=spacing_min)
                if naive.date() != ep_day:
                    raise PlanError(f"Episode {ep} does not fit in one day: {len(pending)} videos to place"
                                    f"{f' besides {booked_here} already scheduled' if booked_here else ''}, at most {limit} "
                                    f"fit from {first_time:%H:%M} every {spacing_min} minutes; raise --first-time "
                                    f"earlier or lower --spacing-minutes")
                try:
                    slots.append(ys.eastern_wall(naive))
                except ys.SpecError as e:
                    raise PlanError(f"Episode {ep}: {e}") from None
                used.add(naive)
                naive += timedelta(minutes=spacing_min)
            slot = dict(zip(pending, slots))
            fixed: list[PlanRow] = []
            for r in out:
                if r.action != "schedule":
                    fixed.append(r)
                    continue
                when = slot[(r.clip, r.orientation)]
                if when - now < MIN_LEAD:
                    fixed.append(PlanRow(r.episode, r.clip, r.orientation, "past",
                                         "slot is in the past or less than 30 minutes away", when))
                else:
                    fixed.append(PlanRow(r.episode, r.clip, r.orientation, "schedule", "", when))
            out = fixed
        rows.extend(out)
    return rows


def format_table(rows: Sequence[PlanRow]) -> str:
    lines = [f"{'clip':<10} {'when (America/New_York)':<24} {'action':<9} reason"]
    for r in rows:
        when = r.when.strftime("%Y-%m-%d %H:%M") if r.when else "-"
        lines.append(f"{r.key:<10} {when:<24} {r.action:<9} {r.reason}")
    counts = {a: sum(1 for r in rows if r.action == a) for a in ("schedule", "past", "skip", "blocked")}
    lines.append("")
    lines.append(", ".join(f"{a}: {n}" for a, n in counts.items()) + f" of {len(rows)} videos")
    return "\n".join(lines)


def _run_plan(args: Namespace) -> int:
    try:
        start = date.fromisoformat(args.start)
        first = time.fromisoformat(args.first_time)
        eps = {int(x) for x in args.episodes.split(",")} if args.episodes else None
        rows = plan_rows(read_manifests(REPO_ROOT), known=load_known(allow_missing=args.allow_no_known),
                         ledger=Ledger().entries(), start=start,
                         first_time=first, spacing_min=args.spacing_minutes, episodes=eps,
                         today=datetime.now(ys.SHOW_ZONE).date())
    except (PlanError, KnownError, LedgerError, ManifestError, ValueError) as e:  # nothing was written; say why
        print(redact(f"refused: {e}"), file=sys.stderr)
        return EXIT_REFUSED
    print(format_table(rows))
    return 0


# ---------------------------------------------------------------------------
# upload-clip
# ---------------------------------------------------------------------------

CHANNEL_HELP = ("SIB_YOUTUBE_CHANNEL is not set: the title lookup and the upload need the channel id (UC + 22 "
                "characters; it is the id in every clip description's Youtube link, not a secret). Add the line "
                "SIB_YOUTUBE_CHANNEL=UC... to scripts/podcast_lib/.env, or run: export SIB_YOUTUBE_CHANNEL=UC...")


# Clips do not set Title and description language: the existing public SIB clips have it unset in Studio and it was
# never asked for. None skips the driver's language step and its read-back. The full-episode upload keeps en-US.
CLIP_LANGUAGE: Optional[str] = None


def _run_forget(args: Namespace) -> int:
    try:
        if not LEDGER_KEY_RE.fullmatch(args.key):
            raise LedgerError(f"{args.key!r} is not a ledger key like E42/C14/V or E42/C14/V#test")
        ledger = Ledger()
        entry = ledger.get(args.key)
        if entry is None:
            raise LedgerError(f"{args.key} has no ledger entry")
        outbound.require_approval(f"forgetting ledger entry {args.key} (status {entry.get('status')})")
        if entry.get("status") == "pending":
            print(f"WARNING: {args.key} is pending: an upload may be running right now. Forgetting it lets a second "
                  f"upload start. Only go on if no upload-clip process is running.", file=sys.stderr)
        entry = ledger.forget(args.key)
    except (LedgerError, human_gate.HumanGateError) as e:
        return _refuse(str(e))
    print(f"forgot {args.key}; it was: {json.dumps(entry, sort_keys=True)}")
    return 0


# ---------------------------------------------------------------------------
# Asana: the system of record for what is scheduled. The ledger above is only the crash-safe in-progress lock.
# ---------------------------------------------------------------------------

LEDGER_CLIP_RE = re.compile(r"E(\d+)/C(\d+)/([VH])")   # a real clip key (no #test)
YT_ID_RE = re.compile(r"(?:/shorts/|[?&]v=|youtu\.be/)([A-Za-z0-9_-]{11})")


def asana_key(key: str) -> str:
    """E42/C14/V -> ep42/clip14/yt-v: the YouTube subtask of the clip (V video, H video)."""
    m = LEDGER_CLIP_RE.fullmatch(key)
    if not m:
        raise LedgerError(f"{key!r} is not a clip key like E42/C14/V")
    return f"ep{m.group(1)}/clip{m.group(2)}/yt-{m.group(3).lower()}"


def youtube_url(video_id: str, orientation: str = "V") -> str:
    """The one URL form recorded in Asana, for Shorts and regular videos alike (/watch?v= plays both)."""
    return f"https://www.youtube.com/watch?v={video_id}"


def scheduled_line(publish_at: Optional[str]) -> Optional[str]:
    """`Scheduled: <ISO 8601 with offset>`, or None when the ledger's time is missing or not exactly that."""
    if not isinstance(publish_at, str):
        return None
    try:
        return asana_tracking.check_note(f"Scheduled: {publish_at}")
    except asana_tracking.TrackingError:
        return None


def record_command(key: str, video_id: str, publish_at: Optional[str] = None) -> str:
    note = scheduled_line(publish_at)
    return (f"python3 -m scripts.podcast_lib.asana_tracking record-url --key {asana_key(key)} "
            f"--url {youtube_url(video_id)} --no-complete" + (f' --note "{note}"' if note else "") + " --apply")


def _asana_session(writes: bool) -> tuple[AsanaClient, Any]:
    """The one seam to Asana (tests replace it with a fake): a client and a fresh read-only snapshot of the project.
    The client is closed again if the snapshot cannot be read."""
    client = AsanaClient(load_token(), writes_enabled=writes)
    try:
        return client, asana_tracking.load_remote(client)
    except BaseException:
        client.close()
        raise


def asana_recorded_url(key: str) -> Optional[str]:
    """The URL Asana holds for this clip's YouTube subtask, or None. Raises when Asana cannot be read."""
    client, remote = _asana_session(False)
    client.close()
    task = remote.by_key.get(asana_key(key))
    urls = asana_tracking.recorded_urls(task.notes) if task else []
    return urls[-1] if urls else None


def record_clip_in_asana(key: str, video_id: str, publish_at: Optional[str] = None,
                         session: Optional[tuple[AsanaClient, Any]] = None) -> bool:
    """Record the video URL and its scheduled time on the clip's Asana YouTube subtask with `asana_tracking.record_url`
    and LEAVE THE SUBTASK OPEN: it is completed only when the video is public (`verify-public`). A no-op when both lines
    are already there. True on success; raises on any Asana problem."""
    client, remote = session or _asana_session(True)
    try:
        asana_tracking.record_url(client, remote, asana_key(key), youtube_url(video_id), apply=True,
                                  complete=False, note=scheduled_line(publish_at))
    finally:
        if session is None:
            client.close()
    return True


def _asana_after_schedule(ledger: Ledger, key: str, video_id: str) -> None:
    """Scheduled successfully: write Asana. NEVER fails or undoes the upload: a problem is a loud warning with the exact
    command to run later, and `asana_pending` stays in the ledger entry for `reconcile`."""
    if not LEDGER_CLIP_RE.fullmatch(key):
        return  # a private test
    publish_at = (ledger.get(key) or {}).get("scheduled_at")
    if scheduled_line(publish_at) is None:
        print(f"WARNING: no valid scheduled time for {key} in the ledger ({redact(repr(publish_at))[:60]}); the Asana "
              f"subtask gets the URL but NO `Scheduled:` line, so verify-public cannot tell when it is due",
              file=sys.stderr)
    try:
        record_clip_in_asana(key, video_id, publish_at)
        pending, why = False, None
    except Exception as e:  # AsanaError, TrackingError, a missing token, a network error: all the same to the upload
        pending, why = True, redact(f"{type(e).__name__}: {e}")[:300]
        print(f"WARNING: the video IS scheduled ({youtube_url(video_id)}) but ASANA WAS NOT UPDATED: {why}\n"
              f"  Run this later (or `youtube_studio reconcile --apply`):\n  {record_command(key, video_id, publish_at)}\n"
              f"  (note, not an upload failure: the upload succeeded and this run exits 0)", file=sys.stderr)
    try:
        ledger.update(key, asana_pending=pending, asana_error=why)
    except Exception as le:
        print(redact(f"the ledger could not record asana_pending={pending} ({le}); use the command above"),
              file=sys.stderr)


def _asana_guard(key: str, resume: Optional[str]) -> None:
    """Refuse a clip whose YouTube subtask already holds a URL in Asana (the record of what is scheduled), unless that
    URL is the very draft being resumed. Asana unreachable: say so and go on (known-videos.json still applies)."""
    try:
        url = asana_recorded_url(key)
    except Exception as e:
        print(redact(f"[asana] not reachable ({type(e).__name__}: {e}): the already-scheduled guard skipped; "
                     f"only known-videos.json and the ledger were checked"), file=sys.stderr)
        return
    if url is None:
        return
    m = YT_ID_RE.search(url)
    if resume and m and m.group(1) == resume:
        return
    raise ys.SpecError(f"{key} is already recorded in Asana as {url} (subtask {asana_key(key)}); --replace does not "
                       f"override this. If that URL is stale or wrong, fix Asana first: edit the subtask's notes and "
                       f"delete the URL: line (and the Scheduled: line), and un-complete the subtask if it was completed")


def _run_reconcile(args: Namespace) -> int:
    """Write to Asana every scheduled ledger entry not yet recorded there. Dry run unless --apply."""
    try:
        entries = Ledger().entries()
    except LedgerError as e:
        return _refuse(str(e))
    todo = sorted((k, e) for k, e in entries.items()
                  if LEDGER_CLIP_RE.fullmatch(k) and e.get("status") == "scheduled" and e.get("video_id")
                  and e.get("asana_pending") is not False)
    if not todo:
        print("reconcile: nothing to do (every scheduled ledger entry is recorded in Asana)")
        return 0
    failed = 0
    session = None
    for key, entry in todo:
        vid = entry["video_id"]
        if not args.apply:
            print(f"would record {youtube_url(vid)} on {asana_key(key)}  (re-run with --apply)")
            continue
        try:
            session = session or _asana_session(True)
            if scheduled_line(entry.get("scheduled_at")) is None:
                print(f"WARNING: no valid scheduled time for {key} in the ledger; recording the URL without a "
                      f"`Scheduled:` line", file=sys.stderr)
            record_clip_in_asana(key, vid, entry.get("scheduled_at"), session=session)
            Ledger().update(key, asana_pending=False, asana_error=None)
            print(f"recorded {key}: {youtube_url(vid)} on {asana_key(key)}")
        except Exception as e:
            failed += 1
            session = None
            print(redact(f"FAILED {key}: {type(e).__name__}: {e}\n  by hand: {record_command(key, vid, entry.get('scheduled_at'))}"), file=sys.stderr)
    return 1 if failed else 0


# ---- verify-public: follows behind the scheduler and closes the Asana tasks once the video is really public ----------

OEMBED_URL = "https://www.youtube.com/oembed"
DEFAULT_GRACE_HOURS = 2.0
YT_SUB_RE = re.compile(r"ep(\d+)/clip(\d+)/yt-([vh])")
SCHEDULED_RE = re.compile(r"^Scheduled(?: for| at)?: (\S+)\s*$", re.M)   # line-anchored, exactly one token
ALERT_RE = re.compile(r"^ALERT: ", re.M)


def _now() -> datetime:
    return datetime.now(timezone.utc)


OEMBED_MAX_BYTES = 64 * 1024
OEMBED_TOTAL_SECONDS = 15.0


def _oembed_fetch(video_id: str) -> tuple[int, str]:
    """(status, body) of YouTube's public oEmbed for the video. No cookies, no login, no Studio, redirects not followed.
    200 only for a public (or unlisted) video; 401/403/404 for not public. The body is capped at 64 KB and the whole
    exchange at 15 s; a longer one raises, which `public_status` reports as unknown. Raises on a network failure."""
    started = monotonic()
    with httpx.Client(timeout=OEMBED_TOTAL_SECONDS, follow_redirects=False, trust_env=False) as client:
        with client.stream("GET", OEMBED_URL, params={"url": youtube_url(video_id), "format": "json"}) as r:
            if r.status_code != 200:
                return r.status_code, ""
            body = bytearray()
            for chunk in r.iter_bytes():
                body += chunk
                if len(body) > OEMBED_MAX_BYTES:
                    raise ValueError("oEmbed body over 64 KB")
                if monotonic() - started > OEMBED_TOTAL_SECONDS:
                    raise TimeoutError("oEmbed took over 15 s")
            return r.status_code, body.decode("utf-8", "replace")


def _end_of_day(d: date) -> datetime:
    return datetime.combine(d, time(23, 59, 59), tzinfo=ys.SHOW_ZONE)


def _aware(value: datetime) -> datetime:
    """A naive time is read as the END of that day in New York (the latest it could mean), never as UTC or local."""
    return value if value.tzinfo is not None else _end_of_day(value.date())


def scheduled_time(task: Any) -> tuple[Optional[datetime], Optional[str]]:
    """(time, source): the LAST valid `Scheduled:` line ("line"), else the task's due date ("due"), else (None, None).
    Always timezone-aware: a date-only or naive value is the end of that day in America/New_York. Only a "line" may let a
    video be completed; "due" may only decide overdue or not."""
    for raw in reversed(SCHEDULED_RE.findall(task.notes)):
        try:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
                return _end_of_day(date.fromisoformat(raw)), "line"
            return _aware(datetime.fromisoformat(raw.replace("Z", "+00:00"))), "line"
        except ValueError:
            continue
    return (_aware(task.due), "due") if task.due is not None else (None, None)


def public_status(video_id: str) -> str:
    """'public', 'not-public' or 'unknown'. Only a clean 200 whose body embeds THIS video is public; only 401, 403 and
    404 are not-public. A redirect, 429, 5xx, a bad body, a timeout or any network error is unknown, never public."""
    try:
        status, body = _oembed_fetch(video_id)
    except Exception:
        return "unknown"
    if status in (401, 403, 404):
        return "not-public"
    if status != 200:
        return "unknown"
    try:
        data = json.loads(body)
    except ValueError:
        return "unknown"
    html = data.get("html") if isinstance(data, dict) else None
    return "public" if isinstance(html, str) and f"/embed/{video_id}" in html else "unknown"


def _run_verify_public(args: Namespace) -> int:
    """For every clip whose Asana YouTube subtask holds a URL and is open (or whose yt-verify is open): ask YouTube
    anonymously whether it is public. Public: complete the subtask and yt-verify. Overdue (past --grace-hours after
    its `Scheduled:` time) and not public: ALERT, once in the Asana notes, exit 1. Never changes anything on YouTube,
    never completes a parent (only `asana_tracking verify` does)."""
    try:
        client, remote = _asana_session(bool(args.apply))
    except Exception as e:
        print(redact(f"verify-public: Asana cannot be read ({type(e).__name__}: {e}); nothing was changed"),
              file=sys.stderr)
        return 1
    grace = timedelta(hours=args.grace_hours)
    bad = 0
    parents = sorted({k.rsplit("/", 1)[0] for k in remote.by_key if YT_SUB_RE.fullmatch(k)})
    NOT_PUBLIC = "not publicly embeddable or visible (private, scheduled, embedding off or age-restricted): check in Studio"

    def put(t: Any, data: dict, op: str) -> bool:
        try:
            client.put(f"/tasks/{t.gid}", data, op=op, key=t.key)
            return True
        except AsanaError as e:
            print(redact(f"{t.key}: Asana could not be written: {e}"), file=sys.stderr)
            return False

    quiet: set[str] = set()

    def check(task: Any, parent: str, clip_due: Optional[datetime]) -> bool:
        """Is this subtask's video public AND due? Prints what it found. True only for a clean public and due video."""
        nonlocal bad
        key, urls = task.key, asana_tracking.recorded_urls(task.notes)
        if not urls:
            when, source = scheduled_time(task)
            if source != "line" and not task.completed:      # a COMPLETED subtask with no URL proves nothing
                due = when if when is not None else (_aware(clip_due) if clip_due is not None else None)
                if due is None or _now() <= due + grace:     # not scheduled yet: the normal state, not an error
                    if parent not in quiet:
                        quiet.add(parent)
                        print(f"{parent}: not scheduled yet (no URL recorded, not overdue)")
                    return False
                print(f"UNKNOWN: {key} has no recorded URL and was due {due.isoformat()}; nothing proves it is "
                      f"public; yt-verify stays open", file=sys.stderr)
            elif task.completed:
                print(f"UNKNOWN: {key} is completed but has no recorded URL, so nothing proves it is public; "
                      f"yt-verify stays open", file=sys.stderr)
            else:
                print(f"UNKNOWN: {key} has a Scheduled: line but no recorded URL (the record is wrong); yt-verify "
                      f"stays open", file=sys.stderr)
            bad += 1
            return False
        vid_m = YT_ID_RE.search(urls[-1])
        if not vid_m:
            print(f"UNKNOWN: {key}: the recorded URL has no video id", file=sys.stderr)
            bad += 1
            return False
        when, source = scheduled_time(task)
        status = public_status(vid_m.group(1))
        if status == "public" and task.completed:
            return True         # already completed with a URL (by hand or earlier): nothing to complete, no time needed
        if status == "not-public" and task.completed and when is None:
            bad += 1            # a completed subtask is a claim that it is public; no schedule time is needed to alert
            print(f"ALERT: {key} ({urls[-1]}) is completed but is {NOT_PUBLIC}. Nothing was changed on YouTube.",
                  file=sys.stderr)
            return False
        if status == "public":
            if source != "line":
                print(f"UNKNOWN: {key} ({urls[-1]}) is public but has no Scheduled: line or due date"
                      if when is None else
                      f"UNKNOWN: {key} ({urls[-1]}) is public but has no Scheduled: line (only the task due date "
                      f"{when.isoformat()}, a planning date)", file=sys.stderr, end="")
                print(", so it cannot be told from a video that went public early or is unlisted (low confidence); "
                      "not completing. Set a Scheduled: line.", file=sys.stderr)
                bad += 1
                return False
            if _now() < when:
                print(f"{key}: oEmbed says public but its scheduled time {when.isoformat()} is still in the future; "
                      f"not completing")
                return False
            return True
        if when is None:
            print(f"UNKNOWN: {key} ({urls[-1]}) is {status} and has no Scheduled: line or due date, so it cannot be "
                  f"judged overdue (low confidence); set one. Nothing was changed.", file=sys.stderr)
            bad += 1
            return False
        if _now() <= when + grace:
            print(f"{key}: pending ({status}; scheduled {when.isoformat()})")
            return False
        bad += 1
        if status == "unknown":
            print(f"UNKNOWN: {key} ({urls[-1]}) was due {when.isoformat()} and YouTube could not be asked or gave no "
                  f"clear answer; nothing was changed. Look at it in YouTube Studio.", file=sys.stderr)
            return False
        print(f"ALERT: {key} ({urls[-1]}) is {NOT_PUBLIC}, {args.grace_hours:g} h after its scheduled time "
              f"{when.isoformat()}. Nothing was changed on YouTube.", file=sys.stderr)
        if args.apply and not ALERT_RE.search(task.notes):
            put(task, {"notes": task.notes.rstrip() + "\n"
                       f"ALERT: not public {args.grace_hours:g} h after its scheduled time {when.isoformat()}; "
                       f"check YouTube Studio (found by youtube_studio verify-public)"}, "verify_public_alert")
        return False
    try:
        for parent in parents:
            subs = {y: remote.by_key.get(f"{parent}/{y}") for y in asana_tracking.YT_SLUGS}
            ver = remote.by_key.get(f"{parent}/{asana_tracking.YT_VERIFY}")
            have = [t for t in subs.values() if t is not None]
            top = remote.by_key.get(parent)
            posted = remote.sections.get("Posted")
            if top is not None and (top.completed or (posted is not None and top.section_gid == posted)):
                continue                    # a Posted parent is history (asana_tracking verify closed it)
            inflight = any(asana_tracking.recorded_urls(t.notes) for t in have)
            clip_due = top.due if top is not None else None
            ok = []
            for task in have:
                public = check(task, parent, clip_due)        # a COMPLETED subtask is still checked: it may be old-convention or by hand
                ok.append(public)
                if public and not task.completed:
                    if not args.apply:
                        print(f"{task.key}: public; would complete {task.key} (re-run with --apply)")
                    elif put(task, {"completed": True}, "verify_public"):
                        print(f"{task.key}: public; completed {task.key}")
                    else:
                        bad += 1
                        ok[-1] = False
            missing = [f"{parent}/{y}" for y, t in subs.items() if t is None] + ([f"{parent}/yt-verify"] if ver is None else [])
            if missing and inflight:
                print(f"{parent}: {', '.join(missing)} missing: run asana_tracking apply --only-missing-subtasks yt-h,yt-verify (adds only these, changes nothing existing); yt-verify cannot be completed "
                      f"until both yt-v and yt-h exist and are public", file=sys.stderr)
                bad += 1
            elif not missing and ver is not None and not ver.completed and all(ok):
                if not args.apply:
                    print(f"{parent}: both YouTube videos public; would complete {ver.key} (re-run with --apply)")
                elif put(ver, {"completed": True}, "verify_public"):
                    print(f"{parent}: both YouTube videos are public; completed {ver.key}")
                else:
                    bad += 1
    finally:
        client.close()
    return 1 if bad else 0


MAX_PER_DAY_ENV = "SIB_YT_MAX_UPLOADS_PER_DAY"
DEFAULT_MAX_PER_DAY = 25


def max_uploads_per_day(environ: Optional[Any] = None) -> int:
    env = os.environ if environ is None else environ
    raw = env.get(MAX_PER_DAY_ENV)
    if raw is None:
        return DEFAULT_MAX_PER_DAY
    try:
        n = int(raw)
    except ValueError:
        n = 0
    if n < 1:
        raise ys.SpecError(f"{MAX_PER_DAY_ENV}={raw!r} is not a whole number of at least 1")
    return n


def check_daily_cap(ledger: "Ledger", key: str, now: Optional[datetime] = None) -> None:
    """Refuse when N other distinct real (non-test) clips were already put in the ledger today (UTC)."""
    limit = max_uploads_per_day()
    today = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date().isoformat()
    done = {k for k, e in ledger.entries().items()
            if k != key and not k.endswith("#test") and str(e.get("created", "")).startswith(today)}
    if len(done) >= limit:
        raise ys.SpecError(f"daily cap reached: {len(done)} clips were already scheduled today (UTC {today}); the "
                           f"limit is {limit} ({MAX_PER_DAY_ENV}). Try again tomorrow or raise the limit on purpose.")


def _refuse(msg: str) -> int:
    print(redact(f"refused: {msg}"), file=sys.stderr)
    return EXIT_REFUSED


def _run_resume(ledger: Ledger, key: str, spec: Any, video_id: str, headed: bool) -> int:
    """--resume-video-id: the video exists; nothing is uploaded. The id goes into the ledger first, then the thumbnail
    and the read-back run. A failure leaves the entry 'unknown' (now with the id); success makes it 'private', or
    'scheduled' (with the time) when the plan has a schedule: then the draft is scheduled in Studio first."""
    ledger.update(key, video_id=video_id)
    thumb_sha = file_sha256(spec.thumbnail)
    scheduled = spec.publish_at is not None
    try:
        result = (ys.schedule_existing if scheduled else ys.adopt_video)(spec, video_id, headed=headed)
    except ys.NotSignedIn as e:
        print(redact(f"not signed in: {e}. Run: {ys.LOGIN_COMMAND}"), file=sys.stderr)
        return ys.EXIT_NOT_SIGNED_IN
    except BaseException as e:
        detail = redact(f"{type(e).__name__}: {e}")
        print(f"FAILED: {detail}", file=sys.stderr)
        try:
            ledger.update(key, detail=detail[:500])
        except Exception as le:
            print(redact(f"the ledger could not be updated ({le})"), file=sys.stderr)
        print(f"the ledger entry {key} stays 'unknown' (video id {video_id}). Nothing was retried.", file=sys.stderr)
        if not isinstance(e, Exception):
            raise
        return 1
    if scheduled:
        ledger.update(key, status="scheduled", video_id=result.video_id, scheduled_at=spec.publish_at.isoformat(),
                      skipped=list(result.skipped), thumbnail_sha256=thumb_sha)
        _asana_after_schedule(ledger, key, result.video_id)
    else:
        ledger.update(key, status="private", video_id=result.video_id, skipped=list(result.skipped),
                      thumbnail_sha256=thumb_sha)
    print(f"done: {key} is video {result.video_id}"
          + (f" (not set by the page: {', '.join(result.skipped)})" if result.skipped else ""))
    return 0


def _run_upload(args: Namespace) -> int:
    private = args.visibility == "private"
    try:
        if private and args.schedule:
            raise ys.SpecError("--schedule cannot be used with --visibility private: a scheduled video goes public")
        if not private and not args.schedule:
            raise ys.SpecError("--schedule YYYY-MM-DDTHH:MM (Eastern) is required unless --visibility private")
        channel = ys.channel_from_env()
        if channel is None:
            raise ys.SpecError(CHANNEL_HELP)
        when = ys.parse_publish_at(args.schedule) if args.schedule else None
        if when is not None and when - datetime.now(ys.SHOW_ZONE) < MIN_LEAD:
            raise ys.SpecError(f"the schedule {when:%Y-%m-%d %H:%M} must be at least 30 minutes from now")
        clip_quote_gate.require([(args.episode, args.clip)], REPO_ROOT, allow=args.allow_missing_quote)
        manifest = find_manifest(read_manifests(REPO_ROOT), args.episode)
        plan = build_plan(manifest, args.clip, args.orientation)
        roots = ys.approved_clip_roots()
        video = clip_video_path(plan, roots)
        thumb = check_thumbnail(Path(args.thumbnail), REPO_ROOT, args.episode, args.clip, args.orientation)
        title = (TEST_PREFIX if private else "") + plan.title
        key = plan.key + ("#test" if private else "")
        known = load_known(allow_missing=args.allow_no_known)
        if plan.key in known:
            raise ys.SpecError(f"{plan.key} is already on the channel as video {known[plan.key]} "
                               f"(known-videos.json); --replace does not override this")
        if not private and args.dry_run:
            print("[asana] dry run: no Asana request is made, so the already-scheduled Asana guard skipped",
                  file=sys.stderr)
        elif not private:
            _asana_guard(plan.key, args.resume_video_id)
        ledger = Ledger()
        entry = ledger.get(key)
        sibling_ids = _sibling_video_ids(plan, ledger, known)
        resume = args.resume_video_id
        if resume:
            ys.check_resume_id(resume)
            if entry is None or entry.get("status") != "unknown":
                raise ys.SpecError(f"{key} must have a ledger entry with status 'unknown' to be resumed (it has "
                                   f"{entry.get('status') if entry else 'no entry'})")
            if entry.get("title") != title:
                raise ys.SpecError(f"the ledger entry {key} has title {entry.get('title')!r}, not {title!r}")
            if entry.get("video_id") not in (None, resume):
                raise ys.SpecError(f"the ledger entry {key} names video {entry.get('video_id')}, not {resume}")
        elif entry is not None and not args.replace:
            raise ys.SpecError(f"{key} already has a ledger entry (status {entry.get('status')}, video id "
                               f"{entry.get('video_id') or 'none'}); a human must check Studio, or pass --replace")
        ids: dict[str, Optional[str]] = {"video": None}
        thumb_sha = file_sha256(thumb)  # what is given to Studio; recorded with the video so a later card change shows

        def on_id(vid: str) -> None:
            ids["video"] = vid
            ledger.update(key, video_id=vid)
        spec = ys.UploadSpec(
            episode=args.episode, video=video, thumbnail=thumb, title=title, description=plan.description,
            visibility="private" if private else "public", publish_at=when, channel=channel,
            clip_roots=tuple(roots), category=CATEGORY, language=CLIP_LANGUAGE, on_video_id=on_id, refuse_if_title_exists=True,
            title_tabs=title_tabs_for(plan),
            video_sha256=plan.video_sha256, title_ok_video_ids=sibling_ids)
        ys.validate(spec)
    except (ys.SpecError, ClipError, KnownError, LedgerError, ManifestError, ValueError) as e:
        return _refuse(str(e))

    print("[youtube] language not set for clips: left as Studio's default", file=sys.stderr)
    print(f"clip:        {key}\ntitle:       {title}\nvideo:       {video} ({video.stat().st_size:,} bytes, "
          f"sha256 matches the manifest)\nthumbnail:   {thumb}\ncategory:    {CATEGORY} (if Studio offers it)\n"
          + (f"schedule:    {when:%Y-%m-%d %H:%M} America/New_York ({when.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC)"
             if when else "visibility:  private (test upload)")
          + f"\nledger:      {ledger.path}\ndescription:\n{plan.description}\n")
    if args.dry_run:
        print("dry run: nothing was opened, written or uploaded")
        return 0

    if not private:
        if not args.yes:
            return _refuse(f"nothing was scheduled: this was only the plan above. Pass --yes to schedule {key} for "
                           f"{when:%Y-%m-%d %H:%M} (no terminal is needed)")
        try:
            check_daily_cap(ledger, key)
        except (ys.SpecError, LedgerError) as e:
            return _refuse(str(e))
    headed = ys.resolve_headed(args.headed)
    with keep_awake():
        code = ys.check_login(channel)
        if code == ys.EXIT_NOT_SIGNED_IN:
            print(f"not signed in to YouTube Studio; nothing was uploaded. Run: {ys.LOGIN_COMMAND}", file=sys.stderr)
            return code
        if code != 0:
            print(f"the Studio login check failed (exit {code}); nothing was uploaded", file=sys.stderr)
            return code
        if resume:
            return _run_resume(ledger, key, spec, resume, headed)
        try:
            ledger.reserve(key, {"title": title, "orientation": args.orientation,
                                 "scheduled_at": when.isoformat() if when else None}, replace=args.replace)
        except (LedgerConflict, LedgerError) as e:
            return _refuse(str(e))
        try:
            result = ys.upload_video(spec, headed=headed)
        except ys.TitleExists as e:
            ledger.release(key)
            return _refuse(f"{e}; check Studio (--replace does not override the title check)")
        except ys.NotSignedIn as e:
            ledger.release(key)
            print(redact(f"not signed in: {e}. Run: {ys.LOGIN_COMMAND}"), file=sys.stderr)
            return ys.EXIT_NOT_SIGNED_IN
        except ys.ChannelChoice as e:
            ledger.release(key)
            print(redact(str(e)), file=sys.stderr)
            return ys.EXIT_CHANNEL_CHOICE
        except ys.SpecError as e:
            ledger.release(key)
            return _refuse(str(e))
        except BaseException as e:  # Ctrl-C too: the transfer may be running, so the state is unknown
            detail = redact(f"{type(e).__name__}: {e}")
            print(f"FAILED: {detail}", file=sys.stderr)  # the original error first, whatever the ledger does next
            if getattr(e, "upload_started", True) is False:  # no file was given to the browser: nothing exists
                try:
                    ledger.release(key)
                    print(f"nothing was uploaded: the failure came before any file was chosen, so the ledger entry "
                          f"{key} was released. Nothing was retried.", file=sys.stderr)
                except Exception as le:  # the entry stays 'pending', which blocks the next run just the same
                    print(redact(f"the ledger could not be updated ({le}); {key} stays 'pending' in {ledger.path}: "
                                 f"nothing was uploaded, so remove it with: python3 -m scripts.podcast_lib."
                                 f"youtube_studio ledger-forget --key {key}"), file=sys.stderr)
                if not isinstance(e, Exception):
                    raise
                return 1
            try:
                ledger.update(key, status="unknown", detail=detail[:500])
                print(f"the ledger entry {key} is now 'unknown' (video id {ids['video'] or 'not read'}). Nothing was "
                      f"retried. A human must reconcile it: look for the video or draft in YouTube Studio Content, "
                      f"then fix the entry in {ledger.path}", file=sys.stderr)
            except Exception as le:  # the entry stays 'pending', which blocks the next run just the same
                print(redact(f"the ledger could not be updated ({le}); {key} stays 'pending' in {ledger.path}: "
                             f"reconcile it by hand in YouTube Studio Content"), file=sys.stderr)
            if not isinstance(e, Exception):
                raise
            return 1
        ledger.update(key, status="private" if private else "scheduled", video_id=result.video_id,
                      skipped=list(result.skipped), thumbnail_sha256=thumb_sha)
        if not private:
            _asana_after_schedule(ledger, key, result.video_id)
    print(f"done: {key} is video {result.video_id}"
          + (f" (not set by the page: {', '.join(result.skipped)})" if result.skipped else ""))
    return 0


# ---------------------------------------------------------------------------
# sync-thumbnails: a card that changed in the repo after the video was uploaded must reach YouTube
# ---------------------------------------------------------------------------

MAX_THUMB_CHANGES_ENV = "SIB_YT_MAX_THUMBNAIL_CHANGES_PER_DAY"
DEFAULT_MAX_THUMB_CHANGES = 10  # Studio has a daily custom-thumbnail limit of its own; stay well under it
SHA256_RE = re.compile(r"[0-9a-f]{64}")
MARK_SYNCED_COMMAND = "python3 -m scripts.podcast_lib.youtube_studio thumbnail-mark-synced"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def max_thumb_changes_per_day(environ: Optional[Any] = None) -> int:
    env = os.environ if environ is None else environ
    raw = env.get(MAX_THUMB_CHANGES_ENV)
    if raw is None:
        return DEFAULT_MAX_THUMB_CHANGES
    try:
        n = int(raw)
    except ValueError:
        n = 0
    if n < 1:
        raise ys.SpecError(f"{MAX_THUMB_CHANGES_ENV}={raw!r} is not a whole number of at least 1")
    return n


@dataclass(frozen=True)
class SyncRow:
    key: str
    video_id: Optional[str]
    state: str  # ok | stale | unknown | skip
    recorded: Optional[str]
    current: Optional[str]
    why: str = ""

    @property
    def card(self) -> Path:
        ep, clip, o = re.fullmatch(r"E(\d+)/C(\d+)/([VH])", self.key).groups()
        return REPO_ROOT / thumbnail_relpath(int(ep), int(clip), o)


def sync_rows(repo: Path, ledger: dict[str, dict], state: dict[str, dict], known: dict[str, str],
              episode: Optional[int] = None) -> list[SyncRow]:
    """One row per real clip video we know of (ledger entries and known-videos.json; never a #test key).
    ok: the card's hash is the recorded one. stale: it differs. unknown: no hash was ever recorded (what was uploaded
    cannot be known, so nothing is replaced and nothing is assumed). skip: not Scheduled or Public, or no card."""
    rows = []
    for key in sorted(k for k in {*ledger, *known} if KEY_RE.fullmatch(k)):
        if episode is not None and int(key[1:].split("/")[0]) != episode:
            continue
        entry, kv = ledger.get(key), known.get(key)
        if entry is not None:
            vid = entry.get("video_id")
            if entry.get("status") != "scheduled":  # a ledger 'scheduled' video is Scheduled or by now Public
                rows.append(SyncRow(key, vid, "skip", None, None, f"ledger status {entry.get('status')}"))
                continue
            if not vid:
                rows.append(SyncRow(key, None, "skip", None, None, "the ledger entry has no video id"))
                continue
            if kv and kv != vid:
                rows.append(SyncRow(key, vid, "skip", None, None,
                                    f"known-videos.json names {kv}, the ledger {vid}: reconcile by hand"))
                continue
        else:
            vid = kv
        ep, clip, o = re.fullmatch(r"E(\d+)/C(\d+)/([VH])", key).groups()
        card = Path(repo) / thumbnail_relpath(int(ep), int(clip), o)
        linked = next((q for q in (card, *card.parents) if q != Path(repo) and q.is_symlink()
                       and Path(repo) in q.parents), None)
        if linked is not None or not card.is_file() or card.stat().st_size == 0:
            why = (f"the card path goes through a symlink: {linked}" if linked is not None
                   else f"the card is missing or empty: {card}")
            rows.append(SyncRow(key, vid, "skip", None, None, why))
            continue
        current = file_sha256(card)
        recorded = (entry or {}).get("thumbnail_sha256")
        side = state.get(key)
        if not recorded and side and side.get("video_id") == vid:
            recorded = side.get("thumbnail_sha256")
        if not recorded:
            rows.append(SyncRow(key, vid, "unknown", None, current, "no hash was recorded for the uploaded thumbnail"))
        elif recorded == current:
            rows.append(SyncRow(key, vid, "ok", recorded, current))
        else:
            rows.append(SyncRow(key, vid, "stale", recorded, current,
                                f"the card is {current[:12]}, YouTube was given {recorded[:12]}"))
    return rows


def format_sync_rows(rows: Sequence[SyncRow]) -> str:
    if not rows:
        return "no clip video is known (ledger and known-videos.json are empty)"
    return "\n".join(f"{r.key:<12} {r.video_id or '-':<12} {r.state:<8} {r.why}".rstrip() for r in rows)


def _thumb_stores() -> tuple[Ledger, Ledger]:
    return Ledger(), Ledger(CONFIG_ROOT / THUMB_STATE_NAME)


def _record_thumb(key: str, video_id: str, **fields: Any) -> None:
    """The fields go on the clip's ledger entry when it has one, else into thumbnail-hashes.json."""
    ledger, state = _thumb_stores()
    if ledger.get(key) is not None:
        ledger.update(key, **fields)
    else:
        state.upsert(key, video_id=video_id, **fields)


def _attempts_today(entries: Sequence[dict], today: str) -> int:
    return sum(int(e.get("thumbnail_sync_count") or 0) for e in entries if e.get("thumbnail_sync_day") == today)


def _run_sync(args: Namespace) -> int:
    try:
        cap = max_thumb_changes_per_day()
        ledger, state = _thumb_stores()
        rows = sync_rows(REPO_ROOT, ledger.entries(), state.entries(), load_known(allow_missing=True), args.episode)
    except (ys.SpecError, LedgerError, KnownError) as e:
        return _refuse(str(e))
    print(format_sync_rows(rows))
    unknown = [r for r in rows if r.state == "unknown"]
    if args.baseline:
        for r in unknown:
            print(f"{MARK_SYNCED_COMMAND} --key {r.key} --sha256 <sha256 of the file that was uploaded to {r.video_id}>")
        print(f"{len(unknown)} video(s) have no recorded hash. Nothing was changed: what YouTube holds is not guessed.")
        return 0
    if unknown:
        print(f"{len(unknown)} video(s) are 'unknown' (no recorded hash) and were left alone; see --baseline")
    stale = []
    for r in (r for r in rows if r.state == "stale"):
        try:  # the same gate upload-clip uses: an approved quote and both real PNG cards, per clip
            clip_quote_gate.require([(int(r.key[1:].split("/")[0]), int(r.key.split("/")[1][1:]))], REPO_ROOT)
        except clip_quote_gate.QuoteGateError as e:
            print(f"skipped {r.key}: {' '.join(str(e).split())}")
            continue
        stale.append(r)
    if not stale:
        print("nothing to replace: no recorded thumbnail differs from its card")
        return 0
    if args.dry_run:
        print(f"dry run: {len(stale)} thumbnail(s) would be replaced; nothing was opened or written")
        return 0
    today = datetime.now(timezone.utc).date().isoformat()
    used = _attempts_today([*ledger.entries().values(), *state.entries().values()], today)
    todo, deferred = stale[:max(cap - used, 0)], stale[max(cap - used, 0):]
    if deferred:
        print(f"deferred by the daily cap ({used} of {cap} attempts used today, UTC {today}; {MAX_THUMB_CHANGES_ENV}): "
              + ", ".join(r.key for r in deferred))
    if not todo:
        return 0
    channel = ys.channel_from_env()
    if channel is None:
        return _refuse(CHANNEL_HELP)
    headed = ys.resolve_headed(args.headed)
    targets = {r.key: r.current for r in todo}
    finished: set[str] = set()
    with keep_awake():
        code = ys.check_login(channel)
        if code != 0:
            print(f"the Studio login check failed (exit {code}); nothing was changed"
                  + (f". Run: {ys.LOGIN_COMMAND}" if code == ys.EXIT_NOT_SIGNED_IN else ""), file=sys.stderr)
            return code

        def before(job: Any) -> None:
            entry = ledger.get(job.key) or state.get(job.key) or {}
            n = int(entry.get("thumbnail_sync_count") or 0) if entry.get("thumbnail_sync_day") == today else 0
            _record_thumb(job.key, job.video_id, thumbnail_sync_state="pending", thumbnail_sync_target=targets[job.key],
                          thumbnail_sync_at=_now_iso(), thumbnail_sync_day=today, thumbnail_sync_count=n + 1)

        def after(job: Any, v: str) -> None:
            # the hash of the file that was given to Studio (read at planning time); if the card changed since, the
            # next run sees the difference and syncs again
            _record_thumb(job.key, job.video_id, thumbnail_sha256=targets[job.key], thumbnail_sync_state="done",
                          thumbnail_synced_at=_now_iso(), thumbnail_header_v=v)
            finished.add(job.key)
            print(f"done: {job.key} ({job.video_id}) now shows thumbnail v={v}")
        jobs = [ys.ThumbnailJob(r.key, r.video_id, r.card.resolve()) for r in todo]
        try:
            ys.replace_thumbnails(jobs, channel=channel, before=before, after=after, headed=headed)
        except ys.NotSignedIn as e:
            print(redact(f"not signed in: {e}. Run: {ys.LOGIN_COMMAND}"), file=sys.stderr)
            return ys.EXIT_NOT_SIGNED_IN
        except ys.ChannelChoice as e:
            print(redact(str(e)), file=sys.stderr)
            return ys.EXIT_CHANNEL_CHOICE
        except Exception as e:
            detail = redact(f"{type(e).__name__}: {e}")
            print(f"FAILED: {detail}", file=sys.stderr)
            # the run stops at its first failure: that is the first job that did not finish (it may have been refused
            # before its attempt began). The old hash stays, so the next run tries again
            failed = next((r for r in todo if r.key not in finished), None)
            if failed is not None:
                try:
                    _record_thumb(failed.key, failed.video_id, thumbnail_sync_state="failed",
                                  thumbnail_sync_detail=detail[:500])
                except Exception as le:
                    print(redact(f"the ledger could not be updated ({le})"), file=sys.stderr)
            return 1
    return 0


def _run_mark_synced(args: Namespace) -> int:
    """Record by hand that `video` already shows the file with this sha256. The one-time entry for a video that was
    replaced outside this tool (E42 C15). Nothing is read from YouTube and nothing is guessed."""
    try:
        if not KEY_RE.fullmatch(args.key):
            raise ys.SpecError(f"{args.key!r} is not a clip key like E42/C15/V")
        digest = args.sha256.strip().lower()
        if not SHA256_RE.fullmatch(digest):
            raise ys.SpecError("--sha256 must be 64 hexadecimal characters (shasum -a 256 <the uploaded file>)")
        ledger, state = _thumb_stores()
        entry = ledger.get(args.key)
        vid = (entry or {}).get("video_id") or load_known(allow_missing=True).get(args.key)
        if not vid:
            raise ys.SpecError(f"{args.key} is in neither the ledger (with a video id) nor known-videos.json")
        if entry is not None and entry.get("status") != "scheduled":  # 'scheduled' covers Scheduled and by now Public
            raise ys.SpecError(f"{args.key} has ledger status {entry.get('status')!r}, not scheduled or public: "
                               f"a private or unknown video's thumbnail is not recorded")
        side = state.get(args.key)
        old = (entry or {}).get("thumbnail_sha256") or (side if side and side.get("video_id") == vid else {}).get(
            "thumbnail_sha256")
        if old and old != digest and not args.force:
            raise ys.SpecError(f"{args.key} already records thumbnail sha256 {old}; the new value is {digest}. "
                               f"Overwriting it can hide a stale thumbnail: pass --force if you checked")
        if old and old != digest:
            print(f"overwriting the recorded sha256 of {args.key}: old {old}, new {digest}")
        _record_thumb(args.key, vid, thumbnail_sha256=digest, thumbnail_sync_state="done",
                      thumbnail_sha256_source="manual", thumbnail_synced_at=_now_iso())
    except (ys.SpecError, LedgerError, KnownError) as e:
        return _refuse(str(e))
    print(f"recorded: {args.key} (video {vid}) shows the thumbnail with sha256 {digest}")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def register(sub: Any) -> None:
    up = sub.add_parser("upload-clip", help="upload one clip (V or H) to YouTube Studio, scheduled or as a private test",
                        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    up.add_argument("--episode", type=int, required=True)
    up.add_argument("--clip", type=int, required=True)
    up.add_argument("--orientation", choices=ORIENTATIONS, required=True)
    up.add_argument("--thumbnail", required=True, help="the clip's d2 card: vertical for V, horizontal for H")
    up.add_argument("--schedule", help="YYYY-MM-DDTHH:MM, America/New_York (required unless --visibility private)")
    up.add_argument("--visibility", choices=("scheduled", "private"), default="scheduled")
    up.add_argument("--yes", action="store_true",
                    help="actually schedule (required for --schedule; no terminal needed). Without it the plan is "
                         "printed and the run is refused")
    up.add_argument("--dry-run", action="store_true", help="check everything and print the plan; open nothing")
    up.add_argument("--replace", action="store_true",
                    help="upload although the ledger has an entry (never overrides known-videos.json or the title "
                         "check)")
    up.add_argument("--allow-no-known", action="store_true",
                    help="proceed although known-videos.json does not exist (no clip is on the channel yet)")
    up.add_argument("--allow-missing-quote", action="store_true",
                    help="upload although the clip has no approved quote and cards (legacy bypass; says what is missing)")
    up.add_argument("--headed", action="store_true", help="show the browser window (do not click in it)")
    up.add_argument("--resume-video-id", metavar="ID",
                    help="finish an EXISTING video instead of uploading. With --visibility private: a private test "
                         "video (ledger key E42/C14/V#test, 'unknown', this exact title): sets the thumbnail and reads "
                         "everything back. With --schedule ... --yes: a private DRAFT of the real clip (ledger key "
                         "E42/C14/V, 'unknown', this exact title): checks the id, title and draft state, makes sure the "
                         "custom thumbnail is saved, schedules it and reads the schedule back")
    fg = sub.add_parser("ledger-forget", help="remove one ledger entry a human has reconciled (status unknown or pending)")
    fg.add_argument("--key", required=True, help="e.g. E42/C14/V#test; entries that record a scheduled or private "
                                                 "video are refused")
    rc = sub.add_parser("reconcile", help="record in Asana every scheduled ledger entry not yet recorded there "
                                          "(dry run unless --apply)")
    rc.add_argument("--apply", action="store_true", help="write to Asana (record-url on each YouTube subtask)")
    vp = sub.add_parser("verify-public", help="complete the Asana YouTube subtasks of clips that are now public; ALERT "
                                               "on ones overdue and still not public (dry run unless --apply)")
    vp.add_argument("--apply", action="store_true", help="write to Asana (complete subtasks, add the ALERT note)")
    vp.add_argument("--grace-hours", type=float, default=DEFAULT_GRACE_HOURS,
                    help="hours after the scheduled time before a not-public video is an ALERT (default 2)")
    st = sub.add_parser("sync-thumbnails", help="replace the thumbnail of every Scheduled or Public clip video whose card "
                                                "changed in the repo since it was uploaded (no --yes needed)")
    st.add_argument("--episode", type=int, help="only this episode's clips")
    st.add_argument("--dry-run", action="store_true", help="list what would be replaced; open nothing, write nothing")
    st.add_argument("--baseline", action="store_true",
                    help="list the videos with no recorded hash and the command to record one; changes nothing")
    st.add_argument("--headed", action="store_true", help="show the browser window (do not click in it)")
    ms = sub.add_parser("thumbnail-mark-synced", help="record by hand the sha256 of the thumbnail a video already shows")
    ms.add_argument("--key", required=True, help="e.g. E42/C15/V")
    ms.add_argument("--sha256", required=True, help="sha256 of the card file that was uploaded")
    ms.add_argument("--force", action="store_true", help="overwrite a different hash that is already recorded")
    pl = sub.add_parser("plan", help="list the clips missing from YouTube and their days and times; opens no browser")
    pl.add_argument("--start", required=True, help="first day, YYYY-MM-DD (today or later)")
    pl.add_argument("--first-time", default=DEFAULT_FIRST_TIME, help="first slot of each day, HH:MM Eastern")
    pl.add_argument("--spacing-minutes", type=int, default=DEFAULT_SPACING_MIN)
    pl.add_argument("--allow-no-known", action="store_true",
                    help="proceed although known-videos.json does not exist (no clip is on the channel yet)")
    pl.add_argument("--episodes", help="comma-separated episode numbers (default: all)")


def run(args: Namespace) -> int:
    if args.command == "ledger-forget":
        return _run_forget(args)
    if args.command == "reconcile":
        return _run_reconcile(args)
    if args.command == "verify-public":
        return _run_verify_public(args)
    if args.command == "sync-thumbnails":
        return _run_sync(args)
    if args.command == "thumbnail-mark-synced":
        return _run_mark_synced(args)
    return _run_upload(args) if args.command == "upload-clip" else _run_plan(args)
