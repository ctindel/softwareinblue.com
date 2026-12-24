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


# ---------------------------------------------------------------------------------------------------------------------
# Live failure 2026-12-24 (E42 clip 17 V, G5wzp7nemFE, 5:16): "no Content-list row links to video G5wzp7nemFE".
# The clip is vertical, so its spec reads only the Shorts tab; but Studio files a video by LENGTH and a 5:16 video is a
# regular video on the Videos tab. Also: each pass walks every page of the lists, so one pass could use up the whole
# 60 s wait, and a first list load that lacked the new row was never repeated.
# ---------------------------------------------------------------------------------------------------------------------
import dataclasses
from datetime import datetime
from zoneinfo import ZoneInfo

from tests.test_youtube_studio import FakeRow

# The real Content-list row of E42 clip 16 V (a Short, 1:40, Scheduled Jan 4, 2027): checkbox cell, then
# duration/title/description, restrictions, Visibility, Date (+ its state), Views, Comments.
REAL_16V_TITLE = "Episode 42 | Clip 16 | Tanya Bragin | VP of Product and Marketing at ClickHouse"
REAL_16V_CELLS = ["", f"1:40\n{REAL_16V_TITLE}\nIn this short clip, Tanya Bragin joins Chad Tindel and Steve Mayzak",
                  "—", "Scheduled", "Jan 4, 2027\nScheduled", "0", "0"]
JAN4 = datetime(2027, 1, 4, 9, 0, tzinfo=ZoneInfo("America/New_York"))


def _vertical_draft(paths, cells, tabs=("short",), **kw):
    """A clip V: the spec names only the Shorts tab. `cells` is the row of VID, which Studio lists on `where`."""
    d = Draft(paths, row_cells=cells, **kw)
    d.spec = dataclasses.replace(d.spec, title_tabs=tabs)
    return d


def _list_on(d, where, cells=SCHEDULED_ROW_CELLS, *, hide_until_load=0, load_cost_s=0):
    """The video's row is on the `where` tab only. It is missing from the first `hide_until_load` loads of any list
    (a stale first page); every list load costs `load_cost_s` of fake time (a slow walk)."""
    real = d.page.on_goto
    loads = {"n": 0}

    def goto(url):
        real(url)
        if "/videos/" not in url:
            return
        loads["n"] += 1
        ys._sleep(load_cost_s)
        mine = [FakeRow(hrefs=[f"/video/{VID}/edit"], cells=cells if d.scheduled else [TITLE, "Draft"])]
        d.page.rows = (mine if url.endswith(f"/videos/{where}") and loads["n"] > hide_until_load else
                       [FakeRow(hrefs=["/video/OTHEROTHER1/edit"], cells=["Another video", "Public"])])
    d.page.on_goto = goto
    return loads


def test_the_real_16v_row_text_reads_as_scheduled_for_jan_4(paths):
    """Why: the exact live cell layout of a passing Short must keep passing (title, state and date all read)."""
    from tests.test_youtube_studio_schedule import _scheduled_dialog
    d = _vertical_draft(paths, REAL_16V_CELLS, title=REAL_16V_TITLE,
                        after_schedule=_scheduled_dialog("Your video will be set to public on January 4, 2027 at 9:00 AM"))
    d.spec = dataclasses.replace(d.spec, title=REAL_16V_TITLE, publish_at=JAN4)
    _list_on(d, "short", REAL_16V_CELLS)
    assert d.run().video_id == VID


def test_a_vertical_clip_over_three_minutes_is_found_on_the_videos_tab(paths):
    """Why: the live 17 V (5:16) is a regular video; reading only the Shorts tab reported 'no row links to it'."""
    cells = ["", f"5:16\n{TITLE}\nAdd description", "—", "Scheduled", "Dec 28, 2026\nScheduled", "0", "0"]
    d = _vertical_draft(paths, cells)
    _list_on(d, "upload", cells)
    assert d.run().video_id == VID
    assert any(u.endswith("/videos/short") for u in d.page.gotos) and any(u.endswith("/videos/upload") for u in d.page.gotos)


def test_a_first_page_that_is_stale_is_reloaded_even_when_one_walk_outlasts_the_wait(paths):
    """Why: each walk took longer than the 60 s wait, so the single pass that missed the new row was the last one."""
    d = Draft(paths)
    loads = _list_on(d, "upload", hide_until_load=4, load_cost_s=40)  # pass 1 = loads 1-2 (no row), pass 2 = 3-4, pass 3 has it
    assert d.run().video_id == VID
    assert loads["n"] >= 5


def test_the_wait_is_bounded_in_passes_and_still_fails_closed(paths):
    d = Draft(paths)
    loads = _list_on(d, "nowhere", load_cost_s=40)
    with pytest.raises(StudioError, match="no Content-list row links"):
        d.run()
    assert loads["n"] == 2 * ys.ROW_READBACK_MIN_PASSES  # two tabs, the minimum number of passes, then it stops


def test_a_row_for_another_video_id_is_never_taken(paths):
    """Why: a row with the right title but another id must not be mistaken for ours, in either tab."""
    d = Draft(paths)
    real = d.page.on_goto

    def other(url):
        real(url)
        if "/videos/" in url:
            d.page.rows = [FakeRow(hrefs=["/video/OTHEROTHER1/edit"], cells=SCHEDULED_ROW_CELLS)]
    d.page.on_goto = other
    with pytest.raises(StudioError):
        d.run()


def test_a_next_page_click_that_is_ignored_once_is_repeated_and_the_row_on_page_two_is_found(paths):
    """Why: live, Studio sometimes ignores a Next click; the walk repeats it (bounded) instead of failing."""
    d = Draft(paths)
    page = d.page
    real_goto, real_click = page.on_goto, page.on_click
    clicks = {"next": 0}
    mine = FakeRow(hrefs=[f"/video/{VID}/edit"], cells=SCHEDULED_ROW_CELLS)
    other = FakeRow(hrefs=["/video/OTHEROTHER1/edit"], cells=["Another video", "Public"])

    def goto(url):
        real_goto(url)
        if url.endswith("/videos/upload") and d.scheduled:
            page.rows, page.body = [other], "Rows per page: 30 1-1 of 2"
            page.enabled.add("next_page")
        elif "/videos/" in url:
            page.rows, page.body = [other], "Rows per page: 30 1-1 of 1"
            page.enabled.discard("next_page")

    def click(key):
        real_click(key)
        if key == "next_page":
            clicks["next"] += 1
            if clicks["next"] >= 2:  # the first click is ignored
                page.rows, page.body = [mine], "Rows per page: 30 2-2 of 2"
                page.enabled.discard("next_page")
    page.on_goto, page.on_click = goto, click
    assert d.run().video_id == VID
    assert clicks["next"] == 2


def test_a_next_page_click_that_is_always_ignored_fails_after_a_bounded_number_of_retries(paths):
    d = Draft(paths)
    page = d.page
    real_goto, real_click = page.on_goto, page.on_click
    clicks = {"next": 0}
    other = FakeRow(hrefs=["/video/OTHEROTHER1/edit"], cells=["Another video", "Public"])

    def goto(url):
        real_goto(url)
        if "/videos/" in url:
            page.rows, page.body = [other], "Rows per page: 30 1-1 of 2"
            page.enabled.add("next_page")

    def click(key):
        real_click(key)
        clicks["next"] += int(key == "next_page")
    page.on_goto, page.on_click = goto, click
    with pytest.raises(StudioError, match="did not change"):
        d.run()
    # per walk of a tab: the click plus the bounded retries, no more; two tabs, the minimum number of passes
    assert clicks["next"] == 2 * ys.ROW_READBACK_MIN_PASSES * (1 + ys.NEXT_RETRIES)


def test_a_row_that_never_says_scheduled_fails_closed(paths):
    """Why: a date alone (no Scheduled state) is not proof the video is scheduled."""
    d = Draft(paths, row_cells=_row("—", "Dec 28, 2026"))
    with pytest.raises(StudioError, match="does not read Scheduled"):
        d.run()


def test_the_walk_stops_after_the_page_that_has_the_row(paths):
    """Why: with the row on page 1 no further page (or tab) needs reading; fewer clicks, fewer chances to be ignored."""
    d = Draft(paths)
    real_goto, real_click = d.page.on_goto, d.page.on_click
    clicks = []

    def goto(url):
        real_goto(url)
        if "/videos/" in url:
            d.page.body = "Rows per page: 30 1-1 of 9"
            d.page.enabled.add("next_page")

    def click(key):
        real_click(key)
        clicks.append(key)
    d.page.on_goto, d.page.on_click = goto, click
    assert d.run().video_id == VID
    assert "next_page" not in clicks and not any(u.endswith("/videos/short") for u in d.page.gotos)


# ---- review round 1 (PR #91): a failing tab on one pass, the Next retry without a footer, the page cap, row lag ----

def test_an_empty_second_tab_on_one_pass_does_not_abort_the_read_back(paths):
    """Why: the Shorts tab can come up empty once; the row on the Videos tab must still be found on a later pass."""
    cells = ["", f"5:16\n{TITLE}\nAdd description", "\u2014", "Scheduled", "Dec 28, 2026\nScheduled"]
    d = _vertical_draft(paths, cells, tabs=("upload", "short"))
    real = d.page.on_goto
    loads = {"short": 0}

    def goto2(url):
        real(url)
        if url.endswith("/videos/upload"):
            d.page.rows = ([FakeRow(hrefs=[f"/video/{VID}/edit"], cells=cells)] if loads["short"] >= 1 and d.scheduled
                           else [FakeRow(hrefs=["/video/OTHEROTHER1/edit"], cells=["Another", "Public"])])
        elif url.endswith("/videos/short"):
            loads["short"] += 1
            d.page.rows, d.page.body = [], "x"
    d.page.on_goto = goto2
    assert d.run().video_id == VID


def test_a_tab_that_stays_empty_still_fails_closed_after_the_passes(paths):
    d = Draft(paths)
    real = d.page.on_goto

    def goto(url):
        real(url)
        if "/videos/" in url:
            d.page.rows, d.page.body = [], "x"
    d.page.on_goto = goto
    with pytest.raises(StudioError, match="did not load|no Content-list row"):
        d.run()


def test_the_next_click_is_repeated_when_the_footer_range_cannot_be_read(paths):
    """Why: with no 'a-b of n' footer the retry used to be switched off, so one ignored click cost the whole wait."""
    d = Draft(paths)
    page = d.page
    real_goto, real_click = page.on_goto, page.on_click
    clicks = {"n": 0}
    other = FakeRow(hrefs=["/video/OTHEROTHER1/edit"], cells=["Another video", "Public"])
    mine = FakeRow(hrefs=[f"/video/{VID}/edit"], cells=SCHEDULED_ROW_CELLS)

    def goto(url):
        real_goto(url)
        if url.endswith("/videos/upload") and d.scheduled:
            page.rows, page.body = [other], "no footer here"
            page.enabled.add("next_page")

    def click(key):
        real_click(key)
        if key == "next_page":
            clicks["n"] += 1
            if clicks["n"] >= 2:
                page.rows = [mine]
                page.enabled.discard("next_page")
    page.on_goto, page.on_click = goto, click
    t0 = ys._now()
    assert d.run().video_id == VID and clicks["n"] == 2
    assert ys._now() - t0 < ys.LIST_TIMEOUT_S  # repeated within the one walk, not rescued by a later pass


def test_an_endless_paginator_stops_at_the_page_cap(paths, monkeypatch):
    """Why: a list that never reaches its last page must raise, not loop for ever."""
    monkeypatch.setattr(ys, "MAX_LIST_PAGES", 3)
    d = Draft(paths)
    page = d.page
    real_goto, real_click = page.on_goto, page.on_click
    state = {"page": 0}

    def goto(url):
        real_goto(url)
        if "/videos/" in url:
            state["page"] = 0
            page.rows, page.body = [FakeRow(hrefs=["/video/OTHEROTHER1/edit"], cells=["Other 0", "Public"])], "1-1 of 9"
            page.enabled.add("next_page")

    def click(key):
        real_click(key)
        if key == "next_page":
            state["page"] += 1
            n = state["page"]
            page.rows = [FakeRow(hrefs=["/video/OTHEROTHER1/edit"], cells=[f"Other {n}", "Public"])]
            page.body = f"{n + 1}-{n + 1} of 9"
    page.on_goto, page.on_click = goto, click
    with pytest.raises(StudioError, match="more than 3 pages"):
        d.run()
    assert state["page"] <= 3 * ys.ROW_READBACK_MIN_PASSES * 2


def test_a_fast_walk_still_waits_for_a_row_that_appears_late(paths):
    """Why: the pass minimum must not replace the 60 s wait; lists that load at once still get polled until the deadline."""
    d = Draft(paths)
    real = d.page.on_goto
    loads = {"n": 0}

    def goto(url):
        real(url)
        if "/videos/" in url:
            loads["n"] += 1
            late = ys._now() >= 50  # the row shows up after 50 fake seconds
            d.page.rows = ([FakeRow(hrefs=[f"/video/{VID}/edit"], cells=SCHEDULED_ROW_CELLS)]
                           if late and url.endswith("/upload") and d.scheduled
                           else [FakeRow(hrefs=["/video/OTHEROTHER1/edit"], cells=["Another", "Public"])])
    d.page.on_goto = goto
    t0 = ys._now()
    assert d.run().video_id == VID
    assert ys._now() - t0 >= 50
