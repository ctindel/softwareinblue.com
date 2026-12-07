"""`podcast publish-episode-spotify EPISODE` — drives Spotify for Creators dashboard.

Spotify has no upload API. This command runs `scripts/podcast_lib/spotify_cloak_upload.py`, which drives the
dashboard with cloakbrowser and the saved login profile (~/.cloak-profiles/spotify-creators).

Prereq: the profile is logged in. Run `publish-episode-spotify EPISODE --login` once in a terminal with a
display; `--test-login` checks it headlessly. Without --publish-at the episode is saved as a draft.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import typer
from rich.console import Console

from scripts.podcast_lib.secrets_env import subprocess_env

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent


def run(
    episode: int = typer.Argument(..., help="Episode number, e.g. 45"),
    video: Path = typer.Option(None, help="Override master video path."),
    cover: Path = typer.Option(None, help="Override cover-art path."),
    publish_at: str = typer.Option(
        None, "--publish-at",
        help="Schedule publish (ISO datetime, e.g. 2026-05-15T10:00). "
             "Omit to save as draft.",
    ),
    resume_draft: str = typer.Option(
        None, "--resume-draft",
        help="Episode id of an empty Untitled draft to continue instead of creating a new episode.",
    ),
    allow_no_cover: bool = typer.Option(
        False, "--allow-no-cover",
        help="Save the draft even if the cover cannot be set (prints COVER NOT SET).",
    ),
    thumbnail: Path = typer.Option(None, help="Override the 16:9 video thumbnail (default: the d2 render)."),
    allow_no_thumbnail: bool = typer.Option(
        False, "--allow-no-thumbnail",
        help="Save the draft even if the video thumbnail cannot be set (prints THUMBNAIL NOT SET).",
    ),
    test_login: bool = typer.Option(
        False, "--test-login",
        help="Skip upload — just verify (headless) that the saved profile is logged in.",
    ),
    login: bool = typer.Option(
        False, "--login",
        help="Skip upload — open a visible browser on the saved profile so the owner can log in.",
    ),
) -> None:
    console = Console()
    cmd: list[str] = ["python3", "-m", "scripts.podcast_lib.spotify_cloak_upload"]
    if login:
        cmd.append("login")
    elif test_login:
        cmd.append("check")
    else:
        cmd += ["upload", str(episode)]
        if video:
            cmd.append(f"--video={video}")
        if cover:
            cmd.append(f"--cover={cover}")
        if publish_at:
            cmd.append(f"--publish-at={publish_at}")
        if resume_draft:
            cmd.append(f"--resume-draft={resume_draft}")
        if allow_no_cover:
            cmd.append("--allow-no-cover")
        if thumbnail:
            cmd.append(f"--thumbnail={thumbnail}")
        if allow_no_thumbnail:
            cmd.append("--allow-no-thumbnail")
    console.print(f"[dim]$ {' '.join(cmd)}[/dim]")
    # The Spotify child gets its own credentials: the 2FA code the release engine passed in, nothing else.
    child_env = subprocess_env({k: os.environ[k] for k in ("SPOTIFY_2FA_CODE",) if k in os.environ})
    proc = subprocess.run(cmd, env=child_env, cwd=str(REPO_ROOT))
    raise typer.Exit(proc.returncode)
