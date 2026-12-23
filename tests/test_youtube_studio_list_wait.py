"""The Content list wait must not take the table's header row for data (5th live private test, 2026-12-23).

Live shape: the list is a table whose first row holds only columnheader elements (no cells); each video is a
further row with cells. 30 videos per page read as 31 rows. While the tab loads, the header is on screen with no
data rows, so a bare row count of 1 looked like a loaded one-row list and the paginator check ran too early.
"""
from __future__ import annotations

import pytest

from scripts.podcast_lib import youtube_studio as ys
from scripts.podcast_lib.youtube_studio import StudioError
from tests.test_youtube_studio import FakePage, FakeRow, _edit_page_shows, _launch_with, paths  # noqa: F401
from tests.test_youtube_studio import EDIT_BODY, RESUME_ID, _draft_page, _draft_row, _resume_spec
from tests.test_youtube_studio_clips import _channel_page, _row, _spec_checked

from tests.test_youtube_studio import FakeRowNode


class _RowList:
    def __init__(self, rows):
        self.rows = rows

    def count(self):
        return len(self.rows)

    def nth(self, i):
        return FakeRowNode(self.rows[i])


HEADER = FakeRow(hrefs=[], cells=[])  # columnheader cells are not role=cell


class TimedPage(FakePage):
    """`script`: what the list shows in each successive poll interval (one step per sleep); the last one stays."""
    frame = 0
    script: list | None = None

    @property
    def rows(self):
        if self.script is None:
            return self.__dict__.get("_plain", [])
        return self.script[min(self.frame, len(self.script) - 1)]

    @rows.setter
    def rows(self, value):
        self.__dict__["_plain"] = value


def _timed(page, script, monkeypatch):
    page.__class__ = TimedPage
    page.script = script
    _slow(page, monkeypatch)
    return page


def _slow(page, monkeypatch):
    real_sleep = ys._sleep

    def sleep(seconds):
        real_sleep(seconds)
        page.frame += 1
    monkeypatch.setattr(ys, "_sleep", sleep)


def test_a_header_row_alone_is_not_a_loaded_list_the_title_found_after_it_fills_in(paths, monkeypatch):
    """Why: a header-only count that held for two polls was accepted, so the real list was read as empty and the
    paginator check failed (or, worse, the title looked free)."""
    data = [_row("Other", "YYYYYYYYYYY"), _row("Episode 46 | Jenny White", "ZZZZZZZZZZZ")]
    page = _timed(_channel_page([]), [[HEADER]] * 8 + [[HEADER] + data], monkeypatch)
    with pytest.raises(ys.TitleExists) as e:
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert e.value.video_ids == ["ZZZZZZZZZZZ"] and page.uploads == []


def test_a_list_that_only_ever_shows_its_header_fails_loudly_and_never_means_the_title_is_free(paths, monkeypatch):
    """Why: no data rows is not evidence the title is free; the wait is bounded and names what it saw."""
    page = _timed(_channel_page([]), [[HEADER]], monkeypatch)
    with pytest.raises(StudioError, match="header") as e:
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert "did not load" in e.value.detail and page.uploads == [] and "create_button" not in page.clicks


def test_the_header_row_is_never_counted_as_a_data_row(paths):
    data = [_row("Other", "YYYYYYYYYYY")]
    page = _channel_page([HEADER] + data)
    _edit_page_shows(page, visibility="Public")
    assert ys.upload_video(_spec_checked(paths), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"


def test_the_paginator_failure_says_when_the_list_looked_still_loading():
    """Why: the live message said '1 rows' and hid that the one row was the header."""
    msg = ys._paginator_problem("short", _RowList([HEADER]))
    assert "still loading" in msg and "header" in msg and "0 data rows" in msg


def test_the_paginator_failure_with_data_rows_reports_data_rows():
    msg = ys._paginator_problem("short", _RowList([HEADER, _row("Other", "YYYYYYYYYYY")]))
    assert "paginator" in msg and "1 data rows" in msg and "still loading" not in msg


def test_after_next_page_a_header_only_list_is_not_taken_as_the_new_page(paths, monkeypatch):
    """Why: between pages the header can be on screen alone; it differs from the old page's signature, so it was
    taken as the new page."""
    first = [HEADER, _row("Other", "YYYYYYYYYYY")]
    second = [HEADER, _row("Episode 46 | Jenny White", "ZZZZZZZZZZZ")]
    page = _channel_page(first)
    page.enabled.add("next_page")

    def on_click(key):
        if key == "next_page":
            page.__class__ = TimedPage
            page.script = [[HEADER]] * 6 + [second]
            page.frame = 0
            _slow(page, monkeypatch)
            page.enabled.discard("next_page")
    page.on_click = on_click
    with pytest.raises(ys.TitleExists) as e:
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert e.value.video_ids == ["ZZZZZZZZZZZ"]


def test_resume_waits_for_the_draft_row_behind_a_header_only_list(paths, monkeypatch):
    """Why: the draft proof read the list as soon as the header showed, and refused a real draft."""
    page = _timed(_draft_page(rows=[], after_save_body=EDIT_BODY.format(vis="Private")),
                  [[HEADER]] * 6 + [[HEADER, _draft_row()]], monkeypatch)
    assert ys.resume_draft(_resume_spec(paths), launch=_launch_with(page)) == RESUME_ID


def test_resume_with_a_header_only_list_fails_as_not_loaded(paths, monkeypatch):
    page = _timed(_draft_page(rows=[]), [[HEADER]], monkeypatch)
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "prove-draft" and "did not load" in exc.value.detail and page.fills == []
