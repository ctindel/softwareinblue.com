"""Length rules for a YouTube description, shared by the renderer and the Studio upload check.

Two limits apply at 5000: the Studio counter counts UTF-16 code units (an emoji is 2), and the YouTube Data API
documents 5000 BYTES (UTF-8). The description is refused when either is exceeded, with a distinct message each.
"""
from __future__ import annotations

from typing import Optional

YOUTUBE_DESCRIPTION_MAX = 5000


def utf16_len(text: str) -> int:
    """Length in UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def description_problem(text: str) -> Optional[str]:
    """Why `text` is too long for a YouTube description, or None."""
    units = utf16_len(text)
    if units > YOUTUBE_DESCRIPTION_MAX:
        return (f"the YouTube description is {units} UTF-16 units (an emoji counts as 2); the Studio limit is "
                f"{YOUTUBE_DESCRIPTION_MAX}")
    size = len(text.encode("utf-8"))
    if size > YOUTUBE_DESCRIPTION_MAX:
        return (f"the YouTube description is {size} UTF-8 bytes; the Data API limit is {YOUTUBE_DESCRIPTION_MAX} "
                "bytes (non-ASCII characters take 2 to 4)")
    return None
