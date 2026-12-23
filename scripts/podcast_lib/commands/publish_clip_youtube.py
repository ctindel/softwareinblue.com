"""`podcast publish-clip-youtube EPISODE CLIP --publish-at ISO [--variant V|H] [--privacy P] [--force] [--post]`.

A clip on YouTube through Buffer's YouTube channel. The clip file is SIB_E<N>_clip<I><V|H>.<ext> (clip_files), and
its YouTube type is decided per file from its width, height and duration (ffprobe for a local file, Drive's own
video metadata for a file that is only in Drive):
- an H file is always regularVideo;
- a V (or vertical/square) file of 180 seconds or less is a short;
- anything else is regularVideo; over 15 minutes is refused (over the Buffer regularVideo limit).
Missing metadata (no local file, and Drive has none yet) is an error, never a guess. The dry run shows the type, the reason and
the duration.

Title = `Episode N | Clip M | Guest Name | Title at Company` (posting.clip_youtube_title: episode.number,
clips[].number, guest.full_name, guest.short_title; the same for H and V; over 100 characters is refused). Description = the clip post text (max 5000). Both pass the
one text check (no '<' or '>', no control or bidi characters, no raw links or unlisted @mentions). categoryId comes
from episode.youtube_category_id in the YAML, default 22. madeForKids is false. Recorded under
clips[].links.buffer.youtube_<variant>.

Dry run is the default. --post uploads, makes the file public (permanent) and schedules; it needs a person at a
terminal who types the confirmation digest printed for this exact plan. Exit codes: 0 done or dry run; 1 failed; 2 refused (nothing was created).
"""
from __future__ import annotations

import typer

from scripts.podcast_lib import buffer_client as bc
from scripts.podcast_lib import buffer_publish as bp
from scripts.podcast_lib import clip_files, clip_quote_gate, drive_share, outbound, posting
from scripts.podcast_lib.clip_artifacts import handles_from_meta
from scripts.podcast_lib.posting import clip_youtube_title, load_metadata, metadata_path, render_clip_post

CHANNELS = ("youtube",)
PLACEHOLDER = "<Drive direct URL, assigned on upload>"


def run(
    episode: int = typer.Argument(..., help="Episode number, e.g. 46"),
    clip: int = typer.Argument(..., help="Clip number, e.g. 1"),
    publish_at: str = typer.Option(..., "--publish-at", help="When to publish (ISO). No offset = America/New_York."),
    variant: str = typer.Option("V", "--variant", help="Which clip file: V (default) or H."),
    privacy: str = typer.Option("public", "--privacy", help="public | unlisted | private."),
    force: bool = typer.Option(False, "--force", help="Rerun after a run that may have created a post (check Buffer first)."),
    allow_fallback_account: bool = typer.Option(False, "--allow-fallback-account",
                                                help="If the first gws account is refused, try the next one."),
    post: bool = typer.Option(False, "--post", help="Really upload, share publicly and schedule. Default: dry run."),
) -> None:
    try:
        meta = load_metadata(episode)
        bp.clip_of(meta, clip)
        clip_quote_gate.require([(episode, clip)], posting.REPO_ROOT, meta=meta, overridable=False)
        due = bc.eastern_due_at(publish_at)
        (v,) = bp.parse_variants(variant)
        ref = drive_share.clip_ref(episode, clip, v)
        probed = drive_share.video_info(ref)
        kind, reason = clip_files.youtube_kind(v, probed)
        title = clip_youtube_title(meta, clip)
        description = render_clip_post(meta, clip)
        bp.check_text(description)
        handles = handles_from_meta(meta)
        allowed = bp.link_allowlist(meta)
        category = meta["episode"].get("youtube_category_id") or bc.DEFAULT_CATEGORY_ID
        metadata = bc.youtube_metadata(title, description, privacy=privacy, category_id=str(category),
                                       short=kind == "short")
    except (bp.PublishRefused, bc.BufferRefused, clip_files.ClipFileError, clip_files.FFProbeError,
            drive_share.DriveError,
            KeyError, ValueError, TypeError, FileNotFoundError) as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(2)

    planned = [bp.Planned(
        channel_key="youtube", record_key=f"youtube_{v}", label=f"YouTube {kind} clip {clip} {v}", channel=None,
        payload=bc.build_create_args(channel_id="", text=description, due_at=due, metadata=metadata,
                                     assets=bc.linkedin_video_assets(PLACEHOLDER)))]
    try:
        bp.validate_payloads(planned, handles, allowed)
    except bp.PublishRefused as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(2)
    typer.echo(f"YouTube for clip {clip} of episode {episode}, variant {v}")
    typer.echo(f"  type: {kind} ({reason}); duration {probed.duration_s:.1f}s; "
               f"{probed.width}x{probed.height}")
    typer.echo(f"  file: {ref.describe()}; Drive folder owner {drive_share.HOST_OWNER}; the file becomes PUBLIC and stays public")
    typer.echo(f"  scheduled: {due}; privacy {privacy}; categoryId {category}; madeForKids false")
    bp.print_post_details({v: ref})
    digest = bp.approval_digest(planned, {v: ref})
    typer.echo(f"  shared by gws account {drive_share.share_account()}; confirmation digest {digest}")
    if not post:
        refusals = bp.dry_preview(planned)
        bp.print_payloads([p for p in planned if p.channel is not None])
        for r in refusals:
            typer.echo(f"refused: {r}", err=True)
        typer.echo("dry run: nothing uploaded, shared or scheduled. Add --post to do it.")
        raise typer.Exit(2 if refusals else 0)
    bp.print_payloads(planned)

    shared: list[str] = []  # the URL made public so far: reported if the run stops after sharing

    def host_file() -> None:
        try:
            url = drive_share.host_ref(ref, episode, allow_fallback=allow_fallback_account)
        except drive_share.HostedButUnplayable as e:
            shared.append(e.url)
            raise
        shared.append(url)
        planned[0].payload["assets"] = bc.linkedin_video_assets(url)

    try:
        bp.require_typed_digest(digest)
        bp.execute(
            gate=lambda: outbound.require_approval(
                f"publishing clip {clip} of episode {episode} as a YouTube {kind} via Buffer "
                "(the file becomes public on Drive)"),
            planned=planned, org_keys=CHANNELS, meta_path=metadata_path(episode), locate=bp.clip_locator(clip),
            client_factory=lambda: bc.BufferClient(bc.load_key()), handles=handles, allowed_links=allowed,
            before_writes=host_file, force=force)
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
    typer.echo(f"scheduled. Recorded under clips[].links.buffer.youtube_{v}.")
