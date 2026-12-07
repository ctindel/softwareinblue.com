"""File names of the generated D-series renders: the highlight color is part of the name."""
from __future__ import annotations

HIGHLIGHT_COLORS = {"d1": "red", "d2": "blue"}  # other variants have no highlight color in their names


def render_filename(variant: str, name: str) -> str:
    color = HIGHLIGHT_COLORS.get(variant)
    return f"{name}-{color}.png" if color else f"{name}.png"
