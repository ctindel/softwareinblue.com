"""`podcast clip-thumbnail EPISODE [CLIP]` — 9:16, 16:9 and 1:1 quote cards for
each clip quote, in both D styles (d1 red / d2 cornflower). Needs
`podcast quotes` to have run. Rendering lives in design/gen_clip_thumbnails.py."""
from __future__ import annotations

import functools
import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Optional

import typer
from rich.console import Console
from rich.text import Text

from ..clip_artifacts import (
    QUOTES_JSON, PipelineError, clip_dir, clip_entry, episode_number, find_slice, load_slices,
    require_meta, require_run_dir, read_json,
)
from ..clip_yaml import content_digest
from ..human_gate import HumanGateError, require_human

# commands/ -> podcast_lib/ -> scripts/ -> repo root
GEN_CLIP_THUMBNAILS = Path(__file__).resolve().parents[3] / "design" / "gen_clip_thumbnails.py"


def load_clip_renderer() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gen_clip_thumbnails", GEN_CLIP_THUMBNAILS)
    if spec is None or spec.loader is None:
        raise PipelineError(f"cannot load {GEN_CLIP_THUMBNAILS}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@functools.lru_cache(maxsize=8)
def cached_exports(ep_id: str, slug: str) -> ModuleType:
    """gen_sib_exports for one episode/guest. Importing it is slow, so it is
    loaded once per (episode, slug) per process."""
    return load_clip_renderer().load_exports(ep_id, slug)


def guest_slug(meta: dict) -> str:
    try:
        return meta["episode"]["guest"]["slug"]
    except (KeyError, TypeError) as e:
        raise PipelineError("metadata YAML is missing episode.guest.slug") from e


def quotes_reviewed(meta: dict, number: int, quotes: list) -> bool:
    """True when a person reviewed exactly this quotes content (`podcast posts --drafts`)."""
    entry = clip_entry(meta, number) or {}
    return entry.get("quotes_reviewed_sha256") == content_digest(quotes)


def render_clip_thumbnails(ep: int, clip: Optional[int], console: Console, *,
                           yes_new: bool = False, skip_missing: bool = False) -> tuple[int, list[str]]:
    """Render quote cards for the selected clips. One clip failing does not stop
    the others. Quotes nobody reviewed are refused unless `yes_new`, which needs a
    person at a terminal. With `skip_missing`, a clip with no quotes.json is reported
    as skipped rather than failed. Returns (clips rendered, one message per failed clip)."""
    if yes_new:
        require_human("rendering unreviewed quotes")
    run_dir = require_run_dir(ep)
    meta = require_meta(ep)
    slug = guest_slug(meta)
    slices = find_slice(load_slices(run_dir), clip)
    exp = cached_exports(f"{ep:02d}", slug)
    renderer = load_clip_renderer()
    rendered = 0
    failures: list[str] = []
    data_errors: list[str] = []  # corrupt files: exit 2, but the other clips still render
    for s in slices:
        num = s["number"]
        qpath = clip_dir(run_dir, num) / QUOTES_JSON
        if not qpath.exists():
            reason = f"clip {num} has no {QUOTES_JSON}; run `podcast quotes {ep} {num}` first"
            if skip_missing:
                console.print(Text(f"clip cards skipped: {reason}"))
            else:
                failures.append(f"clip {num}: no {QUOTES_JSON}; run `podcast quotes {ep} {num}` first")
            continue
        try:
            quotes = read_json(qpath)["quotes"]
        except (OSError, ValueError, KeyError, TypeError) as e:
            data_errors.append(f"clip {num}: {QUOTES_JSON} is unreadable ({e}); "
                               f"rerun `podcast quotes {ep} {num} --force`")
            continue
        try:
            if not yes_new and not quotes_reviewed(meta, num, quotes):
                failures.append(f"clip {num}: quotes not reviewed; run `podcast posts {ep} --drafts` "
                                "to read and record the review, or pass --yes-new")
                continue
            paths = renderer.render_clip_set(exp, num, quotes)
        except (KeyError, TypeError, ValueError, OSError) as e:
            failures.append(f"clip {num}: {e!r}" if isinstance(e, KeyError) else f"clip {num}: {e}")
            continue
        where = f" under {paths[0].parents[1]}" if paths else ""
        console.print(Text(f"clip {num}: {len(paths)} images{where}"))
        rendered += 1
    if data_errors:
        report_failures(console, failures)
        raise PipelineError("; ".join(data_errors))
    return rendered, failures


def report_failures(console: Console, failures: list[str]) -> None:
    for message in failures:
        console.print(Text(message, style="red"))


def run(
    episode: str = typer.Argument(..., help="Episode number or folder, e.g. 46"),
    clip: Optional[int] = typer.Argument(None, help="Only this clip."),
    yes_new: bool = typer.Option(False, "--yes-new",
        help="Render quotes that were not reviewed (see `podcast posts --drafts`)."),
) -> None:
    console = Console()
    try:
        ep = episode_number(episode)
        _rendered, failures = render_clip_thumbnails(ep, clip, console, yes_new=yes_new)
    except (PipelineError, SystemExit, HumanGateError) as e:
        console.print(Text(str(e), style="red"))
        raise typer.Exit(2)
    except (KeyError, ValueError) as e:
        console.print(Text(f"invalid clip data: {e}", style="red"))
        raise typer.Exit(2)
    if failures:
        report_failures(console, failures)
        raise typer.Exit(1)
