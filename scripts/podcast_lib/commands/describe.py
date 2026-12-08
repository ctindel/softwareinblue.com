"""`podcast describe EPISODE` — episode description from the transcript.
Writes `episode.long_description_pending`; the live `episode.long_description`
is only changed by `podcast posts EPISODE --promote` after review. Pending text
is replaced only with --force."""
from __future__ import annotations

import typer
from rich.console import Console
import yaml
from rich.text import Text

from ..clip_artifacts import (
    PipelineError, archive_existing, clips_dir, episode_number, guest_context, metadata_file, require_meta,
    require_run_dir, transcript_for, write_json,
)
from ..clip_llm import LLMError, build_description_prompt, call_json, validate_description
from ..clip_transcript import render_timestamped, transcript_turns
from ..clip_yaml import set_long_description_pending, update_metadata


def run(
    episode: str = typer.Argument(..., help="Episode number or folder, e.g. 46"),
    prompt_only: bool = typer.Option(False, "--prompt-only",
        help="Write the prompt packet and do not call claude."),
    force: bool = typer.Option(False, "--force",
        help="Replace the description already pending review. The previous description.json is archived first."),
) -> None:
    console = Console()
    try:
        ep = episode_number(episode)
        run_dir = require_run_dir(ep)
        meta = require_meta(ep)
        words, _ = transcript_for(run_dir)
    except PipelineError as e:
        console.print(Text(str(e), style="red"))
        raise typer.Exit(2)

    transcript_text = render_timestamped(transcript_turns(words, 0.0, float("inf")))
    prompt = build_description_prompt({
        **guest_context(meta), "episode_number": ep, "transcript": transcript_text,
    })
    if prompt_only:
        path = clips_dir(run_dir) / "prompts" / "describe.prompt.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(prompt)
        console.print(f"prompt packet: {path}")
        return
    if (meta.get("episode") or {}).get("long_description_pending") and not force:
        console.print(Text("episode description is already pending review; pass --force to replace it.",
                           style="yellow"))
        raise typer.Exit(3)  # distinct from 1 (failure) and 2 (bad input)
    try:
        result = call_json(prompt, lambda data: validate_description(data, {}))
    except LLMError as e:
        console.print(Text(str(e), style="red"))
        raise typer.Exit(1)
    artifact = clips_dir(run_dir) / "description.json"
    if force and artifact.exists():
        archive_existing(artifact)
    write_json(artifact, result)
    text = result["youtube_description"]
    try:
        update_metadata(metadata_file(ep), lambda m: set_long_description_pending(m, text))
    except (OSError, ValueError, yaml.YAMLError) as e:
        console.print(Text(f"could not write the pending description to the metadata YAML: {e}. "
                           f"The text is in {clips_dir(run_dir) / 'description.json'}.", style="red"))
        raise typer.Exit(1)
    live = "; episode.long_description is already set and stays as it is until you promote" \
        if (meta.get("episode") or {}).get("long_description") else ""
    console.print(Text(f"Wrote pending episode description to {metadata_file(ep)}{live}; "
                       f"review with `podcast posts {ep} --drafts`, then `--promote`."))
