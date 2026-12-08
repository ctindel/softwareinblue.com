"""`podcast sync-assets EPISODE | --all [--local-only | --drive-only] [--go] [--allow-fallback-account]`.

One-way copy of an episode's generated assets to the local archive and to the Elastic Drive (Software_in_Blue/
Episode<NN>/generated/). The engine is scripts/podcast_lib/asset_sync.py; this module decides what runs and what
exit code it gives.

Dry run is the default: it prints the counts and bytes that --go would copy and upload, reads the source and the
ledger, and calls no gws command and writes nothing. --go runs, one episode at a time, and stops at the first broken
link (the message names it: plan, local_copy, drive_auth, drive_folder, drive_upload:<path>, verify:<path>, ledger).
Exit codes: 0 done or dry run; 1 failed (the link is named; progress already recorded is kept); 2 refused (nothing
changed: bad arguments, an unsafe state, or another sync running).
"""
from __future__ import annotations

import sys
import time
from typing import Any, Callable, Optional

import typer

from scripts.podcast_lib import asset_sync
from scripts.podcast_lib.asset_sync import SyncFailed, SyncRefused


def run(episode: Optional[str], *, local: bool, drive: bool, go: bool, allow_fallback_account: bool = False,
        runner: Optional[Callable[..., Any]] = None, sleep: Callable[[float], None] = time.sleep) -> int:
    """Sync one episode, or every Episode folder when episode is None. Returns the exit code (0, 1 or 2)."""
    try:
        if not (local or drive):
            raise SyncRefused("nothing to do: --local-only and --drive-only exclude each other")
        ids = [episode] if episode is not None else asset_sync.discover_episodes()
        if not ids:
            raise SyncRefused("no Episode folders under the generated folder")

        def sync_all() -> None:
            # Every episode is planned (id, sources, local destination, Drive root, ledger) before the first write,
            # so one bad episode refuses the whole run with nothing changed.
            plans = [asset_sync.plan_episode(ep, local=local, drive=drive) for ep in ids]
            for plan in plans:
                asset_sync.apply_episode(plan, local=local, drive=drive, go=go,
                                         allow_fallback=allow_fallback_account, runner=runner, sleep=sleep)

        if go:
            with asset_sync.run_lock():
                sync_all()
        else:
            sync_all()
            print("dry run: nothing copied or uploaded. The Drive count is from the ledger only; add --go to do it.")
        return 0
    except SyncRefused as e:
        print(f"refused: {asset_sync.scrub(str(e))}", file=sys.stderr)
        return 2
    except SyncFailed as e:
        print(f"failed at {asset_sync.scrub(str(e))}", file=sys.stderr)
        return 1
    except Exception as e:  # never a traceback: a stray OSError would name a local path
        detail = e.strerror if isinstance(e, OSError) and e.strerror else str(e)  # an OSError's text names its file
        print(f"failed: unexpected {type(e).__name__}: {asset_sync.scrub(detail)}", file=sys.stderr)
        return 1


def command(
    episode: Optional[str] = typer.Argument(None, help="Episode number, e.g. 46 or 23.5. Leave out with --all."),
    all_episodes: bool = typer.Option(False, "--all", help="Every Episode folder under design/generated."),
    local_only: bool = typer.Option(False, "--local-only", help="Only the local archive copy."),
    drive_only: bool = typer.Option(False, "--drive-only", help="Only the Drive upload (private)."),
    go: bool = typer.Option(False, "--go", help="Really copy and upload. Default: dry run."),
    allow_fallback_account: bool = typer.Option(False, "--allow-fallback-account",
                                                help="If the Elastic account is refused, try the next one."),
) -> None:
    if all_episodes == (episode is not None):
        typer.echo("refused: give an EPISODE, or --all (not both, not neither)", err=True)
        raise typer.Exit(2)
    if local_only and drive_only:
        typer.echo("refused: --local-only and --drive-only exclude each other", err=True)
        raise typer.Exit(2)
    code = run(None if all_episodes else episode, local=not drive_only, drive=not local_only, go=go,
               allow_fallback_account=allow_fallback_account)
    if code:
        raise typer.Exit(code)
