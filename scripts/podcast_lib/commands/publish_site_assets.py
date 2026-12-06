"""`podcast publish-site-assets EPISODE [--dry-run]`: copy the two generated images the site links
(the w1 podcast cover and profile picture) from design/generated/ into the tracked
hugosite/static/img/episode/<Episode>/w1/. Nothing else is copied.

It is a local copy into the tracked tree, not an outside effect, so it needs no go; the deploy that
publishes the commit still does. Exit 0 when copied or unchanged, 2 when refused (a source is missing or
a destination is unsafe). A refusal writes nothing.
"""
from __future__ import annotations

import typer

from .. import config
from ..clip_artifacts import PipelineError, episode_number
from ..release import site_assets


def run(
    episode: str = typer.Argument(..., help="Episode number or folder, e.g. 46"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be copied; write nothing."),
) -> None:
    try:
        ep = episode_number(episode)
        results = site_assets.publish(ep, config.REPO_ROOT, dry_run=dry_run)
    except (PipelineError, site_assets.SiteAssetError, ValueError) as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2)
    for name, status in results:
        typer.echo(f"{name}: {status}")
