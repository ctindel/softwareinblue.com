"""Unattended clip scheduling: fail-closed checks, a per-run cap, and a log the owner can read.

Used only by publish-clip-socials and top-up-clip-socials with --unattended together with --post. A run that does not
pass every check schedules nothing (the whole run is refused, not just the clip that failed). The checks:
- the clip text is promoted: no *_pending draft in the metadata YAML for the episode, the clip or the chapters;
- every Drive file is owned by this account (ownedByMe is true); no ownership override is accepted;
- every file is named exactly SIB_E<N>_clip<I><V|H>.<ext>;
- no pending marker is left by an earlier run, whatever the --channels and --variants filters;
- no --force and no --allow-fallback-account;
- at most `max_posts` posts per run, in whole clips (a cap smaller than one clip is refused).
A platform that skips a clip (a limit it cannot take, an unconnected channel) is a skip, not a refusal:
the clip still posts on the other platforms.
Tests: tests/test_unattended_clip_scheduling.py, tests/test_delta_review_round.py, tests/test_review_round_p44.py.
Every scheduled post is appended to the log (JSON lines, mode 0600) and listed in a summary. Anything unknown (an
OutcomeUnknown or a marker) stops the run; a person decides what happens next.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from scripts.podcast_lib import clip_files

# A clip on every channel is two variants on four channels (LinkedIn page, X, Instagram, Facebook): 8 posts. The
# default must fit one such clip.
DEFAULT_MAX_POSTS = 10
LOG_ENV = "SIB_UNATTENDED_LOG"


class UnattendedRefused(Exception):
    """A fail-closed check failed. Nothing was created. The message lists every reason."""


def log_path() -> Path:
    """SIB_UNATTENDED_LOG if set, else ~/.config/sib-buffer/unattended.jsonl."""
    env = os.environ.get(LOG_ENV, "").strip()
    return Path(env) if env else Path.home() / ".config" / "sib-buffer" / "unattended.jsonl"


def pending_draft_reasons(meta: dict[str, Any], clip_number: int) -> list[str]:
    """Draft text that a person has not promoted. Unattended posting may use promoted text only."""
    ep = meta.get("episode") or {}
    reasons: list[str] = []
    if ep.get("drafts_pending"):
        reasons.append("episode.drafts_pending is not empty: the draft text is not promoted")
    if ep.get("long_description_pending"):
        reasons.append("episode.long_description_pending is not empty: the draft text is not promoted")
    if meta.get("chapters_pending"):
        reasons.append("chapters_pending is not empty: the draft chapters are not promoted")
    for c in meta.get("clips") or []:
        if c.get("number") == clip_number and c.get("drafts_pending"):
            reasons.append(f"clip {clip_number} has drafts_pending: its text is not promoted")
    return reasons


def naming_reason(episode: int, clip: int, variant: str, name: str) -> Optional[str]:
    if clip_files.clip_name_pattern(episode, clip, variant).fullmatch(name):
        return None
    return f"file {name!r} is not named SIB_E{episode}_clip{clip}{variant}.<video ext>"


def ownership_reason(ref: Any) -> Optional[str]:
    """A local file is on this machine, so it is ours. A Drive file must say it is owned by this account."""
    if getattr(ref, "local", None) is not None:
        return None
    if getattr(ref, "owned_by_me", None) is True:
        return None
    owner = getattr(ref, "owner", None) or "another owner"
    return f"{ref.name} is not owned by this account (owner: {owner}); unattended posting never overrides that"


def clip_reasons(*, meta: dict[str, Any], episode: int, clip: int, variants: dict[str, Any],
                 markers: dict[str, Any]) -> list[str]:
    """Every reason one clip must not be scheduled unattended. Empty means it may be. A platform that skips the clip
    (an unconnected channel, a variant it cannot take, a limit it breaks) is a skip, not a reason here: it is printed
    and the other platforms still post."""
    reasons = pending_draft_reasons(meta, clip)
    for v, ref in sorted(variants.items()):
        for r in (naming_reason(episode, clip, v, ref.name), ownership_reason(ref)):
            if r:
                reasons.append(f"clip {clip} {v}: {r}")
    if markers:
        reasons.append(f"clip {clip} has a pending marker from an earlier run ({', '.join(sorted(markers))}); "
                       "check Buffer by hand")
    return reasons


def cap_reasons(posts: int, cap: int) -> list[str]:
    """Used where a clip cannot be split (one clip, publish-clip-socials): more posts than the cap refuses it."""
    if posts > cap:
        return [f"this clip needs {posts} posts; the unattended cap is {cap} per run; raise --max-posts"]
    return []


def marker_reasons(clips: dict[int, dict[str, Any]]) -> list[str]:
    """Pending markers on any clip, whatever --channels and --variants select: a marker says an earlier run may have
    created a post."""
    return [f"clip {n} has a pending marker from an earlier run ({', '.join(sorted(m))}); check Buffer by hand"
            for n, m in sorted(clips.items()) if m]


def require(reasons: Iterable[str]) -> None:
    listed = list(reasons)
    if listed:
        raise UnattendedRefused("; ".join(listed))


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def log_entries(entries: list[dict[str, Any]], path: Optional[Path] = None) -> Path:
    """Append one JSON line per scheduled post. The file is set to 0600 on every write, whatever it was before. A
    folder this creates is 0700; an existing folder keeps its mode (it may be shared, so it is not changed)."""
    target = path or log_path()
    missing, d = [], target.parent
    while not d.exists():  # every folder created here is 0700, not only the last (test_review_round_p44.py::test_s10_*)
        missing.append(d)
        d = d.parent
    for d in reversed(missing):
        d.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e, sort_keys=True, ensure_ascii=True) + "\n")
    return target


def entry(*, episode: int, clip: int, channel: str, account: str, due_at: str, file: str, text: str,
          post_id: str) -> dict[str, Any]:
    return {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "episode": episode, "clip": clip,
            "channel": channel, "account": account, "dueAt": due_at, "file": file,
            "text_sha256": text_digest(text), "text": text, "post_id": post_id}


def summary_lines(entries: list[dict[str, Any]]) -> list[str]:
    """What was scheduled, for the owner: channel, account, time, file, text, and the Buffer id."""
    lines = [f"unattended: {len(entries)} post(s) scheduled"]
    for e in entries:
        text = " ".join(str(e.get("text", "")).split())
        lines.append(f"  {e['channel']} (account {e['account']}) at {e['dueAt']} from {e['file']}: "
                     f"{text[:200]}{'...' if len(text) > 200 else ''} [id {e['post_id']}]")
    return lines
