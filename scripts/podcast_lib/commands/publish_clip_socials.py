"""`podcast publish-clip-socials EPISODE CLIP --publish-at ISO [--variants V,H] [--channels ...] [--force] [--post]`.

A clip on LinkedIn. Each variant (V = vertical, H = horizontal) is its own LinkedIn video post on each channel
(page softwareinblue and the personal profile), all with the same text. The clip file is any video container
named SIB_E<N>_clip<I><V|H>.<ext> when it is here, else the file already in Drive under Episode<NN> (drive_share.clip_ref).
It must be one Buffer takes (mp4, mov, m4v, avi, webm) and at most 1 GiB. It is made public on Drive (drive_share.host_ref,
permanent) and handed to Buffer as the video URL. A local file that is not yet in Drive is uploaded first.

Dry run is the default: it prints the exact payloads, the files (name, size, md5 or Drive id), the Drive plan (folder,
owner) and the plan cap. --post makes the files public and schedules. It needs a person at a terminal who
types the confirmation digest printed for this exact plan. Exit codes: 0 done or dry run; 1 failed; 2 refused (nothing was created).
"""
from __future__ import annotations

import typer

from scripts.podcast_lib import buffer_client as bc
from scripts.podcast_lib import buffer_publish as bp
from scripts.podcast_lib import clip_files, drive_share, outbound
from scripts.podcast_lib.clip_artifacts import handles_from_meta
from scripts.podcast_lib.posting import load_metadata, metadata_path, render_clip_post

CHANNELS = ("linkedin_page", "linkedin_profile")
PLACEHOLDER = "<Drive direct URL, assigned on upload>"


def run(
    episode: int = typer.Argument(..., help="Episode number, e.g. 46"),
    clip: int = typer.Argument(..., help="Clip number, e.g. 1"),
    publish_at: str = typer.Option(..., "--publish-at", help="When to publish (ISO). No offset = America/New_York."),
    variants: str = typer.Option("V,H", "--variants", help="Which clip files to post: V, H or V,H."),
    channels: str = typer.Option("", "--channels", help="linkedin_page, linkedin_profile, or both (default)."),
    force: bool = typer.Option(False, "--force", help="Rerun after a run that may have created a post (check Buffer first)."),
    allow_fallback_account: bool = typer.Option(False, "--allow-fallback-account",
                                                help="If the first gws account is refused, try the next one."),
    post: bool = typer.Option(False, "--post", help="Really share publicly and schedule. Default: dry run."),
) -> None:
    try:
        meta = load_metadata(episode)
        info = bp.clip_of(meta, clip)
        due = bc.eastern_due_at(publish_at)
        wanted = bp.parse_variants(variants)
        keys = bp.parse_channels(channels, CHANNELS)
        refs = {v: drive_share.clip_ref(episode, clip, v) for v in wanted}
        text = render_clip_post(meta, clip)
        bp.check_text(text)
        handles = handles_from_meta(meta)
        allowed = bp.link_allowlist(meta)
    except (bp.PublishRefused, bc.BufferRefused, clip_files.ClipFileError, drive_share.DriveError, KeyError,
            ValueError, TypeError, FileNotFoundError) as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(2)

    planned = []
    for v in wanted:
        for ch in keys:
            planned.append(bp.Planned(
                channel_key=ch, record_key=f"{ch}_{v}", label=f"LinkedIn {ch} clip {clip} {v}", channel=None,
                payload=bc.build_create_args(channel_id="", text=text, due_at=due,
                                             assets=bc.linkedin_video_assets(PLACEHOLDER))))
    try:
        bp.validate_payloads(planned, handles, allowed)
    except bp.PublishRefused as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(2)
    typer.echo(f"Clip {clip} of episode {episode} ({bp.show(str(info.get('overlay_text', '')))!r}) on LinkedIn")
    typer.echo(f"  channels: {', '.join(keys)}; scheduled: {due}")
    typer.echo(f"  Drive: folder Software_in_Blue/Episode{episode:02d} owned by {drive_share.HOST_OWNER}; "
               "files become PUBLIC (anyone with the link) and stay public")
    bp.print_post_details(refs)
    typer.echo(f"  text: {bp.show(text[:200])!r}{'...' if len(text) > 200 else ''}")
    digest = bp.approval_digest(planned, refs)
    typer.echo(f"  shared by gws account {drive_share.share_account()}; confirmation digest {digest}")
    if not post:
        try:
            bp.dry_preview(planned, keys)
        except bp.PublishRefused as e:
            typer.echo(f"refused: {e}", err=True)
            raise typer.Exit(2)
        bp.print_payloads(planned)
        typer.echo("dry run: nothing shared or scheduled. Add --post to do it.")
        raise typer.Exit(0)
    bp.print_payloads(planned)

    shared: list[str] = []  # every URL made public so far: reported if the run stops after sharing

    def host_files() -> None:
        for v, ref in refs.items():
            try:
                url = drive_share.host_ref(ref, episode, allow_fallback=allow_fallback_account)
            except drive_share.HostedButUnplayable as e:
                shared.append(e.url)
                raise
            shared.append(url)
            for p in planned:
                if p.record_key.endswith(f"_{v}"):
                    p.payload["assets"] = bc.linkedin_video_assets(url)

    try:
        bp.require_typed_digest(digest)
        bp.execute(
            gate=lambda: outbound.require_approval(
                f"publishing clip {clip} of episode {episode} to LinkedIn via Buffer (files become public on Drive)"),
            planned=planned, org_keys=keys, meta_path=metadata_path(episode), locate=bp.clip_locator(clip),
            client_factory=lambda: bc.BufferClient(bc.load_key()), handles=handles, allowed_links=allowed,
            before_writes=host_files, force=force)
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
    typer.echo("scheduled. Recorded under clips[].links.buffer.")
