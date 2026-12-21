#!/usr/bin/env python3
"""Top-level Typer CLI for SIB podcast post-processing."""
from __future__ import annotations

from pathlib import Path

import typer
from scripts.podcast_lib.secrets_env import load_nonsecret_env

# Load secrets from scripts/podcast_lib/.env (HF_TOKEN, etc.) before
# importing any module that reads from os.environ at import time.
# Existing env vars take precedence — supplying HF_TOKEN at the shell
# always wins over the dotenv file.
_ENV_PATH = Path(__file__).resolve().parent / "scripts" / "podcast_lib" / ".env"
load_nonsecret_env(_ENV_PATH)

from scripts.podcast_lib.commands import (
    chapters,
    clip_thumbnail,
    clips,
    describe,
    label,
    linkedin,
    moments,
    posts,
    publish_clip_socials,
    publish_episode_socials,
    topup_clip_socials,
    publish_clip_youtube,
    publish_episode_spotify,
    publish_episode_youtube,
    publish_site_assets,
    quotes,
    status,
    subtitle,
    sync_assets,
    thumbnail,
    transcribe,
    verify_youtube,
)
from scripts.podcast_lib.release.cli import app as release_app


app = typer.Typer(
    help="Post-production for the 'Can I Get That Software in Blue?' podcast.",
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,  # a traceback must not print local variables (they can hold a key)
)

app.command("transcribe")(transcribe.run)
app.command("subtitle")(subtitle.run)
app.command("label")(label.run)
app.command("status")(status.run)
app.command("moments")(moments.run)
app.command("thumbnail")(thumbnail.run)
app.command("describe")(describe.run)
app.command("linkedin")(linkedin.run)
app.command("chapters")(chapters.run)
app.command("clips")(clips.run)
app.command("quotes")(quotes.run)
app.command("clip-thumbnail")(clip_thumbnail.run)
app.command("posts")(posts.run)
app.command("publish-episode-spotify")(publish_episode_spotify.run)
app.command("publish-episode-youtube")(publish_episode_youtube.run)
app.command("publish-clip-youtube")(publish_clip_youtube.run)
app.command("publish-clip-socials")(publish_clip_socials.run)
app.command("top-up-clip-socials")(topup_clip_socials.run)
app.command("publish-episode-socials")(publish_episode_socials.run)
app.command("sync-assets")(sync_assets.command)
app.command("publish-site-assets")(publish_site_assets.run)
app.command("verify-youtube")(verify_youtube.run)
app.add_typer(release_app, name="release")


if __name__ == "__main__":
    app()
