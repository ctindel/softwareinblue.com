"""Typed loader for the SIB episode metadata YAML used by the thumbnail design scripts.

The file is read with PyYAML (yaml_io.load_mapping), so quoted, unquoted, folded and block
scalars all give the value the YAML means. The design scripts used to regex the raw text, which
matched only double-quoted values and rendered "(missing tagline)" for everything else.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from scripts.podcast_lib.yaml_io import load_mapping

log = logging.getLogger(__name__)


class EpisodeMetaError(ValueError):
    """The episode metadata file is unreadable, missing a required value, or describes another episode."""


@dataclass(frozen=True)
class Guest:
    full_name: str
    short_title: str
    company: str


@dataclass(frozen=True)
class EpisodeMeta:
    path: Path
    number: str
    tagline: str
    highlights: tuple[str, ...]
    guest: Guest | None


def load_episode_meta(path: Path, expected_number: str | None = None) -> EpisodeMeta:
    """Read one episodes/Episode<NN>/SIB_E<NN>_metadata.yaml.

    Raises EpisodeMetaError, naming the file and the key, when the file is missing or unreadable,
    when episode.number or episode.tagline is absent or empty, or when episode.number differs from
    `expected_number`. A highlight that is not a case-insensitive substring of the tagline is logged
    as a WARNING and kept, so the other variants still render.
    """
    if not path.is_file():
        raise EpisodeMetaError(f"{path}: episode metadata file not found")
    try:
        data = load_mapping(path)
    except (yaml.YAMLError, ValueError) as exc:
        raise EpisodeMetaError(f"{path}: cannot read as a YAML mapping: {exc}") from exc
    episode = data.get("episode")
    if not isinstance(episode, dict):
        raise EpisodeMetaError(f"{path}: missing top-level 'episode' mapping")

    number = _number(path, episode.get("number"))
    if expected_number is not None and number != expected_number:
        raise EpisodeMetaError(f"{path}: episode.number is {number!r} but episode {expected_number!r} was requested")
    tagline = _text(path, "episode.tagline", episode.get("tagline"), required=True)
    highlights = _highlights(path, episode.get("tagline_highlight"), tagline)
    return EpisodeMeta(path=path, number=number, tagline=tagline, highlights=highlights,
                       guest=_guest(path, episode.get("guest")))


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
    """`tagline_highlight` is one phrase or a pipe-delimited list of phrases. Each must appear in the tagline."""
    text = _text(path, "episode.tagline_highlight", raw, required=False)
    phrases = tuple(p for p in (part.strip() for part in text.split("|")) if p)
    for phrase in phrases:
        if phrase.casefold() not in tagline.casefold():
            log.warning("WARNING: %s: episode.tagline_highlight %r is not a case-insensitive substring of "
                        "episode.tagline %r, so it will not be highlighted", path, phrase, tagline)
    return phrases


def _guest(path: Path, raw: Any) -> Guest | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise EpisodeMetaError(f"{path}: episode.guest must be a mapping")
    return Guest(
        full_name=_text(path, "episode.guest.full_name", raw.get("full_name"), required=False),
        short_title=_text(path, "episode.guest.short_title", raw.get("short_title"), required=False),
        company=_text(path, "episode.guest.company", raw.get("company"), required=False),
    )
