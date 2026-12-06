"""`podcast publish-spotify EPISODE` — drives Spotify for Creators dashboard.

Spotify has no upload API. This command shells out to
`scripts/podcast_lib/spotify_browser.py`, which uses agent-browser to
fill the dashboard form. See that script for the full flow.

Prereq: `agent-browser` CLI installed (`npm i -g agent-browser`); a
working browser session (run with `--test-login` once to seed it); and
SPOTIFY_EMAIL + SPOTIFY_PASSWORD set in `scripts/podcast_lib/.env`.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import typer
from rich.console import Console

from scripts.podcast_lib.secrets_env import subprocess_env


def run(
    episode: int = typer.Argument(..., help="Episode number, e.g. 45"),
    video: Path = typer.Option(None, help="Override master video path."),
    cover: Path = typer.Option(None, help="Override cover-art path."),
    publish_at: str = typer.Option(
        None, "--publish-at",
        help="Schedule publish (ISO datetime, e.g. 2026-05-15T10:00). "
             "Omit to save as draft.",
    ),
    test_login: bool = typer.Option(
        False, "--test-login",
        help="Skip upload — just verify the browser can log in.",
    ),
) -> None:
    console = Console()
    script = Path(__file__).resolve().parent.parent / "spotify_browser.py"
    cmd: list[str] = ["python3", str(script)]
    if test_login:
        cmd.append("--test-login")
    else:
        cmd += ["--upload", str(episode)]
        if video:
            cmd += ["--video", str(video)]
        if cover:
            cmd += ["--cover", str(cover)]
        if publish_at:
            cmd += ["--publish-at", publish_at]
    console.print(f"[dim]$ {' '.join(cmd)}[/dim]")
    # The Spotify child gets its own credentials: the 2FA code the release engine passed in, nothing else.
    child_env = subprocess_env({k: os.environ[k] for k in ("SPOTIFY_2FA_CODE",) if k in os.environ})
    proc = subprocess.run(cmd, env=child_env)
    raise typer.Exit(proc.returncode)
