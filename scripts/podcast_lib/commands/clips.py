"""`podcast clips EPISODE` — parse the clip sheet, cache the clip definitions in
the YAML (the YAML wins over the sheet), then slice the transcript per clip
using the merged YAML values and write artifacts under the latest run."""
from __future__ import annotations

from dataclasses import asdict

import typer
from rich.console import Console
from rich.text import Text

from ..clip_artifacts import (
    CLIPS_JSON, PipelineError, clip_dir, clips_dir, episode_number, load_meta, metadata_file,
    require_run_dir, transcript_for, write_json,
)
from ..clip_transcript import slice_clip
from ..clip_yaml import cache_clips, clip_defs_from_meta, update_metadata
from ..clips_sheet import ClipSheetError, fetch_clips_sheet


def run(episode: str = typer.Argument(..., help="Episode number or folder, e.g. 46 or Episode46")) -> None:
    console = Console()
    try:
        ep = episode_number(episode)
        run_dir = require_run_dir(ep)
        words, _ = transcript_for(run_dir)
        sheet_clips = fetch_clips_sheet(ep)
        meta = load_meta(ep)
        clips = sheet_clips
        cache_warnings: list[str] = []
        if meta is not None:
            cache_warnings = cache_clips(meta, sheet_clips)
            clips = clip_defs_from_meta(meta)  # merged YAML: a hand edit beats the sheet
    except (PipelineError, ClipSheetError) as e:
        console.print(Text(str(e), style="red"))
        raise typer.Exit(2)

    path = metadata_file(ep)
    for w in cache_warnings:
        console.print(Text(f"  {w}", style="yellow"))
    console.print(f"Episode {ep}: {len(clips)} clips, transcript run {run_dir.name}"
                  + ("" if meta is not None else " (no metadata YAML: using the sheet directly)"))

    sheet_by_number = {c.number: c for c in sheet_clips}
    records = []
    for clip in clips:
        sl = slice_clip(words, clip)
        for w in sl.warnings:
            console.print(Text(f"  clip {clip.number}: {w}", style="yellow"))
        cdir = clip_dir(run_dir, clip.number)
        cdir.mkdir(parents=True, exist_ok=True)
        (cdir / "transcript.txt").write_text(sl.text + "\n")
        sheet_clip = sheet_by_number.get(clip.number)
        records.append({
            "number": clip.number,
            "sheet": asdict(sheet_clip) if sheet_clip else None,
            "clip": asdict(clip),
            "start_s": sl.start_s,
            "end_s": sl.end_s,
            "start_matched": sl.start_matched,
            "end_matched": sl.end_matched,
            "warnings": sl.warnings,
            "text": sl.text,
        })
        console.print(Text(f"  clip {clip.number}: {sl.start_s:.1f}-{sl.end_s:.1f}s  "
                           f"quotes {'ok' if sl.start_matched and sl.end_matched else 'UNSNAPPED'}"))
    write_json(clips_dir(run_dir) / CLIPS_JSON, {"episode": ep, "clips": records})
    console.print(Text(f"Wrote {clips_dir(run_dir) / CLIPS_JSON}"))

    if meta is None:
        console.print(Text(f"Metadata YAML not found ({path}); clip definitions were NOT "
                           "cached into YAML. Create the YAML and rerun.", style="yellow"))
        return
    update_metadata(path, lambda m: cache_clips(m, sheet_clips))
    console.print(Text(f"Cached {len(sheet_clips)} clips under `clips:` in {path}"))
