"""The top-up rules for clip posts: fill free Buffer slots in clip order, keep the Mon/Wed cadence, and move Asana due
dates only for clip tasks this tool created and that nobody has approved or finished.

Why: each Buffer account has a plan cap on scheduled posts. Hermes must schedule what fits now and leave the rest
pending with a planned date, without skipping a clip (order matters to the owner) and without moving a task a person
has already approved (Scheduled, Posted) or completed.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timezone

import pytest

from scripts.podcast_lib import asana_tracking as at
from scripts.podcast_lib import clip_schedule as cs


def _items(*accounts: str) -> Counter:
    return Counter(accounts)


# ---- fill in clip order -------------------------------------------------------------------------

def test_clips_fill_free_slots_in_clip_order_and_the_rest_stay_pending():
    """Why: the owner posts clips in order. Clip 3 must not jump ahead of clip 2 just because it is smaller."""
    clips = [(1, _items("b", "b")), (2, _items("b", "b")), (3, _items("b"))]
    scheduled, pending = cs.fill_in_order(clips, {"b": 3})
    assert scheduled == [1]          # clip 1 needs 2 of 3; clip 2 needs 2 more and only 1 is left: stop there
    assert pending == [2, 3]


def test_a_clip_needing_slots_on_two_accounts_waits_unless_both_have_room():
    """Why: a clip goes out on every channel together. If account a is full, the clip waits on account b too."""
    clips = [(1, _items("a", "b")), (2, _items("b"))]
    assert cs.fill_in_order(clips, {"a": 0, "b": 5}) == ([], [1, 2])
    assert cs.fill_in_order(clips, {"a": 1, "b": 5}) == ([1, 2], [])


def test_no_free_slots_schedules_nothing_and_is_not_an_error():
    assert cs.fill_in_order([(1, _items("b"))], {"b": 0}) == ([], [1])


# ---- cadence ------------------------------------------------------------------------------------

def test_planned_dates_are_mondays_and_wednesdays_in_clip_order():
    """Why: the intended cadence is Monday and Wednesday (asana_tracking.CLIP_WEEKDAYS), starting on the first of them
    on or after the start date."""
    dates = cs.planned_clip_dates([1, 2, 3], start=date(2026, 12, 14))  # a Monday
    assert dates == {1: date(2026, 12, 14), 2: date(2026, 12, 16), 3: date(2026, 12, 21)}


def test_the_cadence_starts_after_the_last_recorded_clip_date():
    """Why: a rerun must not plan a clip before one that is already scheduled."""
    assert cs.start_after(date(2026, 12, 16), date(2026, 12, 10)) == date(2026, 12, 17)
    assert cs.start_after(None, date(2026, 12, 10)) == date(2026, 12, 10)
    assert cs.start_after(date(2026, 12, 1), date(2026, 12, 10)) == date(2026, 12, 10)


# ---- Asana due moves ----------------------------------------------------------------------------

def _remote(*tasks: at.RemoteTask, sections: dict[str, str] | None = None) -> at.Remote:
    return at.Remote(me_gid="me", sections=sections or {"Needs approval": "s1", "Scheduled": "s2", "Posted": "s3"},
                     by_key={t.key: t for t in tasks}, open_unmarked=[])


def _task(key: str, due: datetime | None, section_gid: str | None = "s1", completed: bool = False,
          gid: str | None = None) -> at.RemoteTask:
    return at.RemoteTask(gid=gid or f"gid-{key}", key=key, name=f"Post {key}", notes="", completed=completed,
                         due=due, parent_gid=None, section_gid=section_gid)


NEW = datetime(2026, 12, 16, 7, 0, tzinfo=timezone.utc)
OLD = datetime(2026, 12, 14, 7, 0, tzinfo=timezone.utc)


def test_a_clip_task_in_needs_approval_moves_to_its_new_due_date():
    moves = at.plan_due_moves(_remote(_task("ep46/clip1", OLD)), {"ep46/clip1": NEW})
    assert len(moves) == 1 and moves[0].old == OLD and moves[0].new == NEW
    assert moves[0].action is not None and moves[0].action.op == "update"
    assert moves[0].action.changes == {"due_at": at.to_wire(NEW)}


def test_an_approved_task_is_never_moved():
    """Why: Scheduled and Posted are the owner's approval. A date change there is a change the owner must make."""
    for section in ("s2", "s3"):
        moves = at.plan_due_moves(_remote(_task("ep46/clip1", OLD, section_gid=section)), {"ep46/clip1": NEW})
        assert moves[0].action is None and "not moved" in moves[0].reason


def test_a_completed_task_is_never_moved():
    moves = at.plan_due_moves(_remote(_task("ep46/clip1", OLD, completed=True)), {"ep46/clip1": NEW})
    assert moves[0].action is None and "completed" in moves[0].reason


def test_a_key_with_no_task_is_reported_not_created():
    """Why: this step moves dates only; it never creates Asana tasks (that is the tracking plan's job)."""
    moves = at.plan_due_moves(_remote(), {"ep46/clip9": NEW})
    assert moves[0].action is None and "no task" in moves[0].reason


def test_a_task_already_due_on_the_new_date_is_a_noop():
    moves = at.plan_due_moves(_remote(_task("ep46/clip1", NEW)), {"ep46/clip1": NEW})
    assert moves[0].action is None and moves[0].reason == "already due then"


def test_only_clip_task_keys_are_accepted():
    """Why: the top-up may only touch the clip tasks the tracking tool made (ep<N>/clip<n>, and their subtasks)."""
    with pytest.raises(at.TrackingError):
        at.plan_due_moves(_remote(_task("ep46/release/youtube-public", OLD)), {"ep46/release/youtube-public": NEW})
