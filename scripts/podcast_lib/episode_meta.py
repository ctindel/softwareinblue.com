"""Typed loader for the SIB episode metadata YAML used by the thumbnail design scripts.

Red step: this stub copies the old double-quote-only regexes from design/gen_sib_exports.py.
The next commit replaces it with a YAML read.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


class EpisodeMetaError(ValueError):
    """The episode metadata file is missing a required value or cannot be read."""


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
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    tm = re.search(r'^\s+tagline:\s*"([^"]+)"', text, re.MULTILINE)
    hm = re.search(r'^\s+tagline_highlight:\s*"([^"]*)"', text, re.MULTILINE)
    tagline = tm.group(1) if tm else "(missing tagline)"
    highlights = tuple(p.strip() for p in hm.group(1).split("|") if p.strip()) if hm else ()
    return EpisodeMeta(path=path, number="", tagline=tagline, highlights=highlights, guest=None)
