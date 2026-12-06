"""`podcast posts` — render social-media post bodies for an episode, show the
model output waiting for review, and promote reviewed output into the live
fields the publishers read.

Model output lands in `*_pending` fields (see clip_yaml) and quotes.json. `--drafts`
shows it and records a human review, bound to the exact content shown: a value
that changed between printing and the locked write is not marked reviewed.
`--promote` applies only reviewed text that has not changed since, prints what
it applies, and keeps any live value it would overwrite unless `--replace`.
Recording a review and promoting both need a person at a terminal.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator, Optional

import typer
from rich.console import Console
from rich.text import Text

from ..clip_artifacts import (
    QUOTES_JSON, PipelineError, clip_dir, clip_entry, metadata_file, read_json, require_run_dir,
)
from ..config import ArtifactsBaseError
from ..clip_yaml import (
    PendingItem, apply_promotion, coerce_clip_number, content_digest,
    load_metadata as load_yaml, pending_items, record_items, update_metadata,
)
from ..clips_sheet import ClipSheetError
from ..human_gate import HumanGateError, require_human
from ..posting import (
    load_metadata,
    render_all_posts,
    render_clip_post,
    render_full_episode_post,
)

SEP = "=" * 78


class _ReviewedTextChanged(Exception):
    """The pending text changed between what was printed and the locked write."""


def run(
    episode: int = typer.Argument(..., help="Episode number, e.g. 45"),
    clip: Optional[int] = typer.Option(None, "--clip",
        help="Limit to this clip number. Without it, --promote covers everything pending."),
    full: bool = typer.Option(False, "--full",
        help="Render only the full-episode post body."),
    short: bool = typer.Option(False, "--twitter", "--short",
        help="Render the short Twitter variants instead of the long form."),
    drafts: bool = typer.Option(False, "--drafts",
        help="Show pending drafts, descriptions, chapters and quotes; record that you reviewed them."),
    show: bool = typer.Option(False, "--show",
        help="With --drafts: only display the pending text. Records nothing, needs no terminal."),
    promote: bool = typer.Option(False, "--promote",
        help="Move reviewed pending text into the live fields."),
    replace: bool = typer.Option(False, "--replace",
        help="With --promote: overwrite live text; the old text is kept under a timestamped *_previous_ key."),
    yes_new: bool = typer.Option(False, "--yes-new",
        help="With --promote: promote pending text that was not reviewed or changed since review."),
) -> None:
    console = Console()
    if show and not drafts:
        console.print(Text("--show needs --drafts (it displays the pending review text)", style="red"))
        raise typer.Exit(2)
    try:
        meta = load_metadata(episode)
    except FileNotFoundError as e:
        console.print(Text(str(e), style="red"))
        raise typer.Exit(2)

    try:
        if promote or replace or yes_new:
            require_human("promoting or overriding pending text")
        if promote:
            raise typer.Exit(_promote(console, episode, clip, replace=replace, yes_new=yes_new))
        if drafts:
            raise typer.Exit(_show_only(console, episode, clip) if show
                             else _show_and_review(console, episode, clip))
    except HumanGateError as e:
        console.print(Text(str(e), style="red"))
        raise typer.Exit(2)
    except ClipSheetError as e:
        console.print(Text(f"clip numbers: {e}", style="red"))
        raise typer.Exit(2)

    if clip is not None:
        body = render_clip_post(meta, clip, short=short)
        _print_block(console, f"Clip {clip}", body)
        return

    if full:
        _print_block(console, "Full Episode", render_full_episode_post(meta, short=short))
        return

    for label, body in render_all_posts(meta, short=short):
        _print_block(console, label, body)


def _print_block(console: Console, label: str, body: str) -> None:
    console.print(Text(f"\n{label}", style="bold cyan"))
    console.print(Text(f"{SEP}\n{body}\n{SEP}"))


def _render_item(item: PendingItem) -> str:
    if item.kind == "drafts":
        return "\n\n".join(f"{platform}:\n{text}" for platform, text in item.value.items())
    if item.kind == "chapters":
        return "\n".join(f"{c.get('timestamp')} {c.get('title')}" for c in item.value)
    return str(item.value)


def _promote(console: Console, episode: int, clip: Optional[int], *, replace: bool, yes_new: bool) -> int:
    """0: everything in scope went live. 1: something is still pending (see the
    'Still pending' lines), or nothing was promoted because review was not recorded."""
    path = metadata_file(episode)
    items = pending_items(load_yaml(path), clip_number=clip)
    if not items:
        console.print(Text("nothing pending to promote"))
        return 0

    for item in items:
        status = "" if item.reviewed else "  (not reviewed)"
        console.print(Text(f"{item.label}{status}", style="bold cyan"))
        console.print(Text(_render_item(item)))
        console.print()

    unreviewed = [item.label for item in items if not item.reviewed]
    if unreviewed and not yes_new:
        console.print(Text(
            f"not reviewed: {', '.join(unreviewed)}. Read the text above, run "
            f"`podcast posts {episode} --drafts` to record the review, then promote again. "
            "Or pass --yes-new to promote unreviewed text."), style="yellow")
        return 1

    printed = {(item.label, item.digest) for item in items}

    def apply(meta: dict[str, Any]):
        current = pending_items(meta, clip_number=clip)
        if {(i.label, i.digest) for i in current} != printed:
            raise _ReviewedTextChanged()
        return apply_promotion(meta, current, replace=replace)

    try:
        result = update_metadata(path, apply)
    except _ReviewedTextChanged:
        console.print(Text("pending text changed while this ran; nothing promoted. Run `--drafts` "
                           "again to review it.", style="yellow"))
        return 1

    for label in result.applied:
        console.print(Text(f"Promoted: {label}"))
    for line in result.still_pending:
        console.print(Text(f"Still pending: {line}", style="yellow"))
    if result.still_pending:
        console.print(Text("Exit 1: some text was kept pending, so nothing it would overwrite was changed."))
        return 1
    return 0


def _run_dir_or_none(episode: int, console: Console) -> Optional[Path]:
    """The run dir, or None when there is none. An unsafe artifacts base is warned
    about, because the quotes review is then skipped and the reader should know why."""
    try:
        return require_run_dir(episode)
    except PipelineError as e:
        if isinstance(e.__cause__, ArtifactsBaseError):
            console.print(Text(f"warning: quotes not checked: {e}", style="yellow"))
        return None


def _quotes_digest(run_dir: Path, number: int) -> Optional[str]:
    """Digest of the quotes in clip <number>'s quotes.json, or None if there is no file.
    Raises PipelineError, with a message, when the file is not readable JSON."""
    path = clip_dir(run_dir, number) / QUOTES_JSON
    if not path.exists():
        return None
    try:
        data = read_json(path)
    except (OSError, ValueError) as e:
        raise PipelineError(f"clip {number}: quotes.json is unreadable ({e}); rerun `podcast quotes`") from e
    return content_digest(data.get("quotes") if isinstance(data, dict) else None)


def _quotes_pending_review(run_dir: Optional[Path], meta: dict, clip: Optional[int],
                           console: Console) -> tuple[dict[int, tuple[str, list]], list[int]]:
    """Quotes in scope with no review recorded for their current content, and the
    clips whose quotes.json could not be read (those are reported, not skipped silently)."""
    if run_dir is None:
        return {}, []
    pending: dict[int, tuple[str, list]] = {}
    unreadable: list[int] = []
    for c in meta.get("clips") or []:
        number = coerce_clip_number(c.get("number"))
        if clip is not None and number != clip:
            continue
        try:
            digest = _quotes_digest(run_dir, number)
            if digest is None or c.get("quotes_reviewed_sha256") == digest:
                continue
            pending[number] = (digest, read_json(clip_dir(run_dir, number) / QUOTES_JSON)["quotes"])
        except (PipelineError, KeyError, TypeError, ValueError, OSError) as e:
            console.print(Text(f"clip {number}: quotes.json is unreadable ({e})", style="red"))
            unreadable.append(number)
    return pending, unreadable


def _display(console: Console, meta: dict, run_dir: Optional[Path], clip: Optional[int]) -> tuple[
        list[PendingItem], dict[int, tuple[str, list]], list[int]]:
    """Print every pending or stored draft in scope. Returns what was shown as pending."""
    shown = False
    for label, kind, stored in _stored_drafts(meta, clip):
        shown = True
        tag = " (pending: not promoted yet)" if kind == "pending" else ""
        console.print(Text(f"\n{label}{tag}", style="bold cyan"))
        console.print(Text(SEP))
        for platform, text in stored.items():
            console.print(Text(f"{platform} ({len(text)} chars)", style="bold"))
            console.print(Text(f"{text}\n"))
    items = pending_items(meta, clip_number=clip)
    for item in items:
        if item.kind == "drafts":
            continue  # shown above with the other drafts
        shown = True
        console.print(Text(f"\n{item.label} (pending: not promoted yet)", style="bold cyan"))
        console.print(Text(SEP))
        console.print(Text(f"{_render_item(item)}\n"))
    quotes, unreadable = _quotes_pending_review(run_dir, meta, clip, console)
    for number, (_digest, quote_list) in quotes.items():
        shown = True
        console.print(Text(f"\nClip {number}: quotes (pending review; clip-thumbnail refuses them until reviewed)",
                           style="bold cyan"))
        console.print(Text(SEP))
        for i, q in enumerate(quote_list, start=1):
            console.print(Text(f"q{i}: {q.get('quote')}  (highlight: {q.get('highlight')})"))
            if q.get("source"):
                console.print(Text(f"    source: {q['source']}"))
        console.print()
    if not items and not quotes and not unreadable:
        console.print(Text("no pending review" if shown else "no drafts stored"))
    return items, quotes, unreadable


def _show_only(console: Console, episode: int, clip: Optional[int]) -> int:
    """Read-only: display, record nothing, exit 0 even with pending items."""
    meta = load_yaml(metadata_file(episode))
    _items, _quotes, unreadable = _display(console, meta, _run_dir_or_none(episode, console), clip)
    return 2 if unreadable else 0


def _show_and_review(console: Console, episode: int, clip: Optional[int]) -> int:
    path = metadata_file(episode)
    meta = load_yaml(path)
    run_dir = _run_dir_or_none(episode, console)
    items, quotes, unreadable = _display(console, meta, run_dir, clip)
    if unreadable:
        return 2
    if not items and not quotes:
        return 0

    require_human("recording a review of the pending text")
    printed = {(item.label, item.digest) for item in items}

    def record(m: dict[str, Any]):
        current = {(i.label, i.digest): i for i in pending_items(m, clip_number=clip)}
        confirmed = [current[key] for key in printed if key in current]
        changed = sorted(label for (label, digest) in printed if (label, digest) not in current)
        record_items(m, confirmed)
        recorded = len(confirmed)
        for number, (digest, _quote_list) in quotes.items():
            entry = clip_entry(m, number)
            try:
                now = _quotes_digest(run_dir, number)
            except PipelineError:
                now = None
            if entry is not None and now == digest:
                entry["quotes_reviewed_sha256"] = digest
                recorded += 1
            else:
                changed.append(f"Clip {number}: quotes")
        return changed, recorded

    changed, recorded = update_metadata(path, record)
    if changed:
        console.print(Text("changed while reviewing, so not recorded: " + ", ".join(changed)
                           + f". Rerun `podcast posts {episode} --drafts` to review the new text.",
                           style="yellow"))
        return 1
    console.print(Text(f"recorded review of {recorded} pending item(s)"))
    return 0


def _stored_drafts(meta: dict, clip: Optional[int]) -> Iterator[tuple[str, str, dict]]:
    """(label, 'published' | 'pending', drafts) from episode and clip entries."""
    targets: list[tuple[str, dict]] = []
    if clip is None:
        targets.append(("Full Episode", meta.get("episode") or {}))
    for c in meta.get("clips") or []:
        number = coerce_clip_number(c.get("number"))
        if clip is None or number == clip:
            targets.append((f"Clip {number}", c))
    for label, target in targets:
        if target.get("drafts"):
            yield label, "published", target["drafts"]
        if target.get("drafts_pending"):
            yield label, "pending", target["drafts_pending"]
