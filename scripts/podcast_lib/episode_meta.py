"""Typed loader for the SIB episode metadata YAML used by the thumbnail design scripts.

The file is parsed with PyYAML (yaml.safe_load, the loader yaml_io.load_mapping uses), so quoted,
unquoted, folded and block scalars all give the value the YAML means. The read is bounded (see _read_bounded). The design scripts used to regex the raw text, which
matched only double-quoted values and rendered "(missing tagline)" for everything else.
"""
from __future__ import annotations

import logging
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .episode_schema import validate_metadata, youtube_settings  # noqa: F401  (youtube_settings re-exported)

log = logging.getLogger(__name__)

# Real metadata files are a few KB. Refusing anything larger before parsing bounds the cost of a
# hostile or corrupt file: a 1 MiB plain file parses in about 0.2 s, a 60 MB file about 11 s.
MAX_METADATA_BYTES = 1024 * 1024
_CHUNK_BYTES = 64 * 1024


class EpisodeMetaError(ValueError):
    """The episode metadata file is unreadable, too large, missing a required value, or describes another episode."""


@dataclass(frozen=True)
class Guest:
    full_name: str
    short_title: str
    company: str
    slug: str = ""         # optional; which guest of a multi-guest episode this block describes
    full_title: str = ""   # optional; the long title the A/C/W thumbnails print under the name


@dataclass(frozen=True)
class EpisodeMeta:
    path: Path
    number: str
    tagline: str
    highlights: tuple[str, ...]
    guest: Guest | None
    thumbnail_badge: str = ""   # youtube.thumbnail_badge; "" = no pill on the D2 thumbnails


def highlight_pattern(phrase: str) -> re.Pattern[str]:
    """The one matcher for a highlight phrase. The loader's warning and the renderer's painting both use it.

    Lookarounds, not \\b: \\b needs a word character on the phrase's edge, so a phrase such as '6%'
    never matched. Case-insensitive, whole-phrase: 'hate' does not match inside 'hated'.
    """
    return re.compile(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", re.IGNORECASE)


def load_episode_meta(path: Path, expected_number: str | None = None) -> EpisodeMeta:
    """Read one episodes/Episode<NN>/SIB_E<NN>_metadata.yaml.

    Raises EpisodeMetaError, naming the file and the key, when the file is missing, unreadable, not a
    regular file, over MAX_METADATA_BYTES, or not valid YAML; when episode.number or episode.tagline is
    absent or empty; or when episode.number differs from `expected_number`.

    A highlight that the renderer cannot match (see highlight_pattern) is logged as a WARNING and kept.
    A malformed guest block is logged as a WARNING and dropped (guest=None); it never fails the load:
    the renderer takes the guest name from Hugo .md and falls back to the Hugo title parse when there is
    no usable guest block (design/gen_sib_exports.py; tests/test_gen_guest_title.py).

    Enforced by test_missing_or_empty_tagline_fails_loudly, test_file_over_the_cap_is_refused_before_it_is_parsed,
    test_unreadable_file_raises_an_episode_meta_error_naming_the_file,
    test_highlight_warns_exactly_when_the_renderer_would_not_paint_it,
    test_malformed_guest_is_dropped_with_a_warning_and_never_fails_the_tagline.
    """
    data = _read_mapping(path)
    episode = data.get("episode")
    if not isinstance(episode, dict):
        raise EpisodeMetaError(f"{path}: missing top-level 'episode' mapping")

    problems = validate_metadata(data)
    if problems:
        raise EpisodeMetaError(f"{path}: breaks the metadata schema (docs/podcast-episode-metadata.md): " + "; ".join(problems))
    number = _number(path, episode.get("number"))
    if expected_number is not None and number != expected_number:
        raise EpisodeMetaError(f"{path}: episode.number is {number!r} but episode {expected_number!r} was requested")
    tagline = _text(path, "episode.tagline", episode.get("tagline"), required=True)
    highlights = _highlights(path, episode.get("tagline_highlight"), tagline)
    return EpisodeMeta(path=path, number=number, tagline=tagline, highlights=highlights,
                       guest=_guest(path, episode.get("guest")),
                       thumbnail_badge=(data.get("youtube") or {}).get("thumbnail_badge") or "")


def _read_mapping(path: Path) -> dict[str, Any]:
    """Read, size-cap, decode, and parse. Every failure becomes EpisodeMetaError naming the file."""
    raw = _read_bounded(path)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EpisodeMetaError(f"{path}: is not UTF-8 text: {exc}") from exc
    try:
        # Same loader as yaml_io.load_mapping (yaml.safe_load), applied to the bytes read under the cap.
        data = yaml.safe_load(text)
    except (yaml.YAMLError, RecursionError) as exc:
        # RecursionError: PyYAML recurses on nesting depth, and a deep document exceeds Python's limit.
        raise EpisodeMetaError(f"{path}: cannot read as a YAML mapping: {exc}") from exc
    if not isinstance(data, dict):
        raise EpisodeMetaError(f"{path}: is empty or not a YAML mapping")
    return data


def _read_bounded(path: Path) -> bytes:
    """Open once, check the open descriptor, and read at most MAX_METADATA_BYTES + 1 bytes from it.

    Checking the descriptor (not the path) and reading through it closes the gap between a stat and a
    read: the checks and the read all apply to the same inode. O_NONBLOCK makes opening a FIFO return at
    once, so a FIFO is refused by fstat rather than blocking the open. Symlinks are followed on purpose:
    tracked metadata may be a symlink (see tests/test_yaml_io.py).

    Limit: a path replaced by another regular file under the cap after open is not detectable, because
    it is not the descriptor's file. Growth of the open file is detected by the bounded read.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as exc:
        raise EpisodeMetaError(f"{path}: cannot open episode metadata: {exc}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise EpisodeMetaError(f"{path}: episode metadata must be a regular file")
        if info.st_size > MAX_METADATA_BYTES:
            raise EpisodeMetaError(f"{path}: is {info.st_size} bytes, over the {MAX_METADATA_BYTES}-byte limit "
                                   f"for episode metadata; refusing to read it")
        chunks: list[bytes] = []
        total = 0
        while total <= MAX_METADATA_BYTES:
            chunk = os.read(fd, min(_CHUNK_BYTES, MAX_METADATA_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > MAX_METADATA_BYTES:
            raise EpisodeMetaError(f"{path}: grew past the {MAX_METADATA_BYTES}-byte limit while being read; "
                                   f"refusing to parse it")
        return b"".join(chunks)
    except OSError as exc:
        raise EpisodeMetaError(f"{path}: cannot read episode metadata: {exc}") from exc
    finally:
        os.close(fd)


def _number(path: Path, raw: Any) -> str:
    # YAML reads 46 as an int and "23.5" as a float or string; all three are the episode id as text.
    if raw is None or isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise EpisodeMetaError(f"{path}: episode.number is missing or not a number, got {raw!r}")
    text = str(raw).strip()
    if not text:
        raise EpisodeMetaError(f"{path}: episode.number is missing or empty")
    return text


def _text(path: Path, key: str, raw: Any, *, required: bool) -> str:
    """Single-line text. Folded and literal block scalars are joined onto one line."""
    if raw is None:
        if required:
            raise EpisodeMetaError(f"{path}: {key} is missing or empty")
        return ""
    if not isinstance(raw, str):
        raise EpisodeMetaError(f"{path}: {key} must be a string, got {raw!r}; quote the value in the YAML")
    text = " ".join(raw.split())
    if required and not text:
        raise EpisodeMetaError(f"{path}: {key} is missing or empty")
    return text


def _highlights(path: Path, raw: Any, tagline: str) -> tuple[str, ...]:
    """`tagline_highlight` is one phrase or a pipe-delimited list. Each phrase should paint in the tagline."""
    text = _text(path, "episode.tagline_highlight", raw, required=False)
    phrases = tuple(p for p in (part.strip() for part in text.split("|")) if p)
    for phrase in phrases:
        if highlight_pattern(phrase).search(tagline) is None:
            log.warning("WARNING: %s: episode.tagline_highlight %r does not match episode.tagline %r as a whole "
                        "phrase, so it will not be highlighted", path, phrase, tagline)
    return phrases


def _guest(path: Path, raw: Any) -> Guest | None:
    """Optional and lenient: any missing or malformed guest field drops the whole block with a WARNING."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        log.warning("WARNING: %s: episode.guest is not a mapping; guest metadata ignored", path)
        return None
    fields: dict[str, str] = {}
    for name in ("full_name", "short_title", "company"):
        try:
            fields[name] = _text(path, f"episode.guest.{name}", raw.get(name), required=True)
        except EpisodeMetaError as exc:
            log.warning("WARNING: guest metadata ignored: %s", exc)
            return None
    for name in ("slug", "full_title"):
        try:
            fields[name] = _text(path, f"episode.guest.{name}", raw.get(name), required=False)
        except EpisodeMetaError as exc:
            log.warning("WARNING: guest metadata ignored: %s", exc)
            return None
    return Guest(**fields)
