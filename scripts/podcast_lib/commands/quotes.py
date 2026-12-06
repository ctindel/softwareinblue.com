"""`podcast quotes EPISODE [CLIP]` — three thumbnail quotes per clip, each with
a verbatim `highlight` phrase grounded in the clip transcript. Results go to
clips/clip<I>/quotes.json. An existing quotes.json is kept unless --force."""
from __future__ import annotations

from typing import Optional

import typer
from rich.console import Console
from rich.text import Text

from ..clip_artifacts import (
    QUOTES_JSON, SLICE_HASH_KEY, PipelineError, archive_existing, clip_dir, clip_entry, episode_number,
    find_slice, guest_context, handles_from_meta, load_slices, require_meta, require_run_dir,
    slice_changed_message, slice_hash, write_json,
)
from ..clip_llm import LLMError, build_quote_prompt, call_json, validate_quotes


def run(
    episode: str = typer.Argument(..., help="Episode number or folder, e.g. 46"),
    clip: Optional[int] = typer.Argument(None, help="Only this clip."),
    prompt_only: bool = typer.Option(False, "--prompt-only",
        help="Write the prompt packet(s) and do not call claude."),
    force: bool = typer.Option(False, "--force",
        help="Regenerate quotes that already exist (the old quotes.json is moved aside)."),
) -> None:
    console = Console()
    failures = 0
    try:
        ep = episode_number(episode)
        run_dir = require_run_dir(ep)
        meta = require_meta(ep)
        slices = find_slice(load_slices(run_dir), clip)
    except PipelineError as e:
        console.print(Text(str(e), style="red"))
        raise typer.Exit(2)

    base = guest_context(meta)
    handles = handles_from_meta(meta)
    for s in slices:
        num = s["number"]
        text = s["text"]
        if not text.strip():
            failures += 1
            console.print(Text(f"clip {num}: transcript slice is empty; nothing to quote", style="red"))
            continue
        # The YAML entry is the source of truth: hand edits made after `clips` ran count.
        entry = clip_entry(meta, num) or {}
        prompt = build_quote_prompt({
            **base, "episode_number": ep, "overlay": str(entry.get("overlay_text") or ""), "transcript": text,
        })
        cdir = clip_dir(run_dir, num)
        if prompt_only:
            (cdir / "prompts").mkdir(parents=True, exist_ok=True)
            path = cdir / "prompts" / "quotes.prompt.md"
            path.write_text(prompt)
            console.print(Text(f"prompt packet: {path}"))
            continue

        out = cdir / QUOTES_JSON
        digest = slice_hash(text)
        if out.exists() and not force:
            console.print(Text(f"clip {num}: kept existing {QUOTES_JSON} (pass --force to regenerate)"))
            stale = slice_changed_message(out, digest)
            if stale:
                console.print(Text(f"clip {num}: {stale}", style="yellow"))
            continue
        try:
            quotes = call_json(prompt, lambda d, _t=text, _g=base["guest_name"]: validate_quotes(
                d, _t, guest=_g, handles=handles))
        except LLMError as e:
            failures += 1
            console.print(Text(f"clip {num}: {e}", style="red"))
            continue
        moved = archive_existing(out) if force else None
        if moved:
            console.print(Text(f"clip {num}: previous quotes moved to {moved}"))
        # Pending until a person reviews it (`podcast posts --drafts`); clip-thumbnail checks the review.
        write_json(out, {SLICE_HASH_KEY: digest, **quotes})
        for i, q in enumerate(quotes["quotes"], start=1):
            console.print(Text(f"clip {num} q{i}: {q['quote']}  (highlight: {q['highlight']})"))
    if failures:
        raise typer.Exit(1)
