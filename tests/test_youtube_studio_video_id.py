"""A Private upload's Finish closes the dialog with no share-link dialog (8th live private test, 2026-12-23: the video
UABMVybkfpo existed, but the driver waited 120 s for a link in a dialog that was gone and the ledger said 'video id not
read'). The new video's id then comes from its row in the Content list, found by its exact title, and is recorded in the
ledger BEFORE the thumbnail step, so a later failure never leaves a video the ledger cannot name."""
from __future__ import annotations

import pytest

from scripts.podcast_lib import youtube_studio as ys
from tests.test_youtube_studio import FakePage, FakeRow, _edit_page_shows, _launch_with, _spec, paths  # noqa: F401
from tests.test_youtube_studio_clips import CHANNEL, _row, _studio

TITLE = "[TEST] Episode 42 | Clip 14 | Tanya Bragin | VP of Product"
NEW = "UABMVybkfpo"
SHORTS = f"https://studio.youtube.com/channel/{CHANNEL}/videos/short"


class Scene:
    """A Private clip upload on a scripted page: no video link while on the Details step; Finish closes the dialog;
    the new row appears in the Shorts list (unless `row_appears` is False)."""

    def __init__(self, paths, *, row_appears=True, same_title_rows=(), keep_dialog=False, refuse_check=True,
                 draft_link=None, dialog_link=False):
        self.page = page = _studio()
        if not dialog_link:
            page.present.discard("video_link")
            page.visible.discard("video_link")
        if draft_link:
            page.present.add("edit_draft_link")
            page.visible.add("edit_draft_link")
            page.attrs[("edit_draft_link", "href")] = draft_link
        page.present.add("next_page")
        self.shorts = [_row("Other clip", "OOOOOOOOOOO")]
        late_rows = list(same_title_rows)  # on the list only after Finish: the pre-upload lookup found none
        self.recorded: list[tuple] = []
        _edit_page_shows(page, visibility="Private", title=TITLE)
        edit_goto = page.on_goto

        def on_goto(url):
            if url == SHORTS:
                page.rows = list(self.shorts)
            edit_goto(url)
        page.on_goto = on_goto
        prior = page.on_click

        def on_click(key):
            prior(key)
            if key == "final_button":
                if not keep_dialog:
                    page.present -= {"upload_dialog", "video_link", "edit_draft_link"}
                    page.visible -= {"upload_dialog", "video_link", "edit_draft_link"}
                if row_appears:
                    self.shorts.insert(0, _row(TITLE, NEW))
                self.shorts[:0] = late_rows
        page.on_click = on_click
        self.spec = _spec(paths, title=TITLE, visibility="private", channel=CHANNEL, language=None,
                          refuse_if_title_exists=refuse_check, title_tabs=("short",),
                          on_video_id=lambda vid: self.recorded.append(
                              (vid, list(page.gotos), list(page.thumb_uploads), len(page.fills))))

    def run(self):
        return ys.upload_video(self.spec, launch=_launch_with(self.page))


def test_private_finish_closes_the_dialog_and_the_id_comes_from_the_row_with_the_exact_title(paths):
    s = Scene(paths)
    res = s.run()
    assert res.video_id == NEW
    assert SHORTS in s.page.gotos  # the Shorts tab, the V clip's own


def test_the_id_is_recorded_before_the_thumbnail_step_and_before_the_edit_page_is_opened(paths):
    s = Scene(paths)
    s.run()
    (vid, gotos, thumbs, _), = s.recorded
    assert vid == NEW
    assert thumbs == [] and not any(g.endswith(f"/video/{NEW}/edit") for g in gotos)
    assert s.page.thumb_uploads  # and the thumbnail was then set


def test_no_row_with_the_exact_title_is_a_failure_that_records_nothing_and_names_the_step(paths):
    s = Scene(paths, row_appears=False)
    with pytest.raises(ys.StudioError) as e:
        s.run()
    assert e.value.step == "read-video-id" and "no row" in str(e.value)
    assert s.recorded == [] and s.page.thumb_uploads == []


def test_two_rows_with_the_exact_title_are_refused_not_guessed(paths):
    s = Scene(paths, same_title_rows=[_row(TITLE, "DUPDUPDUPDU")])
    with pytest.raises(ys.StudioError) as e:
        s.run()
    assert e.value.step == "read-video-id"
    assert NEW in str(e.value) and "DUPDUPDUPDU" in str(e.value)
    assert s.recorded == [] and s.page.thumb_uploads == []


def test_a_title_that_only_looks_similar_is_not_the_new_video(paths):
    s = Scene(paths, row_appears=False, same_title_rows=[_row(TITLE + " (copy)", "SIMSIMSIMSI")])
    with pytest.raises(ys.StudioError, match="no row"):
        s.run()
    assert s.recorded == []


def test_without_the_title_check_nothing_proves_the_row_is_new_so_the_id_is_not_taken_from_the_list(paths):
    s = Scene(paths, refuse_check=False)
    with pytest.raises(ys.StudioError) as e:
        s.run()
    assert e.value.step == "read-video-id" and s.recorded == []
    assert SHORTS not in s.page.gotos


def test_when_the_dialog_never_closes_and_shows_no_link_the_failure_still_records_the_id_it_finds(paths):
    s = Scene(paths, keep_dialog=True)
    with pytest.raises(ys.StudioError) as e:
        s.run()
    assert e.value.step == "read-video-id"
    assert [r[0] for r in s.recorded] == [NEW] and NEW in str(e.value)
    assert s.page.thumb_uploads == []  # the run stopped; the id is for the human and the ledger


def test_a_failing_thumbnail_step_leaves_the_id_already_recorded(paths):
    s = Scene(paths)
    s.page.on_thumbnail_set = lambda page: None  # Studio never shows 'Uploaded thumbnail'
    with pytest.raises(ys.StudioError):
        s.run()
    assert [r[0] for r in s.recorded] == [NEW]


def test_the_edit_draft_links_udvid_is_the_id_while_the_dialog_is_still_on_the_details_step(paths):
    s = Scene(paths, draft_link=f"https://studio.youtube.com/video/?udvid={NEW}&other=1")
    res = s.run()
    assert res.video_id == NEW
    (vid, _g, _t, fills), = s.recorded
    assert vid == NEW and fills == 0  # known at the details-form step, before anything was typed
    assert s.page.gotos.count(SHORTS) == 1  # only the title check before the upload; no lookup after Finish


def test_a_udvid_that_is_not_an_11_character_id_is_ignored(paths):
    s = Scene(paths, draft_link="https://studio.youtube.com/video/?udvid=short")
    assert s.run().video_id == NEW  # found from the row instead
    assert s.page.gotos.count(SHORTS) == 2  # the title check, then the lookup after Finish


# ---- adopt_video: finish an existing private test video (upload-clip --resume-video-id) -----------------------

def _adopt_page(paths, *, title=TITLE, visibility="Private"):
    s = Scene(paths)
    _edit_page_shows(s.page, visibility=visibility, title=title, description=s.spec.description)
    return s


def test_adopt_sets_the_thumbnail_and_reads_back_without_choosing_a_file(paths):
    s = _adopt_page(paths)
    res = ys.adopt_video(s.spec, NEW, launch=_launch_with(s.page))
    assert res.video_id == NEW and s.page.uploads == [] and s.page.thumb_uploads


@pytest.mark.parametrize("kw", [{"title": "[TEST] another video"}, {"visibility": "Public"}])
def test_adopt_refuses_a_video_with_another_title_or_not_private_and_changes_nothing(paths, kw):
    s = _adopt_page(paths, **kw)
    with pytest.raises(ys.StudioError, match="nothing was changed"):
        ys.adopt_video(s.spec, NEW, launch=_launch_with(s.page))
    assert s.page.thumb_uploads == [] and "edit_save" not in s.page.clicks


def test_the_registered_other_orientation_with_the_same_title_is_not_mistaken_for_the_new_video(paths):
    import dataclasses
    s = Scene(paths)
    s.shorts.append(_row(TITLE, "SIBSIBSIBSI"))  # the clip's V, same title on purpose, registered
    s.spec = dataclasses.replace(s.spec, title_ok_video_ids=frozenset({"SIBSIBSIBSI"}))
    assert s.run().video_id == NEW
