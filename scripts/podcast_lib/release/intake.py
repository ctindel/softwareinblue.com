"""Intake: what the release still needs from the user, computed by code.

`checklist()` lists every input with its status, prompt, expected format,
current value and where the answer is stored. `answer()` validates one value
and stores it (metadata YAML key, state fact, or go grant). The skill only
relays questions and answers; it never edits the YAML itself.
"""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

from .. import calendar_lookup, youtube_studio
from .._publish_helpers import clip_paths
from ..clip_files import ClipFileError
from ..episode import EpisodeError, discover_master_video
from ..yaml_io import update_yaml, write_yaml_atomic
from .context import Context, secret_path, write_secret
from .private import PrivateFileError, open_private, private_dir
from .state import ReleaseState
from .timeutil import parse_publish_time

MIN_PHOTO_PX = 800
DEFAULT_HOSTS = ["Chad Tindel", "Steve Mayzak"]
ENV_SPOTIFY = ("SPOTIFY_EMAIL", "SPOTIFY_PASSWORD")
EXTERNAL_STEPS = ("youtube_publish", "spotify_publish", "site_deploy")
BIO_OPTIONS = ("Paste LinkedIn About text", "Paste a bio",
               "draft (draft from prep doc + transcript and flag for my review)")


class IntakeError(Exception):
    """The answer was rejected; the message says why."""


@dataclass
class Env:
    ctx: Context
    state: ReleaseState
    meta: dict[str, Any]


@dataclass(frozen=True)
class Item:
    key: str
    prompt: str
    format: str
    store: str  # yaml:<dotted key> | fact:<name> | secret:<name> | go:<step> | check
    steps: tuple[str, ...]  # steps that cannot run without it
    kind: str = "ask"  # ask | confirm | check (check = not asked; the fix is in `prompt`)
    validate: Optional[Callable[[str, Env], Any]] = None
    options: tuple[str, ...] = ()
    suggest: Optional[Callable[[Env], Any]] = None
    problem: Optional[Callable[[Env], Optional[str]]] = None  # for checks / stored-value re-checks (open again)
    scope: str = "release"
    applies: Optional[Callable[[Env], bool]] = None
    # Evidence shown next to the question: {"suggestions": [...], "note": str|None, "prompt": str}. It is
    # never stored; only an explicit `answer` is.
    lookup: Optional[Callable[[Env], dict[str, Any]]] = None


# ---- metadata YAML ---------------------------------------------------------

def meta_path(ctx: Context) -> Path:
    n = ctx.episode
    return ctx.repo / "episodes" / f"Episode{n:02d}" / f"SIB_E{n:02d}_metadata.yaml"


TEMPLATE_KEYS = ("footer", "clip_long", "clip_twitter", "episode_long", "episode_twitter")


def _templates_block(ctx: Context) -> dict[str, str]:
    """posting.py reads meta["templates"][...]; a new YAML must have the block.

    The texts are generic and reused every episode, so copy them from the latest
    earlier episode that has them; otherwise the keys exist with empty values.
    """
    for n in range(ctx.episode - 1, 0, -1):
        prev = ctx.repo / "episodes" / f"Episode{n:02d}" / f"SIB_E{n:02d}_metadata.yaml"
        if prev.exists():
            tpl = (yaml.safe_load(prev.read_text()) or {}).get("templates")
            if isinstance(tpl, dict) and all(k in tpl for k in TEMPLATE_KEYS):
                return {k: tpl[k] for k in TEMPLATE_KEYS}
    return {k: "" for k in TEMPLATE_KEYS}


def load_meta(ctx: Context) -> dict[str, Any]:
    p = meta_path(ctx)
    if p.exists():
        return _normalise(yaml.safe_load(p.read_text()) or {})
    return {"schema_version": 1, "episode": {"number": ctx.episode, "guest": {}, "links": {}},
            "clips": [], "templates": _templates_block(ctx)}


def _normalise(meta: dict[str, Any]) -> dict[str, Any]:
    """YAML turns an unquoted `recorded_on: 2026-11-20` into a date. Every consumer here sees the ISO string
    (JSON output, the checklist, validators); the file itself is not rewritten for it."""
    episode = meta.get("episode")
    if isinstance(episode, dict) and isinstance(episode.get("recorded_on"), date) \
            and not isinstance(episode["recorded_on"], datetime):
        episode["recorded_on"] = episode["recorded_on"].isoformat()
    return meta


def update_meta(ctx: Context, fn: Callable[[dict[str, Any]], Any]) -> Any:
    """Read-modify-write of the metadata YAML under yaml_io's lock (atomic replace).

    `fn` receives the freshly read mapping, so edits made by anyone else meanwhile survive.
    A YAML that does not exist yet starts from the default skeleton.
    """
    p = meta_path(ctx)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        return update_yaml(p, fn)
    data = load_meta(ctx)
    result = fn(data)
    write_yaml_atomic(p, data)
    return result


def save_meta(ctx: Context, meta: dict[str, Any]) -> None:
    """Replace the whole mapping (still locked and atomic). Prefer `update_meta` with a small change."""
    def replace(d: dict[str, Any]) -> None:
        d.clear()
        d.update(copy.deepcopy(meta))
    update_meta(ctx, replace)


def _apply_diff(before: Any, after: Any, target: dict[str, Any]) -> None:
    """Apply onto `target` only what changed between `before` and `after` (dict leaves)."""
    for k, v in after.items():
        if k in before and before[k] == v:
            continue
        if isinstance(v, dict) and isinstance(before.get(k), dict) and isinstance(target.get(k), dict):
            _apply_diff(before[k], v, target[k])
        else:
            target[k] = copy.deepcopy(v)
    for k in before:
        if k not in after:
            target.pop(k, None)


def yget(meta: dict[str, Any], dotted: str) -> Any:
    cur: Any = meta
    for part in dotted.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def yset(meta: dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    cur = meta
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
    cur[parts[-1]] = value


# ---- validators (return the value to store, or raise IntakeError) ----------

def _text(max_len: int = 500, min_len: int = 1) -> Callable[[str, Env], str]:
    def v(value: str, env: Env) -> str:
        s = value.strip()
        if not (min_len <= len(s) <= max_len):
            raise IntakeError(f"must be {min_len}-{max_len} characters, got {len(s)}")
        return s
    return v


def _choice(*allowed: str) -> Callable[[str, Env], str]:
    def v(value: str, env: Env) -> str:
        s = value.strip().lower()
        if s not in allowed:
            raise IntakeError(f"must be one of: {', '.join(allowed)}")
        return s
    return v


def _slug(value: str, env: Env) -> str:
    s = value.strip()
    if not re.fullmatch(r"[a-z0-9]+", s):
        raise IntakeError("lowercase letters and digits only, e.g. jennywhite")
    return s


def _linkedin(value: str, env: Env) -> str:
    s = value.strip()
    if not re.fullmatch(r"https://(www\.)?linkedin\.com/in/[^/?#\s]+/?", s):
        raise IntakeError("expected https://www.linkedin.com/in/<handle>/")
    return s


def _date(value: str, env: Env) -> str:
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        raise IntakeError("expected YYYY-MM-DD") from None


def _recorded_on(value: str, env: Env) -> str:
    """The recording date: a real past date, not after the posting date. Only an explicit answer reaches here."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        raise IntakeError("expected YYYY-MM-DD")  # also refuses 20261120 and 2026-W47-5, which fromisoformat accepts
    day = date.fromisoformat(_date(value, env))
    today = env.ctx.now().astimezone(calendar_lookup.TZ).date()
    if day > today:
        raise IntakeError("the recording date cannot be in the future")
    posting = yget(env.meta, "episode.posting_date")
    try:
        if posting and day > date.fromisoformat(str(posting)):
            raise IntakeError(f"the recording date cannot be after the posting date ({posting})")
    except ValueError:
        pass  # an unreadable posting_date is its own intake problem
    return day.isoformat()


def _master_date(env: Env) -> Optional[date]:
    video = env.state.facts.get("master_video")
    try:
        return datetime.fromtimestamp(os.stat(video).st_mtime, calendar_lookup.TZ).date() if video else None
    except OSError:
        return None


def _recorded_on_problem(env: Env) -> Optional[str]:
    """A STORED recording date is held to the same rules as an answer (hand edits included)."""
    current = yget(env.meta, "episode.recorded_on")
    try:
        _recorded_on(current, env)
    except IntakeError as e:
        return f"stored value {current!r} is not usable: {e}; answer a new date"
    return None


# ---- explicit, cached calendar lookup (never run by intake, advance or status) ---------------------------

CACHE_TTL = timedelta(hours=24)
LOOKUP_COMMAND = "python3 -m scripts.podcast_lib.release lookup-recorded-on"


def _cache_file(ctx: Context) -> Optional[Path]:
    return None if ctx.calendar_cache_dir is None else ctx.calendar_cache_dir / f"Episode{ctx.episode}-recorded_on.json"


def _lookup_key(meta: dict[str, Any]) -> dict[str, Any]:
    return {"guest": yget(meta, G + "full_name"), "company": yget(meta, G + "company"),
            "posting_date": str(yget(meta, "episode.posting_date"))}


CACHE_SKEW = timedelta(minutes=5)  # a fetched_at this far ahead of the clock is tolerated; further is damage


def _valid_candidate(c: Any) -> bool:
    try:
        date.fromisoformat(c["date"])
    except (KeyError, TypeError, ValueError):
        return False
    return (all(isinstance(c.get(k), str) for k in ("title", "start", "reason"))
            and isinstance(c.get("mentions_guest"), bool))


CACHE_MAX_BYTES = 64 * 1024  # a real cache is a few KB; anything bigger is damage, not data


def _read_cache_bytes(path: Path) -> Optional[bytes]:
    """Open once, check the OPEN descriptor, read at most CACHE_MAX_BYTES + 1 bytes. None for anything but a
    small private regular file. O_NONBLOCK keeps a FIFO from blocking the open; O_NOFOLLOW refuses a symlink."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077
                or st.st_size > CACHE_MAX_BYTES):
            return None
        data = os.read(fd, CACHE_MAX_BYTES + 1)
        return data if len(data) <= CACHE_MAX_BYTES else None
    finally:
        os.close(fd)


def _read_cache(ctx: Context, meta: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The cached lookup for THIS guest and posting date, or None. ANY damage (loose or symlinked location,
    a FIFO/directory/oversized file, bad or absurdly nested JSON, wrong types, missing keys, naive/unparseable/
    future `fetched_at`) means "no cache". This function never raises and never blocks."""
    path = _cache_file(ctx)
    if path is None:
        return None
    try:
        if path.parent.is_symlink():
            return None
        private_dir(path.parent, create=False)
        raw = _read_cache_bytes(path)
        if raw is None:
            return None
        rec = json.loads(raw.decode("utf-8"))  # RecursionError and MemoryError are Exceptions: caught below
        if not isinstance(rec, dict) or rec["key"] != _lookup_key(meta):
            return None
        fetched = datetime.fromisoformat(rec["fetched_at"])
        if fetched.tzinfo is None or fetched - ctx.now() > CACHE_SKEW:
            return None
        if not (isinstance(rec["candidates"], list) and all(_valid_candidate(c) for c in rec["candidates"])):
            return None
        window = rec["window"]
        if not (isinstance(window, list) and len(window) == 2):
            return None
        for d in window:
            date.fromisoformat(d)
        if rec.get("error") is not None and not isinstance(rec["error"], str):
            return None
    except Exception:  # total on purpose: a damaged cache must never take intake, status or advance down
        return None
    return rec


def _write_cache(ctx: Context, rec: dict[str, Any]) -> None:
    """Atomic and private: a unique 0600 temp file in the (0700) cache dir, then rename over the cache."""
    path = _cache_file(ctx)
    if path.parent.is_symlink():
        raise PrivateFileError(f"{path.parent} is a symlink; refusing to write the calendar cache through it")
    private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(rec, f)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def lookup_recorded_on(ctx: Context, state: ReleaseState) -> dict[str, Any]:
    """Ask the owner's calendar (read-only) for recording-date candidates and cache them. Stores nothing in the
    metadata: only `answer` does. Called by `release lookup-recorded-on` and nothing else.

    A lookup that FAILS is still cached (with its scrubbed `error`) so intake can show it; a lookup that cannot
    even start (no runner, no cache dir, no posting date) raises IntakeError and caches nothing.
    """
    meta = load_meta(ctx)
    try:
        posting_date = date.fromisoformat(str(yget(meta, "episode.posting_date")))
    except ValueError:
        raise IntakeError("posting_date is not known yet, so there is no window to search; answer posting_date first") from None
    if ctx.calendar_runner is None:
        raise IntakeError("calendar lookup is not configured on this machine; give the recording date instead")
    if ctx.calendar_cache_dir is None:
        raise IntakeError("no cache directory is configured for the calendar lookup")
    res = calendar_lookup.find_recording_candidates(
        guest_name=yget(meta, G + "full_name"), company=yget(meta, G + "company"), posting_date=posting_date,
        master_date=_master_date(Env(ctx, state, meta)), run=ctx.calendar_runner)
    rec = {"fetched_at": ctx.now().isoformat(), "key": _lookup_key(meta), "candidates": res.candidates,
           "error": res.error, "window": [res.window[0].isoformat(), res.window[1].isoformat()]}
    _write_cache(ctx, rec)
    return rec


def _recorded_on_lookup(env: Env) -> dict[str, Any]:
    """Evidence for the question, from the CACHE only (no calendar call here). Never stored as the answer."""
    ask = "Recording date: give the date (YYYY-MM-DD)."
    posting = yget(env.meta, "episode.posting_date")
    try:
        date.fromisoformat(str(posting))
    except ValueError:
        return {"suggestions": [], "note": "posting_date is not known yet, so no calendar lookup is possible", "prompt": ask}
    cmd = f"{LOOKUP_COMMAND} {env.ctx.episode}"
    rec = _read_cache(env.ctx, env.meta)
    if rec is None:
        return {"suggestions": [], "note": f"no lookup run yet: run `{cmd}` to search your calendar (optional)",
                "prompt": ask}
    if env.ctx.now() - datetime.fromisoformat(rec["fetched_at"]) > CACHE_TTL:
        return {"suggestions": [], "note": f"the last calendar lookup is older than 24h: run `{cmd}` again", "prompt": ask}
    if rec["candidates"]:
        return {"suggestions": rec["candidates"], "note": rec.get("error"),
                "prompt": "Recording date: confirm one of these or give the date (YYYY-MM-DD)."}
    lo, hi = rec["window"]
    found = f"found nothing in your calendar between {lo} and {hi}"
    err = rec.get("error")
    return {"suggestions": [], "note": f"{err}; and it {found}" if err else f"calendar lookup {found}", "prompt": ask}


def _future(allow_now: bool) -> Callable[[str, Env], str]:
    def v(value: str, env: Env) -> str:
        s = value.strip()
        if allow_now and s.lower() == "now":
            return "now"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            raise IntakeError("expected ISO datetime, e.g. 2026-12-08T10:00") from None
        dt = parse_publish_time(s)  # naive = America/New_York, the show's zone
        if dt <= env.ctx.now():
            raise IntakeError("must be in the future (times are America/New_York unless you give an offset)")
        return s
    return v


def _digits(value: str, env: Env) -> str:
    s = value.strip()
    if not re.fullmatch(r"\d{4,12}", s):
        raise IntakeError("expected the 4-12 digit code")
    return s


def _list(value: str, env: Env) -> list[str]:
    out = [x.strip() for x in value.split(",") if x.strip()]
    if not out:
        raise IntakeError("expected a comma-separated list")
    return out


def _highlight(value: str, env: Env) -> str:
    s = value.strip()
    tagline = yget(env.meta, "episode.tagline") or ""
    if not s or s.casefold() not in tagline.casefold():
        raise IntakeError(f"must be words taken from the tagline ('{tagline}')")
    return s


def _yes(value: str, env: Env) -> str:
    if value.strip().lower() not in ("yes", "y", "true"):
        raise IntakeError("answer yes to confirm (anything else leaves it unconfirmed)")
    return "yes"


def _folder(value: str, env: Env) -> str:
    folder = Path(value.strip()).expanduser()
    if not folder.is_absolute():
        raise IntakeError("give the absolute path of the episode folder")
    try:
        video = discover_master_video(folder)
    except EpisodeError as e:
        raise IntakeError(str(e)) from None
    res = env.ctx.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                       "-of", "csv=p=0", str(video)])
    try:
        seconds = float(res.stdout.strip())
    except ValueError:
        raise IntakeError(f"ffprobe could not read a duration from {video}: {res.stderr.strip()[:200]}") from None
    if res.rc != 0 or seconds <= 0:
        raise IntakeError(f"ffprobe reports no duration for {video}")
    total = int(round(seconds))
    env.state.facts["master_video"] = str(video)
    env.state.facts["duration_s"] = seconds
    yset(env.meta, "episode.duration", f"{total // 3600}:{total % 3600 // 60:02d}:{total % 60:02d}")
    return str(video.parent)


def _photo(value: str, env: Env) -> str:
    from PIL import Image, UnidentifiedImageError

    src = Path(value.strip()).expanduser()
    slug = yget(env.meta, "episode.guest.slug")
    if not slug:
        raise IntakeError("answer guest_slug first; the photo is stored under that name")
    if not src.is_file():
        raise IntakeError(f"file not found: {src}")
    try:
        with Image.open(src) as im:
            w, h = im.size
    except (UnidentifiedImageError, OSError):
        raise IntakeError(f"not an image: {src}") from None
    if min(w, h) < MIN_PHOTO_PX:
        raise IntakeError(f"image is {w}x{h}; need at least {MIN_PHOTO_PX}px on the short side")
    rel = Path("hugosite") / "static" / "img" / "guest" / f"{slug}{src.suffix.lower()}"
    dest = env.ctx.repo / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != dest.resolve():
        shutil.copyfile(src, dest)
    return rel.as_posix()


def _bio(value: str, env: Env) -> str:
    s = value.strip()
    if s.lower() == "draft":
        yset(env.meta, "episode.guest.bio_source", "draft_requested")
        return yget(env.meta, "episode.guest.bio") or ""
    if len(s) < 40:
        raise IntakeError("bio must be at least 40 characters, or answer `draft`")
    if yget(env.meta, "episode.guest.bio_source") == "draft_requested":
        yset(env.meta, "episode.guest.bio_source", "draft_pending_review")
    return s


def _bio_review(value: str, env: Env) -> str:
    yset(env.meta, "episode.guest.bio_source", "reviewed")
    return _yes(value, env)


def _show_notes(value: str, env: Env) -> str:
    s = value.strip().lower()
    if s == "none":
        return "none"
    _yes(value, env)
    if not yget(env.meta, "episode.show_notes"):
        raise IntakeError("episode.show_notes is empty in the YAML; answer `none` only if the "
                          "episode truly has no links (Spotify's description save is destructive)")
    return "yes"


def _links_confirmed(value: str, env: Env) -> str:
    """`none` = the episode truly has no links (an empty block is then omitted); `yes` = the YAML list is right."""
    s = value.strip().lower()
    if s == "none":
        return "none"
    _yes(value, env)
    links = yget(env.meta, "youtube.links_mentioned") or yget(env.meta, "episode.links_mentioned")
    if not links:
        raise IntakeError("no links are in the YAML (youtube.links_mentioned / episode.links_mentioned); add them, "
                          "or answer `none` if the episode mentions none")
    return "yes"


# ---- checks -----------------------------------------------------------------

def env_names_missing(ctx: Context, names: tuple[str, ...]) -> list[str]:
    """Names with no value in the process env or scripts/podcast_lib/.env. Values are never returned."""
    present = {k for k in names if os.environ.get(k)}
    dotenv = ctx.repo / "scripts" / "podcast_lib" / ".env"
    if dotenv.exists():
        for line in dotenv.read_text().splitlines():
            k, sep, v = line.partition("=")
            if sep and k.strip() in names and v.strip().strip("'\""):
                present.add(k.strip())
    return [n for n in names if n not in present]


def _env_problem(names: tuple[str, ...]) -> Callable[[Env], Optional[str]]:
    def p(env: Env) -> Optional[str]:
        missing = env_names_missing(env.ctx, names)
        return f"not set in scripts/podcast_lib/.env: {', '.join(missing)}" if missing else None
    return p


YOUTUBE_LOGIN_TTL_S = 30 * 60  # a passed check-login is reused this long: each tick would otherwise load YouTube Studio
YOUTUBE_LOGIN_CACHE = "youtube_login_ok.json"  # in the run's log dir; steps forgets it on exit 75/76


def _read_login_cache(cache: Path) -> Optional[datetime]:
    try:
        fd = open_private(cache, os.O_RDONLY)
        with os.fdopen(fd) as f:
            return datetime.fromisoformat(json.load(f)["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write_login_cache(cache: Path, now: datetime) -> None:
    """Atomic and private: a 0600 temp file in a 0700 dir, then rename over the cache."""
    private_dir(cache.parent)
    tmp = cache.with_name(cache.name + ".tmp")
    fd = open_private(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps({"at": now.isoformat()}))
    os.replace(tmp, cache)


def _youtube_login_problem(env: Env) -> Optional[str]:
    """Runs the headless check-login. Its exit codes are the only source of truth (no browser code here).

    A pass is cached for YOUTUBE_LOGIN_TTL_S. That is safe: the publish child runs check-login again before it
    uploads, and exits 75/76 (blocked_on_user) if the sign-in has lapsed. Once the publish has started, the
    check is skipped: the start is already approved, and a second browser would only compete with it.
    """
    if env.state.step("youtube_publish").get("pid"):
        return None
    cache = env.ctx.log_dir / YOUTUBE_LOGIN_CACHE
    now = env.ctx.now()
    passed_at = _read_login_cache(cache)
    if passed_at is not None and 0 <= (now - passed_at).total_seconds() < YOUTUBE_LOGIN_TTL_S:
        return None
    res = env.ctx.run([sys.executable or "python3", "-m", "scripts.podcast_lib.youtube_studio", "check-login"])
    if res.rc == 0:
        _write_login_cache(cache, now)
        return None
    cache.unlink(missing_ok=True)
    if res.rc == youtube_studio.EXIT_NOT_SIGNED_IN:
        return f"not signed in to YouTube Studio; run `{youtube_studio.LOGIN_COMMAND}` in a terminal and sign in by hand"
    if res.rc == youtube_studio.EXIT_CHANNEL_CHOICE:
        return ("YouTube Studio needs a channel: set SIB_YOUTUBE_CHANNEL in scripts/podcast_lib/.env to the "
                "channel id (UC...)")
    tail = next((ln for ln in reversed((res.stderr or res.stdout or "").splitlines()) if ln.strip()), "")
    return (f"check-login failed (rc={res.rc}): {tail[:200]}; if you are not signed in, run "
            f"`{youtube_studio.LOGIN_COMMAND}`")


def _clip_files_problem(env: Env) -> Optional[str]:
    folder = env.state.facts.get("episode_folder")
    clips = env.meta.get("clips") or []
    if not folder or not clips:
        return "no episode folder or no clips in the metadata YAML yet"
    problems = []
    for c in clips:
        try:
            clip_paths(Path(folder), env.ctx.episode, c["number"])
        except ClipFileError as e:  # missing, ambiguous, or a symlink: name it, do not guess
            problems.append(str(e))
    return "; ".join(problems) if problems else None


def _path_problem(env: Env) -> Optional[str]:
    folder = env.state.facts.get("episode_folder")
    return None if not folder or Path(folder).is_dir() else f"{folder} no longer exists"


def _slug_suggestion(env: Env) -> Optional[str]:
    name = yget(env.meta, "episode.guest.full_name")
    return re.sub(r"[^a-z0-9]", "", name.lower()) if name else None


def _past_problem(key: str, allow_now: bool) -> Callable[[Env], Optional[str]]:
    """A stored publish time that is already past is open again, so intake asks for a new one."""
    def p(env: Env) -> Optional[str]:
        when = env.state.facts.get(key)
        if not when or (allow_now and when == "now"):
            return None
        try:
            from .timeutil import parse_publish_time
            past = parse_publish_time(when) <= env.ctx.now()
        except ValueError:
            return f"{when!r} is not a time"
        return f"{when} is already past; answer a new time" if past else None
    return p


def _go_item(step: str) -> Item:
    return Item(f"go_{step}", f"Run `{step}` for real? It acts outside this machine and cannot be undone.",
                "yes", f"go:{step}", (step,), kind="confirm", validate=_yes)


G = "episode.guest."
ITEMS: tuple[Item, ...] = (
    Item("episode_folder", "Absolute path of the folder holding the final episode mp4 (exactly one *Final*.mp4).",
         "absolute directory path", "fact:episode_folder", ("transcribe", "episode_page"),
         validate=_folder, problem=_path_problem),
    Item("guest_full_name", "Guest's full name as it should appear everywhere.", "text",
         "yaml:" + G + "full_name", ("guest_page", "wait_anchor_feed"), validate=_text(120)),
    Item("guest_title", "Guest's full job title, including company.", "text",
         "yaml:" + G + "full_title", ("guest_page",), validate=_text(200)),
    Item("guest_company", "Guest's company.", "text", "yaml:" + G + "company", ("guest_page",), validate=_text(120)),
    Item("guest_short_title", "Short title for thumbnails and posts (e.g. 'CRO at Televerde').", "text, max 80",
         "yaml:" + G + "short_title", ("thumbnails",), validate=_text(80)),
    Item("guest_slug", "Guest slug: file name of the guest page and photo.", "lowercase letters/digits",
         "yaml:" + G + "slug", ("guest_page", "thumbnails"), validate=_slug, suggest=_slug_suggestion),
    Item("guest_linkedin", "Guest's LinkedIn profile URL.", "https://www.linkedin.com/in/<handle>/",
         "yaml:" + G + "linkedin", ("guest_page",), validate=_linkedin),
    Item("guest_photo", "Path of the guest's profile photo.", f"image file, at least {MIN_PHOTO_PX}px short side",
         "yaml:" + G + "headshot_original", ("guest_page", "thumbnails"), validate=_photo),
    Item("guest_bio", "Guest bio for the guest page.", "pasted text (40+ chars), or `draft`",
         "yaml:" + G + "bio", ("guest_page",), validate=_bio, options=BIO_OPTIONS),
    Item("guest_bio_review", "The guest bio was drafted from the prep doc and transcript. Approve it as written?",
         "yes", "fact:guest_bio_reviewed", ("guest_page",), kind="confirm", validate=_bio_review,
         applies=lambda env: yget(env.meta, G + "bio_source") == "draft_pending_review"),
    Item("hosts", "Hosts on this episode.", "comma-separated names", "yaml:episode.hosts", ("episode_page",),
         validate=_list, suggest=lambda env: ", ".join(DEFAULT_HOSTS)),
    Item("posting_date", "Posting date of the episode (date on the site).", "YYYY-MM-DD",
         "yaml:episode.posting_date", ("guest_page", "episode_page"), validate=_date),
    Item("publish_at", "When should Spotify publish the episode? (Without a time Spotify only saves a draft.)",
         "ISO datetime, e.g. 2026-12-08T10:00", "fact:publish_at", ("spotify_publish",), validate=_future(False),
         problem=_past_problem("publish_at", False)),
    Item("youtube_publish_at", "When should YouTube publish the video?", "`now` or ISO datetime",
         "fact:youtube_publish_at", ("youtube_publish",), validate=_future(True),
         problem=_past_problem("youtube_publish_at", True)),
    Item("recorded_on", "Recording date of the episode (shown in YouTube Studio).", "YYYY-MM-DD",
         "yaml:episode.recorded_on", ("youtube_publish",), validate=_recorded_on, lookup=_recorded_on_lookup,
         problem=_recorded_on_problem),
    Item("tagline", "Episode tagline (thumbnail headline).", "text, max 80", "yaml:episode.tagline",
         ("thumbnails",), validate=_text(80)),
    Item("tagline_highlight", "Which words of the tagline get the highlight?", "words taken from the tagline",
         "yaml:episode.tagline_highlight", ("thumbnails",), validate=_highlight),
    Item("drive_folder_id", "Google Drive folder id of this episode (Episode_NN under the SIB root).", "Drive id",
         "fact:drive_folder_id", ("clips",), validate=_text(120, 10)),
    Item("clips_sheet_id", "Google Sheet id of Episode_NN_clips.", "Sheet id", "fact:clips_sheet_id", ("clips",),
         validate=_text(120, 10)),
    Item("youtube_title", "YouTube title (also the Hugo episode title).", "text, max 100",
         "yaml:episode.hugo_title", ("youtube_publish", "youtube_wait_public", "episode_page"), validate=_text(100)),
    Item("youtube_description", "Long description (YouTube description and episode page body).", "text, max 4500",
         "yaml:episode.long_description", ("youtube_publish", "episode_page"), validate=_text(4500, 40)),
    Item("youtube_tags", "Topic tags for YouTube and the site.", "comma-separated", "yaml:episode.topics",
         ("youtube_publish",), validate=_list),
    Item("youtube_visibility", "YouTube visibility.", "public | unlisted | private", "fact:youtube_visibility",
         ("youtube_publish",), validate=_choice("public", "unlisted", "private"),
         options=("public", "unlisted", "private"), suggest=lambda env: "public"),
    Item("youtube_links_confirmed", "Are the links mentioned in the episode (youtube.links_mentioned, else "
         "episode.links_mentioned) complete and correct for the YouTube description? Never guessed.",
         "yes | none", "fact:youtube_links_confirmed", ("youtube_publish",), kind="confirm",
         validate=_links_confirmed),
    Item("show_notes_confirmed", "Are the show notes in the metadata YAML complete and correct? Spotify's "
         "description save is destructive.", "yes | none", "fact:show_notes_confirmed", ("spotify_publish",),
         kind="confirm", validate=_show_notes),
    Item("spotify_login_confirmed", "The saved Spotify profile was logged out. In a terminal run "
         "`python3 podcast.py publish-episode-spotify <N> --login`, log in, then answer yes.", "yes",
         "fact:spotify_login_confirmed", ("spotify_publish",), kind="confirm", validate=_yes,
         applies=lambda env: bool(env.state.facts.get("spotify_login_required"))),
    Item("spotify_2fa_code", "Spotify asked for a 2FA code. Enter the code you just received.", "digits",
         "secret:spotify_2fa_code", ("spotify_publish",), validate=_digits,
         applies=lambda env: bool(env.state.facts.get("spotify_2fa_requested"))),
    Item("youtube_logged_in", "YouTube Studio sign-in must be in place (a one-time manual login).", "", "check",
         ("youtube_publish",), kind="check", problem=_youtube_login_problem),
    Item("env_spotify", "Spotify credentials must be set.", "", "check", ("spotify_publish",),
         kind="check", problem=_env_problem(ENV_SPOTIFY)),
    Item("clip_files", "Cut clip files (H and V per clip) must be in the episode folder.", "", "check", (),
         kind="check", problem=_clip_files_problem, scope="clips"),
    *(_go_item(s) for s in EXTERNAL_STEPS),
)
_BY_KEY = {i.key: i for i in ITEMS}


def _deps_done(state: ReleaseState, step: str) -> bool:
    from .steps import build_steps  # late: steps imports intake
    by = {s.name: s for s in build_steps()}
    return all(state.status(d) == "done" for d in by[step].deps) if step in by else True


def _current(item: Item, env: Env) -> Any:
    kind, _, name = item.store.partition(":")
    if kind == "yaml":
        return yget(env.meta, name)
    if kind == "fact":
        return env.state.facts.get(name)
    if kind == "go":
        # a go is spent when its step starts (and marked-done steps need none): both read as answered
        return "yes" if env.state.has_go(name) or env.state.started(name) or env.state.status(name) == "done" else None
    if kind == "secret":  # presence only; the value is never read back into the checklist
        return "yes" if secret_path(env.ctx, name).exists() else None
    return None


def checklist(ctx: Context, state: ReleaseState, *, scope: str = "release",
              steps: Optional[set[str]] = None, stale_go: frozenset = frozenset()) -> list[dict[str, Any]]:
    """Every applicable input with status ok | missing | invalid | task.

    `steps` limits the work to items those steps need (keeps a tick cheap).
    Nothing with status ok is ever asked again.
    """
    env = Env(ctx, state, load_meta(ctx))
    rows = []
    for item in ITEMS:
        if item.scope != "release" and item.scope != scope:
            continue
        if steps is not None and not steps.intersection(item.steps):
            continue
        if item.applies and not item.applies(env):
            continue
        if item.store.startswith("go:") and not _deps_done(state, item.store[3:]):
            continue  # nothing to approve yet: what it would run can still change
        current = _current(item, env)
        error = None
        if item.store.startswith("go:") and item.store[3:] in stale_go:
            current = None  # approved an older command/inputs: ask again with the new preview
            why = f" ({stale_go[item.store[3:]]})" if isinstance(stale_go, dict) else ""
            error = f"what you approved has changed since{why}; approve the new command"
        if item.kind == "check":
            error = item.problem(env)
            status = "invalid" if error else "ok"
        elif current in (None, "", []):
            status = "missing"
            if item.key == "guest_bio" and yget(env.meta, G + "bio_source") == "draft_requested":
                status, error = "task", "sib-guest-page must draft the bio, then store it with `release answer`"
        else:
            error = item.problem(env) if item.problem else None
            status = "invalid" if error else "ok"
        shown = ", ".join(current) if isinstance(current, list) else current
        evidence = item.lookup(env) if item.lookup and status != "ok" else None
        rows.append({
            "key": item.key, "status": status, "kind": item.kind, "prompt": item.prompt,
            "format": item.format, "options": list(item.options), "store": item.store,
            "steps": list(item.steps), "current": shown,
            "suggested": item.suggest(env) if item.suggest and status != "ok" else None,
            "error": error,
            **({"suggestions": evidence["suggestions"], "note": evidence["note"]} if evidence else {}),
        })
        if evidence:
            rows[-1]["prompt"] = evidence["prompt"]
    candidates = state.facts.get("tagline_candidates")
    for r in rows:
        if r["key"] == "tagline" and candidates and r["status"] != "ok":
            r["options"] = list(candidates)[:3]
    return rows


def missing_for(rows: list[dict[str, Any]], step: str) -> list[str]:
    return [r["key"] for r in rows if r["status"] != "ok" and step in r["steps"]]


def item_kind(key: str) -> Optional[str]:
    item = _BY_KEY.get(key)
    return item.kind if item else None


def answer(ctx: Context, state: ReleaseState, key: str, value: str,
           expect_digest: Optional[str] = None) -> dict[str, Any]:
    """Validate and store one answer. Returns {key, stored_in, had_default, changed_default}.

    A go is stored only if the step's approval digest NOW equals `expect_digest` (when given): what
    the human was shown must be what gets approved.
    """
    if key == "tagline_candidates":  # written by the drafting skill, offered as options later
        state.facts[key] = [x.strip() for x in value.split("|") if x.strip()][:3]
        state.save()
        return {"key": key, "stored_in": "fact:tagline_candidates", "had_default": False, "changed_default": False}
    item = _BY_KEY.get(key)
    if item is None or item.kind == "check":
        raise IntakeError(f"Unknown intake key: {key}. Run `python3 -m scripts.podcast_lib.release intake` for the list.")
    env = Env(ctx, state, load_meta(ctx))
    meta_before = copy.deepcopy(env.meta)
    before = _current(item, env)
    default = before if before not in (None, "", []) else (item.suggest(env) if item.suggest else None)
    stored = item.validate(value, env)
    kind, _, name = item.store.partition(":")
    if kind == "yaml":
        yset(env.meta, name, stored)
    elif kind == "fact":
        state.facts[name] = stored
    elif kind == "secret":
        write_secret(ctx, name, stored)
    elif kind == "go":
        from .advance import NotReadyToApprove, approval_parts  # late: steps imports intake
        from .grants import GrantError, digest_of
        from .steps import build_steps
        by = {s.name: s for s in build_steps()}
        absent = [k for k in missing_for(checklist(ctx, state, steps={name}), name) if k != key]
        if absent:  # a grant must never bind a placeholder preview
            raise IntakeError(f"cannot approve {name} yet: required inputs are missing ({', '.join(absent)}); "
                              "answer those first")
        try:
            parts = approval_parts(by[name], ctx, state)
        except GrantError:
            raise
        except NotReadyToApprove as e:
            raise IntakeError(str(e)) from None
        except Exception as e:  # the preview could not be built, so there is nothing to approve yet
            raise IntakeError(f"cannot preview {name} yet ({type(e).__name__}: {e}); fix its inputs first") from None
        digest = digest_of({"step": name, "parts": parts})
        if expect_digest is not None and expect_digest != digest:
            raise IntakeError(f"what you approved has changed: {name} no longer matches the preview you were "
                              "shown. Look at the new preview and approve again")
        state.grant_go([name], {name: digest}, ctx.now(), {name: parts})
    if env.meta != meta_before:  # do not reformat the YAML for a fact or a go grant
        # re-read under the lock right before writing: apply only this answer's own changes
        update_meta(ctx, lambda fresh: _apply_diff(meta_before, env.meta, fresh))
    state.save()
    shown = "<secret>" if kind == "secret" else ", ".join(stored) if isinstance(stored, list) else stored
    return {"key": key, "stored_in": item.store, "had_default": default is not None,
            "changed_default": default is not None and str(default) != str(shown)}
