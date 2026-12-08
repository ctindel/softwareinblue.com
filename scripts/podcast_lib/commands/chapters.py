"""`podcast chapters EPISODE` — timestamped chapters from the transcript.
Validated (first at 00:00:00, strictly increasing, >=10 s apart, within the
episode) and written to `chapters_pending:`. Nothing publishes until you review
and run `podcast posts EPISODE --drafts` then `--promote`. Chapters already pending
review are refused (exit 3) unless --force, which replaces them and archives the
previous chapters.json. Live chapters are never touched here."""
from __future__ import annotations

import typer
from rich.console import Console
import yaml
from rich.text import Text

from ..clip_artifacts import (
    PipelineError, archive_existing, clips_dir, episode_number, guest_context, metadata_file,
    require_meta, require_run_dir, transcript_for, write_json,
)
from ..clip_llm import LLMError, build_chapters_prompt, call_json, validate_chapters
from ..clip_transcript import render_timestamped, transcript_turns
from ..clip_yaml import set_chapters_pending, update_metadata


def run(
    episode: str = typer.Argument(..., help="Episode number or folder, e.g. 46"),
    prompt_only: bool = typer.Option(False, "--prompt-only",
        help="Write the prompt packet and do not call claude."),
    force: bool = typer.Option(False, "--force",
        help="Replace the chapters already pending review. The previous chapters.json is archived first."),
) -> None:
    console = Console()
    try:
        ep = episode_number(episode)
        run_dir = require_run_dir(ep)
        meta = require_meta(ep)
        words, duration = transcript_for(run_dir)
    except PipelineError as e:
        console.print(Text(str(e), style="red"))
        raise typer.Exit(2)

    transcript_text = render_timestamped(transcript_turns(words, 0.0, float("inf")))
    prompt = build_chapters_prompt({
        **guest_context(meta), "episode_number": ep, "transcript": transcript_text,
    })
    if prompt_only:
        path = clips_dir(run_dir) / "prompts" / "chapters.prompt.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(prompt)
        console.print(f"prompt packet: {path}")
        return
    if meta.get("chapters_pending") and not force:
        console.print(Text("chapters are already pending review; pass --force to replace them.", style="yellow"))
        raise typer.Exit(3)  # distinct from 1 (failure) and 2 (bad input)
    try:
        result = call_json(prompt, lambda d: validate_chapters(d, duration))
    except LLMError as e:
        console.print(Text(str(e), style="red"))
        raise typer.Exit(1)
    artifact = clips_dir(run_dir) / "chapters.json"
    if force and artifact.exists():
        archive_existing(artifact)
    write_json(artifact, result)
    chapters = result["chapters"]
    try:
        update_metadata(metadata_file(ep), lambda m: set_chapters_pending(m, chapters))
    except (OSError, ValueError, yaml.YAMLError) as e:
        console.print(Text(f"could not write the pending chapters to the metadata YAML: {e}. "
                           f"The chapters are in {artifact}.", style="red"))
        raise typer.Exit(1)
    console.print(Text(f"Wrote {len(chapters)} pending chapters to {metadata_file(ep)}; "
                       f"review with `podcast posts {ep} --drafts`, then `--promote`."))
