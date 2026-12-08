"""`podcast linkedin EPISODE [CLIP]` — draft every social post for the episode
(and each clip): LinkedIn personal + page, X, Instagram, Facebook, TikTok,
YouTube Shorts title/description (clips) and the YouTube long-form
description (episode). Drafts only: nothing is posted.

Results go to the run's clips/ artifacts and to the YAML under
`drafts_pending` (episode.drafts_pending / clips[].drafts_pending). Pending
drafts are not published until a human promotes them with
`podcast posts EPISODE --promote`. An existing draft is kept unless --force,
and --force moves the old drafts.json aside first.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
import yaml
from rich.console import Console
from rich.text import Text

from ..clip_artifacts import (
    DRAFTS_JSON, PipelineError, SLICE_HASH_KEY, archive_existing, check_clips_in_yaml,
    clip_dir, clip_entry, clips_dir, episode_number, episode_turns_text, find_slice,
    guest_context, handles_from_meta, link_map, load_slices, metadata_file, require_meta,
    require_run_dir, slice_changed_message, slice_hash, transcript_for, write_json,
)
from ..clip_llm import (
    LLMError, build_clip_draft_prompt, build_episode_draft_prompt, call_json,
    validate_clip_drafts, validate_episode_drafts,
)
from ..clip_transcript import render_turns_text
from ..clip_yaml import set_pending_drafts, update_metadata
from ..posting import clip_youtube_title


def run(
    episode: str = typer.Argument(..., help="Episode number or folder, e.g. 46"),
    clip: Optional[int] = typer.Argument(None, help="Only this clip. Omit for episode + all clips."),
    prompt_only: bool = typer.Option(False, "--prompt-only",
        help="Write the prompt packets to the run dir and do not call claude."),
    force: bool = typer.Option(False, "--force",
        help="Regenerate drafts that already exist (the old drafts.json is moved aside)."),
) -> None:
    console = Console()
    failures = 0
    try:
        ep = episode_number(episode)
        run_dir = require_run_dir(ep)
        meta = require_meta(ep)
        slices = find_slice(load_slices(run_dir), clip)
        check_clips_in_yaml(meta, [s["number"] for s in slices])
        words, _ = transcript_for(run_dir)
    except PipelineError as e:
        console.print(Text(str(e), style="red"))
        raise typer.Exit(2)

    base = guest_context(meta)
    handles = handles_from_meta(meta)
    path = metadata_file(ep)

    if clip is None:
        ep_links = link_map(meta)
        ep_transcript = render_turns_text(episode_turns_text(words))
        ep_prompt = build_episode_draft_prompt({
            **base, "episode_number": ep, "available_links": sorted(ep_links),
            "transcript": ep_transcript,
        })
        out_dir = clips_dir(run_dir) / "episode"
        if prompt_only:
            _write_prompt(out_dir, "drafts", ep_prompt, console)
        elif not _store(
            label=f"episode {ep}", text=ep_transcript, prompt=ep_prompt,
            validate=lambda d: validate_episode_drafts(d, ep_links, handles),
            out_dir=out_dir, path=path, clip_number=None,
            existing=_has_drafts(meta.get("episode") or {}), force=force, console=console,
        ):
            failures += 1

    for s in slices:
        num = s["number"]
        text = s["text"]
        if not text.strip():
            failures += 1
            console.print(Text(f"clip {num}: transcript slice is empty; nothing to draft from", style="red"))
            continue
        links = link_map(meta, clip_number=num)
        # The YAML entry is the source of truth: hand edits made after `clips` ran count.
        entry = clip_entry(meta, num) or {}
        try:  # the publisher titles the clip from the YAML; a title it would refuse means no drafts for it
            youtube_title = clip_youtube_title(meta, num)
            prompt = build_clip_draft_prompt({
                **base, "episode_number": ep, "youtube_title": youtube_title,
                "overlay": str(entry.get("overlay_text") or ""),
                "description": str(entry.get("description") or ""), "transcript": text,
                "available_links": sorted(links),
            })
        except ValueError as e:
            failures += 1
            console.print(Text(f"clip {num}: refused, no drafts: {e}", style="red"))
            continue
        cdir = clip_dir(run_dir, num)
        if prompt_only:
            _write_prompt(cdir, "drafts", prompt, console)
            continue
        if not _store(
            label=f"clip {num}", text=text, prompt=prompt,
            validate=lambda d, _l=links, _t=youtube_title: validate_clip_drafts(d, _l, handles, youtube_title=_t),
            out_dir=cdir, path=path, clip_number=num,
            existing=_has_drafts(entry), force=force, console=console,
        ):
            failures += 1

    if failures:
        raise typer.Exit(1)


def _has_drafts(entry: dict) -> bool:
    """Whether the YAML already holds drafts. The YAML decides; a stale
    drafts.json in the run dir does not block regeneration."""
    return bool(entry.get("drafts") or entry.get("drafts_pending"))


def _store(*, label: str, text: str, prompt: str, validate, out_dir: Path, path: Path,
           clip_number: Optional[int], existing: bool, force: bool, console: Console) -> bool:
    """Generate, validate, and store one set of drafts. Returns False on failure.
    The YAML is written first (re-read under lock, so edits made during the slow
    model call are kept). The artifact is written even if the YAML write fails,
    so the drafts are not lost; the failure is reported and makes the run fail."""
    digest = slice_hash(text)
    artifact = out_dir / DRAFTS_JSON
    if existing and not force:
        console.print(Text(f"{label}: kept existing drafts (pass --force to regenerate)"))
        stale = slice_changed_message(artifact, digest)
        if stale:
            console.print(Text(f"{label}: {stale}", style="yellow"))
        return True
    try:
        drafts = call_json(prompt, validate)
    except LLMError as e:
        console.print(Text(f"{label}: {e}", style="red"))
        return False
    yaml_ok = True
    try:
        update_metadata(path, lambda m: set_pending_drafts(m, clip_number=clip_number, drafts=drafts))
    except (OSError, ValueError, yaml.YAMLError) as e:
        yaml_ok = False
        console.print(Text(f"{label}: could not write the drafts to the metadata YAML: {e}", style="red"))
    moved = archive_existing(artifact) if force else None
    if moved:
        console.print(Text(f"{label}: previous drafts moved to {moved}"))
    write_json(artifact, {SLICE_HASH_KEY: digest, "drafts": drafts})
    if yaml_ok:
        console.print(Text(f"{label}: {len(drafts)} drafts (pending) -> {artifact}", style="green"))
    else:
        console.print(Text(f"{label}: drafts kept in {artifact} only; fix the YAML and rerun", style="red"))
    return yaml_ok


def _write_prompt(directory: Path, name: str, prompt: str, console: Console) -> None:
    path = directory / "prompts" / f"{name}.prompt.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(prompt)
    console.print(Text(f"prompt packet: {path}"))
