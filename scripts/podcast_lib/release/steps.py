"""The release step table. One small function per step; all I/O via Context.

Commands of other pipeline stages are invoked through `podcast.py`, never
reimplemented. Steps whose command is not final yet report `blocked` with
"integration pending" instead of guessing.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import secrets
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from typing import Callable, Optional

from .. import asset_sync, config, episode_schema, outbound, render_names, spotify_profile_lock, youtube_studio
from . import amplify, feed, pages, site_assets, transcripts
from .advance import NotReadyToApprove, Outcome, Step
from .context import Context
from .private import open_private, private_dir
from .intake import YOUTUBE_LOGIN_CACHE, load_meta, update_meta, yget, yset
from .redact import redact
from .grants import default_dir
from .state import CMD, ReleaseState, StateBusy, lock as state_lock
from .timeutil import parse_publish_time, parse_when

PY = sys.executable or "python3"
FOREIGN_TRANSCRIBE_QUIET_S = 900
PODTRAC_GRACE_S = 900
MAX_UNPUSHED_COMMITS = 1
MAX_CONSECUTIVE_ERRORS = 5  # transient AWS / HTTP errors tolerated in a row before failing
UNCONFIRMED = -1  # pid marker: a start was recorded but the spawn result was never saved
# Steps that act outside; `retry` of these refuses without --force once an attempt was recorded.
ATTEMPT_GUARDED = ("youtube_publish", "spotify_publish")
FORBIDDEN_PATH = re.compile(r"(^|/)\.env(\.|$)|credential|\.pem$|_release_state\.json|\.events\.jsonl|\.lock$|\.rc$",
                            re.I)


# ---- helpers -----------------------------------------------------------------

def _detached(ctx: Context, state: ReleaseState, name: str, argv: list[str], link: str,
              env: Optional[dict[str, str]] = None,
              blocked_rc: Optional[dict[int, tuple[str, str]]] = None,
              on_blocked: Optional[Callable[[], None]] = None) -> Outcome:
    """Start `argv` detached, or report on the one already started.

    `blocked_rc` maps an exit code that means "a human must act first, nothing was published" to
    (the intake key that needs the fix, the message). Any other nonzero exit is a failure.
    `on_blocked` runs when such an exit is seen (for example, forget a cached sign-in).
    """
    log = ctx.log_dir / f"{name}.log"
    rc_file = log.with_suffix(".rc")
    st = state.step(name)
    pid = st.get("pid")
    if pid == UNCONFIRMED:
        return Outcome("failed", f"{link}: a start was recorded at {state.facts.get(name + '_attempted_at')} "
                                 "but never confirmed (the process died between starting the command and saving "
                                 "its pid), so it may or may not have run. Verify in the outside world, check "
                                 f"{log}; then `python3 -m scripts.podcast_lib.release mark {ctx.episode} {name}` if it happened or "
                                 f"`python3 -m scripts.podcast_lib.release retry {ctx.episode} {name} --force` if it did not")
    if pid:
        rc_text = rc_file.read_text().strip() if rc_file.exists() else ""
        if rc_text:  # an empty .rc is the shell mid-write: the process has not finished yet
            rc = int(rc_text)
            if rc == 0:
                return Outcome("done", f"{link} finished")
            if blocked_rc and rc in blocked_rc:
                need, text = blocked_rc[rc]
                if on_blocked:
                    on_blocked()
                return Outcome("blocked_on_user", f"{link}: {text}", fields={"needs": [need], "pid": None})
            return Outcome("failed", f"{link}: rc={rc}; see log {log}")
        if ctx.pid_alive(pid):
            return Outcome("running", f"pid {pid} still running; log {log}")
        return Outcome("failed", f"{link}: process exited without a result; see log {log}")
    rc_file.unlink(missing_ok=True)
    # Write-ahead: record the attempt BEFORE the side effect, so a crash after the
    # spawn can never lead to a second spawn (and a second publish).
    st["pid"] = UNCONFIRMED
    state.facts[f"{name}_attempted_at"] = ctx.now().isoformat()
    state.facts[f"{name}_log"] = str(log)
    state.save()
    if name in ATTEMPT_GUARDED:
        state.revoke_go(name)  # a go is for ONE start: spent as soon as the attempt is on record
    try:
        pid = ctx.spawn(argv, log, env)
    except BaseException:
        st["pid"] = None
        state.save()
        raise
    return Outcome("running", f"started pid {pid}; log {log}", fields={"pid": pid})


def _arg(value: object, what: str) -> str:
    """A fact that becomes a child argument must not be able to act as an option."""
    s = str(value)
    if not s or s.startswith("-") or "\x00" in s or "\n" in s:
        raise ValueError(f"{what} {s[:40]!r} is not a safe command-line value")
    return s


def _when_problem(ctx: Context, state: ReleaseState, key: str, label: str) -> Optional[Outcome]:
    """Right before starting a publish: is the scheduled time still in the future?"""
    when = state.facts.get(key)
    if key == "youtube_publish_at" and (not when or when == "now"):
        return None
    try:
        ok = bool(when) and parse_publish_time(when) > ctx.now()
    except ValueError:
        ok = False
    if ok:
        return None
    return Outcome("blocked_on_user", f"{label} time {when!r} is missing, unreadable or already past; "
                                      f"answer a new `{key}`", fields={"needs": [key]})


def _get_feed(ctx: Context, url: str) -> Optional[list[feed.FeedItem]]:
    status, body = ctx.http_get(url)
    if status != 200:
        return None
    try:
        return feed.parse_feed(body)
    except feed.FeedError:
        return None


def _guest_name(ctx: Context) -> Optional[str]:
    return yget(load_meta(ctx), "episode.guest.full_name")


def _gen_dir(ctx: Context) -> Path:
    """The gitignored folder the thumbnails step renders into (the site copy is made by publish_site_assets)."""
    return config.generated_dir(ctx.episode, ctx.repo)


def _podcast(*args: object) -> list[str]:
    return [PY, "podcast.py", *(str(a) for a in args)]


def _shown(argv: list[str]) -> str:
    """The command as a human reads (and a grant binds) it: the interpreter is always `python3`.

    The real interpreter path (sys.executable) is where the child runs, not what was approved; it
    must not decide whether a go is still valid.
    """
    return " ".join(["python3", *argv[1:]])


def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


# ---- prepare-content -----------------------------------------------------------

def _artifacts_problem(ctx: Context, e: config.ArtifactsBaseError) -> Outcome:
    return Outcome("failed", f"transcribe: the artifacts folder is not safe to use: {e}. Fix it, then "
                             f"`{CMD} retry {ctx.episode} transcribe`")


def _transcript_done(ctx: Context, state: ReleaseState) -> Optional[Outcome]:
    try:
        run_dir = config.latest_run_dir(ctx.episode)
    except config.ArtifactsBaseError as e:
        return _artifacts_problem(ctx, e)
    if run_dir is not None and (run_dir / config.TRANSCRIPT_JSON).exists():
        return Outcome("done", f"transcript at {run_dir / config.TRANSCRIPT_JSON}")
    return None


def transcribe(ctx: Context, state: ReleaseState, go: bool) -> Outcome:
    if not state.step("transcribe").get("pid"):
        try:
            run_dir = config.latest_run_dir(ctx.episode)
        except config.ArtifactsBaseError as e:
            return _artifacts_problem(ctx, e)
        if run_dir is not None:
            newest = max((p.stat().st_mtime for p in run_dir.iterdir()), default=run_dir.stat().st_mtime)
            if ctx.now().timestamp() - newest < FOREIGN_TRANSCRIBE_QUIET_S:
                return Outcome("waiting", f"another transcribe run is active in {run_dir}; not starting a second one")
    argv = _podcast("transcribe", _arg(state.facts["episode_folder"], "episode_folder"))
    if state.facts.get("transcribe_backend"):
        argv += [f"--backend={_arg(state.facts['transcribe_backend'], 'transcribe_backend')}"]
    return _detached(ctx, state, "transcribe", argv, "transcribe")


def _clips_done(ctx: Context, state: ReleaseState) -> Optional[Outcome]:
    clips = load_meta(ctx).get("clips") or []
    if any(c.get("timestamp_start") for c in clips):
        return Outcome("done", f"{len(clips)} clips in the metadata YAML")
    return None


def _pending(skill: str, how: str):
    def run(ctx: Context, state: ReleaseState, go: bool) -> Outcome:
        return Outcome("blocked", f"integration pending: run the {skill} skill's command by hand; {how}")
    return run


def _thumbs_done(ctx: Context, state: ReleaseState) -> Optional[Outcome]:
    d = _gen_dir(ctx)
    wanted = [render_names.blue_thumbnail(d), render_names.blue_cover(d),
              d / "w1" / "podcast-cover-3000x3000.png"]
    return Outcome("done", "thumbnail set exists") if all(p.exists() for p in wanted) else None


def thumbnails(ctx: Context, state: ReleaseState, go: bool) -> Outcome:
    slug = yget(load_meta(ctx), "episode.guest.slug") or ""
    if not re.fullmatch(r"[a-z0-9]+", slug):
        raise ValueError(f"guest slug {slug!r} must be lowercase letters and digits only")
    out = _detached(ctx, state, "thumbnails",
                    [PY, "design/gen_sib_exports.py", str(ctx.episode), _arg(slug, "guest slug")], "thumbnails")
    if out.status == "done":  # rc 0 but the files the publish steps need are not there
        return Outcome("failed", "thumbnails: gen_sib_exports finished but the d2/w1 files are missing "
                                 f"(skipped variant? see log {ctx.log_dir / 'thumbnails.log'})")
    return out


def _assets_done(ctx: Context, state: ReleaseState) -> Optional[Outcome]:
    if site_assets.is_published(ctx.episode, ctx.repo):
        return Outcome("done", "site images match the generated ones")
    return None


def publish_site_assets(ctx: Context, state: ReleaseState, go: bool) -> Outcome:
    """Copy the two generated images the site links into the tracked folder. A missing source fails loudly."""
    try:
        results = site_assets.publish(ctx.episode, ctx.repo)
    except site_assets.SiteAssetError as e:
        return Outcome("failed", f"site images: {e}")
    return Outcome("done", "site images: " + ", ".join(f"{name} {status}" for name, status in results))


def _sync_done(ctx: Context, state: ReleaseState) -> Optional[Outcome]:
    """Done when a fresh plan has nothing to copy locally and nothing to upload (the ledger is the Drive record)."""
    try:
        plan = asset_sync.plan_episode(str(ctx.episode), local=True, drive=True)
    except Exception:  # not done: sync_assets reports why, labelled and scrubbed (the engine's generic handler would not)
        return None
    if plan.copies or any(not asset_sync.up_to_date(plan.ledger.get(s.rel), s) for s in plan.sources):
        return None
    return Outcome("done", f"{len(plan.sources)} generated files match the local archive and the Drive ledger")


def sync_assets(ctx: Context, state: ReleaseState, go: bool) -> Outcome:
    """Copy the episode's generated folder to the local archive and to the private Drive folder (one way, never deletes).

    Nothing depends on this step. A failure is reported with the link it broke and holds nothing else.
    """
    if not go:
        return Outcome("blocked", f"sync-assets {ctx.episode}: copy the generated folder to the local archive and "
                                  "upload it to Drive (private, one way)")
    out = StringIO()
    try:
        with contextlib.redirect_stdout(out):  # the sync's progress lines go into the message, not into --json output
            asset_sync.sync_episode(str(ctx.episode), go=True)
    except asset_sync.SyncBusy as e:
        return Outcome("waiting", asset_sync.scrub(f"sync-assets: {e}"), next_check_in=300)
    except asset_sync.SyncFailed as e:  # the link is named; its message has no local path (see asset_sync.scrub)
        return Outcome("failed", asset_sync.scrub(f"sync-assets: {e}"))
    except asset_sync.SyncRefused as e:
        return Outcome("failed", asset_sync.scrub(f"sync-assets: refused: {e}"))
    except Exception as e:  # any other error: labelled "unexpected", and an OSError gives only its strerror, never its path
        detail = e.strerror if isinstance(e, OSError) and e.strerror else str(e)
        return Outcome("failed", asset_sync.scrub(f"sync-assets: unexpected: {type(e).__name__}: {detail}"))
    lines = [ln.strip() for ln in out.getvalue().splitlines() if ln.strip()]
    return Outcome("done", asset_sync.scrub("sync-assets: " + (" | ".join(lines) or "nothing to do")))


def _guest_page_done(ctx: Context, state: ReleaseState) -> Optional[Outcome]:
    slug = yget(load_meta(ctx), "episode.guest.slug")
    if slug and (ctx.repo / pages.guest_page_path(slug)).exists():
        return Outcome("done", f"{pages.guest_page_path(slug)} exists")
    return None


def guest_page(ctx: Context, state: ReleaseState, go: bool) -> Outcome:
    meta = load_meta(ctx)
    text = pages.render_guest_page(meta)
    path = ctx.repo / pages.guest_page_path(meta["episode"]["guest"]["slug"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return Outcome("done", f"wrote {path.relative_to(ctx.repo)}")


# ---- publish-episode -------------------------------------------------------------

def _checked_id(vid: object, where: str) -> str:
    if not feed.valid_video_id(vid):
        raise ValueError(f"{where}: {str(vid)[:40]!r} is not a YouTube video id (11 characters of A-Z a-z 0-9 _ -)")
    return str(vid)


def _youtube_done(ctx: Context, state: ReleaseState) -> Optional[Outcome]:
    if state.facts.get("youtube_id"):
        vid = _checked_id(state.facts["youtube_id"], "fact youtube_id")
        return Outcome("done", f"video id {vid} already known")
    meta = load_meta(ctx)
    if yget(meta, "episode.links.youtube_full"):
        return Outcome("done", "links.youtube_full already set in the metadata YAML")
    status, body = ctx.http_get(feed.YOUTUBE_CHANNEL_FEED_URL)
    vid = feed.find_youtube_video(body, yget(meta, "episode.hugo_title") or "") if status == 200 else None
    if vid:
        return Outcome("done", f"already on the channel as {vid}", facts={"youtube_id": vid})
    return None


def _thumb(ctx: Context) -> Path:
    return render_names.blue_thumbnail(_gen_dir(ctx))


def _spotify_cover(ctx: Context) -> Path:
    return render_names.blue_cover(_gen_dir(ctx))


def _need_file(path: Path, what: str) -> str:
    if not path.is_file():
        raise NotReadyToApprove(f"{what} is missing ({path})")
    return str(path)


def _master_video(ctx: Context, state: ReleaseState) -> str:
    """The video the children upload: passed to them explicitly, so what is shown and hashed is what is sent."""
    video = state.facts.get("master_video")
    if not video:
        raise NotReadyToApprove("the master video is not recorded (answer `episode_folder`)")
    return _need_file(Path(_arg(video, "master_video")), "the master video")


def _video_root_for(ctx: Context, state: ReleaseState) -> Optional[str]:
    """--video-root for a master video outside the repo's episodes/: the intake's episode_folder, validated.

    None for a video inside episodes/. Only the intake fact is used (never free text), and the video must sit
    inside that folder, so the root the child is given is the one the operator's answer named.
    """
    if not state.facts.get("master_video"):
        return None  # youtube_publish itself refuses a missing video; the approval digest only needs to not crash
    video = Path(_arg(state.facts["master_video"], "master_video")).resolve()
    if (ctx.repo / "episodes").resolve() in video.parents:
        return None
    folder = state.facts.get("episode_folder")
    if not folder:
        raise NotReadyToApprove("the master video is outside episodes/: answer episode_folder (its folder is the "
                                "video root for the upload)")
    try:
        root = youtube_studio.check_video_root(_arg(folder, "episode_folder"), repo=ctx.repo)
    except youtube_studio.SpecError as e:
        raise NotReadyToApprove(f"the master video is outside episodes/ and its folder cannot be the video "
                                f"root: {e}") from None
    if os.path.commonpath([str(root), str(video)]) != str(root):
        raise NotReadyToApprove(f"the master video {video} is not inside the episode folder {root}")
    return str(root)


def _forget_youtube_login(ctx: Context) -> None:
    """A 75/76 means the cached sign-in is no longer true: the next intake must check again."""
    (ctx.log_dir / YOUTUBE_LOGIN_CACHE).unlink(missing_ok=True)


YOUTUBE_BLOCKED_RC = {  # exit codes of publish-episode-youtube raised before any upload started
    youtube_studio.EXIT_NOT_SIGNED_IN: ("youtube_logged_in",
                                        f"not signed in to YouTube Studio: run `{youtube_studio.LOGIN_COMMAND}` "
                                        "in a terminal and sign in by hand"),
    youtube_studio.EXIT_CHANNEL_CHOICE: ("youtube_logged_in",
                                         "YouTube Studio needs a channel: set SIB_YOUTUBE_CHANNEL in "
                                         "scripts/podcast_lib/.env to the channel id (UC...)"),
}


def youtube_publish(ctx: Context, state: ReleaseState, go: bool) -> Outcome:
    # Fail closed: a missing visibility or time is never a silent public or "now" publish.
    visibility = state.facts.get("youtube_visibility")
    if not visibility:
        raise NotReadyToApprove("youtube_visibility is not set: answer public, unlisted or private")
    if visibility not in ("public", "unlisted", "private"):
        raise ValueError(f"youtube_visibility {visibility!r} must be public, unlisted or private")
    when = state.facts.get("youtube_publish_at")
    if not when:
        raise NotReadyToApprove("youtube_publish_at is not set: answer a publish time, or now")
    scheduled = when != "now"
    if scheduled and visibility != "public":
        raise NotReadyToApprove("a scheduled YouTube video goes public at its time: set youtube_visibility to "
                                "public, or publish now")
    polling = go and bool(state.step("youtube_publish").get("pid"))  # argv is only used to start
    # --upload is part of what a go approves: the preview shows it, and only a go ever starts the child.
    argv: list[str] = []
    if not polling:
        root = _video_root_for(ctx, state)
        argv = _podcast("publish-episode-youtube", ctx.episode, f"--visibility={visibility}",
                        f"--video={_master_video(ctx, state)}",
                        *([f"--video-root={root}"] if root else []),
                        f"--thumbnail={_need_file(_thumb(ctx), 'the YouTube thumbnail')}",
                        "--upload")
    if scheduled:
        parse_publish_time(when)  # ValueError (-> failed) if it is not a time
        argv += [] if polling else [f"--publish-at={_arg(when, 'youtube_publish_at')}"]
    if not go:
        meta = load_meta(ctx)
        ep = meta.get("episode") or {}
        desc = " ".join(str(ep.get("long_description") or "").split())[:200]
        return Outcome("blocked_on_user",
                       f"{_shown(argv)} | title {ep.get('hugo_title')!r} | visibility {visibility} | "
                       f"publish {_instant(when)} | channel {youtube_studio.configured_channel() or 'default'} | "
                       f"video {state.facts.get('master_video')} | "
                       f"thumbnail {_thumb(ctx)} | description: {desc!r} | "
                       f"{len(meta.get('chapters') or [])} chapter(s)")
    child_env = None
    if not state.step("youtube_publish").get("pid"):  # about to start, not polling
        late = _when_problem(ctx, state, "youtube_publish_at", "YouTube publish")
        if late:
            return late
        # One token per approved start. Only its sha256 is recorded (grants store, scope go:youtube_publish); the
        # child gets the token in its spawn environment and nowhere else. The child's gate consumes the record.
        token = secrets.token_hex(16)
        state.grants.issue_child(outbound.YOUTUBE_PUBLISH_SCOPE, token, ctx.now())
        child_env = {youtube_studio.RELEASE_CHILD_ENV: token}
    return _detached(ctx, state, "youtube_publish", argv, "YouTube publish (YouTube Studio)", env=child_env,
                     blocked_rc=YOUTUBE_BLOCKED_RC, on_blocked=lambda: _forget_youtube_login(ctx))


def _instant(value: str) -> str:
    """'now', or the publish instant in the show's zone and in UTC."""
    if value == "now":
        return "now"
    when = parse_publish_time(value)
    return f"{when:%Y-%m-%d %H:%M %Z} ({when.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC)"


def youtube_wait_public(ctx: Context, state: ReleaseState, go: bool) -> Outcome:
    meta = load_meta(ctx)
    title = yget(meta, "episode.hugo_title") or ""
    vid = state.facts.get("youtube_id")
    if vid:
        _checked_id(vid, "fact youtube_id")
    else:
        vid = feed.video_id_from_url(yget(meta, "episode.links.youtube_full") or "")
    if not vid:
        status, body = ctx.http_get(feed.YOUTUBE_CHANNEL_FEED_URL)
        vid = feed.find_youtube_video(body, title) if status == 200 else None
    if not vid:
        return Outcome("waiting", f"YouTube: '{title}' is not on the public channel feed yet; "
                                  "check the video's processing in YouTube Studio")
    oembed = "https://www.youtube.com/oembed?" + urllib.parse.urlencode(
        {"format": "json", "url": f"https://www.youtube.com/watch?v={vid}"})
    status, _ = ctx.http_get(oembed)
    if status != 200:
        return Outcome("waiting", f"YouTube: video {vid} is not public yet (oEmbed HTTP {status})",
                       facts={"youtube_id": vid})
    def record(meta: dict) -> None:  # runs on a fresh read under the YAML lock
        if not yget(meta, "episode.links.youtube_full"):
            yset(meta, "episode.links.youtube_full", f"https://youtu.be/{vid}")
    update_meta(ctx, record)
    return Outcome("done", f"YouTube video {vid} is public", facts={"youtube_id": vid})


def _find_new(ctx: Context, state: ReleaseState, items: list[feed.FeedItem]) -> Optional[feed.FeedItem]:
    """The NEW episode in the Anchor feed: never an item that existed before the release.

    Needs the baseline recorded at init. Without baseline_guids only the
    <itunes:episode> number matches (no guest-name guess).
    """
    base = state.facts.get("baseline_guids")
    count = state.facts.get("baseline_item_count")
    if count is not None and len(items) < int(count) + 1:
        return None
    if base is None:
        return feed.find_episode(items, ctx.episode)
    return feed.find_episode(items, ctx.episode, _guest_name(ctx), exclude_guids=base)


def _in_anchor(ctx: Context, state: ReleaseState) -> Optional[feed.FeedItem]:
    items = _get_feed(ctx, feed.ANCHOR_RSS_URL)
    return _find_new(ctx, state, items) if items is not None else None


def _spotify_done(ctx: Context, state: ReleaseState) -> Optional[Outcome]:
    item = _in_anchor(ctx, state)
    if item:
        return Outcome("done", f"already in the Anchor feed as '{item.title}'")
    return None


SPOTIFY_URL = re.compile(r'"episode_url":\s*"(https://open\.spotify\.com/episode/[A-Za-z0-9]+)"')


def _record_spotify_link(ctx: Context, log: Path) -> Optional[str]:
    """spotify_browser.py prints a JSON result with `episode_url`; keep it in the YAML for the announcement."""
    try:
        m = SPOTIFY_URL.search(log.read_text(errors="replace"))
    except OSError:
        return None
    if not m:
        return None
    url = m.group(1)

    def record(meta: dict) -> None:
        if not yget(meta, "episode.links.spotify"):
            yset(meta, "episode.links.spotify", url)
    update_meta(ctx, record)
    return url


def _spotify_blocked_rc(ctx: Context) -> dict[int, tuple[str, str]]:
    """The uploader exits 75 before touching Spotify when the saved profile is logged out (like youtube's 75)."""
    return {spotify_profile_lock.EXIT_NOT_LOGGED_IN: (
        "spotify_login_confirmed",
        "the saved Spotify profile is not logged in: run: "
        f"python3 podcast.py publish-episode-spotify {ctx.episode} --login in a terminal, log in, then answer "
        "yes and give a new go")}


def spotify_publish(ctx: Context, state: ReleaseState, go: bool) -> Outcome:
    polling = go and bool(state.step("spotify_publish").get("pid"))  # argv is only used to start
    argv = [] if polling else _podcast(
        "publish-episode-spotify", ctx.episode, f"--video={_master_video(ctx, state)}",
        f"--cover={_need_file(_spotify_cover(ctx), 'the Spotify cover')}",
        f"--thumbnail={_need_file(_thumb(ctx), 'the Spotify video thumbnail')}",
        f"--publish-at={_arg(state.facts.get('publish_at', '?'), 'publish_at')}")
    if not go:
        return Outcome("blocked_on_user", _shown(argv))
    st = state.step("spotify_publish")
    if not st.get("pid"):  # about to start, not polling
        late = _when_problem(ctx, state, "publish_at", "Spotify publish")
        if late:
            return late
    out = _detached(ctx, state, "spotify_publish", argv, "Spotify publish",
                    blocked_rc=_spotify_blocked_rc(ctx))
    if out.status == "blocked_on_user":  # logged out: ask the owner, and forget any earlier confirmation
        return Outcome(out.status, out.message, fields=out.fields,
                       facts={"spotify_login_required": True, "spotify_login_confirmed": ""})
    if out.status in ("done", "failed"):
        facts: dict = {"spotify_login_required": False}
        if out.status == "done":
            url = _record_spotify_link(ctx, ctx.log_dir / "spotify_publish.log")
            if url:
                facts["spotify_url"] = url
        return Outcome(out.status, out.message, facts=facts)
    return Outcome(out.status, out.message, facts={"spotify_login_required": False}, fields=out.fields,
                   next_check_in=out.next_check_in)


def wait_anchor_feed(ctx: Context, state: ReleaseState, go: bool) -> Outcome:
    items = _get_feed(ctx, feed.ANCHOR_RSS_URL)
    if items is None:
        return Outcome("waiting", f"Anchor feed: {feed.ANCHOR_RSS_URL} not readable right now")
    item = _find_new(ctx, state, items)
    if item is None:
        return Outcome("waiting", f"Anchor feed: episode {ctx.episode} not in {feed.ANCHOR_RSS_URL} yet "
                                  f"({len(items)} items); Spotify publish reported success, so check it is "
                                  "Published (not Draft/Scheduled) in Spotify for Creators")
    return Outcome("done", f"Anchor feed has episode {ctx.episode}: '{item.title}' ({len(items)} items)",
                   facts={"anchor_guid": item.guid, "anchor_title": item.title,
                          "anchor_ready_at": ctx.now().isoformat()})


# ---- publish-site ------------------------------------------------------------------

def _body(page_text: str) -> list[str]:
    """The page body (after the front matter) as lines without trailing spaces and without blank edges."""
    body = page_text.split("\n+++\n", 1)[-1]
    return [ln.rstrip() for ln in body.strip().split("\n")]


def _stale_body(ctx: Context, text: str, vid: str, rel: str) -> Optional[str]:
    """Why an existing page body is not the template render (naming the first differing line), or None."""
    try:
        want = _body(pages.render_episode_page(load_meta(ctx), vid))
    except (pages.PageError, ValueError) as e:
        return (f"episode page: {rel} exists and its body cannot be checked against the template ({e}); fix the "
                "metadata, or pass --keep-page-body to keep the existing body")
    have = _body(text)
    for i in range(max(len(want), len(have))):
        a = have[i] if i < len(have) else "<end of page>"
        b = want[i] if i < len(want) else "<end of render>"
        if a != b:
            return (f"episode page: the body of {rel} differs from the template render at line {i + 1} of the body: "
                    f"page has {a!r}, render has {b!r}. Delete the file to regenerate it, fix it by hand, or pass "
                    "--keep-page-body to keep the existing body")
    return None


def episode_page(ctx: Context, state: ReleaseState, go: bool) -> Outcome:
    vid = _checked_id(state.facts["youtube_id"], "fact youtube_id")
    rel = pages.episode_page_path(ctx.episode)
    path = ctx.repo / rel
    if path.exists():
        text = path.read_text()
        stale = None if ctx.keep_page_body else _stale_body(ctx, text, vid, rel)
        if stale:
            return Outcome("failed", stale)
        if f'youtube = "{vid}"' in text:
            return Outcome("done", f"{rel} already has youtube id {vid}")
        if '\nyoutube = ""\n' in text:  # page prepared before the video existed
            path.write_text(text.replace('\nyoutube = ""\n', f'\nyoutube = "{vid}"\n', 1))
            return Outcome("done", f"filled youtube id {vid} into existing {rel}")
        return Outcome("failed", f"episode page: {rel} exists with a different youtube id than {vid}; "
                                 "not overwriting, fix or remove it by hand")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(pages.render_episode_page(load_meta(ctx), vid))
    return Outcome("done", f"wrote {rel}")


def _transcript_published(ctx: Context, state: ReleaseState) -> Optional[Outcome]:
    """Done when the committed VTT and manifest entry exist for the Anchor guid (and match the run folder if it still exists)."""
    guid = state.facts.get("anchor_guid")
    if not guid:
        return None
    try:
        run_dir = config.latest_run_dir(ctx.episode)
    except config.ArtifactsBaseError:
        run_dir = None
    if transcripts.is_published(ctx.episode, ctx.repo, guid, run_dir):
        return Outcome("done", f"transcript {transcripts.transcript_url(ctx.episode)} is in the site folder",
                       facts=_transcript_facts(ctx))
    return None


def _transcript_facts(ctx: Context) -> dict:
    text = (ctx.repo / transcripts.site_paths(ctx.episode)[0]).read_bytes()
    return {"transcript_url": transcripts.transcript_url(ctx.episode),
            "transcript_sha256": hashlib.sha256(text).hexdigest()}


def publish_transcript(ctx: Context, state: ReleaseState, go: bool) -> Outcome:
    """Render the speaker-labeled VTT into the site folder and list it in the manifest the feed transform reads.

    Local repo files only; the deploy that commits and pushes them is the gated step.
    """
    guid = state.facts.get("anchor_guid")
    if not guid:
        return Outcome("failed", "publish_transcript: fact anchor_guid is missing (wait_anchor_feed records it); "
                                 f"rerun `{CMD} advance {ctx.episode} --only wait_anchor_feed`")
    deployed = state.status("site_deploy") == "done"
    if deployed and state.facts.get("transcript_backfill") != "1":
        # A run that started before this step existed: files written now would sit uncommitted and the feed
        # would not change until an unrelated deploy. Skipped unless the owner opts in (tests/test_release_transcript_step.py).
        return Outcome("done", "skipped: this run's site_deploy finished before publish_transcript existed, so no "
                               "transcript is published for it. To publish one anyway: "
                               f"`{CMD} set {ctx.episode} transcript_backfill=1`, then "
                               f"`{CMD} retry {ctx.episode} publish_transcript --force`, then "
                               f"`{CMD} retry {ctx.episode} site_deploy --force`")
    try:
        run_dir = config.latest_run_dir(ctx.episode)
    except config.ArtifactsBaseError as e:
        return Outcome("failed", f"publish_transcript: the artifacts folder is not safe to use: {e}")
    if run_dir is None:
        return Outcome("failed", f"publish_transcript: no transcribe run found for episode {ctx.episode}; "
                                 f"run `{CMD} advance {ctx.episode} --only transcribe`")
    try:
        status = transcripts.publish(ctx.episode, ctx.repo, run_dir, guid,
                                     ack=str(state.facts.get("transcript_flags_ack") or ""))
    except transcripts.TranscriptFlagged as e:
        return Outcome("blocked_on_user", f"publish_transcript: {e}; record it with "
                       f"`{CMD} set {ctx.episode} transcript_flags_ack={e.sha256}`",
                       fields={"needs": ["transcript_flags_ack"]})
    except transcripts.TranscriptError as e:
        return Outcome("failed", f"publish_transcript: {e}")
    redo = (f"; site_deploy is already done: redeploy with `{CMD} retry {ctx.episode} site_deploy --force`"
            if deployed else "")
    return Outcome("done", f"transcript {status}: {transcripts.transcript_url(ctx.episode)}{redo}",
                   facts=_transcript_facts(ctx))


def _site_paths(ctx: Context) -> list[str]:
    slug = yget(load_meta(ctx), "episode.guest.slug") or ""
    candidates = [pages.episode_page_path(ctx.episode), pages.guest_page_path(slug),  # PageError on a bad slug
                  *site_assets.site_image_paths(ctx.episode),  # the two images only, never the episode folder
                  *transcripts.site_paths(ctx.episode)]  # the VTT and the manifest the feed transform reads
    candidates += [p.relative_to(ctx.repo).as_posix()
                   for p in (ctx.repo / "hugosite" / "static" / "img" / "guest").glob(f"{slug}.*")]
    paths = [c for c in candidates if (ctx.repo / c).exists()]
    if not paths:
        raise RuntimeError("no site files exist for this episode (episode page, guest page, images); "
                           "refusing to commit with an empty path list")
    return paths


def _git(ctx: Context, *args: str, what: str, raw: bool = False) -> str:
    res = ctx.run(["git", *args])
    if res.rc != 0:
        raise RuntimeError(redact(f"{what} (`git {' '.join(args[:3])}` rc={res.rc}): {res.stderr.strip()[:300]}"))
    return res.stdout.rstrip("\n") if raw else res.stdout.strip()  # raw keeps the leading status column


def _site_changes(ctx: Context, paths: list[str]) -> dict[str, dict]:
    """{file: {size, sha256}} of exactly what a release commit of `paths` would contain (not .DS_Store)."""
    out = _git(ctx, "status", "--porcelain", "--untracked-files=all", "--", *paths,
               what="git status failed", raw=True)
    changes = {}
    for ln in out.splitlines():
        name = ln[3:]
        if not name or name.endswith(".DS_Store"):
            continue
        f = ctx.repo / name
        changes[name] = ({"size": f.stat().st_size, "sha256": hashlib.sha256(f.read_bytes()).hexdigest()}
                         if f.is_file() else {"size": 0, "sha256": "DELETED"})
    return changes


def _within(path: str, roots: list[str]) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def _deploy_done(ctx: Context, state: ReleaseState) -> Optional[Outcome]:
    if state.facts.get("amplify_job_id"):
        return Outcome("done", f"Amplify job {state.facts['amplify_job_id']} already triggered")
    return None


def _amplify_error(state: ReleaseState, e: amplify.AmplifyError, what: str, facts: dict) -> Outcome:
    """Transient AWS errors wait and retry; auth/binary errors and a run of errors fail loudly."""
    n = int(state.facts.get("amplify_errors", 0)) + 1
    if not e.transient or n >= MAX_CONSECUTIVE_ERRORS:
        raise e
    return Outcome("waiting", f"{what}: {e} (transient, attempt {n}/{MAX_CONSECUTIVE_ERRORS})",
                   facts={**facts, "amplify_errors": n}, next_check_in=60)


def _start_marker(ctx: Context, state: ReleaseState) -> None:
    """Record, before the first outside effect, that site_deploy started; this spends its go (as `_detached` does)."""
    st = state.step("site_deploy")
    if not st.get("pid"):
        st["pid"] = UNCONFIRMED
        state.facts["site_deploy_attempted_at"] = ctx.now().isoformat()
        state.save()
        state.revoke_go("site_deploy")


def _repo_lock(ctx: Context):
    """One git-writing release at a time on this machine (the repo is shared by every episode)."""
    return state_lock(private_dir(ctx.grants_dir or default_dir()) / "repo")


def _push_release(ctx: Context, state: ReleaseState, paths: list[str]) -> Optional[Outcome]:
    """Commit the site files and push them; sets pushed_sha. An Outcome means: stop here with it."""
    remote = f"origin/{amplify.BRANCH}"
    branch = _git(ctx, "rev-parse", "--abbrev-ref", "HEAD", what="git rev-parse failed")
    if branch != amplify.BRANCH:
        return Outcome("failed", f"git: on branch '{branch}', not '{amplify.BRANCH}'; the release only deploys "
                                 f"from {amplify.BRANCH}. Switch branch, then `{CMD} retry {ctx.episode} site_deploy`")
    # Fetch and compare BEFORE committing anything.
    _git(ctx, "fetch", "origin", amplify.BRANCH, what="git fetch failed")
    if int(_git(ctx, "rev-list", "--count", f"HEAD..{remote}", what="git rev-list failed") or 0):
        return Outcome("failed", f"git: local {amplify.BRANCH} is behind {remote}; reconcile by hand, "
                                 f"then `{CMD} retry {ctx.episode} site_deploy`")
    ahead = int(_git(ctx, "rev-list", "--count", f"{remote}..HEAD", what="git rev-list failed") or 0)
    if ahead > MAX_UNPUSHED_COMMITS:
        return Outcome("failed", f"git: {ahead} unpushed commits on {amplify.BRANCH}; the release only "
                                 "pushes its own commit. Push or reconcile the others yourself first")
    dirty = _git(ctx, "status", "--porcelain", "--untracked-files=all", "--", *paths,
                 what="git status failed", raw=True)
    bad = [ln[3:] for ln in dirty.splitlines() if FORBIDDEN_PATH.search(ln[3:])]
    if bad:
        return Outcome("failed", f"git: refusing to commit secret/state-looking files: {', '.join(bad)}")
    if dirty:
        _start_marker(ctx, state)
        _git(ctx, "add", "--", *paths, what="git add failed")
        _git(ctx, "commit", "-m", f"Episode {ctx.episode}: site content", "--", *paths, what="git commit failed")
        state.facts["release_commit_sha"] = _git(ctx, "rev-parse", "HEAD", what="git rev-parse failed")
        state.save()  # recorded at once: a crash before the push must not forget which commit is ours
    ahead = int(_git(ctx, "rev-list", "--count", f"{remote}..HEAD", what="git rev-list failed") or 0)
    head = _git(ctx, "rev-parse", "HEAD", what="git rev-parse failed")
    if ahead:
        if head != state.facts.get("release_commit_sha"):
            return Outcome("failed", f"git: HEAD {head[:7]} is not the commit this release made "
                                     f"({str(state.facts.get('release_commit_sha'))[:7]}); not pushing a commit "
                                     f"the release did not create. Push it yourself, then `{CMD} retry {ctx.episode} site_deploy`")
        changed = _git(ctx, "diff", "--no-renames", "--name-only", f"{remote}..HEAD", what="git diff failed").splitlines()
        outside = [c for c in changed if not _within(c, paths) or FORBIDDEN_PATH.search(c)]
        if outside:
            return Outcome("failed", f"git: the push would include files outside this release's site paths: "
                                     f"{', '.join(outside[:8])}; nothing was pushed")
        _start_marker(ctx, state)
        # Recorded BEFORE the push: if we crash mid-push, the next tick still applies the
        # auto-build grace window instead of starting a duplicate Amplify build.
        state.facts["pushed_at"] = ctx.now().isoformat()
        state.save()
        _git(ctx, "push", "origin", f"HEAD:{amplify.BRANCH}", what="git push failed")
    state.facts["pushed_sha"] = head  # kept even if the Amplify calls below fail
    state.save()
    return None


def _amplify_target() -> str:
    return (f"Amplify app {amplify.APP_ID} region {amplify.REGION} profile {amplify.profile()} "
            f"branch {amplify.BRANCH}")


def _page_will_change(ctx: Context, state: ReleaseState) -> None:
    """Deploying before the episode page has its YouTube id would ship a page that changes again."""
    if not state.facts.get("youtube_id"):
        raise NotReadyToApprove("the YouTube video id is not recorded, so the episode page is still to change")
    page = ctx.repo / pages.episode_page_path(ctx.episode)
    if page.exists() and '\nyoutube = ""\n' in page.read_text():
        raise NotReadyToApprove(f"{pages.episode_page_path(ctx.episode)} still has an empty youtube id")


def site_deploy(ctx: Context, state: ReleaseState, go: bool) -> Outcome:
    paths = _site_paths(ctx)
    if not go:
        _page_will_change(ctx, state)
        changes = _site_changes(ctx, paths)
        listed = "; ".join(f"{n} | {c['size']} B | {c['sha256'][:8]}" for n, c in sorted(changes.items())) \
            or "nothing new (already committed)"
        return Outcome("blocked_on_user", f"commit {len(changes)} file(s): {listed}; "
                                          f"git push origin HEAD:{amplify.BRANCH}; adopt or start a build on "
                                          f"{_amplify_target()}")
    if not state.facts.get("anchor_ready_at"):
        return Outcome("failed", "site_deploy: the time the Anchor feed got the episode is not recorded "
                                 "(wait_anchor_feed was marked done by hand). Check that the Anchor feed has the "
                                 f"episode, then `{CMD} retry {ctx.episode} wait_anchor_feed --force` so it records "
                                 "the time and guid, and run again")
    facts: dict[str, object] = {}
    if not state.facts.get("pushed_sha"):
        try:
            with _repo_lock(ctx):  # the git commands below run one release at a time, whatever the episode
                early = _push_release(ctx, state, paths)
        except StateBusy:
            return Outcome("waiting", "another release is using the git repo right now; trying again shortly",
                           next_check_in=60)
        if early:
            return early
        facts["pushed_sha"] = state.facts["pushed_sha"]
    merged = {**state.facts, **facts}
    pushed_at = merged.get("pushed_at")
    try:
        jobs = amplify.list_jobs(ctx)
    except amplify.AmplifyError as e:
        return _amplify_error(state, e, "Amplify list-jobs", facts)
    decision = amplify.decide_trigger(
        jobs, head_sha=merged["pushed_sha"],
        pushed_at=parse_when(pushed_at) if pushed_at else None,
        anchor_ready_at=parse_when(merged["anchor_ready_at"]), now=ctx.now(),
        excluded=set(merged.get("amplify_excluded_jobs") or ()))
    facts["amplify_errors"] = 0
    if decision.action == "wait":
        return Outcome("waiting", "pushed; waiting for the Amplify auto-build to appear", facts, next_check_in=60)
    if decision.action == "start":
        _start_marker(ctx, state)
        try:
            job = amplify.start_job(ctx)
        except amplify.AmplifyError as e:  # never retried blindly: it may have started
            raise amplify.AmplifyError(f"{e}; check the Amplify console before `{CMD} retry "
                                       f"{ctx.episode} site_deploy`") from None
        started = parse_when(job["startTime"]).isoformat() if job.get("startTime") else ctx.now().isoformat()
        decision = amplify.Trigger("adopt", str(job["jobId"]), started)
        how = "started"
    else:
        how = "adopted"
    facts.update(amplify_job_id=decision.job_id,
                 amplify_job_started_at=parse_when(decision.started_at).isoformat())
    return Outcome("done", f"{how} Amplify job {decision.job_id}", facts)


def wait_amplify_build(ctx: Context, state: ReleaseState, go: bool) -> Outcome:
    job_id = state.facts["amplify_job_id"]
    try:
        job = amplify.get_job(ctx, job_id)
    except amplify.AmplifyError as e:
        return _amplify_error(state, e, f"Amplify get-job {job_id}", {})
    status = job["status"]
    reset = {"amplify_errors": 0}
    if status == "SUCCEED":
        ended = parse_when(job["endTime"]).isoformat() if job.get("endTime") else ctx.now().isoformat()
        return Outcome("done", f"Amplify job {job_id} succeeded", facts={**reset, "amplify_job_ended_at": ended})
    if status in ("FAILED", "CANCELLED"):
        return Outcome("failed", f"Amplify build: job {job_id} {status}; {amplify.console_url(job_id)}; fix the cause, "
                                 f"then `python3 -m scripts.podcast_lib.release retry {ctx.episode} site_deploy --force` for a new build",
                       facts=reset)
    return Outcome("waiting", f"Amplify job {job_id} is {status}", facts=reset)


def _local_transform(ctx: Context, anchor_xml: str) -> Optional[str]:
    """The XSL run locally over the Anchor feed; None when the comparison is not possible.

    None (tool missing, timed out, hostile input, or a failure that is not the stylesheet's)
    keeps a stale live feed from being blamed on the XSL. Only a stylesheet error
    (xsltproc exit 4, 5 or 10) comes back as "" so the verification can name xsltproc.
    """
    if re.search(r"<!(DOCTYPE|ENTITY)", anchor_xml, re.I):
        return None
    d = private_dir(ctx.log_dir)
    src = d / "anchor_rss.xml"
    fd = open_private(src, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    with os.fdopen(fd, "w") as f:
        f.write(anchor_xml)
    # --nonet: the stylesheet must never fetch anything. (--noout is not used: it would discard
    # the output this comparison needs.)
    res = ctx.run(["xsltproc", "--nonet", str(ctx.repo / "hugosite" / "anchor-podtrac-rss-transform.xsl"),
                   str(src)])
    if res.rc == 0:
        return res.stdout
    # Checked against xsltproc 10135: 4 = stylesheet does not parse, 10 = it failed while running (a bad
    # XPath, xsl:message terminate); 5 is the documented "error in stylesheet" (not reproduced here).
    # 6 = the DOCUMENT is malformed: not the stylesheet's fault.
    return "" if res.rc in (4, 5, 10) else None


def verify_podtrac_feed(ctx: Context, state: ReleaseState, go: bool) -> Outcome:
    a_status, anchor_xml = ctx.http_get(feed.ANCHOR_RSS_URL)
    p_status, pod_xml = ctx.http_get(f"{feed.PODTRAC_RSS_URL}?release={int(ctx.now().timestamp())}")
    c_status, canon_xml = ctx.http_get(feed.PODTRAC_RSS_URL)  # what podcast apps actually fetch
    statuses = f"HTTP anchor={a_status} podtrac={p_status} canonical={c_status}"
    f = state.facts
    if not (a_status == p_status == c_status == 200):
        n = int(f.get("verify_http_errors", 0)) + 1
        if n >= MAX_CONSECUTIVE_ERRORS:
            return Outcome("failed", f"Podtrac feed: could not read the feeds {n} times in a row ({statuses})")
        return Outcome("waiting", f"cannot read a feed right now ({statuses}); attempt {n}/{MAX_CONSECUTIVE_ERRORS}",
                       facts={"verify_http_errors": n}, next_check_in=120)
    try:  # every transcript committed in the manifest must be on the live feed, not only the new episode's
        listed = {e["guid"]: f"{transcripts.URL_BASE}/{e['file']}" for e in transcripts.read_manifest(ctx.repo)}
    except transcripts.TranscriptError as e:
        return Outcome("failed", f"verify_podtrac_feed: the transcript manifest cannot be read: {e}")
    local = _local_transform(ctx, anchor_xml)
    base = f.get("baseline_guids")
    common = dict(
        anchor_xml=anchor_xml, episode=ctx.episode, baseline_count=f["baseline_item_count"],
        guest_name=_guest_name(ctx) if base is not None else None, baseline_guids=base,
        spotify_published=state.status("spotify_publish") == "done", local_transform_xml=local,
        build_started_at=parse_when(f["amplify_job_started_at"]) if f.get("amplify_job_started_at") else None,
        anchor_ready_at=parse_when(f["anchor_ready_at"]) if f.get("anchor_ready_at") else None,
        expect_transcript_url=f.get("transcript_url"), expect_transcripts=listed)
    fresh = feed.verify_podtrac(podtrac_xml=pod_xml, **common)
    v = fresh if not fresh.ok else feed.verify_podtrac(podtrac_xml=canon_xml, **common)
    if v.ok and f.get("transcript_url"):  # the tag is live; the file it points at must be served too
        t_status, _ = ctx.http_get(f["transcript_url"])
        if t_status != 200:
            v = feed.Verification(False, feed.BrokenLink.AMPLIFY_BUILD,
                                  f"Amplify build: {f['transcript_url']} answers HTTP {t_status}, not 200 "
                                  "(file not deployed or CloudFront cache)")
    if v.ok:
        return Outcome("done", v.message, facts={"verify_http_errors": 0})
    ended = f.get("amplify_job_ended_at")
    if ended and ctx.now() - parse_when(ended) < timedelta(seconds=PODTRAC_GRACE_S):
        return Outcome("waiting", f"not yet ({v.message}); re-checking while CloudFront settles ({statuses})",
                       facts={"verify_http_errors": 0}, next_check_in=120)
    return Outcome("failed", v.message + ("" if not fresh.ok else
                   " (the cache-busted URL is fine; the canonical URL is still stale: CloudFront cache)"))


ENDS = 1024 * 1024  # a big file is fingerprinted by size + mtime + sha256 of its first and last 1 MB


def _fingerprint(path: Path) -> str:
    """Size, mtime and content hash of a file; for one over 2 MB only its first and last 1 MB are read.

    Interim measure for the video: a change in the middle of a big file that keeps its size AND its
    mtime goes unnoticed. The durable fix is for the child to re-verify an --expect-digest (see the plan).
    """
    try:
        st = path.stat()
    except OSError:
        return "missing"
    h = hashlib.sha256()
    with path.open("rb") as f:
        if st.st_size <= 2 * ENDS:
            h.update(f.read())
        else:
            h.update(f.read(ENDS))
            f.seek(-ENDS, os.SEEK_END)
            h.update(f.read(ENDS))
    return f"{st.st_size}:{st.st_mtime_ns}:{h.hexdigest()}"


def _media_inputs(ctx: Context, state: ReleaseState) -> dict:
    """Everything a publish child reads from the metadata YAML and from disk, whole, not field by field."""
    meta = load_meta(ctx)
    d = _gen_dir(ctx)
    video = state.facts.get("master_video")
    return {
        "yaml.episode": meta.get("episode"), "yaml.chapters": meta.get("chapters"),
        "yaml.templates": meta.get("templates"), "yaml.links": (meta.get("episode") or {}).get("links"),
        "file.thumbnail": _fingerprint(render_names.blue_thumbnail(d)),
        "file.cover_d2": _fingerprint(render_names.blue_cover(d)),
        "file.cover_w1": _fingerprint(d / "w1" / "podcast-cover-3000x3000.png"),
        "file.video": _fingerprint(Path(video)) if video else "none",
    }


def _youtube_inputs(ctx: Context, state: ReleaseState) -> dict:
    f = state.facts
    when = f.get("youtube_publish_at")
    root = _video_root_for(ctx, state)  # bound into the approval only when it is passed: in-repo digests are unchanged
    return {**_media_inputs(ctx, state),
            **{k: f.get(k) for k in ("youtube_visibility", "youtube_publish_at", "master_video")},
            "youtube_channel": youtube_studio.configured_channel(),
            "youtube_publish_instant": _instant(when) if when else None,
            **({"youtube_video_root": root} if root else {})}


def _spotify_inputs(ctx: Context, state: ReleaseState) -> dict:
    f = state.facts
    return {**_media_inputs(ctx, state),
            # the description is the YouTube one: bind what it is rendered from beyond yaml.episode / chapters
            "yaml.youtube": load_meta(ctx).get("youtube"),
            "defaults.youtube_description": episode_schema.load_defaults().get("youtube_description"),
            **{k: f.get(k) for k in ("publish_at", "show_notes_confirmed", "master_video")}}


def _deploy_inputs(ctx: Context, state: ReleaseState) -> dict:
    """The files a release commit would contain (not everything under the site paths), and where it goes."""
    _page_will_change(ctx, state)
    return {**_media_inputs(ctx, state), "files": _site_changes(ctx, _site_paths(ctx)),
            "amplify": {"branch": amplify.BRANCH, "app": amplify.APP_ID, "region": amplify.REGION,
                        "profile": amplify.profile()}}


def build_steps() -> list[Step]:
    P, E, S = "prepare-content", "publish-episode", "publish-site"
    return [
        Step("transcribe", P, transcribe, probe=_transcript_done, timeout_s=8 * 3600, link="transcribe"),
        Step("clips", P, _pending("sib-clips", "this step completes by itself once the metadata YAML has clips"),
             probe=_clips_done),
        Step("social_drafts", P, _pending("sib-social-drafts", "then `python3 -m scripts.podcast_lib.release mark N social_drafts`")),
        Step("thumbnails", P, thumbnails, probe=_thumbs_done, timeout_s=3600, poll_s=60, link="thumbnails"),
        Step("guest_page", P, guest_page, probe=_guest_page_done, link="guest page"),
        Step("youtube_publish", E, youtube_publish, deps=("thumbnails",), external=True, probe=_youtube_done,
             timeout_s=3 * 3600, poll_s=120, link="YouTube publish (YouTube Studio)",
             approval=_youtube_inputs),
        Step("youtube_wait_public", E, youtube_wait_public, deps=("youtube_publish",), timeout_s=6 * 3600,
             link="YouTube",
             not_before=lambda st: (None if st.facts.get("youtube_publish_at") in (None, "", "now")
                                    else st.facts["youtube_publish_at"])),
        Step("spotify_publish", E, spotify_publish, deps=("thumbnails",), external=True, probe=_spotify_done,
             timeout_s=2 * 3600, poll_s=120, link="Spotify publish",
             approval=_spotify_inputs),
        Step("wait_anchor_feed", E, wait_anchor_feed, deps=("spotify_publish",), timeout_s=24 * 3600,
             link="Anchor feed", not_before=lambda st: st.facts.get("publish_at")),
        Step("publish_site_assets", S, publish_site_assets, deps=("thumbnails",), probe=_assets_done,
             link="site images"),
        Step("episode_page", S, episode_page, deps=("guest_page", "youtube_wait_public"), link="episode page"),
        Step("publish_transcript", S, publish_transcript, deps=("transcribe", "wait_anchor_feed"),
             probe=_transcript_published, link="transcript"),
        Step("site_deploy", S, site_deploy,
             deps=("episode_page", "wait_anchor_feed", "publish_site_assets", "publish_transcript"),
             external=True,
             probe=_deploy_done, timeout_s=1800, poll_s=60, link="Amplify trigger",
             approval=_deploy_inputs),
        Step("wait_amplify_build", S, wait_amplify_build, deps=("site_deploy",), timeout_s=45 * 60, poll_s=120,
             link="Amplify build"),
        Step("verify_podtrac_feed", S, verify_podtrac_feed, deps=("wait_amplify_build",), poll_s=120,
             link="Podtrac feed"),
        # Last, and depended on by nothing: a Drive problem is reported, never a reason to hold a publish or deploy.
        Step("sync_assets", S, sync_assets, deps=("thumbnails", "publish_site_assets"), probe=_sync_done,
             timeout_s=3600, poll_s=300, link="sync-assets"),
    ]
