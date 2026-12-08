"""File names of the generated D-series renders: the highlight color is part of the name.

The generator, the clip card renderer and every consumer take names from here.
"""
from __future__ import annotations

from pathlib import Path

HIGHLIGHT_COLORS = {"d1": "red", "d2": "blue"}  # other variants have no highlight color in their names
BLUE_VARIANT = "d2"  # the only variant any consumer publishes (owner, 2026-12-07)


def render_filename(variant: str, name: str) -> str:
    color = HIGHLIGHT_COLORS.get(variant)
    return f"{name}-{color}.png" if color else f"{name}.png"


def _blue(generated: Path, name: str) -> Path:
    return generated / BLUE_VARIANT / render_filename(BLUE_VARIANT, name)


def blue_thumbnail(generated: Path) -> Path:
    """The 16:9 video thumbnail (YouTube and Spotify) inside an episode's generated folder."""
    return _blue(generated, "thumbnail-youtube-1920x1080")


def blue_cover(generated: Path) -> Path:
    """The square episode cover."""
    return _blue(generated, "podcast-cover-3000x3000")
