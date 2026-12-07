"""`podcast verify-youtube EPISODE --video-id ID` - read-only pre-publish sanity check through the YouTube Data API.

Run it after the video is drafted (uploaded, still private or scheduled) and before you click Publish. It
compares the video's real settings with the episode metadata and prints PASS / FAIL / UNCHECKED per field,
then READY TO PUBLISH or NOT READY. Exit 0 only when every required check passed.

Needs a one-time setup (full steps: docs/podcast-youtube-verify.md):
create a Google Cloud project, enable "YouTube Data API v3", configure the OAuth consent screen in Testing
mode with yourself as a test user, create an OAuth client of type Desktop app, download its JSON, export
SIB_YOUTUBE_OAUTH_CLIENT=/path/to/client_secret.json, then run (interactive, you at the terminal):
python3 -m scripts.podcast_lib.youtube_verify login

Only read requests are ever sent (videos.list, commentThreads.list, the thumbnail image, token refresh).
Settings the API cannot show (notify subscribers, automatic chapters/places/concepts, Shorts remixing, comment
hold mode) are listed at the end: verify those by eye in Studio.

Exit codes: 0 ready; 1 not ready, or the video could not be fetched; 2 bad arguments or metadata;
75 no usable token (setup steps are printed).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

import typer

from scripts.podcast_lib import config, youtube_studio, youtube_verify as yv
from scripts.podcast_lib.commands import publish_episode_youtube as pey
from scripts.podcast_lib.episode_schema import youtube_settings

VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")


def token_path() -> Path:
    return yv.TOKEN_PATH


def http_client() -> yv.HttpClient:
    return yv.urllib_http


def _duration_seconds(raw: Any) -> Optional[int]:
    if isinstance(raw, int) and not isinstance(raw, bool):  # unquoted 1:00:08 is a YAML sexagesimal int
        return raw
    if isinstance(raw, str) and re.fullmatch(r"\d+(:\d{1,2}){1,2}", raw.strip()):
        secs = 0
        for part in raw.strip().split(":"):
            secs = secs * 60 + int(part)
        return secs
    return None


def build_expected(meta: dict, *, visibility: str, publish_at: Optional[str], thumbnail: Optional[Path],
                   channel: Optional[str]) -> yv.Expected:
    """What the video should look like, from the metadata (youtube_settings merges the channel defaults)."""
    s = youtube_settings(meta)
    ep = meta.get("episode") or {}
    description = pey._build_description(meta)
    if s.description_extra:
        description = "\n\n".join([description, *s.description_extra]) if description else "\n\n".join(s.description_extra)
    thumb = thumbnail or Path(s.thumbnail)
    if not thumb.is_absolute():
        thumb = pey.REPO_ROOT / thumb
    return yv.Expected(
        title=s.title, description=description or None, tags=s.tags, category=s.category, language=s.language,
        recorded_on=s.recorded_on, made_for_kids=s.made_for_kids, age_restricted=s.age_restricted,
        altered_content=s.altered_content, paid_promotion=s.paid_promotion, license=s.license,
        allow_embedding=s.allow_embedding, comments=s.comments, visibility=visibility,
        publish_at=publish_at or s.publish_at, duration_s=_duration_seconds(ep.get("duration")),
        thumbnail=thumb, channel_id=channel or youtube_studio.channel_from_env() or yv.DEFAULT_CHANNEL_ID,
    )


def run(
    episode: int = typer.Argument(..., help="Episode number, e.g. 46"),
    video_id: str = typer.Option(..., "--video-id", help="The drafted video's YouTube id (11 characters)."),
    expect_visibility: str = typer.Option("private", "--expect-visibility",
                                          help="private | unlisted | public. Default private (pre-publish)."),
    expect_publish_at: str = typer.Option(None, "--expect-publish-at",
                                          help="ISO time with offset the video should be scheduled for. "
                                               "Default: youtube.publish_at from the metadata, else no schedule."),
    allow_unchecked: list[str] = typer.Option(
        None, "--allow-unchecked",
        help="Field whose UNCHECKED result you accept (repeatable). It is still printed. Never forgives a FAIL."),
    thumbnail: Path = typer.Option(None, help="Local thumbnail to compare with (default: the metadata's d1 YouTube thumbnail)."),
    skip_thumbnail: bool = typer.Option(
        False, "--skip-thumbnail",
        help="Owner override for the approximate thumbnail comparison: marks it SKIPPED (shown loudly, banner says "
             "'thumbnail skipped by owner'). Use after checking the thumbnail by eye in Studio. Never forgives another field."),
    json_output: bool = typer.Option(False, "--json", help="Print one JSON document instead of the table."),
) -> None:
    """Read-only pre-publish sanity check of a drafted video. Needs the one-time OAuth setup (docs/podcast-youtube-verify.md):
    Google Cloud project, YouTube Data API v3, consent screen in Testing mode with you as test user, a Desktop app
    OAuth client, SIB_YOUTUBE_OAUTH_CLIENT=/path/client.json, then `python3 -m scripts.podcast_lib.youtube_verify login`."""
    if expect_visibility not in ("private", "unlisted", "public"):
        typer.echo("refused: --expect-visibility must be private, unlisted or public", err=True)
        raise typer.Exit(2)
    if not VIDEO_ID_RE.fullmatch(video_id):
        typer.echo("refused: --video-id must be the 11-character YouTube id (not a URL)", err=True)
        raise typer.Exit(2)
    if expect_publish_at:
        try:
            yv.parse_aware_instant(expect_publish_at)
        except ValueError:
            typer.echo("refused: --expect-publish-at needs a time with a UTC offset, e.g. 2026-12-08T10:00:00-05:00 "
                       "(a time without an offset is ambiguous)", err=True)
            raise typer.Exit(2)
    try:
        expected = build_expected(pey._load_metadata(episode), visibility=expect_visibility,
                                  publish_at=expect_publish_at, thumbnail=thumbnail, channel=None)
    except (FileNotFoundError, ValueError, youtube_studio.SpecError, TypeError, KeyError) as e:
        typer.echo(yv.scrub(f"refused: cannot build the expected values from the episode metadata: {e}"), err=True)
        raise typer.Exit(2)

    http = http_client()
    try:
        token = yv.get_access_token(http, token_path())
    except yv.AuthSetupError as e:
        typer.echo(yv.scrub(str(e)), err=True)
        raise typer.Exit(75)
    try:
        report = yv.check_video(expected, video_id, http, token, allow_unchecked=tuple(allow_unchecked or ()),
                                  skip_thumbnail=skip_thumbnail)
    except (yv.VerifyError, yv.GuardError) as e:
        typer.echo(yv.scrub(f"could not verify: {e}", [token]), err=True)
        raise typer.Exit(1)

    if json_output:
        typer.echo(json.dumps(yv.scrub_obj(report.to_json(episode=episode, video_id=video_id), [token]), indent=2))
    else:
        typer.echo(yv.scrub_lines(report.render(), [token]))
    raise typer.Exit(0 if report.ready else 1)
