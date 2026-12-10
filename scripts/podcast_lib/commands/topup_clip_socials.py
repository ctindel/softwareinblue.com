"""`podcast top-up-clip-socials EPISODE [--start YYYY-MM-DD] [--time HH:MM] [--variants V,H] [--channels ...]
[--force] [--no-asana] [--post]`.

The idempotent top-up for clip posts, for Hermes and other recurring runs. It is safe to run again at any time:
- Posts already recorded under clips[].links.buffer are never planned again.
- Each Buffer account is read live: its plan cap and its scheduled count. Free slots are filled in clip order
  (clip_schedule.fill_in_order); a clip goes out on every channel together or waits. A full plan is not an error:
  the rest stay pending with a planned date.
- Pending clips keep the Monday/Wednesday cadence from --start (default: tomorrow, America/New_York), and never a
  date on or before the last recorded clip. A clip that moves is shifted with the later ones.
- Before a post is created, Buffer is asked whether the same post already exists (channel, text and time). If it
  does, the ledger records it as already there and nothing is posted.
- The Asana clip tasks made by the tracking plan (ep<N>/clip<n> and their subtasks) get the new due dates, old -> new
  shown in the dry run. A task in Scheduled or Posted, or completed, is never moved. Nothing is ever marked complete
  here: a clip task closes only when a person (or record-url after verify) confirms the post is published.

Dry run is the default and writes nothing (it does read Buffer and Asana). --post needs a person at a terminal who types
the confirmation digest for the posts it schedules. Exit codes: 0 done or dry run; 1 failed (something may have been
created; the message says what); 2 refused (nothing was created).
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Optional

import typer

from scripts.podcast_lib import asana_client, asana_tracking as at
from scripts.podcast_lib import buffer_client as bc
from scripts.podcast_lib import buffer_publish as bp
from scripts.podcast_lib import clip_schedule as cs
from scripts.podcast_lib import drive_share, outbound
from scripts.podcast_lib.clip_artifacts import handles_from_meta
from scripts.podcast_lib.commands.publish_clip_socials import CHANNELS, plan_clip
from scripts.podcast_lib.posting import load_metadata, metadata_path, render_clip_post
from scripts.podcast_lib.release.timeutil import SHOW_ZONE


@dataclass
class ClipWork:
    number: int
    planned: list[bp.Planned]          # pending posts (not recorded) that pass the platform limits
    skipped: list[str]
    refs: dict[str, Any]
    recorded: dict[str, Any] = field(default_factory=dict)
    scheduled: bool = False


def _ny_date(iso: str) -> date:
    return datetime.fromisoformat(iso).astimezone(SHOW_ZONE).date()


def clip_work(meta: dict[str, Any], episode: int, number: int, wanted: tuple[str, ...],
              keys: tuple[str, ...]) -> ClipWork:
    clip = bp.clip_of(meta, number)
    recorded = dict((clip.get("links") or {}).get("buffer") or {})
    refs = {v: drive_share.clip_ref(episode, number, v) for v in wanted}
    probed = {v: drive_share.video_info(refs[v]) for v in wanted}
    text = render_clip_post(meta, number)
    short = render_clip_post(meta, number, short=True)
    bp.check_text(text)
    bp.check_text(short)
    planned, skipped = plan_clip(clip=number, wanted=wanted, keys=keys, refs=refs, probed=probed, text=text,
                                 short_text=short, due="")
    return ClipWork(number=number, planned=[p for p in planned if p.record_key not in recorded], skipped=skipped,
                    refs=refs, recorded=recorded)


def recorded_dates(works: list[ClipWork]) -> Optional[date]:
    days = [_ny_date(entry["due_at"]) for w in works for entry in w.recorded.values() if entry.get("due_at")]
    return max(days) if days else None


def run(
    episode: int = typer.Argument(..., help="Episode number, e.g. 46"),
    start: str = typer.Option("", "--start", help="First day the cadence may use (YYYY-MM-DD). Default: tomorrow."),
    time: str = typer.Option(at.DEFAULT_TIME, "--time", help="Time of day in America/New_York (HH:MM)."),
    variants: str = typer.Option("V,H", "--variants", help="V, H or V,H."),
    channels: str = typer.Option("", "--channels", help="Any of: linkedin_page, linkedin_profile, x, instagram, facebook."),
    force: bool = typer.Option(False, "--force", help="Rerun after a run that may have created a post (check Buffer first)."),
    no_asana: bool = typer.Option(False, "--no-asana", help="Do not read or move the Asana due dates."),
    post: bool = typer.Option(False, "--post", help="Really schedule the free slots and move the Asana dates."),
) -> None:
    try:
        meta = load_metadata(episode)
        wanted = bp.parse_variants(variants)
        keys = bp.parse_channels(channels, CHANNELS)
        today = datetime.now(SHOW_ZONE).date()
        first = date.fromisoformat(start) if start else today + timedelta(days=1)
        numbers = sorted(c["number"] for c in meta["clips"])
        works = [clip_work(meta, episode, n, wanted, keys) for n in numbers]
    except (bp.PublishRefused, bc.BufferRefused, at.TrackingError, KeyError, ValueError, TypeError,
            FileNotFoundError) as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(2)

    # Live Buffer state, per account: channels, plan cap and scheduled count. Read only. An account that cannot be
    # read has no free slots, so its clips stay pending; a channel that is not connected is reported and left out.
    free: dict[str, int] = {}
    refused: dict[str, str] = {}
    chans_by_account: dict[str, dict[str, bc.Channel]] = {}
    for account in sorted({p.account for w in works for p in w.planned}):
        needed = tuple(dict.fromkeys(p.channel_key for w in works for p in w.planned if p.account == account))
        try:
            chans, cap = bp.dry_plan(needed, account)
        except bp.PublishRefused as e:
            refused[account] = str(e)
            free[account] = 0
            continue
        chans_by_account[account] = chans
        free[account] = cap.free
        typer.echo(f"account {account}: {cap.scheduled} of {cap.cap} scheduled, {cap.free} free")
    for account, msg in refused.items():
        typer.echo(f"account {account}: refused, its clips stay pending: {msg}", err=True)
    for w in works:
        kept = []
        for p in w.planned:
            if p.account in chans_by_account and p.channel_key not in chans_by_account[p.account]:
                typer.echo(f"not connected: {p.label} ({p.channel_key} is not connected in Buffer); not posted")
                continue
            if p.account in chans_by_account:
                p.channel = chans_by_account[p.account][p.channel_key]
                p.payload["channelId"] = p.channel.id
            kept.append(p)
        w.planned = kept

    pending = [w for w in works if w.planned]
    start_eff = cs.start_after(recorded_dates(works), first)
    dates = cs.planned_clip_dates([w.number for w in pending], start=start_eff)
    clips = [(w.number, Counter(p.account for p in w.planned)) for w in pending]
    scheduled_nums, pending_nums = cs.fill_in_order(clips, free)
    by_number = {w.number: w for w in works}
    for n in scheduled_nums:
        by_number[n].scheduled = True

    dt_of: dict[int, datetime] = {n: at.local_instant(dates[n], time) for n in dates}
    now = datetime.now(SHOW_ZONE)
    for n in scheduled_nums:
        if dt_of[n] <= now:
            typer.echo(f"refused: clip {n} is planned for {dt_of[n].isoformat()}, which is not in the future; "
                       "pass a later --start", err=True)
            raise typer.Exit(2)
    for w in pending:
        due_iso = dt_of[w.number].isoformat(timespec="seconds")
        for p in w.planned:
            p.payload["dueAt"] = due_iso
    for w in works:
        if w.skipped:
            for s in w.skipped:
                typer.echo(f"skipped {s}")

    for n in scheduled_nums:
        channels_now = ", ".join(sorted({p.channel_key for p in by_number[n].planned}))
        typer.echo(f"clip {n}: schedule now for {dt_of[n].isoformat(timespec='minutes')} on {channels_now}")
    for n in pending_nums:
        typer.echo(f"clip {n}: pending, planned for {dt_of[n].isoformat(timespec='minutes')} "
                   "(waits for free slots on every account it needs)")
    if not pending:
        typer.echo("nothing to schedule: every clip is recorded or was skipped on every platform")

    # Asana due dates: clip tasks this tool made. Read only unless --post.
    moves: list[at.DueMove] = []
    if not no_asana and pending:
        try:
            client = asana_client.AsanaClient(asana_client.load_token(), writes_enabled=post)
            remote = at.load_remote(client)
            new_due = {k: dt_of[w.number] for w in pending for k in at.clip_keys_for(episode, w.number)}
            moves = at.plan_due_moves(remote, new_due)
        except (at.TrackingError, asana_client.AsanaError, OSError, ValueError) as e:
            typer.echo(f"asana: not read, no due dates moved ({e})", err=True)
            moves = []
        for m in moves:
            old = m.old.isoformat(timespec="minutes") if m.old else "none"
            if m.action is None:
                typer.echo(f"asana {m.key}: {old} stays ({m.reason})")
            else:
                typer.echo(f"asana {m.key}: {old} -> {m.new.isoformat(timespec='minutes')}")

    if not post:
        typer.echo("dry run: nothing scheduled and no Asana date moved. Add --post to do it.")
        raise typer.Exit(2 if refused else 0)

    # --post: schedule the free slots, one clip at a time, in order. A failure stops the run.
    scheduled_work = [by_number[n] for n in scheduled_nums if by_number[n].planned]
    if not scheduled_work:
        typer.echo("nothing to schedule now (no free slots)")
    else:
        digest_refs = {f"clip{w.number}_{v}": w.refs[v] for w in scheduled_work for v in wanted
                       if any(p.record_key.endswith(f"_{v}") for p in w.planned)}
        s_planned = [p for w in scheduled_work for p in w.planned]
        digest = bp.approval_digest(s_planned, digest_refs)
        typer.echo(f"confirmation digest {digest} for {len(s_planned)} post(s) in clips "
                   f"{', '.join(str(w.number) for w in scheduled_work)}")
        try:
            bp.require_typed_digest(digest)
            outbound.require_approval(
                f"scheduling clip posts for episode {episode} via Buffer (top-up; the clip files become public)")
            handles = handles_from_meta(meta)
            allowed = bp.link_allowlist(meta)
            for w in scheduled_work:
                host_clip(episode, w, wanted)
                outcomes = bp.execute_accounts(
                    gate=lambda: None, planned=w.planned, meta_path=metadata_path(episode),
                    locate=bp.clip_locator(w.number), client_factory=lambda a: bc.BufferClient(bc.load_key(account=a)),
                    handles=handles, allowed_links=allowed, force=force)
                bp.report(outcomes)
                if bp.exit_code(outcomes):
                    typer.echo(f"stopped after clip {w.number}: fix the account named above, then rerun (posts already "
                               "created are recorded and will not be posted again)", err=True)
                    raise typer.Exit(bp.exit_code(outcomes))
        except bp.PublishRefused as e:
            typer.echo(f"refused: {e}", err=True)
            raise typer.Exit(2)
        except (bp.PublishFailed, drive_share.DriveError, bc.BufferError, ValueError) as e:
            typer.echo(f"failed: {e}", err=True)
            raise typer.Exit(1)

    if moves and not no_asana:
        try:
            client = asana_client.AsanaClient(asana_client.load_token(), writes_enabled=True)
            remote = at.load_remote(client)
            actions = [m.action for m in at.plan_due_moves(remote, {m.key: m.new for m in moves}) if m.action]
            counts = at.execute(client, [], actions, remote)
            typer.echo(f"asana: {counts.updated} due date(s) moved; no task was marked complete")
        except (at.TrackingError, asana_client.AsanaError, OSError, ValueError) as e:
            typer.echo(f"failed: Asana due dates not moved ({e}); the Buffer posts above are unaffected", err=True)
            raise typer.Exit(1)
    typer.echo("done. Recorded under clips[].links.buffer; pending clips are planned, not posted.")


def host_clip(episode: int, work: ClipWork, wanted: tuple[str, ...]) -> None:
    """Host this clip's variants (once each) and point its planned posts at the public URLs."""
    for v in wanted:
        if not any(p.record_key.endswith(f"_{v}") for p in work.planned):
            continue
        url = drive_share.host_ref(work.refs[v], episode)
        for p in work.planned:
            if p.record_key.endswith(f"_{v}"):
                p.payload["assets"] = bc.linkedin_video_assets(url)
