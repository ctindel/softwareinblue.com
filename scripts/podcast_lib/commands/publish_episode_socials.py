"""`podcast publish-episode-socials EPISODE --publish-at ISO [--channels x,instagram,facebook] [--allow-missing-links]
[--force] [--post]`.

The full-episode announcement on the social channels of the Buffer accounts: X, Instagram and Facebook (account b)
once connected. Each post carries the episode text and the show's cover image (hugosite/static/img/episode/...,
served at https://softwareinblue.com/img/...). The full episode VIDEO is never uploaded: no platform gets it here.

Not announced here, and why:
- YouTube: the long-form video is published separately (YouTube Studio, publish-episode-youtube).
- LinkedIn page and profile: the owner schedules the full-episode LinkedIn posts by hand in LinkedIn (sib-social
  formats 4 and 5). A Buffer announcement on those channels would post the episode a second time. Design decision:
  left out until the owner decides which path owns LinkedIn.

Text: X gets the short episode text (episode_twitter template), the rest the long one (episode_long). Each
platform's text limit (platform_limits) is checked; a text over a limit skips that platform with the reason.
Instagram also needs its image in the 4:5 to 1.91:1 range (platform_limits.INSTAGRAM_IMAGE_ASPECT); otherwise it is
skipped.

Links: the episode's YouTube and Spotify links must be in the metadata YAML. If one is missing the run is refused,
unless --allow-missing-links is given: then every line still holding a <TBD> placeholder is dropped from the text
(and listed) and the post goes out without it. Use that only when the links are known to be out of date.

Dry run is the default: it prints each account's channels and plan cap, the payloads, and any skipped platform.
--post needs a person at a terminal who types the confirmation digest for this exact plan. Each channel is recorded
under episode.links.buffer (key b_x_E, b_instagram_E, b_facebook_E, with its account), so a rerun posts nothing twice.
Exit codes: 0 done or dry run; 1 failed or partly done; 2 refused (nothing was created).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import typer

from scripts.podcast_lib import buffer_client as bc
from scripts.podcast_lib import buffer_publish as bp
from scripts.podcast_lib import outbound, platform_limits
from scripts.podcast_lib.clip_artifacts import handles_from_meta
from scripts.podcast_lib.posting import load_metadata, metadata_path, render_full_episode_post

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
CHANNELS = ("x", "instagram", "facebook")
LABELS = {"x": "X", "instagram": "Instagram", "facebook": "Facebook"}
NOT_ANNOUNCED = (
    "YouTube: the long-form video is published separately (publish-episode-youtube)",
    "LinkedIn page and profile: scheduled by hand in LinkedIn (sib-social formats 4 and 5); a Buffer post would double them",
)
IMAGE_REL = "img/episode/default-social.jpg"
SITE_URL = "https://softwareinblue.com/"
REQUIRED_LINKS = ("youtube_full", "spotify")


def static_root() -> Path:
    return REPO_ROOT / "hugosite" / "static"


def image_size(path: Path) -> tuple[int, int]:
    from PIL import Image  # local import: only this command needs it

    with Image.open(path) as im:
        return im.size


def image_reasons(channel_key: str, size: tuple[int, int]) -> list[str]:
    if channel_key != "instagram":
        return []
    w, h = size
    lo, hi = platform_limits.INSTAGRAM_IMAGE_ASPECT
    ratio = w / h
    if not lo <= ratio <= hi:
        return [f"image {w}x{h} (aspect {ratio:.3f}) is outside Instagram's {lo:g} to {hi:g} range"]
    return []


def missing_links(meta: dict[str, Any]) -> list[str]:
    links = (meta.get("episode") or {}).get("links") or {}
    # a link still holding a <TBD...> placeholder is missing (test_review_round_p44.py::test_d4_*)
    return [k for k in REQUIRED_LINKS if not links.get(k) or str(links.get(k)).lstrip().startswith("<TBD")]


def drop_placeholder_lines(text: str) -> tuple[str, list[str]]:
    """The text without every line that still holds a <TBD> placeholder, and those lines (for the report)."""
    kept, dropped = [], []
    for line in text.splitlines():
        (dropped if "<TBD" in line else kept).append(line)
    return "\n".join(kept).strip(), dropped


def metadata_for(channel_key: str) -> Optional[dict[str, Any]]:
    if channel_key == "instagram":
        return {"instagram": {"type": "post", "shouldShareToFeed": True}}
    if channel_key == "facebook":
        return {"facebook": {"type": "post"}}
    return None


def plan_episode(*, episode: int, keys: tuple[str, ...], due: str, long_text: str, short_text: str, image_url: str,
                 size: tuple[int, int]) -> tuple[list[bp.Planned], list[str]]:
    """One announcement per connected-or-not channel in `keys` that passes its limits. Returns (planned, skipped)."""
    planned: list[bp.Planned] = []
    skipped: list[str] = []
    for ch in keys:
        body = short_text if ch == "x" else long_text
        label = f"{LABELS[ch]} episode {episode}"
        if not body.strip():
            skipped.append(f"{label}: no text is left once the placeholder lines are dropped")
            continue
        reasons = platform_limits.text_reasons(ch, body) + image_reasons(ch, size)
        if reasons:
            skipped.append(f"{label}: {'; '.join(reasons)}")
            continue
        planned.append(bp.Planned(
            channel_key=ch, record_key=bc.record_key(ch, "E"), label=label, channel=None, account=bc.account_of(ch),
            payload=bc.build_create_args(channel_id="", text=body, due_at=due, metadata=metadata_for(ch),
                                         assets=[{"image": {"url": image_url}}])))
    return planned, skipped


def episode_locator(data: dict[str, Any]) -> dict[str, Any]:
    """The episode's links dict: where the announcement ledger (links.buffer) lives."""
    return data["episode"].setdefault("links", {})


def run(
    episode: int = typer.Argument(..., help="Episode number, e.g. 46"),
    publish_at: str = typer.Option(..., "--publish-at", help="When to publish (ISO). No offset = America/New_York."),
    channels: str = typer.Option("", "--channels", help="Any of: x, instagram, facebook. Default: all."),
    allow_missing_links: bool = typer.Option(False, "--allow-missing-links",
                                             help="Post even if the YouTube or Spotify link is unset; lines with "
                                                  "<TBD> placeholders are dropped."),
    force: bool = typer.Option(False, "--force", help="Rerun after a run that may have created a post (check Buffer first)."),
    post: bool = typer.Option(False, "--post", help="Really schedule the announcements. Default: dry run."),
) -> None:
    try:
        meta = load_metadata(episode)
        due = bc.eastern_due_at(publish_at)
        keys = bp.parse_channels(channels, CHANNELS)
        image = static_root() / IMAGE_REL
        if not image.is_file():
            raise bp.PublishRefused(f"cover image {image} is missing; the site must have it before announcing")
        size = image_size(image)
        absent = missing_links(meta)
        if absent and not allow_missing_links:
            raise bp.PublishRefused(f"episode links are unset ({', '.join(absent)}) in the metadata YAML; fill them, "
                                    "or pass --allow-missing-links to drop the placeholder lines")
        long_text = render_full_episode_post(meta)
        short_text = render_full_episode_post(meta, short=True)
        dropped: list[str] = []
        if absent:
            long_text, dropped_long = drop_placeholder_lines(long_text)
            short_text, dropped_short = drop_placeholder_lines(short_text)
            dropped = sorted(set(dropped_long + dropped_short))
        bp.check_text(long_text)
        bp.check_text(short_text)
        handles = handles_from_meta(meta)
        allowed = bp.link_allowlist(meta)
        planned, skipped = plan_episode(episode=episode, keys=keys, due=due, long_text=long_text,
                                        short_text=short_text, image_url=f"{SITE_URL}{IMAGE_REL}", size=size)
        if planned:
            bp.validate_payloads(planned, handles, allowed)
    except (bp.PublishRefused, bc.BufferRefused, KeyError, ValueError, TypeError, FileNotFoundError, OSError) as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(2)

    typer.echo(f"Episode {episode} announcement; scheduled: {due}")
    for line in NOT_ANNOUNCED:
        typer.echo(f"  not announced: {line}")
    typer.echo(f"  image: {SITE_URL}{IMAGE_REL} ({size[0]}x{size[1]}); the full episode video is not uploaded")
    if dropped:
        typer.echo(f"  dropped placeholder lines (links unset): {'; '.join(bp.show(d) for d in dropped)}")
    for s in skipped:
        typer.echo(f"skipped {s}")
    if not planned:
        typer.echo("refused: every platform was skipped (see the reasons above); nothing was created", err=True)
        raise typer.Exit(2)
    digest = bp.approval_digest(planned, {})
    typer.echo(f"  shared by: Buffer account(s) {', '.join(sorted({p.account for p in planned}))}; "
               f"confirmation digest {digest}")
    if not post:
        refusals = bp.dry_preview(planned)
        bp.print_payloads([p for p in planned if p.channel is not None])
        for r in refusals:
            typer.echo(f"refused: {r}", err=True)
        typer.echo("dry run: nothing scheduled. Add --post to do it.")
        raise typer.Exit(2 if refusals else 0)
    bp.print_payloads(planned)
    try:
        bp.require_typed_digest(digest)
        outcomes = bp.execute_accounts(
            gate=lambda: outbound.require_approval(
                f"publishing the episode {episode} announcement to social channels via Buffer (image and link only)"),
            planned=planned, meta_path=metadata_path(episode), locate=episode_locator,
            client_factory=lambda account: bc.BufferClient(bc.load_key(account=account)),
            handles=handles, allowed_links=allowed, force=force)
    except bp.PublishRefused as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(2)
    except (bp.PublishFailed, bc.BufferError, ValueError) as e:
        typer.echo(f"failed: {e}", err=True)
        raise typer.Exit(1)
    bp.report(outcomes)
    code = bp.exit_code(outcomes)
    if code:
        raise typer.Exit(code)
    if not any(o.result and o.result.created for o in outcomes):
        if not any(o.result and o.result.skipped for o in outcomes):
            typer.echo("refused: nothing was scheduled (see the lines above: no connected channel?); nothing was created",
                       err=True)
            raise typer.Exit(2)
        typer.echo("nothing new was scheduled: every planned announcement is already recorded.")
        raise typer.Exit(0)
    typer.echo("scheduled. Recorded under episode.links.buffer.")
