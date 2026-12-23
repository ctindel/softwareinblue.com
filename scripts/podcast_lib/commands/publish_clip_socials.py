"""`podcast publish-clip-socials EPISODE CLIP --publish-at ISO [--variants V,H] [--channels ...] [--force] [--post]`.

A clip on the social channels of both Buffer accounts:
- account a: LinkedIn page softwareinblue only (linkedin_page). The personal LinkedIn profile is posted by hand,
  so no clip command targets it, by default or by name;
- account b: X (x), Instagram (instagram) and Facebook (facebook, only once it is connected; until then it is
  reported as not connected).
Each variant (V = vertical, H = horizontal) is its own video post on each channel, with the same text (X gets its
own short text, from the clip_twitter template). The clip file is any video container named
SIB_E<N>_clip<I><V|H>.<ext> when it is here, else the file already in Drive under Episode<NN> (drive_share.clip_ref).
It must be one Buffer takes (mp4, mov, m4v, avi, webm) and at most 1 GiB. It is made public on Drive (drive_share.host_ref,
permanent) and handed to Buffer as the video URL. A local file that is not yet in Drive is uploaded first.

Per-platform limits (platform_limits, sources cited there) are checked before anything is shared. A variant that
breaks one platform's length, size, aspect or text limit is skipped for that platform only, and the reason is
printed; the other platforms still post.

Dry run is the default: it prints the exact payloads, the files (name, size, md5 or Drive id), the Drive plan (folder,
owner), each account's channels and plan cap, and any skipped platform. --post makes the files public and schedules.
It needs a person at a terminal who types the confirmation digest printed for this exact plan, unless --unattended
(unattended.py: no digest, every check fails closed). Each account is run on
its own: a failure on one is reported and the other still runs; a rerun posts only what is not yet recorded.
Exit codes: 0 done or dry run; 1 failed; 2 refused (nothing was created).
"""
from __future__ import annotations

from typing import Any, Optional

import typer

from scripts.podcast_lib import buffer_client as bc
from scripts.podcast_lib import buffer_publish as bp
from scripts.podcast_lib import clip_files, clip_quote_gate, drive_share, outbound, platform_limits, posting, unattended as ua
from scripts.podcast_lib.clip_artifacts import handles_from_meta
from scripts.podcast_lib.posting import load_metadata, metadata_path, render_clip_post

CHANNELS = ("linkedin_page", "x", "instagram", "facebook")  # never linkedin_profile (owner decision)
LABELS = {"x": "X", "instagram": "Instagram Reel", "facebook": "Facebook Reel"}
PLACEHOLDER = bp.UNHOSTED_VIDEO


def _label(channel_key: str, clip: int, variant: str) -> str:
    if channel_key.startswith("linkedin"):
        return f"LinkedIn {channel_key} clip {clip} {variant}"
    return f"{LABELS[channel_key]} clip {clip} {variant}"


def _metadata(channel_key: str) -> Optional[dict[str, Any]]:
    """Per-service metadata the create_post schema asks for. Reels for Instagram and Facebook (their limits apply)."""
    if channel_key == "instagram":
        return {"instagram": {"type": "reel", "shouldShareToFeed": True}}
    if channel_key == "facebook":
        return {"facebook": {"type": "reel"}}
    return None


def plan_clip(*, clip: int, wanted: tuple[str, ...], keys: tuple[str, ...], refs: dict, probed: dict,
              text: str, short_text: str, due: str) -> tuple[list[bp.Planned], list[str]]:
    """The create_post plan for one clip: every variant on every channel it fits. Returns (planned, skipped reasons).
    Shared by publish-clip-socials and top-up-clip-socials, so both apply the same limits and labels."""
    planned: list[bp.Planned] = []
    skipped: list[str] = []
    for v in wanted:
        for ch in keys:
            body = short_text if ch == "x" else text
            label = _label(ch, clip, v)
            reasons = platform_limits.skip_reasons(ch, probed[v], refs[v].size, body)
            if reasons:
                skipped.append(f"{label}: {'; '.join(reasons)}")
                continue
            planned.append(bp.Planned(
                channel_key=ch, record_key=bc.record_key(ch, v), label=label, channel=None,
                account=bc.account_of(ch),
                payload=bc.build_create_args(channel_id="", text=body, due_at=due, metadata=_metadata(ch),
                                             assets=bc.linkedin_video_assets(PLACEHOLDER))))
    return planned, skipped


def run(
    episode: int = typer.Argument(..., help="Episode number, e.g. 46"),
    clip: int = typer.Argument(..., help="Clip number, e.g. 1"),
    publish_at: str = typer.Option(..., "--publish-at", help="When to publish (ISO). No offset = America/New_York."),
    variants: str = typer.Option("V,H", "--variants", help="Which clip files to post: V, H or V,H."),
    channels: str = typer.Option("", "--channels", help="Any of: linkedin_page, x, instagram, "
                                                        "facebook. Default: all."),
    force: bool = typer.Option(False, "--force", help="Rerun after a run that may have created a post (check Buffer first)."),
    allow_fallback_account: bool = typer.Option(False, "--allow-fallback-account",
                                                help="If the first gws account is refused, try the next one."),
    allow_foreign_owner: bool = typer.Option(False, "--allow-foreign-owner",
                                             help="Use a Drive file this account does not own (not in unattended mode)."),
    unattended: bool = typer.Option(False, "--unattended", help="No typed digest; fail closed on every check. Needs --post."),
    max_posts: int = typer.Option(ua.DEFAULT_MAX_POSTS, "--max-posts", help="Unattended: most posts per run."),
    post: bool = typer.Option(False, "--post", help="Really share publicly and schedule. Default: dry run."),
) -> None:
    if unattended and (not post or force or allow_foreign_owner or allow_fallback_account):
        typer.echo("refused: --unattended needs --post and never takes --force, --allow-foreign-owner or "
                   "--allow-fallback-account", err=True)
        raise typer.Exit(2)
    try:
        meta = load_metadata(episode)
        info = bp.clip_of(meta, clip)
        clip_quote_gate.require([(episode, clip)], posting.REPO_ROOT, meta=meta, overridable=False)
        due = bc.eastern_due_at(publish_at)
        wanted = bp.parse_variants(variants)
        keys = bp.parse_channels(channels, CHANNELS)
        refs = {v: drive_share.clip_ref(episode, clip, v, allow_foreign_owner=allow_foreign_owner) for v in wanted}
        probed = {v: drive_share.video_info(refs[v]) for v in wanted}
        text = render_clip_post(meta, clip)
        short_text = render_clip_post(meta, clip, short=True)
        bp.check_text(text)
        bp.check_text(short_text)
        handles = handles_from_meta(meta)
        allowed = bp.link_allowlist(meta)
    except (bp.PublishRefused, bc.BufferRefused, clip_files.ClipFileError, drive_share.DriveError, KeyError,
            ValueError, TypeError, FileNotFoundError) as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(2)

    planned, skipped = plan_clip(clip=clip, wanted=wanted, keys=keys, refs=refs, probed=probed, text=text,
                                 short_text=short_text, due=due)
    try:
        bp.validate_payloads(planned, handles, allowed)
    except bp.PublishRefused as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(2)
    for s in skipped:
        typer.echo(f"skipped {s}")
    if not planned:
        typer.echo("refused: every platform was skipped for these clips (see the reasons above); nothing was created",
                   err=True)
        raise typer.Exit(2)
    # Channels are read first (read only; the digest does not cover channel ids). A channel that is not connected
    # sends nothing, and a variant with no connected channel is not made public.
    unread = bp.dry_preview(planned)
    refs = {v: r for v, r in refs.items()
            if any(p.channel is not None and p.record_key.endswith(f"_{v}") for p in planned)}
    if not any(p.channel is not None for p in planned):
        typer.echo("refused: no planned post has a connected channel (see the reasons above); nothing was created",
                   err=True)
        raise typer.Exit(2)
    if unattended:
        markers = dict((clip_entry(meta, clip).get("links") or {}).get("buffer_pending") or {})
        if unread:
            typer.echo("refused, unattended (nothing was created): " + "; ".join(unread), err=True)
            raise typer.Exit(2)
        planned = [p for p in planned if p.channel is not None]
        reasons = ua.clip_reasons(meta=meta, episode=episode, clip=clip, variants=refs, markers=markers)
        reasons += ua.cap_reasons(len(planned), max_posts)
        if reasons:
            typer.echo("refused, unattended (nothing was created): " + "; ".join(reasons), err=True)
            raise typer.Exit(2)

    typer.echo(f"Clip {clip} of episode {episode} ({bp.show(str(info.get('overlay_text', '')))!r}) on "
               f"{', '.join(keys)}")
    typer.echo(f"  accounts: {', '.join(sorted({p.account for p in planned}))}; scheduled: {due}")
    typer.echo(f"  Drive: folder Software_in_Blue/Episode{episode:02d} owned by {drive_share.HOST_OWNER}; "
               "files become PUBLIC (anyone with the link) and stay public")
    bp.print_post_details(refs)
    typer.echo(f"  text: {bp.show(text[:200])!r}{'...' if len(text) > 200 else ''}")
    digest = bp.approval_digest(planned, refs)
    typer.echo(f"  shared by gws account {drive_share.share_account()}; confirmation digest {digest}")
    if not post:
        bp.print_payloads([p for p in planned if p.channel is not None])  # only what would be sent
        for r in unread:
            typer.echo(f"refused: {r}", err=True)
        typer.echo("dry run: nothing shared or scheduled. Add --post to do it.")
        raise typer.Exit(2 if unread else 0)
    bp.print_payloads(planned)

    shared: list[str] = []  # every URL made public so far: reported if the run stops after sharing

    def host_files() -> None:
        for v, ref in refs.items():
            try:
                url = drive_share.host_ref(ref, episode, allow_fallback=allow_fallback_account,
                                           approved_unattended=unattended)
            except drive_share.HostedButUnplayable as e:
                shared.append(e.url)
                raise
            shared.append(url)
            for p in planned:
                if p.record_key.endswith(f"_{v}"):
                    p.payload["assets"] = bc.linkedin_video_assets(url)

    def approve() -> None:
        if not unattended:
            bp.require_typed_digest(digest)
            bp._gate(lambda: outbound.require_approval(
                f"publishing clip {clip} of episode {episode} to social channels via Buffer (files become public on Drive)"))

    try:
        approve()
        outcomes = bp.execute_accounts(
            gate=lambda: None,
            planned=planned, meta_path=metadata_path(episode), locate=bp.clip_locator(clip),
            client_factory=lambda account: bc.BufferClient(bc.load_key(account=account)),
            handles=handles, allowed_links=allowed, before_writes=host_files, force=force)
    except bp.PublishRefused as e:
        typer.echo(f"refused: {e}", err=True)
        if shared:
            typer.echo(drive_share.hint_after_failure(shared), err=True)
        raise typer.Exit(2)
    except (bp.PublishFailed, drive_share.DriveError, bc.BufferError, ValueError) as e:
        typer.echo(f"failed: {e}", err=True)
        if shared:
            typer.echo(drive_share.hint_after_failure(shared), err=True)
        raise typer.Exit(1)
    bp.report(outcomes)
    code = bp.exit_code(outcomes)
    if unattended:
        by_key = {p.record_key: p for p in planned}
        made = [ua.entry(episode=episode, clip=clip, channel=by_key[rk].channel.name, account=by_key[rk].account,
                         due_at=by_key[rk].payload["dueAt"], file=refs[rk.split("_")[-1]].name,
                         text=by_key[rk].payload["text"], post_id=pid)
                for o in outcomes for rk, pid in (o.result.created if o.result else [])]
        if made:  # logged before the summary; a failed write is reported with the ids, never a traceback that hides them
            try:
                ua.log_entries(made)
            except OSError as e:
                typer.echo(f"failed: the unattended log could not be written ({bp.terminal_text(e)}); posts created: "
                           + ", ".join(f"{m['channel']}={m['post_id']}" for m in made), err=True)
                code = max(code, 1)
        for line in ua.summary_lines(made):
            typer.echo(bp.terminal_text(line, limit=2000))
    if code and shared:
        typer.echo(drive_share.hint_after_failure(shared), err=True)
    if code:
        raise typer.Exit(code)
    if not any(o.result and o.result.created for o in outcomes):
        if not any(o.result and o.result.skipped for o in outcomes):
            typer.echo("refused: nothing was scheduled (see the lines above); nothing was created", err=True)
            raise typer.Exit(2)
        typer.echo("nothing new was scheduled: every planned post is already recorded.")
        raise typer.Exit(0)
    typer.echo("scheduled. Recorded under clips[].links.buffer.")


def clip_entry(meta: dict, number: int) -> dict:
    return bp.clip_of(meta, number)
