"""Read/write the per-episode metadata YAML for the clip + copy pipeline.

Field names are the ones the publish commands and `posting.py` already read:
`clips[]` (number, timestamp_start/end, quote_starts_with/ends_with,
description, overlay_text, links), `episode.long_description` (YouTube
long-form description) and top-level `chapters`.

Model output never lands in a field the publishers read. It goes to a pending
key first:

    drafts_pending              episode.drafts_pending / clips[].drafts_pending
    long_description_pending    episode.long_description_pending
    chapters_pending            top-level chapters_pending

A human promotes pending output with `podcast posts EPISODE --promote`. Promotion
only applies text that was reviewed: `posts --drafts` stores a digest of each
pending value under `<key>_reviewed_sha256`, and a changed value no longer
matches. It never overwrites a live value unless --replace, which keeps the old
one under `<key>_previous`.

Writes go through yaml_io (atomic, locked). Comments in the file are not
preserved (PyYAML).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, TypeVar

from .clips_sheet import ClipDef, ClipSheetError, format_hms, parse_timestamp
from .yaml_io import load_mapping, update_yaml, write_yaml_atomic

T = TypeVar("T")
PENDING_DRAFTS = "drafts_pending"
LIVE_DRAFTS = "drafts"
PREVIOUS_DRAFTS = "drafts_previous"
LONG_PENDING = "long_description_pending"
LONG_LIVE = "long_description"
CHAPTERS_PENDING = "chapters_pending"
CHAPTERS_LIVE = "chapters"


def load_metadata(path: Path) -> dict[str, Any]:
    return load_mapping(path)


def save_metadata(path: Path, meta: dict[str, Any]) -> None:
    write_yaml_atomic(path, meta)


def update_metadata(path: Path, fn: Callable[[dict[str, Any]], T]) -> T:
    """Lock, re-read, apply `fn`, write atomically. Use this for any write that
    follows a slow step, so concurrent edits are kept."""
    return update_yaml(path, fn)


def _as_seconds(value: Any) -> Optional[float]:
    """YAML may hold 'HH:MM:SS' as a string or, for some unquoted values, as a
    sexagesimal int (already seconds)."""
    if isinstance(value, bool) or value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return parse_timestamp(str(value))


def coerce_clip_number(value: Any) -> int:
    """A clip number must be a non-negative whole number, written as an int or
    as a string of digits (surrounding spaces allowed). Bools, floats, inf and
    anything else are refused rather than truncated."""
    if isinstance(value, bool):
        raise ClipSheetError(f"clip number {value!r} is not an integer")
    if isinstance(value, int):
        if value < 0:
            raise ClipSheetError(f"clip number {value!r} must not be negative")
        return value
    if isinstance(value, str) and re.fullmatch(r"\s*[0-9]+\s*", value):
        return int(value)
    raise ClipSheetError(f"clip number {value!r} is not an integer")


def _default_links() -> dict[str, str]:
    return {"youtube": "", "posted_tiktok": "", "posted_linkedin": "", "posted_twitter": ""}


def _is_clip(clip: dict[str, Any], number: int) -> bool:
    return str(clip.get("number", "")).strip() == str(number)


def cache_clips(meta: dict[str, Any], clips: list[ClipDef]) -> list[str]:
    """Merge sheet clips into meta['clips'].

    Missing or empty YAML fields are filled from the sheet. Non-empty YAML
    values are kept, and a warning is returned when the sheet disagrees, so a
    hand edit is never silently overwritten.
    """
    warnings: list[str] = []
    existing = meta.get("clips") or []
    meta["clips"] = existing
    for c in existing:
        c["number"] = coerce_clip_number(c.get("number"))
    by_number = {c["number"]: c for c in existing}

    for clip in clips:
        target = by_number.get(clip.number)
        if target is None:
            target = {
                "number": clip.number,
                "timestamp_start": format_hms(clip.start_s),
                "timestamp_end": format_hms(clip.end_s),
                "quote_starts_with": clip.start_quote,
                "quote_ends_with": clip.end_quote,
                "description": clip.description,
                "overlay_text": clip.overlay,
                "links": _default_links(),
            }
            existing.append(target)
            by_number[clip.number] = target
            continue

        for key, sheet_value in (("timestamp_start", clip.start_s), ("timestamp_end", clip.end_s)):
            current = target.get(key)
            if current in (None, ""):
                target[key] = format_hms(sheet_value)
                continue
            try:
                if abs((_as_seconds(current) or 0.0) - sheet_value) > 1.0:
                    warnings.append(f"clip {clip.number}: YAML {key}={current} differs from sheet "
                                    f"{format_hms(sheet_value)}; kept YAML")
            except ClipSheetError:
                warnings.append(f"clip {clip.number}: YAML {key}={current!r} is not a timestamp")

        for key, sheet_value in (("quote_starts_with", clip.start_quote),
                                 ("quote_ends_with", clip.end_quote),
                                 ("description", clip.description),
                                 ("overlay_text", clip.overlay)):
            current = target.get(key)
            if current in (None, ""):
                if sheet_value:
                    target[key] = sheet_value
            elif sheet_value and current != sheet_value:
                warnings.append(f"clip {clip.number}: YAML {key} differs from sheet; kept YAML")

        target.setdefault("links", _default_links())
    existing.sort(key=lambda c: c["number"])
    return warnings


def clip_defs_from_meta(meta: dict[str, Any]) -> list[ClipDef]:
    """The clip definitions the pipeline uses: the merged YAML values, so a
    hand edit wins over the sheet everywhere downstream."""
    out: list[ClipDef] = []
    for c in meta.get("clips") or []:
        number = coerce_clip_number(c.get("number"))
        start_s = _as_seconds(c.get("timestamp_start"))
        end_s = _as_seconds(c.get("timestamp_end"))
        if start_s is None or end_s is None:
            raise ClipSheetError(f"clip {number}: timestamp_start/timestamp_end missing in YAML")
        out.append(ClipDef(
            number=number, start_s=start_s, end_s=end_s,
            start_quote=str(c.get("quote_starts_with") or ""),
            end_quote=str(c.get("quote_ends_with") or ""),
            description=str(c.get("description") or ""),
            overlay=str(c.get("overlay_text") or ""),
        ))
    return sorted(out, key=lambda c: c.number)


def _target(meta: dict[str, Any], clip_number: Optional[int]) -> dict[str, Any]:
    if clip_number is None:
        return meta.setdefault("episode", {})
    target = next((c for c in meta.get("clips") or [] if _is_clip(c, clip_number)), None)
    if target is None:
        raise KeyError(f"no clip {clip_number} in metadata YAML")
    return target


def _review_key(pending_key: str) -> str:
    return pending_key + "_reviewed_sha256"


def content_digest(value: Any) -> str:
    """Stable digest of a JSON-like value, used to bind a review to exact content."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


_digest = content_digest


def set_pending_drafts(meta: dict[str, Any], *, clip_number: Optional[int], drafts: dict[str, str]) -> None:
    """Store model drafts under `drafts_pending`. Platform keys merge, so a
    single-platform re-run does not drop the rest. Any earlier review is void."""
    target = _target(meta, clip_number)
    pending = target.get(PENDING_DRAFTS) or {}
    pending.update(drafts)
    target[PENDING_DRAFTS] = pending
    target.pop(_review_key(PENDING_DRAFTS), None)


def set_drafts(meta: dict[str, Any], *, clip_number: Optional[int], drafts: dict[str, str]) -> None:
    """Store human-approved drafts under `drafts` (merged per platform)."""
    target = _target(meta, clip_number)
    published = target.get(LIVE_DRAFTS) or {}
    published.update(drafts)
    target[LIVE_DRAFTS] = published


def set_long_description_pending(meta: dict[str, Any], text: str) -> None:
    ep = meta.setdefault("episode", {})
    ep[LONG_PENDING] = text
    ep.pop(_review_key(LONG_PENDING), None)


def set_chapters_pending(meta: dict[str, Any], chapters: list[dict[str, str]]) -> None:
    meta[CHAPTERS_PENDING] = chapters
    meta.pop(_review_key(CHAPTERS_PENDING), None)


@dataclass(frozen=True)
class PendingItem:
    label: str                # e.g. "Clip 1: drafts", "Full Episode: long_description"
    kind: str                 # "drafts" | "long_description" | "chapters"
    clip_number: Optional[int]  # None for episode-level and top-level items
    value: Any                # pending text, list, or drafts dict
    digest: str               # digest of `value` now
    reviewed: bool            # the stored review digest equals `digest`


def _slots(meta: dict[str, Any], clip_number: Optional[int]) -> Iterator[tuple[str, str, Optional[int], dict, str]]:
    """(label, kind, clip number, owning dict, pending key) for every pending slot in scope."""
    ep = meta.get("episode") or {}
    if clip_number is None:
        yield ("Full Episode: long_description", "long_description", None, ep, LONG_PENDING)
        yield ("Chapters", "chapters", None, meta, CHAPTERS_PENDING)
        yield ("Full Episode: drafts", "drafts", None, ep, PENDING_DRAFTS)
    for c in meta.get("clips") or []:
        number = coerce_clip_number(c.get("number"))
        if clip_number is not None and number != clip_number:
            continue
        yield (f"Clip {number}: drafts", "drafts", number, c, PENDING_DRAFTS)


def pending_items(meta: dict[str, Any], *, clip_number: Optional[int] = None) -> list[PendingItem]:
    items = []
    for label, kind, number, owner, key in _slots(meta, clip_number):
        value = owner.get(key)
        if not value:
            continue
        digest = _digest(value)
        items.append(PendingItem(label, kind, number, value, digest,
                                 reviewed=owner.get(_review_key(key)) == digest))
    return items


def record_review(meta: dict[str, Any], *, clip_number: Optional[int] = None) -> None:
    """Mark pending values as reviewed as they stand now. A clip-scoped review
    covers only that clip, so it cannot approve episode-level text nobody saw."""
    for _label, _kind, _number, owner, key in _slots(meta, clip_number):
        if owner.get(key):
            owner[_review_key(key)] = _digest(owner[key])


def _owner_of(meta: dict[str, Any], item: PendingItem) -> dict[str, Any]:
    if item.kind == "chapters":
        return meta
    if item.clip_number is None:
        return meta.setdefault("episode", {})
    return _target(meta, item.clip_number)


def _pending_key_for(kind: str) -> str:
    return {"drafts": PENDING_DRAFTS, "long_description": LONG_PENDING, "chapters": CHAPTERS_PENDING}[kind]


def _keep_previous(owner: dict[str, Any], base: str, value: Any) -> None:
    """Store a replaced live value under `<base>_previous_<UTC timestamp>`. Every
    replacement gets its own key, so an earlier hand-written value is never
    overwritten by a later one."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    key = f"{base}_previous_{stamp}"
    n = 1
    while key in owner:
        n += 1
        key = f"{base}_previous_{stamp}_{n}"
    owner[key] = value


@dataclass(frozen=True)
class Promotion:
    """What a promotion did. `applied` lists what went live; `still_pending`
    lists what was kept pending, with the reason. Both are for printing."""
    applied: list[str]
    still_pending: list[str]


def apply_promotion(meta: dict[str, Any], items: list[PendingItem], *, replace: bool) -> Promotion:
    """Move reviewed pending values into their live fields. A live value that
    would be overwritten is kept (and reported as still pending) unless `replace`,
    which keeps the old value under a timestamped `*_previous_` key."""
    applied: list[str] = []
    still: list[str] = []
    for item in items:
        owner = _owner_of(meta, item)
        if item.kind == "drafts":
            live = owner.get(LIVE_DRAFTS) or {}
            went_live: list[str] = []
            remaining: dict[str, str] = {}
            for platform, text in item.value.items():
                current = live.get(platform)
                if current in (None, "") or current == text:
                    live[platform] = text
                    went_live.append(platform)
                elif replace:
                    _keep_previous(owner, LIVE_DRAFTS, {platform: current})
                    live[platform] = text
                    went_live.append(platform)
                else:
                    remaining[platform] = text
            owner[LIVE_DRAFTS] = live
            if went_live:
                applied.append(f"{item.label}: {', '.join(went_live)}")
            if remaining:
                owner[PENDING_DRAFTS] = remaining
                still.append(f"{item.label}: {', '.join(remaining)} (the live draft differs; "
                             "rerun with --replace to overwrite it, the old draft is kept)")
                if item.reviewed:  # the remaining text is a subset of what was reviewed
                    owner[_review_key(PENDING_DRAFTS)] = _digest(remaining)
                else:
                    owner.pop(_review_key(PENDING_DRAFTS), None)
            else:
                owner.pop(PENDING_DRAFTS, None)
                owner.pop(_review_key(PENDING_DRAFTS), None)
            continue

        pending_key, live_key = ((LONG_PENDING, LONG_LIVE) if item.kind == "long_description"
                                 else (CHAPTERS_PENDING, CHAPTERS_LIVE))
        current = owner.get(live_key)
        if current and current != item.value:
            if not replace:
                still.append(f"{item.label} (a different live value exists; rerun with --replace "
                             "to overwrite it, the old value is kept)")
                continue
            _keep_previous(owner, live_key, current)
        owner[live_key] = item.value
        owner.pop(pending_key, None)
        owner.pop(_review_key(pending_key), None)
        applied.append(item.label)
    return Promotion(applied=applied, still_pending=still)


def record_items(meta: dict[str, Any], items: list[PendingItem]) -> None:
    """Mark exactly these pending items as reviewed, as they stand now."""
    for item in items:
        _owner_of(meta, item)[_review_key(_pending_key_for(item.kind))] = item.digest
