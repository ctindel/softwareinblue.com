"""Scheduling an EXISTING private draft (schedule_existing), on a scripted page. No browser, no network.

Why this exists: the first live clip upload (E42 clip 14 V, 2026-12-23) stopped at the Schedule step and left a PRIVATE
draft with no id in the ledger. The draft must be scheduled WITHOUT uploading again and without ever going public early:
the Visibility dialog of a draft shows Public selected by default, and its Publish button goes live at once.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from scripts.podcast_lib import youtube_studio as ys
from scripts.podcast_lib.youtube_studio import StudioError
from tests.test_youtube_studio import FakeDialog, FakeRow, _launch_with, paths  # noqa: F401  (paths is a fixture)
from tests.test_youtube_studio_clips import CHANNEL, _studio

VID = "E6ZFppoMKeM"
TITLE = "Episode 42 | Clip 14 | Tanya Bragin | VP of Product and Marketing at ClickHouse"
WHEN = datetime(2026, 12, 28, 9, 0, tzinfo=ZoneInfo("America/New_York"))
DRAFT_BODY = f"This video is in a draft state\nEdit draft\n{TITLE}\n"
# Live 2026-12-23 (video yH0cFRw0Y-M): a scheduled video's edit page shows only this in the sidebar, no date or time.
SCHEDULED_BODY = "Visibility\nScheduled\n"
# The Content-list row of that video: title cell, restrictions, Visibility 'Scheduled' and the date.
SCHEDULED_ROW_CELLS = [TITLE + "\nAdd description", "\u2014", "Scheduled", "Dec 28, 2026"]
EDIT = f"https://studio.youtube.com/video/{VID}/edit"


def _dialog(extra: str = "Saved as private") -> FakeDialog:
    """The Edit draft dialog (live): the title and a 'Saved as private' mark, tabs, Back and the final button."""
    return FakeDialog(f"{TITLE} {extra}", "Visibility\nChoose when to publish and who can see your video",
                      buttons=("Send Feedback", "Save and close", "Back", "Publish"))


def _scheduled_dialog(text: str = "Your video will be set to public on December 28, 2026 at 9:00 AM",
                      heading: str = "Video scheduled", buttons=("Close", "Close")) -> FakeDialog:
    """What Studio shows after Schedule (live 2026-12-23, snapshot 20261223T223050-finish): this dialog, with the
    Visibility dialog still in the DOM behind it."""
    return FakeDialog(heading, text, buttons=buttons)


class Draft:
    """The draft on a scripted page. thumbnail: a custom thumbnail is already saved. dialog_extra: what Edit draft opens."""

    def __init__(self, paths, *, thumbnail=True, dialog_extra="Saved as private", draft_text=True, title=TITLE,
                 stored_schedule=SCHEDULED_BODY, after_schedule="live", row_cells=None):
        self.page = page = _studio()
        page.url = f"https://studio.youtube.com/channel/{CHANNEL}"
        page.present |= {"edit_draft_button", "visibility_tab", "thumbnail_uploaded"}
        page.visible |= {"edit_draft_button", "visibility_tab"}
        page.enabled |= {"edit_draft_button", "visibility_tab"}
        if not thumbnail:
            page.present.discard("thumbnail_uploaded")
        page.thumb_src = ("https://i9.ytimg.com/vi/E6ZFppoMKeM/mqdefault.jpg?v=6b180d60" if thumbnail
                          else "https://i9.ytimg.com/vi/E6ZFppoMKeM/mq2.jpg?sqp=auto")
        page.after_schedule = "none"  # this class scripts what follows Schedule itself (below)
        self.scheduled = False

        page.present.add("next_page")  # the Content list's paginator (disabled: one page)
        cells = SCHEDULED_ROW_CELLS if row_cells is None else row_cells

        def on_goto(url):
            page.dialogs = []  # a navigation drops every dialog
            if "/videos/" in url:  # the video is listed on the Videos tab only
                page.rows = ([FakeRow(hrefs=[f"/video/{VID}/edit"], cells=cells if self.scheduled else [TITLE, "Draft"])]
                             if url.endswith("/videos/upload") else [FakeRow(hrefs=["/video/OTHEROTHER1/edit"],
                                                                             cells=["Another short", "Public"])])
            if "/edit" in url:
                page.body = stored_schedule if self.scheduled else (DRAFT_BODY if draft_text else f"{TITLE}\n")
                page.readback["title_box"] = title
                page.readback["description_box"] = "Line one.\n\nLine two."
        page.on_goto = on_goto

        def on_click(key):
            if key == "edit_draft_button":
                page.dialogs = [_dialog(dialog_extra)]
            if key == "schedule_button":
                self.scheduled = True
                if after_schedule == "closed":  # the Visibility dialog went away and nothing replaced it
                    page.dialogs = []
                elif isinstance(after_schedule, FakeDialog):  # live: Visibility dialog stays, this one appears
                    page.dialogs = [_dialog(dialog_extra), after_schedule]
                else:
                    page.dialogs = [_dialog(dialog_extra), _scheduled_dialog()]
        page.on_click = on_click
        self.spec = ys.UploadSpec(episode=42, video=paths["video"], thumbnail=paths["thumb"], title=TITLE,
                                  description="Line one.\n\nLine two.", visibility="public", publish_at=WHEN,
                                  channel=CHANNEL, language=None)

    def run(self, video_id=VID):
        return ys.schedule_existing(self.spec, video_id, launch=_launch_with(self.page))


def test_a_private_draft_is_scheduled_through_the_visibility_dialog_and_read_back(paths):
    d = Draft(paths)
    res = d.run()
    assert res.video_id == VID
    p = d.page
    assert EDIT in p.gotos and p.uploads == []  # the draft's own page; nothing uploaded, no file chosen
    c = p.clicks
    assert c.index("edit_draft_button") < c.index("visibility_tab") < c.index("schedule_expander") < c.index("schedule_button")
    assert p.sched["date"] == "Dec 28, 2026" and p.sched["time"] == "9:00 AM"
    assert {"final_button", "visibility_public", "visibility_unlisted", "visibility_private",
            "visibility_schedule"}.isdisjoint(c)  # Public is the default radio; Publish is the other button: untouched
    assert p.thumb_uploads == [] and "edit_save" not in c  # the custom thumbnail was already there


def test_a_draft_without_a_custom_thumbnail_gets_it_saved_first_and_then_the_schedule(paths):
    """Why: the live draft has the automatic thumbnail (header image mq2.jpg): the original run stopped before its
    thumbnail step. The same step the upload runs sets the card, Save is read back, and only then is it scheduled."""
    d = Draft(paths, thumbnail=False)
    d.run()
    c = d.page.clicks
    assert d.page.thumb_uploads == [str(d.spec.thumbnail)]
    assert c.index("edit_save") < c.index("edit_draft_button") < c.index("schedule_button")


def test_a_title_that_differs_stops_the_run_before_anything_is_clicked(paths):
    d = Draft(paths, title="Episode 42 | Clip 14 | somebody else")
    with pytest.raises(StudioError, match="not 'Episode 42"):
        d.run()
    assert d.page.clicks == [] and d.page.fills == []


def test_a_page_that_is_not_a_draft_is_refused_untouched(paths):
    """Why: only a video in the draft state may be scheduled; a scheduled or public one is never touched."""
    d = Draft(paths, draft_text=False)
    with pytest.raises(StudioError, match="draft"):
        d.run()
    assert "edit_draft_button" not in d.page.clicks and "schedule_button" not in d.page.clicks


@pytest.mark.parametrize("extra", ["Saved as public", "Scheduled", "", "Saved as private. Scheduled for Dec 25, 2026"])
def test_a_dialog_that_does_not_say_saved_as_private_and_unscheduled_is_refused(paths, extra):
    d = Draft(paths, dialog_extra=extra)
    with pytest.raises(StudioError, match="private"):
        d.run()
    assert not {"schedule_expander", "schedule_button", "schedule_date_trigger"} & set(d.page.clicks)


def test_the_id_must_be_a_real_id(paths):
    d = Draft(paths)
    with pytest.raises(ys.SpecError):
        d.run(video_id="short")
    assert d.page.clicks == []


def test_the_page_must_be_that_videos_edit_page(paths):
    d = Draft(paths)
    other = "https://studio.youtube.com/video/OTHEROTHER1/edit"
    d.page.on_goto = lambda url: setattr(d.page, "url", other) if "/edit" in url else None
    with pytest.raises(StudioError, match="not /video/"):
        d.run()
    assert "edit_draft_button" not in d.page.clicks


def test_a_schedule_the_edit_page_reads_back_differently_is_a_failure_that_names_the_id(paths):
    d = Draft(paths, stored_schedule="Scheduled for Dec 28, 2026 at 10:00 AM")
    with pytest.raises(StudioError, match=VID):
        d.run()
    assert d.page.clicks.count("schedule_button") == 1  # pressed once; the failure is the read-back, nothing retried


def test_a_dialog_that_stays_open_after_schedule_is_a_failure(paths):
    d = Draft(paths)
    prior = d.page.on_click
    d.page.on_click = lambda key: None if key == "schedule_button" else prior(key)
    with pytest.raises(StudioError, match="still open"):
        d.run()


def test_a_schedule_without_a_time_is_refused_before_a_browser_opens(paths, monkeypatch):
    d = Draft(paths)
    spec = ys.UploadSpec(**{**d.spec.__dict__, "publish_at": None})

    def no_browser(**kw):
        raise AssertionError("browser opened")
    monkeypatch.setattr(ys, "_open_context", no_browser)
    with pytest.raises(ys.SpecError, match="schedule"):
        ys.schedule_existing(spec, VID)


def test_a_thumbnail_that_does_not_read_back_stops_the_run_before_any_schedule_click(paths):
    """Why: the schedule must not be set on a draft whose custom thumbnail did not stick."""
    d = Draft(paths, thumbnail=False)
    d.page.save_commits = False  # Save is clicked but the thumbnail is not stored
    with pytest.raises(StudioError, match="nothing was scheduled|Uploaded thumbnail"):
        d.run()
    assert not {"edit_draft_button", "schedule_expander", "schedule_button"} & set(d.page.clicks)


def test_the_thumbnail_readback_failure_says_nothing_was_scheduled(paths):
    d = Draft(paths, thumbnail=False)

    prior = d.page.on_goto

    def on_goto(url):
        prior(url)
        d.page.present.discard("thumbnail_uploaded")  # the fresh load shows no saved thumbnail
    d.page.on_goto = on_goto
    with pytest.raises(StudioError, match="nothing was scheduled"):
        d.run()
    assert "schedule_button" not in d.page.clicks


# --- the Edit draft dialog opens before it has rendered (live 2026-12-23, Episode 42 snapshot 20261223T221312) -------
# Why: the dialog showed a blank panel, a progress bar, an empty tab list and a disabled Next, so the Visibility tab
# matched 0 elements and the run failed closed. The driver must wait (bounded) for the tab, never guess at it.


def _render_later(d: Draft, monkeypatch, polls: int, *keys: str) -> None:
    """Edit draft opens a dialog whose `keys` elements appear only after `polls` sleeps (the fake clock ticks per sleep)."""
    page = d.page
    prior_click, sleeps = page.on_click, {"n": 0}

    def on_click(key):
        prior_click(key)
        if key == "edit_draft_button":
            for k in keys:
                page.present.discard(k)
                page.visible.discard(k)
                page.enabled.discard(k)
            sleeps["n"] = 0
    page.on_click = on_click
    tick = ys._sleep

    def sleep(seconds):
        tick(seconds)
        sleeps["n"] += 1
        if sleeps["n"] == polls:
            for k in keys:
                page.present.add(k)
                page.visible.add(k)
                page.enabled.add(k)
    monkeypatch.setattr(ys, "_sleep", sleep)


def test_a_visibility_tab_that_renders_after_a_few_polls_is_waited_for_then_scheduled(paths, monkeypatch):
    d = Draft(paths)
    _render_later(d, monkeypatch, 5, "visibility_tab")
    d.run()
    c = d.page.clicks
    assert c.index("edit_draft_button") < c.index("visibility_tab") < c.index("schedule_button")


def test_a_visibility_tab_that_never_renders_fails_closed_after_the_timeout_and_presses_nothing_more(paths, monkeypatch):
    d = Draft(paths)
    _render_later(d, monkeypatch, 10**9, "visibility_tab")
    with pytest.raises(StudioError, match="Visibility tab"):
        d.run()
    assert not {"visibility_tab", "schedule_expander", "schedule_button"} & set(d.page.clicks)
    assert ys._now() >= ys.DIALOG_LOAD_TIMEOUT_S  # it did wait the whole bound before giving up


def test_two_visibility_tabs_still_fail_closed_at_once_without_waiting_or_clicking_the_first(paths):
    d = Draft(paths)
    d.page.counts["visibility_tab"] = 2
    with pytest.raises(StudioError, match="2 elements"):
        d.run()
    assert "visibility_tab" not in d.page.clicks
    assert ys._now() == 0 or ys._now() < ys.DIALOG_LOAD_TIMEOUT_S


def test_a_dialog_text_that_loads_after_the_tab_click_is_waited_for(paths, monkeypatch):
    """Why: the 'Saved as private' mark is part of the loading dialog too; reading it at once would refuse a good draft."""
    d = Draft(paths)
    page = d.page
    prior, n = page.on_click, {"polls": 0}

    def on_click(key):
        prior(key)
        if key == "visibility_tab":
            page.dialogs = [_dialog("")]
            n["polls"] = 0
    page.on_click = on_click
    tick = ys._sleep

    def sleep(seconds):
        tick(seconds)
        n["polls"] += 1
        if n["polls"] == 3 and page.dialogs:
            page.dialogs = [_dialog("Saved as private")]
    monkeypatch.setattr(ys, "_sleep", sleep)
    d.run()
    assert "schedule_button" in d.page.clicks


def test_a_dialog_that_never_says_saved_as_private_still_fails_closed(paths, monkeypatch):
    d = Draft(paths, dialog_extra="Saved as public")
    with pytest.raises(StudioError, match="Saved as private"):
        d.run()
    assert not {"schedule_expander", "schedule_button"} & set(d.page.clicks)


def test_the_schedule_section_that_expands_slowly_is_waited_for(paths, monkeypatch):
    d = Draft(paths)
    page = d.page
    prior, n = page.on_click, {"polls": 0}
    page.present.add("schedule_expander")
    page.visible.add("schedule_expander")

    def on_click(key):
        prior(key)
        if key == "visibility_tab":
            page.present.discard("schedule_expander")
            n["polls"] = 0
    page.on_click = on_click
    tick = ys._sleep

    def sleep(seconds):
        tick(seconds)
        n["polls"] += 1
        if n["polls"] == 4:
            page.present.add("schedule_expander")
            page.visible.add("schedule_expander")
    monkeypatch.setattr(ys, "_sleep", sleep)
    d.run()
    assert "schedule_button" in d.page.clicks


# --- the live finish (2026-12-23): 'Video scheduled' is shown while the Visibility dialog stays in the DOM ---

def test_the_video_scheduled_dialog_with_the_visibility_dialog_still_present_is_success_and_is_closed(paths):
    """Why: the live run failed with 'the Visibility dialog is still open' although the video WAS scheduled. Success
    is the 'Video scheduled' dialog naming the requested instant; it is closed with Close, never with a button that
    publishes."""
    d = Draft(paths)
    assert d.run().video_id == VID
    p = d.page
    assert p.dialog_clicks == [("Video scheduled", "Close")]
    assert p.clicks.count("schedule_button") == 1 and "final_button" not in p.clicks


def test_a_closed_visibility_dialog_without_a_scheduled_dialog_is_still_read_back_and_succeeds(paths):
    d = Draft(paths, after_schedule="closed")
    assert d.run().video_id == VID
    assert d.page.dialog_clicks == []


@pytest.mark.parametrize("text", [
    "Your video will be set to public on December 28, 2026 at 10:00 AM",   # wrong hour
    "Your video will be set to public on December 29, 2026 at 9:00 AM",    # wrong day
    "Your video will be set to public on November 28, 2026 at 9:00 AM",    # wrong month
    "Your video will be set to public on December 28, 2027 at 9:00 AM",    # wrong year
    "Your video will be set to public on December 28, 2026 at 9:00 PM",    # AM/PM
    "Your video is scheduled",                                             # no date at all
])
def test_a_wrong_or_missing_date_in_the_video_scheduled_dialog_fails_closed_and_closes_nothing(paths, text):
    """Why: a video that goes public at the wrong time is the failure to avoid. The dialog's text is compared to the
    requested instant; any difference fails with the id so a human checks Studio, and nothing is clicked."""
    d = Draft(paths, after_schedule=_scheduled_dialog(text))
    with pytest.raises(StudioError, match=VID) as e:
        d.run()
    assert "Video scheduled" in e.value.detail
    assert d.page.dialog_clicks == []


def test_an_unrelated_dialog_after_schedule_still_fails_closed_with_the_current_message(paths):
    d = Draft(paths, after_schedule=_scheduled_dialog("Something else", heading="Discard changes?",
                                                      buttons=("Cancel", "Discard")))
    with pytest.raises(StudioError, match="the Visibility dialog is still open 120s after Schedule was pressed"):
        d.run()
    assert d.page.dialog_clicks == []


def test_a_video_scheduled_dialog_next_to_an_unrelated_dialog_is_not_trusted(paths):
    d = Draft(paths)
    prior = d.page.on_click

    def click(key):
        prior(key)
        if key == "schedule_button":
            d.page.dialogs.append(FakeDialog("Discard changes?", "", buttons=("Cancel", "Discard")))
    d.page.on_click = click
    with pytest.raises(StudioError, match="still open"):
        d.run()
    assert d.page.dialog_clicks == []


def test_the_video_scheduled_dialog_is_closed_with_close_or_done_only(paths):
    d = Draft(paths, after_schedule=_scheduled_dialog(buttons=("Publish now", "Done")))
    d.run()
    assert d.page.dialog_clicks == [("Video scheduled", "Done")]
    d = Draft(paths, after_schedule=_scheduled_dialog(buttons=("Publish now",)))
    d.run()  # no Close control: nothing is pressed; the read-back decides
    assert d.page.dialog_clicks == []


# --- round 1 review: other dialogs, hour range, read-back branch, close check, id before close ---

def test_an_unrelated_dialog_that_merely_contains_the_word_visibility_is_not_the_visibility_dialog(paths):
    """Why: a stray dialog ('Change visibility?') next to a matching 'Video scheduled' must not be trusted as the
    Visibility dialog left behind; only the upload wizard or the Visibility dialog (Back button) may stay."""
    d = Draft(paths)
    prior = d.page.on_click

    def click(key):
        prior(key)
        if key == "schedule_button":
            d.page.dialogs.append(FakeDialog("Change visibility?", "Visibility will change.", buttons=("Cancel", "OK")))
    d.page.on_click = click
    with pytest.raises(StudioError, match="still open"):
        d.run()
    assert d.page.dialog_clicks == []


def test_a_dialog_with_another_heading_that_says_scheduled_with_the_right_date_is_not_accepted(paths):
    text = "Your video will be set to public on December 28, 2026 at 9:00 AM"
    d = Draft(paths, after_schedule=_scheduled_dialog(text, heading="Discard scheduled changes?"))
    with pytest.raises(StudioError, match="still open"):
        d.run()
    assert d.page.dialog_clicks == []


def test_two_video_scheduled_dialogs_fail_closed(paths):
    d = Draft(paths)
    prior = d.page.on_click

    def click(key):
        prior(key)
        if key == "schedule_button":
            d.page.dialogs.append(_scheduled_dialog())
    d.page.on_click = click
    with pytest.raises(StudioError, match="2 'Video scheduled' dialogs"):
        d.run()
    assert d.page.dialog_clicks == []


def test_with_every_dialog_closed_the_read_back_must_still_show_the_exact_date_and_time(paths):
    """Why: success without a 'Video scheduled' dialog rests on the read-back alone, which compares the full date and
    time (verify_saved -> _readback); a different stored day or hour must fail there."""
    for stored in ("Scheduled for Dec 29, 2026 at 9:00 AM", "Scheduled for Dec 28, 2026 at 9:00 PM",
                   "Scheduled for Dec 28, 2026 at 21:00 PM"):
        d = Draft(paths, after_schedule="closed", stored_schedule=stored)
        with pytest.raises(StudioError, match=VID):
            d.run()


@pytest.mark.parametrize("hour", ["21:00 PM", "13:00 PM", "0:30 AM", "9:75 AM"])
def test_an_impossible_clock_time_in_the_video_scheduled_dialog_is_not_read_as_a_time(paths, hour):
    d = Draft(paths, after_schedule=_scheduled_dialog(f"Your video will be set to public on December 28, 2026 at {hour}"))
    with pytest.raises(StudioError, match="Video scheduled"):
        d.run()
    assert d.page.dialog_clicks == []


@pytest.mark.parametrize("text", ["will be set to public on December 28, 2026 at 21:00 PM",
                                  "will be set to public on December 28, 2026 at 0:30 AM",
                                  "will be set to public on December 28, 2026 at 9:00"])
def test_the_dialog_time_parser_rejects_impossible_hours_and_a_missing_am_pm(text):
    assert ys._scheduled_dialog_time(text) is None
    assert ys._scheduled_dialog_time("will be set to public on December 28, 2026 at 12:30 AM") == datetime(2026, 12, 28, 0, 30)


@pytest.mark.parametrize("body", ["Scheduled for Dec 28, 2026 at 21:00 PM", "Scheduled for Dec 28, 2026 at 13:00 PM",
                                  "Scheduled for Dec 28, 2026 at 0:30 AM"])
def test_the_edit_page_schedule_pattern_rejects_impossible_hours(body):
    assert ys.SCHEDULE_RE.search(body) is None


def test_a_video_scheduled_dialog_that_will_not_close_is_noted_not_hidden(paths):
    """Why: the close is checked (bounded). A dialog that stays after Close is recorded as a note on the result
    (fail soft: the video IS scheduled and read back), never retried with another button."""
    d = Draft(paths)
    from tests.test_youtube_studio import FakeButtonNode
    stay = []

    def click_keeps_dialog(self):  # Close does nothing
        self.page.dialog_clicks.append((self.dialog.heading, self.name))
        stay.append(1)
    import pytest as _p
    mp = _p.MonkeyPatch()
    mp.setattr(FakeButtonNode, "click", click_keeps_dialog)
    try:
        res = d.run()
    finally:
        mp.undo()
    assert len(d.page.dialog_clicks) == 1 and any("not close" in n for n in res.skipped)


def test_a_video_scheduled_dialog_without_close_or_done_is_noted_and_nothing_else_is_clicked(paths):
    d = Draft(paths, after_schedule=_scheduled_dialog(buttons=("Publish now",)))
    res = d.run()
    assert d.page.dialog_clicks == [] and any("no Close or Done" in n for n in res.skipped)
