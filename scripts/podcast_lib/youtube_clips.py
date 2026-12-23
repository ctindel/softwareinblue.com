"""Every podcast clip, V and H, goes to YouTube through the Studio driver (youtube_studio.py).

    python3 -m scripts.podcast_lib.youtube_studio plan --start 2026-12-28
    python3 -m scripts.podcast_lib.youtube_studio upload-clip --episode 42 --clip 14 --orientation V \\
        --thumbnail hugosite/static/img/episode/Episode42/Clip14/d2/short-tiktok-1080x1920-blue.png \\
        --schedule 2026-12-28T09:00 [--visibility private] [--dry-run] [--replace] [--headed]

`plan` opens no browser and writes nothing. It reads the clip manifests (the `clip-manifests` branch), the ledger and
the known-videos file, lists every (episode, clip, orientation) that is not on YouTube, and gives each episode ONE day
with distinct times (all clips of one episode on that day; the next episode the next day).

`upload-clip` uploads one video: title and description from the manifest's YouTube copy, the clip file from an approved
clip root (hash checked against the manifest), the clip's d2 card as the custom thumbnail (vertical card for V,
horizontal for H), not made for kids, category Science & Technology if Studio offers the box, schedule in Eastern
time, read-back of title, description, schedule or visibility and thumbnail, and the video id recorded.

Checks and records, in this order:
  1. everything that can be checked offline (plan, file, hash, card, schedule, known videos, ledger); --dry-run stops here
  2. a person approves a scheduled upload (a private test needs none)
  3. `check-login` first: exit 75 (signed out) or 76 (channel choice) uploads nothing
  4. the ledger entry is written as `pending` BEFORE anything is clicked
  5. the driver lists the channel and refuses when a video with this exact title is already there
  6. upload; the id is written to the ledger the moment it is read; then the read-back
  7. `scheduled` (or `private`) is written. Any failure after step 4 leaves `unknown` for a human to reconcile in
     Studio. Nothing is retried, and the next run is refused until the entry is fixed by hand.

Run long uploads under `caffeinate -i` (the command also starts one for itself on macOS) so the Mac does not sleep.

Files (0600 / 0700, under ~/.config/sib-youtube/):
  clips-ledger.json   {"version": 1, "entries": {"E42/C14/V": {status, video_id, scheduled_at, title, ...}}}
  known-videos.json   {"E42/C14/V": "<11-character video id>", ...} videos that already exist on the channel
                      (from the thumbnail-upload records). A known video is refused even with --replace.
A private test upload is keyed "E42/C14/V#test" and its title starts "[TEST] ", so it never blocks the real clip.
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
import sys
from argparse import Namespace
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence

from scripts.podcast_lib import human_gate, outbound
from scripts.podcast_lib import youtube_studio as ys
from scripts.podcast_lib.clip_manifest import ManifestError, read_manifests
from scripts.podcast_lib.release.private import PrivateFileError, open_private, private_dir
from scripts.podcast_lib.release.redact import redact

CONFIG_ROOT = ys.CONFIG_ROOT
REPO_ROOT = ys.REPO_ROOT
LEDGER_NAME = "clips-ledger.json"
KNOWN_NAME = "known-videos.json"
COMMANDS = ("upload-clip", "plan")
ORIENTATIONS = ("V", "H")
CATEGORY = "Science & Technology"
TEST_PREFIX = "[TEST] "
MIN_LEAD = timedelta(minutes=30)  # Studio refuses a schedule too close to now
DEFAULT_FIRST_TIME = "09:00"
DEFAULT_SPACING_MIN = 15
KEY_RE = re.compile(r"E\d+/C\d+/[VH]")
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
                    f["sha256"])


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
    raise ys.SpecError(f"{plan.video_name} (Episode{plan.episode}) was not found under the approved clip roots "
                       f"({', '.join(map(str, roots)) or 'none'})")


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
        lock = os.open(self.path.parent / (LEDGER_NAME + ".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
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

    def release(self, key: str) -> None:
        """Undo a reservation: nothing was created. Restores the entry --replace had set aside, if any."""
        with self._locked() as entries:
            entry = entries.pop(key, None)
            if entry and entry.get("previous"):
                restored = dict(entry["previous"][-1])
                if entry["previous"][:-1]:
                    restored["previous"] = entry["previous"][:-1]
                entries[key] = restored


def load_known(path: Optional[Path] = None) -> dict[str, str]:
    path = path or (CONFIG_ROOT / KNOWN_NAME)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
    except ValueError:
        raise KnownError(f"{path} is not valid JSON") from None
    if not isinstance(data, dict):
        raise KnownError(f"{path} must be an object of 'E42/C14/V': '<video id>'")
    for key, vid in data.items():
        if not KEY_RE.fullmatch(key) or not isinstance(vid, str) or not ys.VIDEO_ID_RE.fullmatch(vid):
            raise KnownError(f"{path}: bad entry {key!r}: {vid!r} (a key like E42/C14/V and an 11-character video id)")
    return data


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


def plan_rows(manifests: Sequence[dict], *, known: dict[str, str], ledger: dict[str, dict], start: date,
              first_time: time, spacing_min: int, episodes: Optional[set[int]], today: date) -> list[PlanRow]:
    """Every (clip, orientation) of the chosen episodes with what happens to it. Missing ones get a day per episode (all
    the episode's clips on that day, `spacing_min` apart from `first_time`, Eastern); the rest are listed with why."""
    if start < today:
        raise PlanError(f"start date {start} is before today {today}")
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
            base = datetime.combine(day, first_time, tzinfo=ys.SHOW_ZONE)
            last = base + timedelta(minutes=spacing_min * (len(pending) - 1))
            if last.date() != day:
                raise PlanError(f"Episode {ep} does not fit in one day: {len(pending)} videos, {spacing_min} minutes "
                                f"apart from {first_time:%H:%M} end on {last:%Y-%m-%d %H:%M}; lower --spacing-minutes")
            slot = {p: base + timedelta(minutes=spacing_min * i) for i, p in enumerate(pending)}
            out = [PlanRow(r.episode, r.clip, r.orientation, r.action, r.reason, slot[(r.clip, r.orientation)])
                   if r.action == "schedule" else r for r in out]
            day += timedelta(days=1)
        rows.extend(out)
    return rows


def format_table(rows: Sequence[PlanRow]) -> str:
    lines = [f"{'clip':<10} {'when (America/New_York)':<24} {'action':<9} reason"]
    for r in rows:
        when = r.when.strftime("%Y-%m-%d %H:%M") if r.when else "-"
        lines.append(f"{r.key:<10} {when:<24} {r.action:<9} {r.reason}")
    counts = {a: sum(1 for r in rows if r.action == a) for a in ("schedule", "skip", "blocked")}
    lines.append("")
    lines.append(", ".join(f"{a}: {n}" for a, n in counts.items()) + f" of {len(rows)} videos")
    return "\n".join(lines)


def _run_plan(args: Namespace) -> int:
    try:
        start = date.fromisoformat(args.start)
        first = time.fromisoformat(args.first_time)
        eps = {int(x) for x in args.episodes.split(",")} if args.episodes else None
        rows = plan_rows(read_manifests(REPO_ROOT), known=load_known(), ledger=Ledger().entries(), start=start,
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

def _refuse(msg: str) -> int:
    print(redact(f"refused: {msg}"), file=sys.stderr)
    return EXIT_REFUSED


def _run_upload(args: Namespace) -> int:
    private = args.visibility == "private"
    try:
        if private and args.schedule:
            raise ys.SpecError("--schedule cannot be used with --visibility private: a scheduled video goes public")
        if not private and not args.schedule:
            raise ys.SpecError("--schedule YYYY-MM-DDTHH:MM (Eastern) is required unless --visibility private")
        channel = ys.channel_from_env()
        if channel is None:
            raise ys.SpecError("SIB_YOUTUBE_CHANNEL is not set: the title lookup and the upload need the channel id")
        when = ys.parse_publish_at(args.schedule) if args.schedule else None
        if when is not None and when - datetime.now(ys.SHOW_ZONE) < MIN_LEAD:
            raise ys.SpecError(f"the schedule {when:%Y-%m-%d %H:%M} must be at least 30 minutes from now")
        manifest = find_manifest(read_manifests(REPO_ROOT), args.episode)
        plan = build_plan(manifest, args.clip, args.orientation)
        roots = ys.approved_clip_roots()
        video = clip_video_path(plan, roots)
        thumb = check_thumbnail(Path(args.thumbnail), REPO_ROOT, args.episode, args.clip, args.orientation)
        title = (TEST_PREFIX if private else "") + plan.title
        key = plan.key + ("#test" if private else "")
        known = load_known()
        if plan.key in known:
            raise ys.SpecError(f"{plan.key} is already on the channel as video {known[plan.key]} "
                               f"(known-videos.json); --replace does not override this")
        ledger = Ledger()
        entry = ledger.get(key)
        if entry is not None and not args.replace:
            raise ys.SpecError(f"{key} already has a ledger entry (status {entry.get('status')}, video id "
                               f"{entry.get('video_id') or 'none'}); a human must check Studio, or pass --replace")
        ids: dict[str, Optional[str]] = {"video": None}

        def on_id(vid: str) -> None:
            ids["video"] = vid
            ledger.update(key, video_id=vid)
        spec = ys.UploadSpec(
            episode=args.episode, video=video, thumbnail=thumb, title=title, description=plan.description,
            visibility="private" if private else "public", publish_at=when, channel=channel,
            clip_roots=tuple(roots), category=CATEGORY, on_video_id=on_id, refuse_if_title_exists=not args.replace)
        ys.validate(spec)
    except (ys.SpecError, ClipError, KnownError, LedgerError, ManifestError, ValueError) as e:
        return _refuse(str(e))

    print(f"clip:        {key}\ntitle:       {title}\nvideo:       {video} ({video.stat().st_size:,} bytes, "
          f"sha256 matches the manifest)\nthumbnail:   {thumb}\ncategory:    {CATEGORY} (if Studio offers it)\n"
          + (f"schedule:    {when:%Y-%m-%d %H:%M} America/New_York ({when.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC)"
             if when else "visibility:  private (test upload)")
          + f"\nledger:      {ledger.path}\ndescription:\n{plan.description}\n")
    if args.dry_run:
        print("dry run: nothing was opened, written or uploaded")
        return 0

    if not private:
        try:
            outbound.require_approval(f"scheduling YouTube clip {key} for {when:%Y-%m-%d %H:%M}")
        except human_gate.HumanGateError as e:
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
        try:
            ledger.reserve(key, {"title": title, "orientation": args.orientation,
                                 "scheduled_at": when.isoformat() if when else None}, replace=args.replace)
        except (LedgerConflict, LedgerError) as e:
            return _refuse(str(e))
        try:
            result = ys.upload_video(spec, headed=headed)
        except ys.TitleExists as e:
            ledger.release(key)
            return _refuse(f"{e}; check Studio, or pass --replace")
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
            ledger.update(key, status="unknown", detail=redact(f"{type(e).__name__}: {e}")[:500])
            print(redact(f"FAILED: {type(e).__name__}: {e}\nthe ledger entry {key} is now 'unknown' (video id "
                         f"{ids['video'] or 'not read'}). Nothing was retried. A human must reconcile it: look for the "
                         f"video or draft in YouTube Studio Content, then fix the entry in {ledger.path}"),
                  file=sys.stderr)
            if not isinstance(e, Exception):
                raise
            return 1
        ledger.update(key, status="private" if private else "scheduled", video_id=result.video_id,
                      skipped=list(result.skipped))
    print(f"done: {key} is video {result.video_id}"
          + (f" (not set by the page: {', '.join(result.skipped)})" if result.skipped else ""))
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
    up.add_argument("--dry-run", action="store_true", help="check everything and print the plan; open nothing")
    up.add_argument("--replace", action="store_true",
                    help="upload although the ledger has an entry or the channel has this title (never overrides "
                         "known-videos.json)")
    up.add_argument("--headed", action="store_true", help="show the browser window (do not click in it)")
    pl = sub.add_parser("plan", help="list the clips missing from YouTube and their days and times; opens no browser")
    pl.add_argument("--start", required=True, help="first day, YYYY-MM-DD (today or later)")
    pl.add_argument("--first-time", default=DEFAULT_FIRST_TIME, help="first slot of each day, HH:MM Eastern")
    pl.add_argument("--spacing-minutes", type=int, default=DEFAULT_SPACING_MIN)
    pl.add_argument("--episodes", help="comma-separated episode numbers (default: all)")


def run(args: Namespace) -> int:
    return _run_upload(args) if args.command == "upload-clip" else _run_plan(args)
