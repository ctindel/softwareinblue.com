"""The saved-video read-back of a SCHEDULED video, modelled on the live state (E42 clip 15 H, yH0cFRw0Y-M, 2026-12-23).

Why: the live run scheduled, set the thumbnail and then failed verify-in-studio twice, both false negatives. (1) The
edit page of a scheduled video says only 'Visibility / Scheduled' in the sidebar; the date is in the Content-list row
and the exact time is confirmed by the 'Video scheduled' dialog (matched strictly against the request). (2) The
'Uploaded thumbnail' label renders a moment after the page loads. The read-back must accept those true states and
still fail closed on a Public/Private/Unlisted/Draft row, a wrong date, a missing row or a label that never comes.
"""
from __future__ import annotations

import pytest

from scripts.podcast_lib import youtube_studio as ys
from scripts.podcast_lib.youtube_studio import StudioError
from tests.test_youtube_studio import paths  # noqa: F401  (fixture)
from tests.test_youtube_studio_schedule import SCHEDULED_ROW_CELLS, TITLE, VID, Draft


def _row(*tail: str):
    return [TITLE + "\nAdd description", "—", *tail]


def test_the_live_state_passes_sidebar_scheduled_without_a_date_and_a_list_row_with_the_date(paths):
    """Why: this is exactly what Studio showed for the video that was falsely failed."""
    d = Draft(paths)
    assert d.run().video_id == VID
    assert any(u.endswith("/videos/upload") for u in d.page.gotos)  # the date was read from the Content list


@pytest.mark.parametrize("tail", [("Public", "Dec 28, 2026"), ("Private", "Dec 28, 2026"),
                                  ("Unlisted", "Dec 28, 2026"), ("Draft",), ("Scheduled", "Public", "Dec 28, 2026")])
def test_a_row_that_is_not_scheduled_fails_closed(paths, tail):
    """Why: a video that went live (or never got scheduled) must never be reported as scheduled."""
    d = Draft(paths, row_cells=_row(*tail))
    with pytest.raises(StudioError, match="Content-list row"):
        d.run()


@pytest.mark.parametrize("date", ["Dec 29, 2026", "Dec 27, 2026", "Jan 28, 2026"])
def test_a_row_with_a_different_date_fails(paths, date):
    """Why: the date is what the list can prove; a different day means the schedule did not take."""
    d = Draft(paths, row_cells=_row("Scheduled", date))
    with pytest.raises(StudioError, match=r"expected Dec 28, 2026"):
        d.run()


def test_a_scheduled_row_without_any_date_fails(paths):
    d = Draft(paths, row_cells=_row("Scheduled"))
    with pytest.raises(StudioError, match="shows no date"):
        d.run()


def test_the_row_must_be_for_the_exact_title(paths):
    """Why: a row with the right id but another title is not the video this run was told to schedule."""
    d = Draft(paths, row_cells=["Some other title"] + SCHEDULED_ROW_CELLS[1:])
    with pytest.raises(StudioError, match="is titled"):
        d.run()


@pytest.mark.parametrize("body", ["Visibility\nPublic\n", "Visibility\nPrivate\n", "Visibility\nUnlisted\n"])
def test_a_sidebar_that_is_not_scheduled_fails_even_if_the_list_row_says_scheduled(paths, body):
    d = Draft(paths, stored_schedule=body)
    with pytest.raises(StudioError, match="not Scheduled"):
        d.run()


def test_a_page_with_no_visibility_text_fails(paths):
    d = Draft(paths, stored_schedule="nothing useful here")
    with pytest.raises(StudioError, match="Visibility / Scheduled"):
        d.run()


def test_a_row_that_never_appears_fails_after_a_bounded_wait(paths):
    d = Draft(paths)
    real = d.page.on_goto

    def no_row(url):
        real(url)
        if "/videos/" in url:
            d.page.rows = []
            d.page.body = "x"  # no footer range
    d.page.on_goto = no_row
    with pytest.raises(StudioError, match="did not load|no Content-list row"):
        d.run()


def test_a_row_that_shows_up_on_a_later_poll_passes(paths):
    """Why: the list can lag the edit page; waiting is allowed, accepting a wrong row is not."""
    d = Draft(paths)
    real = d.page.on_goto
    loads = {"n": 0}

    def late(url):
        real(url)
        if url.endswith("/videos/upload") and d.scheduled:
            loads["n"] += 1
            if loads["n"] < 3:  # the video is not in the list yet: an unrelated row only
                d.page.rows = [type(d.page.rows[0])(hrefs=["/video/OTHEROTHER1/edit"], cells=["Other", "Public"])]
    d.page.on_goto = late
    d.run()
    assert loads["n"] == 3


def _thumbnail_after(d, polls, monkeypatch):
    """The 'Uploaded thumbnail' label is absent on the fresh load and appears after `polls` sleeps."""
    real_goto, real_sleep = d.page.on_goto, ys._sleep
    state = {"left": None}

    def goto(url):
        real_goto(url)
        if "/edit" in url and d.scheduled:
            d.page.present.discard("thumbnail_uploaded")
            state["left"] = polls

    def sleep(s):
        real_sleep(s)
        if state["left"] is not None:
            state["left"] -= 1
            if state["left"] <= 0 and polls is not None:
                d.page.present.add("thumbnail_uploaded")
    d.page.on_goto = goto
    monkeypatch.setattr(ys, "_sleep", sleep)


def test_a_thumbnail_label_that_renders_after_a_few_polls_is_waited_for(paths, monkeypatch):
    """Why: the live label had not rendered yet; a read-only check a moment later showed it."""
    d = Draft(paths)
    _thumbnail_after(d, 5, monkeypatch)
    assert d.run().video_id == VID


def test_a_thumbnail_label_that_never_renders_fails_after_the_timeout(paths, monkeypatch):
    d = Draft(paths)
    _thumbnail_after(d, 10**9, monkeypatch)
    t0 = ys._now()
    with pytest.raises(StudioError, match=r"Uploaded thumbnail.*waited 60s"):
        d.run()
    assert ys._now() - t0 >= ys.THUMBNAIL_LABEL_TIMEOUT_S


def test_no_channel_and_no_exact_time_on_the_page_fails_closed(paths):
    """Why: without the list or an exact time on the page nothing proves the date; that must not pass."""
    d = Draft(paths)
    spec = ys.UploadSpec(**{**d.spec.__dict__, "channel": None})
    sp = ys.StudioPage.__new__(ys.StudioPage)
    assert "no channel id" in ys.StudioPage._scheduled_row_problem(sp, VID, spec, need_row=True)
