"""`podcast top-up-clip-socials EPISODE [--start YYYY-MM-DD] [--time HH:MM] [--variants V,H] [--channels ...]
[--force] [--no-asana] [--allow-foreign-owner] [--unattended --max-posts N] [--post]`.

The idempotent top-up for clip posts (Hermes and other recurring runs). Safe to run again:
- Posts recorded under clips[].links.buffer are never planned again. A post Buffer already holds (same channel, text
  and time) is recorded in the ledger, not posted and not refused.
- Each account is read live (plan cap, scheduled count). Free slots fill in clip order (clip_schedule.fill_in_order);
  a clip goes out on every channel together or waits. A full plan is not an error.
- A clip with a pending marker keeps the time its marker stored, so a forced rerun posts at the same instant.
  Other pending clips keep the Monday/Wednesday cadence from --start (default: tomorrow, America/New_York).
- Asana: only clips with nothing recorded and nothing pending before this run move. A clip scheduled in this run moves
  to its post time (also after a later failure, from the ledger). A pending clip's planned date moves only with the
  approval (the typed digest covers the Asana moves as well as the posts). Tasks in Scheduled, Posted or completed never
  move. Nothing is marked complete.
- An account that cannot be read does nothing: its clips stay pending, no date moves for them, and --post exits 2.

Dry run is the default and writes nothing (it reads Buffer and Asana, and shows the text, payloads and file details).

--post needs a person at a terminal who types the confirmation digest, unless --unattended is given (see
scripts/podcast_lib/unattended.py): then nothing is asked, and the run fails closed (refused entirely) on any check:
promoted text only, Drive files owned by this account, exact file names, pending
marker, no --force, no ownership override, at most --max-posts posts (whole clips only; a cap smaller
than one clip is refused). A platform that skips a clip (a limit it cannot take, an unconnected channel)
is a skip, not a refusal: the clip still posts on the other platforms. Every post is logged and summarized.

Exit codes: 0 done or dry run; 1 failed (something may have been created: the message lists it, and the shared URLs
are printed); 2 refused (nothing was created).
"""
from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Optional

import typer

from scripts.podcast_lib import asana_client
from scripts.podcast_lib import asana_tracking as at
from scripts.podcast_lib import buffer_client as bc
from scripts.podcast_lib import buffer_publish as bp
from scripts.podcast_lib import clip_schedule as cs
from scripts.podcast_lib import clip_files, clip_quote_gate, drive_share, outbound, posting, unattended as ua
from scripts.podcast_lib.clip_artifacts import handles_from_meta
from scripts.podcast_lib.commands.publish_clip_socials import CHANNELS, plan_clip
from scripts.podcast_lib.posting import load_metadata, metadata_path, render_clip_post
from scripts.podcast_lib.release.timeutil import SHOW_ZONE
from scripts.podcast_lib.yaml_io import load_mapping


@dataclass
class ClipWork:
    number: int
    planned: list[bp.Planned]                       # pending posts that pass the platform limits
    skipped: list[str]
    refs: dict[str, Any]
    recorded: dict[str, Any] = field(default_factory=dict)
    markers: dict[str, Any] = field(default_factory=dict)

    @property
    def touched(self) -> bool:
        """Something for this clip is on Buffer or may be (a recorded post or a pending marker) before this run."""
        return bool(self.recorded or self.markers)


def _ny_date(iso: str) -> date:
    return datetime.fromisoformat(iso).astimezone(SHOW_ZONE).date()


def postable_keys(keys: tuple[str, ...]) -> tuple[str, ...]:
    """The wanted channels that can still post: connected in Buffer, or on an account that cannot be read (its clips
    keep needing their files, so that refusal is unchanged). A channel that is not connected (Facebook, until it is
    added) cannot post, so it does not need a file. Read only."""
    out: list[str] = []
    for account in bc.ACCOUNTS:
        subset = tuple(k for k in keys if bc.account_of(k) == account)
        if not subset:
            continue
        try:
            with bc.BufferClient(bc.load_key(account=account)) as client:
                org_id, _ = bc.resolve_org(client)
                connected = bc.resolve_channels(client, org_id, subset)
        except (bc.BufferError, ValueError):
            out += subset  # unknown: treated as postable
            continue
        out += [k for k in subset if k in connected]
    return tuple(out)


def clip_work(meta: dict[str, Any], episode: int, number: int, wanted: tuple[str, ...],
              keys: tuple[str, ...], *, allow_foreign_owner: bool, postable: tuple[str, ...]) -> ClipWork:
    clip = bp.clip_of(meta, number)
    links = clip.get("links") or {}
    recorded = dict(links.get("buffer") or {})
    markers = dict(links.get("buffer_pending") or {})
    # A variant needs its file only while one of its postable channels is still to post: a clip fully on Buffer, or
    # whose only missing channel is not connected, needs no file.
    todo = tuple(v for v in wanted if any(bc.record_key(k, v) not in recorded for k in postable))
    refs = {v: drive_share.clip_ref(episode, number, v, allow_foreign_owner=allow_foreign_owner) for v in todo}
    probed = {v: drive_share.video_info(refs[v]) for v in todo}
    text = render_clip_post(meta, number)
    short = render_clip_post(meta, number, short=True)
    bp.check_text(text)
    bp.check_text(short)
    planned, skipped = plan_clip(clip=number, wanted=todo, keys=keys, refs=refs, probed=probed, text=text,
                                 short_text=short, due="")
    return ClipWork(number=number, planned=[p for p in planned if p.record_key not in recorded], skipped=skipped,
                    refs=refs, recorded=recorded, markers=markers)


def _fixed_due(work: ClipWork) -> Optional[datetime]:
    """The time this clip's variants already have: what a pending marker or a recorded post stored. A clip that is
    part posted keeps that day for the rest, so its variants never split across days. Times that disagree refuse."""
    dues = {datetime.fromisoformat(e["due_at"]) for e in [*work.markers.values(), *work.recorded.values()]
            if e.get("due_at")}
    if len(dues) > 1:
        raise bp.PublishRefused(f"clip {work.number}: its recorded and pending posts name different times "
                                f"{sorted(d.isoformat() for d in dues)}; check Buffer and fix the ledger by hand")
    return dues.pop() if dues else None


def recorded_dates(works: list[ClipWork]) -> Optional[date]:
    days = [_ny_date(e["due_at"]) for w in works for e in w.recorded.values() if e.get("due_at")]
    return max(days) if days else None


def plan_digest(posts_digest: str, moves: list[at.DueMove]) -> str:
    """The digest the person types: the posts' digest plus every Asana date that will move."""
    body = posts_digest + "|" + "|".join(f"{m.key}={m.new.isoformat()}" for m in sorted(moves, key=lambda m: m.key)
                                         if m.action is not None)
    return hashlib.sha256(body.encode()).hexdigest()[:8]


def host_clip(episode: int, work: ClipWork, wanted: tuple[str, ...], shared: list[str], *,
              unattended: bool = False) -> None:
    """Host this clip's variants (once each) and point its planned posts at the public URLs. Each URL is kept in
    `shared` so a failure can say which files became public."""
    for v in wanted:
        if not any(p.record_key.endswith(f"_{v}") for p in work.planned):
            continue
        url = drive_share.host_ref(work.refs[v], episode, approved_unattended=unattended)
        shared.append(url)
        for p in work.planned:
            if p.record_key.endswith(f"_{v}"):
                p.payload["assets"] = bc.linkedin_video_assets(url)


def run(
    episode: int = typer.Argument(..., help="Episode number, e.g. 46"),
    start: str = typer.Option("", "--start", help="First day the cadence may use (YYYY-MM-DD). Default: tomorrow."),
    time: str = typer.Option(at.DEFAULT_TIME, "--time", help="Time of day in America/New_York (HH:MM)."),
    variants: str = typer.Option("V,H", "--variants", help="V, H or V,H."),
    channels: str = typer.Option("", "--channels", help="Any of: linkedin_page, x, instagram, facebook."),
    force: bool = typer.Option(False, "--force", help="Rerun after a run that may have created a post (check Buffer first)."),
    no_asana: bool = typer.Option(False, "--no-asana", help="Do not read or move the Asana due dates."),
    allow_foreign_owner: bool = typer.Option(False, "--allow-foreign-owner",
                                             help="Use a Drive file this account does not own (not in unattended mode)."),
    unattended: bool = typer.Option(False, "--unattended", help="No typed digest; fail closed on every check. Needs --post."),
    max_posts: int = typer.Option(ua.DEFAULT_MAX_POSTS, "--max-posts", help="Unattended: most posts per run."),
    post: bool = typer.Option(False, "--post", help="Really schedule the free slots and move the Asana dates."),
) -> None:
    if unattended and (not post or force or allow_foreign_owner):
        typer.echo("refused: --unattended needs --post and never takes --force or --allow-foreign-owner", err=True)
        raise typer.Exit(2)
    try:
        meta = load_metadata(episode)
        clip_quote_gate.require([(episode, c["number"]) for c in meta["clips"]], posting.REPO_ROOT, meta=meta,
                                overridable=False)
        wanted = bp.parse_variants(variants)
        keys = bp.parse_channels(channels, CHANNELS)
        first = date.fromisoformat(start) if start else datetime.now(SHOW_ZONE).date() + timedelta(days=1)
        postable = postable_keys(keys)
        works = [clip_work(meta, episode, n, wanted, keys, allow_foreign_owner=allow_foreign_owner,
                           postable=postable)
                 for n in sorted(c["number"] for c in meta["clips"])]
    except (bp.PublishRefused, bc.BufferRefused, at.TrackingError, KeyError, ValueError, TypeError,
            FileNotFoundError, clip_files.ClipFileError, drive_share.DriveError) as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(2)

    # Live Buffer state, per account. Read only. An account that cannot be read has no free slots, so its clips wait.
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
            typer.echo(f"account {account}: refused, nothing is done for it: {bp.terminal_text(e)}", err=True)
            continue
        chans_by_account[account] = chans
        free[account] = cap.free
        typer.echo(f"account {account}: {cap.scheduled} of {cap.cap} scheduled, {cap.free} free")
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

    # The same text checks as the live post, dry run included: a draft that would be refused must fail here.
    handles = handles_from_meta(meta)
    allowed = bp.link_allowlist(meta)
    try:
        bp.validate_payloads([p for w in works for p in w.planned], handles, allowed)
    except bp.PublishRefused as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(2)
    pending = [w for w in works if w.planned]
    blocked = {w.number for w in pending if any(p.account in refused for p in w.planned)}
    try:
        fixed = {w.number: d for w in pending if (d := _fixed_due(w)) is not None}
    except bp.PublishRefused as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(2)
    anchors = [d for d in [recorded_dates(works), *(f.date() for f in fixed.values())] if d]
    start_eff = cs.start_after(max(anchors) if anchors else None, first)
    cadence = [w.number for w in pending if w.number not in fixed]
    dates = cs.planned_clip_dates(cadence, start=start_eff)
    dt_of: dict[int, datetime] = dict(fixed)
    for n in cadence:
        dt_of[n] = at.local_instant(dates[n], time)
    now = datetime.now(SHOW_ZONE)
    # A clip whose fixed time (a pending marker or a recorded post) has passed cannot be planned at that time again.
    # It waits for a person alone: it must not refuse the run, or every later clip would wait on it (F-17).
    stranded = {n for n, d in fixed.items() if d <= now}
    for n in sorted(stranded):
        typer.echo(f"clip {n}: its recorded time {dt_of[n].isoformat(timespec='minutes')} has passed; its remaining "
                   "posts are not scheduled: check Buffer by hand, then decide")
    clips = [(w.number, Counter(p.account for p in w.planned)) for w in pending if w.number not in stranded]
    scheduled_nums, pending_nums = cs.fill_in_order(clips, free)
    cut_by_cap: set[int] = set()
    if unattended:  # the cap trims to whole clips: what fits in the run goes, the rest waits for a later run
        kept, total = [], 0
        for n in scheduled_nums:
            size = len(next(w for w in pending if w.number == n).planned)
            if total + size > max_posts:
                break
            kept.append(n)
            total += size
        cut_by_cap = set(scheduled_nums[len(kept):])
        if scheduled_nums and not kept:  # not even the first clip fits: a misconfigured cap, not a full plan
            first_cut = scheduled_nums[0]
            size = len(next(w for w in pending if w.number == first_cut).planned)
            typer.echo(f"refused: --max-posts {max_posts} is smaller than one clip: clip {first_cut} needs {size} "
                       "posts; raise --max-posts (a clip is never split). Nothing was created.", err=True)
            raise typer.Exit(2)
        pending_nums = sorted(cut_by_cap | set(pending_nums))
        scheduled_nums = kept
    by_number = {w.number: w for w in works}
    for n in scheduled_nums:
        if dt_of[n] <= now:
            typer.echo(f"refused: clip {n} is planned for {dt_of[n].isoformat()}, which is not in the future; "
                       "pass a later --start", err=True)
            raise typer.Exit(2)
        for p in by_number[n].planned:
            p.payload["dueAt"] = dt_of[n].isoformat(timespec="seconds")
    for n in pending_nums:
        for p in by_number[n].planned:
            p.payload["dueAt"] = dt_of[n].isoformat(timespec="seconds")
    for w in works:
        for s in w.skipped:
            typer.echo(f"skipped {s}")

    # Plan: what would be sent, and the file details, for every clip scheduled now.
    for n in scheduled_nums:
        w = by_number[n]
        typer.echo(f"clip {n}: schedule now for {dt_of[n].isoformat(timespec='minutes')}")
        bp.print_post_details({v: w.refs[v] for v in wanted if any(p.record_key.endswith(f"_{v}") for p in w.planned)})
        for p in w.planned:
            typer.echo(f"  {p.label} -> {bp.show(p.channel.name) if p.channel else p.channel_key} "
                       f"(account {p.account}) at {p.payload['dueAt']}")
        bp.print_payloads(w.planned)
    for n in pending_nums:
        why = "waits for free slots on every account it needs"
        if n in blocked:
            why = "waits: an account that cannot be read"
        if n in cut_by_cap:
            why = f"waits: the unattended cap of {max_posts} posts per run is reached"
        typer.echo(f"clip {n}: pending, planned for {dt_of[n].isoformat(timespec='minutes')} ({why})")
    if not pending:
        typer.echo("nothing to schedule: every clip is recorded or was skipped on every platform")

    # Asana: the moves. Clips untouched before this run; a clip needing an unreadable account never moves.
    moves: list[at.DueMove] = []
    if not no_asana and pending:
        try:
            client = asana_client.AsanaClient(asana_client.load_token(), writes_enabled=False)
            remote = at.load_remote(client)
            new_due = {k: dt_of[w.number] for w in pending if not w.touched and w.number not in blocked
                       and (not unattended or w.number in scheduled_nums)
                       for k in at.clip_keys_for(episode, w.number)}
            moves = at.plan_due_moves(remote, new_due)
        except (at.TrackingError, asana_client.AsanaError, OSError, ValueError) as e:
            typer.echo(f"asana: not read, no due dates moved ({bp.terminal_text(e)})", err=True)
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

    # --- post ---
    s_works = [by_number[n] for n in scheduled_nums if by_number[n].planned]
    if unattended:
        reasons: list[str] = ua.marker_reasons({w.number: w.markers for w in works})  # whatever the filters select
        for w in s_works:
            reasons += ua.clip_reasons(meta=meta, episode=episode, clip=w.number, variants=w.refs, markers={})
        if refused:
            reasons += [f"account {a} cannot be read: {bp.terminal_text(m)}" for a, m in refused.items()]
        if reasons:
            typer.echo("refused, unattended (nothing was created): " + "; ".join(reasons), err=True)
            raise typer.Exit(2)
    s_planned = [p for w in s_works for p in w.planned]
    digest_refs = {f"clip{w.number}_{v}": w.refs[v] for w in s_works for v in wanted
                   if any(p.record_key.endswith(f"_{v}") for p in w.planned)}
    posts_digest = bp.approval_digest(s_planned, digest_refs) if s_planned else "none"
    digest = plan_digest(posts_digest, moves)
    if not unattended:
        typer.echo(f"confirmation digest {digest} for {len(s_planned)} post(s) and "
                   f"{sum(1 for m in moves if m.action)} Asana date(s)")
        try:
            bp.require_typed_digest(digest)
            bp._gate(lambda: outbound.require_approval(
                f"scheduling clip posts for episode {episode} via Buffer (top-up; the clip files become public)"))
        except bp.PublishRefused as e:
            typer.echo(f"refused: {e}", err=True)
            raise typer.Exit(2)

    code = 0
    shared: list[str] = []
    created: list[dict[str, Any]] = []
    for w in s_works:
        try:
            outcomes = bp.execute_accounts(
                gate=lambda: None, planned=w.planned, meta_path=metadata_path(episode),
                locate=bp.clip_locator(w.number), client_factory=lambda a: bc.BufferClient(bc.load_key(account=a)),
                handles=handles, allowed_links=allowed,
                before_writes=lambda w=w: host_clip(episode, w, wanted, shared, unattended=unattended),
                force=force, record_existing=True)
        except bp.PublishRefused as e:
            typer.echo(f"refused: {bp.terminal_text(e)}", err=True)
            code = 2
            break
        except (bp.PublishFailed, drive_share.DriveError, bc.BufferError, ValueError) as e:
            typer.echo(f"failed: {bp.terminal_text(e)}", err=True)
            code = 1
            break
        by_key = {p.record_key: p for p in w.planned}
        made = [ua.entry(episode=episode, clip=w.number, channel=by_key[rk].channel.name,
                         account=by_key[rk].account, due_at=by_key[rk].payload["dueAt"],
                         file=w.refs[rk.split("_")[-1]].name, text=by_key[rk].payload["text"], post_id=post_id)
                for o in outcomes for rk, post_id in (o.result.created if o.result else [])]
        created += made
        if unattended and made:  # logged first; a failed write is reported with the ids, never a traceback that hides them
            try:
                ua.log_entries(made)
            except OSError as e:
                typer.echo(f"failed: the unattended log could not be written ({bp.terminal_text(e)}); posts created: "
                           + ", ".join(f"{m['channel']}={m['post_id']}" for m in made), err=True)
                code = max(code, 1)
        bp.report(outcomes)
        if bp.exit_code(outcomes):
            code = bp.exit_code(outcomes)
            typer.echo(f"stopped after clip {w.number}: fix the account named above, then rerun (posts already "
                       "created are recorded and will not be posted again)", err=True)
            break

    # Asana, after the posts: reconcile from the ledger, so a clip recorded before a later failure still moves.
    asana_code = 0
    if not no_asana and (created or moves):
        try:
            client = asana_client.AsanaClient(asana_client.load_token(), writes_enabled=True)
            remote = at.load_remote(client)
            ledger = load_mapping(metadata_path(episode))
            recorded_now = {w.number for w in s_works if (bp.clip_of(ledger, w.number).get("links") or {}).get("buffer")}
            due_now = {k: dt_of[w.number] for w in s_works if not w.touched and w.number in recorded_now
                       for k in at.clip_keys_for(episode, w.number)}
            if not unattended:
                due_now.update({m.key: m.new for m in moves if m.action is not None and m.key not in due_now})
            actions = [m.action for m in at.plan_due_moves(remote, due_now) if m.action]
            counts = at.execute(client, [], actions, remote)
            typer.echo(f"asana: {counts.updated} due date(s) moved; no task was marked complete")
        except (at.TrackingError, asana_client.AsanaError, OSError, ValueError) as e:
            typer.echo(f"failed: Asana due dates not moved ({bp.terminal_text(e)}); the Buffer posts above are "
                       "unaffected", err=True)
            asana_code = 1

    if shared:
        typer.echo("shared (public) URLs from this run: " + " ".join(shared))
    if created:
        for line in ua.summary_lines(created):
            typer.echo(bp.terminal_text(line, limit=2000))
    if refused:
        code = max(code, 2)
    if created and code == 2:  # refused and something created on another account: that is a failure (exit 1)
        code = 1
    code = max(code, asana_code)
    if code == 0:
        typer.echo("done. Recorded under clips[].links.buffer; pending clips are planned, not posted.")
    raise typer.Exit(code)
