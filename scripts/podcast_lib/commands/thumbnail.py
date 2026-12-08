"""`podcast thumbnail EPISODE` — main-episode thumbnails (D1 red / D2 cornflower
via the gen_sib_exports pipeline) plus the per-clip quote cards."""
from __future__ import annotations

import typer
from rich.console import Console
from rich.text import Text

from ..clip_artifacts import ArtifactsMissing, PipelineError, episode_number, require_meta
from ..human_gate import HumanGateError, require_human
from .clip_thumbnail import cached_exports, guest_slug, render_clip_thumbnails, report_failures


def run(
    episode: str = typer.Argument(..., help="Episode number or folder, e.g. 45"),
    yes_new: bool = typer.Option(False, "--yes-new",
        help="Render clip cards from quotes that were not reviewed. Needs a person at a terminal."),
    main_only: bool = typer.Option(False, "--main-only",
        help="Render only the main-episode thumbnails; leave the clip cards alone."),
) -> None:
    console = Console()
    try:
        ep = episode_number(episode)
        meta = require_meta(ep)
        exp = cached_exports(f"{ep:02d}", guest_slug(meta))
        if yes_new and not main_only:
            require_human("rendering unreviewed quotes")
    except (PipelineError, SystemExit, KeyError, ValueError, HumanGateError) as e:
        console.print(Text(str(e), style="red"))
        raise typer.Exit(2)

    if exp.QUOTE_TAGLINE == "(missing tagline)":
        console.print(Text("episode.tagline/tagline_highlight missing in YAML; "
                           "the main thumbnail would render a placeholder.", style="red"))
        raise typer.Exit(2)

    for variant in ("d1", "d2"):
        console.print(f"=== {variant.upper()} ===")
        for name, w, h in exp.RENDER_TARGETS:
            exp.render_one(variant, name, w, h)
        exp.make_profile_pics(variant)
    console.print(f"Main thumbnails under {exp.OUT_DIR}/d1 (red) and /d2 (blue, the published one)")
    if main_only:
        return

    # Exit 0 when there are no clip artifacts yet (a skip, not a failure). Exit 1 only
    # when quotes exist but were not reviewed, or a clip card failed to render.
    try:
        _rendered, failures = render_clip_thumbnails(ep, None, console, yes_new=yes_new,
                                                     skip_missing=True)
    except HumanGateError as e:
        console.print(Text(str(e), style="red"))
        raise typer.Exit(2)
    except ArtifactsMissing as e:
        console.print(Text(f"clip cards skipped: {e}"))
        return
    except PipelineError as e:
        console.print(Text(str(e), style="red"))
        raise typer.Exit(2)
    if failures:
        report_failures(console, failures)
        raise typer.Exit(1)
