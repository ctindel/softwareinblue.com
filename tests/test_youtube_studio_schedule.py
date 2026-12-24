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
from tests.test_youtube_studio import FakeDialog, _launch_with, paths  # noqa: F401  (paths is a fixture)
from tests.test_youtube_studio_clips import CHANNEL, _studio

VID = "E6ZFppoMKeM"
TITLE = "Episode 42 | Clip 14 | Tanya Bragin | VP of Product and Marketing at ClickHouse"
WHEN = datetime(2026, 12, 28, 9, 0, tzinfo=ZoneInfo("America/New_York"))
DRAFT_BODY = f"This video is in a draft state\nEdit draft\n{TITLE}\n"
SCHEDULED_BODY = "Scheduled for Dec 28, 2026 at 9:00 AM"
EDIT = f"https://studio.youtube.com/video/{VID}/edit"


def _dialog(extra: str = "Saved as private") -> FakeDialog:
    """The Edit draft dialog (live): the title and a 'Saved as private' mark, tabs, Back and the final button."""
    return FakeDialog(f"{TITLE} {extra}", "Visibility\nChoose when to publish and who can see your video",
                      buttons=("Send Feedback", "Save and close", "Back", "Publish"))


class Draft:
    """The draft on a scripted page. thumbnail: a custom thumbnail is already saved. dialog_extra: what Edit draft opens."""

    def __init__(self, paths, *, thumbnail=True, dialog_extra="Saved as private", draft_text=True, title=TITLE,
                 stored_schedule=SCHEDULED_BODY):
        self.page = page = _studio()
        page.url = f"https://studio.youtube.com/channel/{CHANNEL}"
        page.present |= {"edit_draft_button", "visibility_tab", "thumbnail_uploaded"}
        page.visible |= {"edit_draft_button", "visibility_tab"}
        page.enabled |= {"edit_draft_button", "visibility_tab"}
        if not thumbnail:
            page.present.discard("thumbnail_uploaded")
        page.thumb_src = ("https://i9.ytimg.com/vi/E6ZFppoMKeM/mqdefault.jpg?v=6b180d60" if thumbnail
                          else "https://i9.ytimg.com/vi/E6ZFppoMKeM/mq2.jpg?sqp=auto")
        self.scheduled = False

        def on_goto(url):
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
                page.dialogs = []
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
