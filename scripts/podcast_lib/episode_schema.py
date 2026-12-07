"""Schema, channel defaults and typed YouTube settings for the per-episode metadata YAML.

`validate_metadata` returns every problem as "<dotted key>: <what is wrong>" (empty list = valid); the loader
(`episode_meta.load_episode_meta`) raises on a non-empty list. `youtube_settings` merges
episodes/_defaults.yaml UNDER the episode's own `youtube:` block (episode wins, empty = missing) and resolves
title, tags and thumbnail from the episode when the block does not override them. The recording date
(`episode.recorded_on`) has no default on purpose: it is asked for or confirmed, never invented.

Field-by-field documentation: docs/podcast-episode-metadata.md.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULTS_PATH = REPO_ROOT / "episodes" / "_defaults.yaml"

PLATFORMS = ("linkedin_company", "linkedin_personal", "youtube_community")
IMAGE_TEXT_KEYS = ("balloon_no_overlay", "balloon_with_overlay", "podcast_cover_canonical", "thumbnail_youtube")
LINK_URL = re.compile(r"https?://\S+")  # a links_mentioned entry must carry a URL
_LANG = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})*")

# name -> (kind, allowed values). kinds: bool | choice | text | text_list | iso_offset | lang | badge
YOUTUBE_FIELDS: dict[str, tuple[str, tuple[str, ...]]] = {
    "visibility": ("choice", ("public", "unlisted", "private")),
    "publish_at": ("iso_offset", ()),
    "comments": ("choice", ("off", "on", "hold")),
    "made_for_kids": ("bool", ()),
    "age_restricted": ("bool", ()),
    "category": ("text", ()),
    "language": ("lang", ()),
    "altered_content": ("bool", ()),
    "paid_promotion": ("bool", ()),
    "license": ("choice", ("youtube", "creative_commons")),
    "allow_embedding": ("bool", ()),
    "notify_subscribers": ("bool", ()),
    "automatic_chapters": ("bool", ()),
    "automatic_places": ("bool", ()),
    "automatic_concepts": ("bool", ()),
    "shorts_remixing": ("choice", ("allow", "audio_only", "off")),
    "tags": ("text_list", ()),
    "thumbnail": ("text", ()),
    "title": ("text", ()),
    "description_extra": ("text_list", ()),
    "thumbnail_badge": ("badge", ()),
}
BADGE_MAX_CHARS = 12

# Description parts (see youtube_description.py). Not in YOUTUBE_FIELDS: they have no Studio setting of their own
# and no channel default (the show-wide text is the top-level `youtube_description:` block of the defaults file).
DESCRIPTION_FIELDS: dict[str, tuple[str, tuple[str, ...]]] = {
    "intro_hook": ("text", ()),
    "guest_bio": ("text", ()),
    "links_mentioned": ("links", ()),
    "include_chapters": ("bool", ()),
    "description_override": ("text", ()),
}


def _empty(v: Any) -> bool:
    return v is None or v == "" or v == []


def _is_text(v: Any) -> bool:
    return isinstance(v, str)


def _check_field(key: str, kind: str, allowed: tuple[str, ...], v: Any) -> Optional[str]:
    if kind == "bool":
        return None if isinstance(v, bool) else f"{key}: must be true or false (unquoted), got {v!r}"
    if kind == "choice":
        return None if v in allowed else f"{key}: must be one of {', '.join(allowed)}, got {v!r}"
    if kind == "text":
        return None if _is_text(v) else f"{key}: must be text, got {v!r}"
    if kind == "text_list":
        ok = isinstance(v, list) and all(_is_text(x) for x in v)
        return None if ok else f"{key}: must be a list of text, got {v!r}"
    if kind == "links":
        ok = isinstance(v, list) and all(
            (_is_text(x) and LINK_URL.search(x)) or (isinstance(x, dict) and set(x) == {"label", "url"} and _is_text(x["label"])
                            and _is_text(x["url"]) and LINK_URL.match(x["url"].strip()) and x["label"].strip()) for x in v)
        return None if ok else (f"{key}: must be a list of 'Label: URL' text (with an http(s) URL) or {{label, url}} entries, got {v!r}")
    if kind == "badge":
        if not _is_text(v):
            return f"{key}: must be a short text such as NEW or EP 46, got {v!r}"
        if not v.strip() or v != v.strip():
            return f"{key}: must not be blank or start or end with whitespace, got {v!r}"
        if len(v) > BADGE_MAX_CHARS:
            return f"{key}: at most {BADGE_MAX_CHARS} characters (the pill sits in a corner), got {len(v)}"
        if any(not 0x20 <= ord(c) <= 0x7E for c in v):
            return (f"{key}: badge text must be printable ASCII: the thumbnail font cannot render other "
                    f"characters, got {v!r}")
        return None
    if kind == "lang":
        return None if _is_text(v) and _LANG.fullmatch(v) else f"{key}: must be a language tag like en-US, got {v!r}"
    if kind == "iso_offset":
        if isinstance(v, datetime):
            return None if v.tzinfo else f"{key}: needs a UTC offset, e.g. 2026-12-08T10:00:00-05:00"
        try:
            ok = _is_text(v) and datetime.fromisoformat(v).tzinfo is not None
        except ValueError:
            ok = False
        return None if ok else f"{key}: must be an ISO datetime with a UTC offset, e.g. 2026-12-08T10:00:00-05:00, got {v!r}"
    raise AssertionError(kind)  # pragma: no cover


def _is_iso_date(v: Any) -> bool:
    if isinstance(v, datetime):
        return False
    if isinstance(v, date):  # YAML turns an unquoted 2026-11-20 into a date
        return True
    try:
        return _is_text(v) and date.fromisoformat(v) is not None and len(v) == 10
    except ValueError:
        return False


def validate_metadata(data: Any, *, is_defaults: bool = False) -> list[str]:
    """Every schema problem in one metadata mapping. Unknown top-level and episode keys are allowed (the file
    carries pipeline-private keys); unknown keys inside `youtube` and `social` are errors (they are typos)."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["<file>: must be a mapping"]
    episode = data.get("episode")
    if isinstance(episode, dict):
        rec = episode.get("recorded_on")
        if not _empty(rec) and not _is_iso_date(rec):
            errors.append(f"episode.recorded_on: must be YYYY-MM-DD, got {rec!r}")
        images = episode.get("images")
        if images is not None:
            if not isinstance(images, dict):
                errors.append("episode.images: must be a mapping")
            else:
                for k in IMAGE_TEXT_KEYS:
                    if k in images and not _empty(images[k]) and not _is_text(images[k]):
                        errors.append(f"episode.images.{k}: must be a file path (text), got {images[k]!r}")
                si = images.get("site_images")
                if si is not None and not (isinstance(si, list) and all(_is_text(x) for x in si)):
                    errors.append(f"episode.images.site_images: must be a list of file paths, got {si!r}")
    yt = data.get("youtube")
    if yt is not None:
        if not isinstance(yt, dict):
            errors.append("youtube: must be a mapping")
        else:
            for k, v in yt.items():
                known = {**YOUTUBE_FIELDS, **DESCRIPTION_FIELDS}
                if k not in known:
                    errors.append(f"youtube.{k}: unknown key (known: {', '.join(known)})")
                elif is_defaults and k == "thumbnail_badge":
                    errors.append("youtube.thumbnail_badge: is per episode; it has no channel default and is ignored here")
                elif not _empty(v):
                    kind, allowed = known[k]
                    if (msg := _check_field(f"youtube.{k}", kind, allowed, v)):
                        errors.append(msg)
    if is_defaults and "youtube_description" in data:
        from .youtube_description import check_templates  # late: it imports this module
        errors += check_templates(data["youtube_description"])
    errors += _validate_social(data.get("social"), data.get("clips"))
    return errors


def _validate_social(social: Any, clips: Any) -> list[str]:
    if social is None:
        return []
    if not isinstance(social, dict):
        return ["social: must be a mapping"]
    errors: list[str] = []

    def copy_block(prefix: str, block: Any, extra: tuple[str, ...] = ()) -> None:
        if not isinstance(block, dict):
            errors.append(f"{prefix}: must be a mapping")
            return
        for k, v in block.items():
            if k in extra:
                continue
            if k not in PLATFORMS:
                errors.append(f"{prefix}.{k}: unknown platform (known: {', '.join(PLATFORMS)})")
            elif not _empty(v) and not _is_text(v):
                errors.append(f"{prefix}.{k}: must be text, got {v!r}")

    for k in social:
        if k not in ("episode", "clips"):
            errors.append(f"social.{k}: unknown key (known: episode, clips)")
    if social.get("episode") is not None:
        copy_block("social.episode", social["episode"])
    sc = social.get("clips")
    if sc is not None:
        if not isinstance(sc, list):
            errors.append("social.clips: must be a list")
        else:
            known = {c.get("number") for c in clips or [] if isinstance(c, dict)}
            for i, entry in enumerate(sc):
                copy_block(f"social.clips[{i}]", entry, extra=("number",))
                n = entry.get("number") if isinstance(entry, dict) else None
                if isinstance(entry, dict) and (not isinstance(n, int) or isinstance(n, bool) or n not in known):
                    errors.append(f"social.clips[{i}].number: {n!r} is not the number of a clip in clips[]")
    return errors


# ---- defaults and the typed accessor ------------------------------------------------------------

@dataclass(frozen=True)
class YoutubeSettings:
    """Every YouTube Studio setting for one episode, defaults merged. Nothing here is optional except
    `publish_at`, `recorded_on` and `thumbnail`/`title` when the episode has nothing to resolve them from."""
    visibility: str
    publish_at: Optional[str]
    recorded_on: Optional[str]
    comments: str
    made_for_kids: bool
    age_restricted: bool
    category: str
    language: str
    altered_content: bool
    paid_promotion: bool
    license: str
    allow_embedding: bool
    notify_subscribers: bool
    automatic_chapters: bool
    automatic_places: bool
    automatic_concepts: bool
    shorts_remixing: str
    tags: tuple[str, ...]
    thumbnail: str
    title: Optional[str]
    description_extra: tuple[str, ...]


def load_defaults(path: Path = DEFAULTS_PATH) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    errors = validate_metadata(data, is_defaults=True)
    if errors:
        raise ValueError(f"{path}: " + "; ".join(errors))
    return data


def _iso(v: Any) -> Optional[str]:
    if _empty(v):
        return None
    return v.isoformat() if isinstance(v, (date, datetime)) else str(v)


def youtube_settings(meta: dict[str, Any], defaults: Optional[dict[str, Any]] = None) -> YoutubeSettings:
    """Resolve the `youtube:` block of one metadata mapping. Episode value wins; None/''/[] fall back to the
    default; `False` is a real value. Raises ValueError when the merged result breaks the schema."""
    base = copy.deepcopy((load_defaults() if defaults is None else defaults).get("youtube") or {})
    own = meta.get("youtube") or {}
    if not isinstance(own, dict):
        raise ValueError(f"youtube: must be a mapping, got {own!r}")
    merged = {**base, **{k: v for k, v in own.items() if not _empty(v)}}
    episode = meta.get("episode") or {}
    errors = validate_metadata({"youtube": merged})
    if errors:
        raise ValueError("; ".join(errors))
    images = episode.get("images") or {}
    number = episode.get("number")
    from . import config  # late: config pulls in the artifact paths
    convention = (Path("design") / "generated" / config.episode_folder_name(number)
                  / "d2" / "thumbnail-youtube-1920x1080.png").as_posix()
    missing = [k for k in YOUTUBE_FIELDS if k not in merged and k not in ("publish_at", "thumbnail", "title", "thumbnail_badge")]
    if missing:
        raise ValueError(f"youtube defaults lack: {', '.join(missing)}")
    return YoutubeSettings(
        visibility=merged["visibility"], publish_at=_iso(merged.get("publish_at")),
        recorded_on=_iso(episode.get("recorded_on")),
        comments=merged["comments"], made_for_kids=merged["made_for_kids"],
        age_restricted=merged["age_restricted"], category=merged["category"], language=merged["language"],
        altered_content=merged["altered_content"], paid_promotion=merged["paid_promotion"],
        license=merged["license"], allow_embedding=merged["allow_embedding"],
        notify_subscribers=merged["notify_subscribers"], automatic_chapters=merged["automatic_chapters"],
        automatic_places=merged["automatic_places"], automatic_concepts=merged["automatic_concepts"],
        shorts_remixing=merged["shorts_remixing"],
        tags=tuple(merged.get("tags") or episode.get("topics") or ()),
        thumbnail=merged.get("thumbnail") or images.get("thumbnail_youtube") or convention,
        title=merged.get("title") or episode.get("hugo_title") or None,
        description_extra=tuple(merged.get("description_extra") or ()),
    )
