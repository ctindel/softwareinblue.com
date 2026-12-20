"""The shared publish flow for the three Buffer commands (episode socials, clip socials, clip YouTube).

Order of a real run (--post), all under the metadata YAML lock (M4):
  1. the gate (a person at the terminal, or the release engine's verified start token);
  2. re-read the YAML: keys already recorded are skipped with a notice; a key with a pending marker (an
     earlier create that may have happened) refuses the run unless --force;
  3. validate every text and link once (validate_payloads);
  4. read Buffer: channels, plan cap (CapReached says when a slot frees);
  5. host the clip files (before_writes), which is the only step that makes anything public;
  6. duplicate check per post, now that the media URL is known;
  7. per post: write a pending marker, create_post (never retried), record the id, poll the status once a while.

A write that times out or answers unreadably is OutcomeUnknown: the marker stays, the run stops, and a rerun
refuses until someone checks Buffer and passes --force. Exit codes: PublishRefused = 2 (nothing created),
PublishFailed = 1 (something may have been created; the message lists it).
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from scripts.podcast_lib import buffer_client as bc
from scripts.podcast_lib import human_gate, platform_limits
from scripts.podcast_lib.clip_files import sha256_of
from scripts.podcast_lib.buffer_client import (
    BufferClient, BufferError, BufferRateLimited, BufferRefused, Capacity, Channel, OutcomeUnknown,
    account_of, capacity, check_capacity, existing_post, post_id_of, resolve_channels, resolve_org,
)
from scripts.podcast_lib.release.redact import redact
from scripts.podcast_lib.yaml_io import load_mapping, locked_yaml, update_yaml

POLL_ATTEMPTS = 3
POLL_WAIT_S = 20
# The video URL a planned clip post carries until its file is hosted. Never sent: execute refuses it (tests/test_buffer_commands.py::test_a_post_whose_video_was_never_hosted_is_refused_before_any_create).
UNHOSTED_VIDEO = "<Drive direct URL, assigned on upload>"


class PublishRefused(Exception):
    """Exit 2: nothing was created."""


class PublishFailed(Exception):
    """Exit 1: something was created or may have been; the message says what."""


@dataclass
class Planned:
    channel_key: str        # youtube | linkedin_page | linkedin_profile | x | instagram | facebook
    record_key: str         # flat key under links.buffer, e.g. linkedin_page_V or b_x_V (see buffer_client.record_key)
    label: str
    channel: Optional[Channel]
    payload: dict[str, Any]  # create_post arguments (channelId filled after resolution)
    account: str = "a"       # the Buffer account this channel belongs to (buffer_client.account_of)


@dataclass
class Result:
    created: list[tuple[str, str]] = field(default_factory=list)  # (record_key, post id)
    skipped: list[str] = field(default_factory=list)              # already recorded, not posted again


@dataclass
class AccountOutcome:
    """What one Buffer account did in a run. `refused`: nothing was created for it. `failed`: something may have
    been created (the message says what). Neither affects the other account's outcome."""
    account: str
    result: Optional[Result] = None
    refused: Optional[str] = None
    failed: Optional[str] = None


def group_by_account(planned: list[Planned]) -> dict[str, list[Planned]]:
    groups: dict[str, list[Planned]] = {}
    for p in planned:
        groups.setdefault(p.account, []).append(p)
    return groups


def show(text: str) -> str:
    """Text as shown for approval: every non-printable (controls, bidi, zero-width) as \\uXXXX."""
    return "".join(ch if ch.isprintable() else f"\\u{ord(ch):04x}" for ch in text)


def terminal_text(value: Any, limit: int = 240) -> str:
    """A value from Buffer (post id, link, error, message) as it may be shown on a terminal: escaped, one line, short."""
    text = show(str(value))
    return text if len(text) <= limit else text[:limit - 3] + "..."


def print_payloads(planned: list[Planned]) -> None:
    """The exact create_post arguments. ASCII-escaped, so a hidden character shows up instead of vanishing."""
    for p in planned:
        print(f"--- {p.label} ({p.record_key})")
        print(json.dumps(p.payload, indent=1, ensure_ascii=True))


def print_post_details(refs: dict[str, Any]) -> None:
    """Each clip that will be made public, named exactly: local files with sha256, Drive files with their
    Drive id, md5 and modified time. The approval shows these so a changed file is noticed."""
    for variant, ref in refs.items():
        extra = f" sha256 {sha256_of(ref.local)}" if ref.local is not None else f" drive {ref.drive_id}"
        print(f"  {variant}: {ref.name} {ref.size} bytes md5 {ref.md5} modified {ref.modified}{extra}")


def approval_digest(planned: list[Planned], refs: dict[str, Any]) -> str:
    """Eight hex digits over what the person approves: each post's channel, label, text, time, metadata and assets
    (the image URL of an announcement; the clip's placeholder until hosting), and each clip file's name, size and md5
    (or Drive id). The public Drive URL is left out: hosting assigns it after approval, and the placeholder stands in
    for it. A file, text or image that changed between the dry run and --post changes the digest (SEC-L4/CR-M1)."""
    body = {
        "posts": [{"channel": p.channel_key, "label": p.label, "text": p.payload.get("text"),
                   "dueAt": p.payload.get("dueAt"), "mode": p.payload.get("mode"),
                   "metadata": p.payload.get("metadata"), "assets": p.payload.get("assets")} for p in planned],
        "files": {v: {"name": r.name, "size": r.size, "md5": r.md5, "drive_id": r.drive_id}
                  for v, r in sorted(refs.items())},
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=True, default=str).encode()).hexdigest()[:8]


def require_typed_digest(digest: str) -> None:
    """At a terminal, the person types the digest printed for this exact plan before anything is shared or
    scheduled. The episode number is not enough: it is not what changed. Not at a terminal: the gate decides."""
    if not human_gate.is_human():
        return
    typed = input(f"Type {digest} (the confirmation digest shown above) to confirm: ").strip().lower()
    if typed != digest:
        raise PublishRefused(f"not confirmed: {typed!r} is not the digest {digest}; nothing was shared or scheduled")


def parse_channels(text: str, allowed: tuple[str, ...]) -> tuple[str, ...]:
    """--channels: a comma list of channel keys from `allowed`. Empty means all of them."""
    if not text.strip():
        return allowed
    keys = tuple(k.strip() for k in text.split(",") if k.strip())
    unknown = [k for k in keys if k not in allowed]
    if unknown or not keys:
        raise PublishRefused(f"--channels must be a comma list of {', '.join(allowed)}; not {unknown or text!r}")
    return tuple(k for k in allowed if k in keys)


def parse_variants(text: str, allowed: tuple[str, ...] = ("V", "H")) -> tuple[str, ...]:
    """--variants: V, H or V,H (the clip variants)."""
    keys = tuple(v.strip().upper() for v in text.split(",") if v.strip())
    if not keys or any(v not in allowed for v in keys):
        raise PublishRefused(f"--variants must be {' or '.join(allowed)} or a comma list of them; not {text!r}")
    return tuple(dict.fromkeys(keys))


def dry_preview(planned: list[Planned]) -> list[str]:
    """Read-only preview of the planned posts: for each account, read its channels and plan cap, print the capacity,
    and fill in the channel ids so the payloads printed after it are exact. A channel that is not connected is printed
    as such. An account that cannot be read is reported and the others still are. Returns those account refusals
    (empty when all read). Callers: the dry runs, and publish-clip-socials, which calls it before the digest on every
    run (so it can host only the variants with a connected channel). The other real runs read the channels in
    execute_accounts, after the gate."""
    refusals: list[str] = []
    for account, group in group_by_account(planned).items():
        try:
            chans, cap = dry_plan(tuple(dict.fromkeys(p.channel_key for p in group)), account)
        except PublishRefused as e:
            refusals.append(f"account {account}: {e}")
            print(f"  account {account}: refused: {e}")
            continue
        print_capacity(cap, len(group), account)
        for p in group:
            if p.channel_key not in chans:
                print(f"  not connected: {p.label} ({p.channel_key} is not connected in Buffer); not posted")
                continue
            p.channel = chans[p.channel_key]
            p.payload["channelId"] = p.channel.id
            print(f"  channel: {p.label} -> {show(p.channel.name)}")
    return refusals


def check_text(text: str) -> None:
    """A '<TBD: ...>' placeholder means a YAML field is empty: never post a placeholder."""
    if "<TBD" in text:
        raise PublishRefused("the text still has a <TBD: ...> placeholder; fill the metadata YAML first")


def dry_plan(keys: tuple[str, ...], account: str = "a") -> tuple[dict[str, Channel], Capacity]:
    """Read-only: the account's channels and its plan's cap headroom, for the dry-run preview."""
    try:
        with bc.BufferClient(bc.load_key(account=account)) as client:
            org_id, org = resolve_org(client)
            chans = resolve_channels(client, org_id, keys)
            cap = capacity(client, org_id, org)
    except BufferError as e:
        raise PublishRefused(redact(str(e))) from e
    return chans, cap


def print_capacity(cap: Capacity, new_posts: int, account: str = "a") -> None:
    soonest = cap.earliest_due or "none scheduled"
    print(f"Buffer account {account} plan: {cap.scheduled} of {cap.cap} scheduled posts used, {cap.free} free; "
          f"this run needs {new_posts}. Soonest scheduled post: {soonest}")


def already_recorded(links: dict[str, Any], keys: Iterable[str]) -> list[str]:
    buffer = links.get("buffer") or {}
    return [k for k in keys if buffer.get(k)]


def pending_keys(links: dict[str, Any]) -> list[str]:
    return sorted((links.get("buffer_pending") or {}).keys())


_TEMPLATE_LINK = re.compile(r"https?://[^\s<>\"']+")


def link_allowlist(meta: dict[str, Any]) -> tuple[str, ...]:
    """Every link the metadata YAML supplies: the episode and clip link fields, and the links in the footer template
    (the show's footer is in every clip post; the template is the one source). Only these may appear in a post."""
    found: list[str] = []
    for source in [(meta.get("episode") or {}).get("links") or {}] + [
            c.get("links") or {} for c in meta.get("clips") or []]:
        found += [str(v) for v in source.values() if isinstance(v, str) and v.strip()]
    footer = str((meta.get("templates") or {}).get("footer") or "")
    found += [m.rstrip(".,;:)") for m in _TEMPLATE_LINK.findall(footer)]
    return tuple(dict.fromkeys(found))


def validate_payloads(planned: list[Planned], handles: Iterable[str] = (),
                      allowed_links: Iterable[str] = ()) -> None:
    """The one text check at publish time, for every field that will be sent. Raises PublishRefused."""
    handles, allowed = tuple(handles), tuple(allowed_links)
    problems: list[str] = []
    for p in planned:
        name = p.label
        try:
            if p.channel_key == "youtube":
                bc.validate_public_text(p.payload["text"], field=f"{name} description", handles=handles,
                                        limit=bc.YOUTUBE_DESCRIPTION_MAX, allowed_links=allowed)
                title = ((p.payload.get("metadata") or {}).get("youtube") or {}).get("title", "")
                bc.validate_public_text(title, field=f"{name} title", handles=handles,
                                        limit=bc.YOUTUBE_TITLE_MAX, multiline=False, allowed_links=allowed)
            else:
                limit = bc.LINKEDIN_TEXT_MAX if p.channel_key.startswith("linkedin") else None
                bc.validate_public_text(p.payload["text"], field=f"{name} text", handles=handles,
                                        limit=limit, allowed_links=allowed)
                # X and Instagram limits (platform_limits); a text over one of them is skipped upstream, never sent.
                problems += [f"{name}: {r}" for r in platform_limits.text_reasons(p.channel_key, p.payload["text"])]
        except BufferRefused as e:
            problems.append(str(e))
    if problems:
        raise PublishRefused("; ".join(problems))


def _poll_status(client: BufferClient, post_id: str,
                 sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """Read the post a few times and return the last view (status, externalLink, error)."""
    post: dict[str, Any] = {}
    for attempt in range(POLL_ATTEMPTS):
        post = client.get_post(post_id)
        if post.get("status") not in (None, "draft", "needs_approval"):
            break
        if attempt + 1 < POLL_ATTEMPTS:
            sleep(POLL_WAIT_S)
    return {"status": post.get("status"), "externalLink": post.get("externalLink"), "error": post.get("error")}


def _gate(gate: Callable[[], None]) -> None:
    try:
        gate()
    except human_gate.HumanGateError as e:
        raise PublishRefused(redact(str(e))) from e


def _text_digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _refuse_changed_marker(p: Planned, links: dict[str, Any], meta_path: Path) -> None:
    """test_review_round_p44.py::test_c1_*: the lookup uses the new text and time, so it cannot find a post the
    unknown-outcome run may have created with the old ones."""
    marker = (links.get("buffer_pending") or {}).get(p.record_key)
    if marker and (marker.get("text_sha256") != _text_digest(p.payload["text"])
                   or (marker.get("due_at") and marker.get("due_at") != p.payload["dueAt"])):
        raise PublishRefused(
            f"{p.label}: the text or due date changed since the run whose outcome is unknown "
            f"(buffer_pending {p.record_key} in {meta_path.name}); Buffer may hold the old post. "
            "Check Buffer (list_posts), remove that pending entry by hand, then rerun")


def _record_existing(meta_path: Path, locate: Callable[[dict[str, Any]], dict[str, Any]], p: Planned,
                     node: dict[str, Any]) -> None:
    """Ledger entry for a post Buffer already holds (found by channel, text and time), so a rerun skips it."""
    if not node.get("id"):
        raise PublishRefused(f"{p.label}: a matching post on Buffer has no id; check Buffer (list_posts)")

    def record(data: dict[str, Any], links: dict[str, Any]) -> None:
        links.setdefault("buffer", {})[p.record_key] = {
            "post_id": str(node.get("id")), "account": p.account, "channel": p.channel.name,
            "due_at": p.payload["dueAt"], "reconciled": True}
        _pop_pending(links, p.record_key)
    update_yaml(meta_path, lambda data: record(data, locate(data)))


def _refuse_duplicates(todo: list[Planned]) -> None:
    """test_review_round_p44.py::test_c2_*, test_r5_1_*: the same post twice in one run would be created twice. Run
    before hosting (the same ledger key) and again after it, when each clip post carries its own hosted video."""
    seen: dict[tuple[str, str, str, str, str], str] = {}
    keys: set[str] = set()
    for p in todo:
        media = bc.media_marker(p.payload)  # before hosting this is the shared placeholder: V and H cannot be told apart yet
        same = (p.account, p.channel_key, p.payload.get("text") or "", str(p.payload.get("dueAt")), media)
        if p.record_key in keys or (UNHOSTED_VIDEO not in media and same in seen):
            raise PublishRefused(f"{p.label} is the same post as {seen.get(same, p.label)} (same ledger key, or the same "
                                 "channel, text, time and media); nothing was created")
        keys.add(p.record_key)
        seen[same] = p.label


def execute(*, gate: Callable[[], None], planned: list[Planned], org_keys: tuple[str, ...], meta_path: Path,
            locate: Callable[[dict[str, Any]], dict[str, Any]], client_factory: Callable[[], BufferClient],
            handles: Iterable[str] = (), allowed_links: Iterable[str] = (),
            before_writes: Optional[Callable[[], None]] = None,
            sleep: Callable[[float], None] = time.sleep, force: bool = False,
            record_existing: bool = False) -> Result:
    """The real run. Gate first. The YAML lock is held only for each short read-decide-write step (M4/G): never
    across the Drive hosting, a Buffer call or a status poll. Every step re-reads the YAML under the lock."""
    _gate(gate)
    result = Result()
    with locked_yaml(meta_path):
        snapshot = load_mapping(meta_path)
    links = locate(snapshot)
    todo: list[Planned] = []
    for p in planned:
        if already_recorded(links, [p.record_key]):
            existing = (links.get("buffer") or {}).get(p.record_key) or {}
            print(f"skipped {p.label}: already recorded as post {existing.get('post_id')} "
                  f"({p.record_key} in {meta_path.name})")
            result.skipped.append(p.record_key)
            continue
        todo.append(p)
    stuck = {k for k in pending_keys(links)} & {p.record_key for p in todo}
    if stuck and not force:
        raise PublishRefused(f"a previous run may have created {', '.join(sorted(stuck))} (pending marker in "
                             f"{meta_path.name}); check Buffer (list_posts), then rerun with --force")
    if not todo:
        print("nothing to post: every planned post is already recorded")
        return result
    validate_payloads(todo, handles, allowed_links)
    _refuse_duplicates(todo)

    # Read-only checks before anything is public. This session is closed before any hosting.
    try:
        check = client_factory()  # a missing or unsafe key fails here, before any write: a refusal
    except BufferError as e:
        raise PublishRefused(redact(str(e))) from e
    try:
        try:
            org_id, org = resolve_org(check)
            chans = resolve_channels(check, org_id, org_keys)
            for p in todo:
                if p.channel_key not in chans:  # an optional channel that is not connected: reported, not posted
                    print(f"not connected: {p.label} ({p.channel_key} is not connected in Buffer); not posted")
                    continue
                p.channel = chans[p.channel_key]
                p.payload["channelId"] = p.channel.id
            todo = [p for p in todo if p.channel_key in chans]
            if not todo:
                return result
            check_capacity(check, org_id, org, len(todo))
        except BufferError as e:  # includes BufferRefused and CapReached: a read before any write
            raise PublishRefused(redact(str(e))) from e
    finally:
        check.close()

    if before_writes:  # hosts the clip files: the first step that makes anything public
        before_writes()

    # A fresh session after hosting: the Drive upload may have outlasted the first one.
    client = client_factory()
    try:
        try:
            org_id, _ = resolve_org(client)
            _refuse_duplicates(todo)
            keep: list[Planned] = []
            for p in todo:
                if record_existing and p.record_key in stuck:  # test_r5_2_*: a changed payload is checked before any match is recorded
                    _refuse_changed_marker(p, links, meta_path)
                node = existing_post(client, org_id, channel_id=p.channel.id, text=p.payload["text"],
                                     due_at=p.payload["dueAt"], media=bc.media_marker(p.payload),
                                     strict=p.record_key in stuck)
                if node is None:
                    if p.record_key in stuck:
                        _refuse_changed_marker(p, links, meta_path)
                    keep.append(p)
                    continue
                shown = terminal_text(node.get("id"))
                if not node.get("id"):  # test_review_round_p44.py::test_c7_*: never record the post id "None"
                    raise PublishRefused(f"{p.label}: a matching post on Buffer has no id; check Buffer (list_posts)")
                if not record_existing:
                    clear = (f"; its pending marker buffer_pending {p.record_key} in {meta_path.name} stays until you "
                             "remove it by hand" if p.record_key in stuck else "")
                    raise PublishRefused(redact(f"a post with the same channel, text and time already exists "
                                                f"(id {shown}, status {terminal_text(node.get('status'))}); "
                                                f"not creating another{clear}"))
                _record_existing(meta_path, locate, p, node)  # Buffer already holds it: record it, never post it
                result.skipped.append(p.record_key)
                print(f"recorded {p.label}: already on Buffer as {shown}; not posted again")
            todo = keep
            if not todo:
                return result
        except BufferError as e:
            raise PublishRefused(redact(str(e))) from e

        for p in todo:
            if UNHOSTED_VIDEO in str(p.payload.get("assets") or ""):
                raise PublishRefused(f"{p.label}: its video was never hosted (a placeholder URL); nothing was created "
                                     "for it. Run the clip command again so the file is hosted first")
        try:
            for p in todo:
                _create_one(client, p, meta_path=meta_path, locate=locate, result=result, sleep=sleep, force=force)
        except PublishFailed as e:
            e.result = result  # the posts created before this failure stay known to the caller (logged, summarized)
            raise
        except PublishRefused as e:
            if not result.created:
                raise
            # test_review_round_p44.py::test_s4_*: a refusal after a create is a failure; the created posts must be reported
            failed = PublishFailed(f"{redact(str(e))}. Created before it: "
                                   + ", ".join(f"{k}={v}" for k, v in result.created))
            failed.result = result
            raise failed from e
    finally:
        client.close()
    return result


def execute_accounts(*, gate: Callable[[], None], planned: list[Planned], meta_path: Path,
                     locate: Callable[[dict[str, Any]], dict[str, Any]],
                     client_factory: Callable[[str], BufferClient], handles: Iterable[str] = (),
                     allowed_links: Iterable[str] = (), before_writes: Optional[Callable[[], None]] = None,
                     sleep: Callable[[float], None] = time.sleep, force: bool = False,
                     record_existing: bool = False) -> list[AccountOutcome]:
    """Run each Buffer account's posts on its own, in account order. The gate runs once, before any account.
    The clip files are hosted once, by the first account that gets past its read checks. A refusal on one account is
    recorded and the next account still runs. A failure with an unknown state (PublishFailed, or a BufferError or
    ValueError after a write may have started) stops the accounts after it: nothing is posted on top of an outcome
    nobody has checked. The ledger (links.buffer, per record key) means a rerun skips what was already created, on
    either account. A hosting failure stops the whole run (DriveError)."""
    for p in planned:  # test_review_round_p44.py::test_c3_*, test_r5_3_*: the account is the channel's, never the caller's guess
        try:
            owner = account_of(p.channel_key)
        except BufferError as e:
            raise PublishRefused(f"{p.label}: {e}; nothing was created") from e
        if p.account != owner:
            raise PublishRefused(f"{p.label}: planned for account {p.account} but {p.channel_key} belongs to account "
                                 f"{owner}; nothing was created")
    _gate(gate)
    hosted = _run_once(before_writes) if before_writes else None
    outcomes: list[AccountOutcome] = []
    groups = group_by_account(planned)
    for index, (account, group) in enumerate(groups.items()):
        try:
            result = execute(gate=lambda: None, planned=group, org_keys=tuple(p.channel_key for p in group),
                             meta_path=meta_path, locate=locate, client_factory=lambda a=account: client_factory(a),
                             handles=handles, allowed_links=allowed_links, before_writes=hosted, sleep=sleep,
                             force=force, record_existing=record_existing)
            outcomes.append(AccountOutcome(account, result=result))
        except PublishRefused as e:
            outcomes.append(AccountOutcome(account, refused=str(e)))
        except PublishFailed as e:
            outcomes.append(AccountOutcome(account, result=getattr(e, "result", None), failed=str(e)))
            # An outcome unknown: the post may exist. Nothing else is posted in this run, on any account.
            for later in list(groups)[index + 1:]:
                outcomes.append(AccountOutcome(later, refused=f"not attempted: account {account} failed with an "
                                                              "unknown outcome; check Buffer, then rerun"))
            break
        except (BufferError, ValueError) as e:
            # The same unknown state as PublishFailed: the later accounts are not attempted either.
            outcomes.append(AccountOutcome(account, failed=redact(str(e))))
            for later in list(groups)[index + 1:]:
                outcomes.append(AccountOutcome(later, refused=f"not attempted: account {account} failed; check "
                                                              "Buffer, then rerun"))
            break
    return outcomes


def _run_once(fn: Callable[[], None]) -> Callable[[], None]:
    done = {"ran": False}

    def run() -> None:
        if not done["ran"]:
            fn()
            done["ran"] = True
    return run


def exit_code(outcomes: list[AccountOutcome]) -> int:
    """0 when every account finished (created or already recorded). 2 when something was refused and nothing was
    created anywhere. 1 when anything failed, or when something was created while another part was not."""
    if not any(o.refused or o.failed for o in outcomes):
        return 0
    created = any(o.result and o.result.created for o in outcomes)
    return 1 if created or any(o.failed for o in outcomes) else 2


def report(outcomes: list[AccountOutcome]) -> None:
    for o in outcomes:
        if o.refused:
            print(f"account {o.account}: refused, nothing created for it: {o.refused}", file=sys.stderr)
        elif o.failed:
            print(f"account {o.account}: failed: {o.failed}", file=sys.stderr)
        else:
            made = (", ".join(f"{k}={terminal_text(v)}" for k, v in o.result.created)
                    if o.result and o.result.created else "none")
            print(f"account {o.account}: done. Created: {made}")


def _pop_pending(links: dict[str, Any], record_key: str) -> None:
    pending = links.get("buffer_pending") or {}
    pending.pop(record_key, None)
    if not pending:
        links.pop("buffer_pending", None)


def _create_one(client: BufferClient, p: Planned, *, meta_path: Path, locate: Callable[[dict[str, Any]], dict[str, Any]],
                result: Result, sleep: Callable[[float], None], force: bool) -> None:
    """One create_post with its pending marker. Each YAML step is its own locked, re-read cycle."""
    def created_so_far() -> str:
        return ", ".join(f"{k}={v}" for k, v in result.created) or "none"

    def mark(data: dict[str, Any], links: dict[str, Any]) -> None:
        if already_recorded(links, [p.record_key]):
            raise PublishRefused(f"{p.label} was recorded by another run while this one was running; not posting it again")
        pending = links.get("buffer_pending") or {}
        if p.record_key in pending and not force:
            raise PublishRefused(f"{p.label} has a pending marker from an earlier run; check Buffer, then --force")
        links.setdefault("buffer_pending", {})[p.record_key] = {
            "channel": p.channel.name, "text_sha256": _text_digest(p.payload["text"]), "due_at": p.payload["dueAt"],
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    update_yaml(meta_path, lambda data: mark(data, locate(data)))

    try:
        post_id = post_id_of(client.create_post(p.payload))
    except BufferRefused as e:
        update_yaml(meta_path, lambda data: _pop_pending(locate(data), p.record_key))
        msg = f"{p.label}: Buffer refused it, nothing created: {redact(str(e))}. Created before it: {created_so_far()}"
        raise (PublishFailed(msg) if result.created else PublishRefused(msg)) from e
    except BufferRateLimited as e:
        update_yaml(meta_path, lambda data: _pop_pending(locate(data), p.record_key))
        msg = f"{p.label}: {redact(str(e))}. Created before it: {created_so_far()}"
        raise (PublishFailed(msg) if result.created else PublishRefused(msg)) from e
    except (OutcomeUnknown, BufferError, ValueError) as e:
        raise PublishFailed(f"{p.label}: {redact(str(e))}. The pending marker for {p.record_key} stays in "
                            f"{meta_path.name}: check Buffer (list_posts) for it, then rerun with --force. "
                            f"Created before it: {created_so_far()}") from e

    result.created.append((p.record_key, post_id))

    def record(data: dict[str, Any], links: dict[str, Any]) -> None:
        links.setdefault("buffer", {})[p.record_key] = {
            "post_id": post_id, "account": p.account, "channel": p.channel.name, "due_at": p.payload["dueAt"]}
        _pop_pending(links, p.record_key)
    try:
        update_yaml(meta_path, lambda data: record(data, locate(data)))
    except Exception as e:  # the post exists; the YAML did not take it: say so loudly
        raise PublishFailed(f"{p.label} was created (id {post_id}) but NOT recorded in {meta_path.name}: "
                            f"{redact(str(e))}") from e
    try:
        status = _poll_status(client, post_id, sleep)
        print(f"{p.label}: post {terminal_text(post_id)} status={terminal_text(status['status'])} "
              f"link={terminal_text(status['externalLink'] or 'pending')}"
              + (f" error={terminal_text(status['error'])}" if status.get("error") else ""))
    except (BufferError, ValueError) as e:
        print(f"{p.label}: post {terminal_text(post_id)} created and recorded; status unknown "
              f"({terminal_text(redact(str(e)))})")


def clip_of(meta: dict[str, Any], number: int) -> dict[str, Any]:
    for c in meta.get("clips") or []:
        if c.get("number") == number:
            return c
    raise PublishRefused(f"no clip {number} in the metadata YAML")


def clip_locator(number: int) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Finds clip `number` in a freshly loaded YAML and returns its links dict (created if absent)."""
    def locate(data: dict[str, Any]) -> dict[str, Any]:
        clip = clip_of(data, number)
        return clip.setdefault("links", {})
    return locate
