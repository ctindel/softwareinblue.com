"""Pure rules for topping up clip posts to each Buffer account's plan cap. No network, no file writes.

- fill_in_order: schedule clips in clip order while every account they need has free slots. The first clip that
  does not fit stops the fill: that clip and all later ones stay pending (order is kept).
- planned_clip_dates: the intended cadence, Monday and Wednesday (asana_tracking.CLIP_WEEKDAYS), in clip order.
- start_after: a pending clip is never planned on or before the last clip already recorded.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from typing import Mapping, Optional, Sequence

from scripts.podcast_lib.asana_tracking import CLIP_WEEKDAYS, clip_post_dates

NO_SKIP = date(1, 1, 1)  # an empty skip window: clip_post_dates needs one, and nothing is skipped


def fill_in_order(clips: Sequence[tuple[int, Counter]], free: Mapping[str, int]) -> tuple[list[int], list[int]]:
    """(scheduled clip numbers, pending clip numbers). `clips` is [(number, posts needed per account)] in clip order."""
    left = dict(free)
    for idx, (number, need) in enumerate(clips):
        if any(left.get(account, 0) < n for account, n in need.items()):
            return [c for c, _ in clips[:idx]], [c for c, _ in clips[idx:]]
        for account, n in need.items():
            left[account] = left.get(account, 0) - n
    return [c for c, _ in clips], []


def planned_clip_dates(numbers: Sequence[int], *, start: date) -> dict[int, date]:
    if not numbers:
        return {}
    return clip_post_dates(list(numbers), start=start, skip_from=NO_SKIP, skip_to=NO_SKIP, weekdays=CLIP_WEEKDAYS)


def start_after(last_recorded: Optional[date], start: date) -> date:
    """The later of `start` and the day after the last recorded clip date."""
    if last_recorded is None:
        return start
    return max(start, last_recorded + timedelta(days=1))
