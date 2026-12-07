"""`podcast publish-episode-youtube EPISODE` — upload the episode video to YouTube Studio.

Browser automation (scripts/podcast_lib/youtube_studio.py), not an API.

Dry run is the default: it prints what would be uploaded and opens no browser.
The real upload needs `--upload`. It is refused (exit 2) when the episode already
has a YouTube id (episode.links.youtube_full or the Hugo `youtube` field). A public
or scheduled upload also needs a person at a terminal, unless the release engine
started this command for its one approved go.

Times: `--publish-at` without an offset is America/New_York, the show's zone, and
the browser runs in that zone. The plan prints the instant in Eastern and UTC.

The saved video is read back on its Studio edit page (title, description,
visibility or schedule, thumbnail) before its id is accepted. A public video
that publishes now is also checked with oEmbed. Only then is the id written to
`episode.links.youtube_full` in the metadata YAML and to the Hugo episode page.
A failed check records nothing and prints the id, so the upload is not lost.

One-time setup: `python3 -m scripts.podcast_lib.youtube_studio login`
(sign in by hand in the window that opens). `check-login` reports whether it
has been done.

Exit codes: 0 ok or dry run; 1 failed (the step and a snapshot folder under
~/.config/sib-youtube/snapshots/ are printed); 2 bad arguments, a refused plan,
or a human gate; 75 not signed in (run `login`); 76 channel not chosen (set
SIB_YOUTUBE_CHANNEL).
"""
from __future__ import annotations

import os
import traceback
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import typer
import yaml

from scripts.podcast_lib import config, human_gate, outbound, youtube_studio
from scripts.podcast_lib.episode_schema import load_defaults, youtube_settings
from scripts.podcast_lib.publish_handoff import publish_handoff, show_time
from scripts.podcast_lib.release import pages
from scripts.podcast_lib.release.redact import redact
from scripts.podcast_lib.yaml_io import atomic_write_text, update_yaml

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
PUBLIC_WAIT_S = 600
PUBLIC_POLL_S = 30


class RecordError(Exception):
    """The verified id cannot be recorded without overwriting something. Nothing was written."""


def _find_master_video(episode_num: int) -> Path:
    ep_dir = REPO_ROOT / "episodes" / f"Episode{episode_num:02d}"
    if not ep_dir.exists():
        raise FileNotFoundError(f"Episode dir not found: {ep_dir}")
    matches = [
        p for p in ep_dir.iterdir()
        if p.is_file()
        and re.search(r"final", p.name, re.IGNORECASE)
        and p.suffix.lower() == ".mp4"
        and "audio" not in p.name.lower()
    ]
    if not matches:
        raise FileNotFoundError(
            f"No master video matching '*Final*.mp4' in {ep_dir} "
            "(audio-only variants excluded). Pass --video PATH."
        )
    if len(matches) > 1:
        raise FileNotFoundError(
            f"Multiple candidate videos in {ep_dir}: "
            f"{[p.name for p in matches]}. Pass --video PATH."
        )
    return matches[0]


def _metadata_path(episode_num: int) -> Path:
    return REPO_ROOT / "episodes" / f"Episode{episode_num:02d}" / f"SIB_E{episode_num:02d}_metadata.yaml"


def _load_metadata(episode_num: int) -> dict:
    p = _metadata_path(episode_num)
    if not p.exists():
        raise FileNotFoundError(f"Metadata YAML not found: {p}")
    with p.open() as f:
        return yaml.safe_load(f)


def _default_thumbnail(episode_num: int) -> Path:
    return config.generated_dir(episode_num, REPO_ROOT) / "d1" / "thumbnail-youtube-1920x1080.png"


def _build_description(meta: dict) -> str:
    """YouTube description = long_description + chapters + links + footer."""
    ep = meta["episode"]
    parts: list[str] = []
    if ep.get("long_description"):
        parts.append(ep["long_description"].strip())
    chapters = meta.get("chapters") or []
    if chapters:
        parts.append("Chapters:")
        for c in chapters:
            parts.append(f"{c['timestamp']} - {c['title']}")
    links = ep.get("links_mentioned") or []
    if links:
        parts.append("Links mentioned:")
        parts.extend(links)
    footer = (meta.get("templates") or {}).get("footer", "").strip()
    if footer:
        parts.append(footer)
    return "\n\n".join(parts)


def _build_tags(meta: dict) -> list[str]:
    """Show-wide tags plus the episode topics. Printed in the plan; the Studio flow does not set them yet."""
    base = ["software in blue", "tech sales", "presales", "solution architecture"]
    topics = meta["episode"].get("topics") or []
    return base + [str(t) for t in topics]


def _studio_language(meta: dict) -> Optional[str]:
    """The language tag for Studio's "Title and description language", or None. Total: it never raises and never
    guesses. The handoff block is advisory, so a settings problem must not stop an upload; the tag then comes from
    the episode's own `youtube.language`, else the show default in episodes/_defaults.yaml. If neither yields one,
    the result is None (the Studio step is skipped) and stderr says to set it by hand."""
    try:
        return youtube_settings(meta).language
    except Exception as e:
        problem = e
    own = meta.get("youtube") if isinstance(meta, dict) else None
    tag = own.get("language") if isinstance(own, dict) else None
    source = "the episode's youtube.language"
    if not (isinstance(tag, str) and tag):
        try:
            tag = load_defaults()["youtube"]["language"]
            if not (isinstance(tag, str) and tag):
                raise ValueError("episodes/_defaults.yaml has no youtube.language")
            source = "the show default"
        except Exception as e:
            reason = " ".join(redact(f"{type(e).__name__}: {e}").split())[:200]
            typer.echo(f"language NOT set: {reason}; set Title and description language by hand", err=True)
            return None
    reason = " ".join(redact(f"{type(problem).__name__}: {problem}").split())[:120]
    typer.echo(f"note: youtube settings did not resolve ({reason}); the Studio language is {tag} from {source}",
               err=True)
    return tag


def build_spec(episode: int, video: Optional[Path], thumbnail: Optional[Path], publish_at: Optional[str],
               visibility: str, video_root: Optional[Path] = None) -> youtube_studio.UploadSpec:
    """Everything the upload needs, from the metadata YAML and the arguments. Raises SpecError for a bad plan."""
    meta = _load_metadata(episode)
    spec = youtube_studio.UploadSpec(
        episode=episode,
        video=video or _find_master_video(episode),
        thumbnail=thumbnail or _default_thumbnail(episode),
        title=meta["episode"]["hugo_title"],
        description=_build_description(meta),
        visibility=visibility,
        publish_at=youtube_studio.parse_publish_at(publish_at) if publish_at else None,
        channel=youtube_studio.channel_from_env(),
        video_root=video_root,
        language=_studio_language(meta),
    )
    youtube_studio.validate(spec)
    return spec


def _instant_text(when: Optional[datetime]) -> str:
    if when is None:
        return "now"
    return f"{when:%Y-%m-%d %H:%M %Z} ({when.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC)"


def print_plan(spec: youtube_studio.UploadSpec) -> None:
    meta = _load_metadata(spec.episode)
    channel = spec.channel or ("not set: the account's default channel (set SIB_YOUTUBE_CHANNEL if the "
                               "account has several)")
    typer.echo("YouTube upload plan (dry run: no browser opened, nothing uploaded)")
    typer.echo(f"  title:       {spec.title}")
    typer.echo(f"  visibility:  {spec.visibility}")
    typer.echo(f"  publish at:  {_instant_text(spec.publish_at)}")
    typer.echo(f"  video:       {spec.video} ({spec.video.stat().st_size:,} bytes)")
    if spec.video_root is not None:
        typer.echo(f"  video root:  {spec.video_root}")
    typer.echo(f"  thumbnail:   {spec.thumbnail} ({spec.thumbnail.stat().st_size:,} bytes)")
    typer.echo(f"  channel:     {channel}")
    typer.echo(f"  chapters:    {len(meta.get('chapters') or [])}")
    typer.echo(f"  tags:        {', '.join(_build_tags(meta))}  (NOT applied: the Studio upload does not set tags yet)")
    typer.echo(f"  profile:     {youtube_studio.PROFILE_DIR}")
    typer.echo(f"  description ({len(spec.description)} chars):")
    typer.echo(spec.description)


def already_published(repo: Path, episode: int) -> Optional[str]:
    """Why an upload must be refused because the episode already has a YouTube id, or None."""
    existing = (((_load_metadata(episode).get("episode") or {}).get("links")) or {}).get("youtube_full")
    if existing:
        return f"episode.links.youtube_full is already {existing}"
    page = repo / pages.episode_page_path(episode)
    if page.exists():
        m = re.search(r'^youtube\s*=\s*"([^"]*)"', page.read_text(), re.MULTILINE)
        if m and m.group(1):
            return f"the Hugo page already has youtube = {m.group(1)!r}"
    return None


def _oembed_status(video_id: str) -> int:
    """HTTP status of YouTube's oEmbed for the watch URL; 599 when the network itself fails."""
    query = urllib.parse.urlencode({"format": "json", "url": f"https://www.youtube.com/watch?v={video_id}"})
    req = urllib.request.Request(f"https://www.youtube.com/oembed?{query}",
                                 headers={"User-Agent": "sib-youtube-publish/1"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, TimeoutError, OSError):
        return 599


def wait_public(video_id: str, *, timeout_s: int = PUBLIC_WAIT_S, interval_s: int = PUBLIC_POLL_S,
                status: Callable[[str], int] = _oembed_status,
                sleep: Callable[[float], None] = time.sleep,
                clock: Callable[[], float] = time.monotonic) -> bool:
    """True once oEmbed answers 200 for the video (it is public). Bounded; prints a line per poll."""
    deadline = clock() + timeout_s
    while True:
        code = status(video_id)
        if code == 200:
            return True
        if clock() >= deadline:
            typer.echo(f"oEmbed still answers {code} for {video_id} after {timeout_s}s", err=True)
            return False
        typer.echo(f"oEmbed answers {code} for {video_id}; waiting {interval_s}s")
        sleep(interval_s)


def record_video(repo: Path, episode: int, video_id: str) -> list[Path]:
    """Write the verified id to episode.links.youtube_full and the Hugo page. Refuses to overwrite another id.

    Everything is checked before anything is written, so a refusal changes nothing.
    """
    url = f"https://youtu.be/{video_id}"
    meta_path = _metadata_path(episode)
    page_path = repo / pages.episode_page_path(episode)
    page_text: Optional[str] = None
    if page_path.exists():
        page_text = page_path.read_text()
        if f'youtube = "{video_id}"' in page_text:
            page_text = None  # already there
        elif '\nyoutube = ""\n' in page_text:
            page_text = page_text.replace('\nyoutube = ""\n', f'\nyoutube = "{video_id}"\n', 1)
        else:
            raise RecordError(f"{page_path.relative_to(repo)} has a different youtube id; not overwriting it")

    def set_link(meta: dict) -> bool:
        ep = meta.setdefault("episode", {})
        links = ep.get("links") or {}
        current = links.get("youtube_full")
        if current and current != url:
            raise RecordError(f"episode.links.youtube_full is {current!r}; not overwriting it with {url}")
        if current == url:
            return False
        links["youtube_full"] = url
        ep["links"] = links
        return True

    changed: list[Path] = []
    if update_yaml(meta_path, set_link):
        changed.append(meta_path)
    if page_text is not None:
        atomic_write_text(page_path, page_text)
        changed.append(page_path)
    return changed


def _recorded_in(meta: dict, video_id: str) -> bool:
    """True when the metadata's episode.links.youtube_full names this video (what record_video writes)."""
    links = (meta.get("episode") or {}).get("links") or {}
    return str(links.get("youtube_full") or "") in (f"https://youtu.be/{video_id}", video_id)


def _advisory(e: BaseException, state: str) -> str:
    """One stderr line: the reason (redacted, single line, at most 200 characters) and where it was raised."""
    frames = traceback.extract_tb(e.__traceback__)
    where = f"{Path(frames[-1].filename).name}:{frames[-1].name}" if frames else "unknown location"
    reason = " ".join(redact(f"{type(e).__name__}: {e}").split())[:200]
    return (f"handoff block not printed ({reason} at {where}); the video id above is {state}. "
            "Check the metadata before you click anything in Studio.")


def _print_handoff(episode: int, video_id: str, visibility: str, *, title: str, thumbnail: Path,
                   description: str, language_set: bool = True) -> None:
    """The DRAFT READY block. It is advisory: it runs after the id is settled, and any failure is one stderr line.
    It never changes the exit code and never hides the id. Whether the id is recorded is read from the metadata."""
    recorded: Optional[bool] = None  # None: the metadata could not be read, so it is not known
    try:
        meta = _load_metadata(episode)
        recorded = _recorded_in(meta, video_id)
        settings = youtube_settings(meta)
        try:
            channel = youtube_studio.configured_channel()
        except youtube_studio.SpecError:
            channel = None
        text = publish_handoff(meta, video_id, visibility, settings=settings, channel=channel, title=title,
                               thumbnail=thumbnail, description=description, recorded=recorded,
                               language_set=language_set,
                               now=datetime.now(timezone.utc))
    except Exception as e:  # advisory: every failure is said, none is raised
        state = {True: "recorded", False: "not recorded", None: "not checkable (the metadata did not load)"}[recorded]
        typer.echo(_advisory(e, state), err=True)
        return
    typer.echo(text)


def print_resume_plan(spec: youtube_studio.ResumeSpec) -> None:
    typer.echo("YouTube RESUME plan: RESUME existing draft (no upload). No file is chosen and nothing is uploaded.")
    typer.echo(f"  video:       {spec.video_id}  ({youtube_studio.STUDIO_URL}/video/{spec.video_id}/edit)")
    typer.echo(f"  title:       {spec.title}")
    typer.echo(f"  description: first 300 of {len(spec.description)} characters:")
    typer.echo(spec.description[:300])
    typer.echo(f"  thumbnail:   {spec.thumbnail}")
    typer.echo(f"  visibility:  {spec.visibility}")
    typer.echo(f"  publish at:  {_instant_text(spec.publish_at)}")
    typer.echo(f"  channel:     {spec.channel or 'not set (SIB_YOUTUBE_CHANNEL is required for resume)'}")


def _resume(episode: int, video_id: str, video: Optional[Path], video_root: Optional[Path], thumbnail: Optional[Path],
            publish_at: Optional[str], visibility: str, upload: bool, dry_run: bool, headed: bool) -> None:
    """--resume-video-id: finish an existing draft. Never uploads; a published or scheduled result needs the gate."""
    if video is not None or video_root is not None or upload:
        typer.echo("refused: --resume-video-id uploads nothing; do not combine it with --video, --video-root or "
                   "--upload", err=True)
        raise typer.Exit(2)
    if youtube_studio.RELEASE_CHILD_ENV in os.environ:
        typer.echo("refused: resume is for a person at the terminal, not the release engine", err=True)
        raise typer.Exit(2)
    try:
        youtube_studio.check_resume_id(video_id)
        meta = _load_metadata(episode)
        spec = youtube_studio.ResumeSpec(
            video_id=video_id, episode=episode, thumbnail=thumbnail or _default_thumbnail(episode),
            title=meta["episode"]["hugo_title"], description=_build_description(meta), visibility=visibility,
            publish_at=youtube_studio.parse_publish_at(publish_at) if publish_at else None,
            channel=youtube_studio.channel_from_env(), language=_studio_language(meta))
        youtube_studio.validate_resume(spec)
    except (FileNotFoundError, ValueError, youtube_studio.SpecError) as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(2)
    print_resume_plan(spec)
    if dry_run:
        typer.echo("dry run: nothing was opened or changed. Remove --dry-run to finish the draft.")
        raise typer.Exit(0)

    existing = already_published(REPO_ROOT, episode)
    if existing and video_id not in existing:
        typer.echo(f"refused: {existing}. Not finishing a second video.", err=True)
        raise typer.Exit(2)
    if spec.visibility != "private" or spec.publish_at is not None:
        try:  # the same gate as the upload: a person at a terminal, or the engine's child (never resume)
            outbound.require_engine_or_human("finishing a YouTube draft as public or scheduled", episode=episode,
                                             scope=outbound.YOUTUBE_PUBLISH_SCOPE)
        except human_gate.HumanGateError as e:
            typer.echo(f"refused: {e}", err=True)
            raise typer.Exit(2)

    headed = youtube_studio.resolve_headed(headed)  # the same rule as the upload: the option, else SIB_YOUTUBE_HEADED=1
    typer.echo(f"resuming the existing draft {video_id} (no upload) ...")
    try:
        youtube_studio.resume_draft(spec, headed=headed)
    except youtube_studio.NotSignedIn as e:
        typer.echo(redact(f"not signed in: {e}. Run: {youtube_studio.LOGIN_COMMAND}"), err=True)
        raise typer.Exit(youtube_studio.EXIT_NOT_SIGNED_IN)
    except youtube_studio.ChannelChoice as e:
        typer.echo(redact(str(e)), err=True)
        raise typer.Exit(youtube_studio.EXIT_CHANNEL_CHOICE)
    except youtube_studio.StudioError as e:
        typer.echo(str(e), err=True)
        typer.echo("nothing recorded. The draft may be partly edited: check YouTube Studio before retrying.", err=True)
        raise typer.Exit(1)

    if spec.visibility == "public" and spec.publish_at is None and not wait_public(video_id):
        typer.echo(f"NOT verified (oEmbed did not answer 200). Video {video_id} exists; nothing recorded. "
                   f"Check {youtube_studio.STUDIO_URL}/video/{video_id}/edit", err=True)
        raise typer.Exit(1)
    if spec.visibility != "public" and spec.publish_at is None:  # private or unlisted: saved, nothing recorded
        typer.echo(f"saved and read back as {spec.visibility}; nothing recorded (the id is recorded only when the "
                   "result is public or scheduled)")
        if spec.visibility == "private":
            _print_handoff(episode, video_id, "private", title=spec.title, thumbnail=spec.thumbnail,
                           description=spec.description, language_set=spec.language is not None)
        return
    try:
        changed = record_video(REPO_ROOT, episode, video_id)
    except RecordError as e:
        typer.echo(f"verified but NOT recorded: {e}. Video id: {video_id}", err=True)
        raise typer.Exit(1)
    typer.echo(f"recorded {video_id}")
    for path in changed:
        typer.echo(f"  wrote {path.relative_to(REPO_ROOT)}")


def run(
    episode: int = typer.Argument(..., help="Episode number, e.g. 45"),
    video: Path = typer.Option(None, help="Master video (.mp4, under episodes/). Default: the episode's *Final*.mp4."),
    video_root: Path = typer.Option(
        None, "--video-root",
        help="One extra folder the --video may come from (absolute, owned by you, at least 3 levels deep). "
             "A .mp4 or .mov with Final in its name. Default: $SIB_VIDEO_ROOT, else none.",
    ),
    thumbnail: Path = typer.Option(None, help="Thumbnail (.png or .jpg, 2 MB max). Default: the d1 YouTube thumbnail."),
    publish_at: str = typer.Option(
        None, "--publish-at",
        help="Schedule the public video (ISO, e.g. 2026-12-08T07:00). Without an offset it is America/New_York "
             "(the show's zone; the browser runs there too). Needs --visibility public.",
    ),
    visibility: str = typer.Option("private", help="public | unlisted | private (default private)."),
    upload: bool = typer.Option(False, "--upload", help="Really upload. Without it this is a dry run."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the plan (this is already the default)."),
    resume_video_id: Optional[str] = typer.Option(
        None, "--resume-video-id",
        help="Finish an EXISTING draft with this id (the 11 characters in its Studio URL). It must show as Draft in "
             "the channel's Content list (exactly one row; the title and description are not evidence). Uploads "
             "nothing: no --video, --video-root or --upload with it. Private: fill and save only, nothing recorded. "
             "Unlisted, public or scheduled: needs a person at a terminal; only public or scheduled, once verified, "
             "is recorded.",
    ),
    headed: bool = typer.Option(
        False, "--headed",
        help="Show the browser window during the upload, so you can watch it. Same steps and checks; do not click "
             "in the window. Default: headless. Or set SIB_YOUTUBE_HEADED=1.",
    ),
) -> None:
    if resume_video_id is not None:
        _resume(episode, resume_video_id, video, video_root, thumbnail, publish_at, visibility, upload, dry_run,
                headed)
        return
    if upload and dry_run:
        typer.echo("--upload and --dry-run cannot be combined", err=True)
        raise typer.Exit(2)
    root = str(video_root) if video_root is not None else youtube_studio.video_root_from_env()
    try:
        spec = build_spec(episode, video, thumbnail, publish_at, visibility, Path(root) if root else None)
    except (FileNotFoundError, ValueError, youtube_studio.SpecError) as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(2)

    print_plan(spec)
    if not upload:
        typer.echo("dry run: nothing was opened or uploaded. Add --upload to upload.")
        raise typer.Exit(0)

    existing = already_published(REPO_ROOT, episode)
    if existing:
        typer.echo(f"refused: {existing}. Not uploading a second copy.", err=True)
        raise typer.Exit(2)

    if spec.visibility != "private" or spec.publish_at is not None:
        try:  # a person at a terminal, or the engine's child holding the live token recorded for this start
            outbound.require_engine_or_human("uploading a public or scheduled YouTube video", episode=episode,
                                             scope=outbound.YOUTUBE_PUBLISH_SCOPE)
        except human_gate.HumanGateError as e:
            typer.echo(f"refused: {e}", err=True)
            raise typer.Exit(2)

    headed = youtube_studio.resolve_headed(headed)
    if headed and youtube_studio.RELEASE_CHILD_ENV in os.environ:  # the engine runs unattended: never a window
        typer.echo("headed mode is ignored for a release-engine run (it runs unattended)", err=True)
        headed = False
    typer.echo("uploading to YouTube Studio ...")
    try:
        result = youtube_studio.upload_video(spec, headed=headed)
    except youtube_studio.NotSignedIn as e:
        typer.echo(redact(f"not signed in: {e}. Run: {youtube_studio.LOGIN_COMMAND}"), err=True)
        raise typer.Exit(youtube_studio.EXIT_NOT_SIGNED_IN)
    except youtube_studio.ChannelChoice as e:
        typer.echo(redact(str(e)), err=True)
        raise typer.Exit(youtube_studio.EXIT_CHANNEL_CHOICE)
    except youtube_studio.StudioError as e:
        typer.echo(str(e), err=True)
        typer.echo("nothing recorded. Check YouTube Studio for a copy of this upload before retrying.", err=True)
        raise typer.Exit(1)

    video_id = result.video_id
    url = f"https://youtu.be/{video_id}"
    typer.echo(f"uploaded {video_id} ({url}); the Studio page matched the plan")
    if spec.visibility == "public" and spec.publish_at is None:
        if not wait_public(video_id):
            typer.echo(f"NOT verified (oEmbed did not answer 200). Video {video_id} exists; nothing recorded. "
                       f"Check {youtube_studio.STUDIO_URL}/video/{video_id}/edit", err=True)
            raise typer.Exit(1)

    try:
        changed = record_video(REPO_ROOT, episode, video_id)
    except RecordError as e:
        typer.echo(f"verified but NOT recorded: {e}. Video id: {video_id}", err=True)
        raise typer.Exit(1)
    typer.echo(f"recorded {video_id}")
    for path in changed:
        typer.echo(f"  wrote {path.relative_to(REPO_ROOT)}")
    if spec.visibility == "private":
        _print_handoff(episode, video_id, "private", title=spec.title, thumbnail=spec.thumbnail,
                       description=spec.description, language_set=spec.language is not None)
    elif spec.publish_at is not None:
        typer.echo(f"scheduled for {show_time(spec.publish_at.isoformat())}: the video goes live then, not now. "
                   "Verify it in Studio, and tell the assistant.")
    else:
        typer.echo(f"{spec.visibility}: the video is live as {spec.visibility}; no click is needed. Tell the "
                   "assistant and it verifies the video read-only.")
