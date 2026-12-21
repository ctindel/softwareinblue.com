"""The gate for outward-facing actions: scheduling posts, making Drive files public.

Two rules:
- Clip posts and Drive shares need a person at a terminal (human_gate.require_human). The one other way is the owner-approved
  --unattended mode of publish-clip-socials and top-up-clip-socials (unattended.py): no typed digest, every check fails closed.
- The episode announcement may also run as the release engine's child, but only with the per-start token the
  engine recorded (sha256 in the private grants store, one scope per step). The token is consumed on
  use. An environment variable that is not on that record is refused, so setting SIB_RELEASE_CHILD by hand
  does not pass.

The gate does not stop someone who can write to the grants directory, and the TTY check can be faked by a
pty wrapper (see human_gate). It stops unattended runs and forged start markers.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Mapping, Optional

from scripts.podcast_lib import human_gate
from scripts.podcast_lib.release.grants import GrantError, GrantStore

CHILD_ENV = "SIB_RELEASE_CHILD"
YOUTUBE_PUBLISH_SCOPE = "go:youtube_publish"  # the engine's youtube_publish start


def require_approval(action: str) -> None:
    """A person at a terminal, and nothing else. Raises human_gate.HumanGateError otherwise."""
    human_gate.require_human(action)


def require_engine_or_human(action: str, *, episode: int, scope: str,
                            environ: Optional[Mapping[str, str]] = None,
                            grants_dir=None, now: Optional[datetime] = None) -> None:
    """A person at a terminal, or the release engine's child holding the live token for `scope`."""
    if human_gate.is_human():
        return
    env = os.environ if environ is None else environ
    try:
        ok = GrantStore(grants_dir, episode).consume_child(scope, env.get(CHILD_ENV, ""),
                                                           now or datetime.now(timezone.utc))
    except GrantError as e:
        raise human_gate.HumanGateError(f"{action}: the grants record cannot be checked ({e})") from None
    if not ok:
        human_gate.require_human(action)  # raises with the usual explanation when no person is here
        raise human_gate.HumanGateError(f"{action}: no person at the terminal and no live engine token")
