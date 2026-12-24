"""Replacing the thumbnail of a video that is already scheduled or public, on its Studio edit page.

Why it matters: the card in the repo can change after the video was uploaded (PR #93 replaced eight quote cards), and the
existing `_choose_thumbnail` only works while NO custom thumbnail is set. A replacement must (1) reach YouTube,
(2) change nothing but the thumbnail on a video that is live or about to go live, and (3) be reported as done only
after the header image really changed on a fresh load. Scripted page, no browser.
"""
from __future__ import annotations

import pytest

from scripts.podcast_lib import youtube_studio as ys
from tests.test_youtube_studio import (FakePage, _launch_with, _signed_in_studio, paths)  # noqa: F401

VID = "sxS4m9JAyZY"
OLD = f"https://i9.ytimg.com/vi/{VID}/mqdefault.jpg?v=aaaa1111&sqp=x"
NEW = f"https://i9.ytimg.com/vi/{VID}/mqdefault.jpg?v=6b180d60&sqp=y"
# a click on any of these changes what the video shows to viewers or when it goes live: never allowed here
FORBIDDEN_CLICKS = {"visibility_private", "visibility_unlisted", "visibility_public", "visibility_schedule",
                    "schedule_expander", "schedule_button", "final_button", "next_button", "show_more",
                    "category_box", "language_box", "edit_draft_button", "not_made_for_kids"}


class Mouse:
    def __init__(self, page=None) -> None:
        self.page = page
        self.moves: list[tuple[float, float]] = []
        self.clicks: list[tuple[float, float]] = []

    def move(self, x: float, y: float) -> None:
        self.moves.append((x, y))
        if self.page is not None:
            self.page.hovered = True  # hovering the tile is what makes Studio show its Options button

    def click(self, x: float, y: float) -> None:
        self.clicks.append((x, y))


class ReplacePage(FakePage):
    """The edit page of a video that already has a custom thumbnail (live 2026-12-24: tile `Uploaded thumbnail`, its
    `Options` button shows on hover, menu item `Change`). Saving changes the header image, after `stale_loads` loads
    that still show the old one (YouTube's CDN lags a minute or so)."""

    def __init__(self, *, visibility: str = "Scheduled", custom: bool = True) -> None:
        base = _signed_in_studio()
        super().__init__(base.url)
        self.__dict__.update({k: v for k, v in base.__dict__.items()
                              if k not in ("keyboard", "on_goto", "dialogs")})
        self.keyboard = type(base.keyboard)(self)
        self.hovered = False
        self.mouse = Mouse(self)
        self.thumb_src = OLD
        self.old_src = OLD
        self.stale_loads = 0
        self.save_commits = True
        self.body = f"Visibility\n{visibility}\n"
        self.visible.add("title_box")
        if custom:
            self.present.add("thumbnail_uploaded")
            self.present.discard("thumbnail_button")
        self.present.add("thumbnail_change")
        self.on_thumbnail_set = self._chosen
        self.on_click = self._clicked
        self.on_goto = self._loaded

    def _chosen(self, page) -> None:
        self.present.discard("thumbnail_button")
        self.enabled.add("edit_save")
        self.thumb_pending = True

    def _clicked(self, key: str) -> None:
        if key == "edit_save" and self.save_commits and self.thumb_src == self.old_src:
            pass  # FakeLocator.click already swapped thumb_src to ITS new value; see evaluate

    def _loaded(self, url: str) -> None:
        if self.stale_loads > 0 and self.thumb_src != self.old_src:
            self.stale_loads -= 1

    def evaluate(self, js: str):
        if "Video thumbnail" in js:
            shown = self.thumb_src
            if self.stale_loads > 0 and shown != self.old_src:
                return self.old_src
            return shown
        if 'aria-label="Uploaded thumbnail"' in js:
            return [100.0, 500.0]
        if 'aria-label="Options"' in js:
            return [240.0, 560.0] if self.hovered else None
        raise AttributeError("unexpected script")


@pytest.fixture
def card(paths):
    return paths["thumb"]


def _run(paths, page, card, *, before=None, after=None, video_id=VID):
    events: list[str] = []
    job = ys.ThumbnailJob(key="E42/C15/V", video_id=video_id, thumbnail=card)

    def b(j):
        events.append("before")
        page_clicks_at_before.append(list(page.clicks))
        if before:
            before(j)

    def a(j, v):
        events.append(f"after:{v}")
        if after:
            after(j, v)
    page_clicks_at_before: list = []
    ys.replace_thumbnails([job], channel=None, before=b, after=a, launch=_launch_with(page))
    return events, page_clicks_at_before


def test_a_card_changed_after_upload_reaches_youtube_through_the_options_menu(paths, card):
    page = ReplacePage()
    events, _ = _run(paths, page, card)
    assert page.thumb_uploads == [str(card)]  # the NEW file went to the file chooser
    assert "thumbnail_change" in page.clicks and "edit_save" in page.clicks
    assert page.mouse.clicks == [(240.0, 560.0)]  # the Options button was clicked to open the menu
    assert events == ["before", "after:6b180d60"]


def test_only_the_thumbnail_is_touched_never_visibility_schedule_title_or_category(paths, card):
    page = ReplacePage(visibility="Scheduled")
    _run(paths, page, card)
    assert page.fills == [] and page.keys == []  # nothing typed anywhere
    assert not (set(page.clicks) & FORBIDDEN_CLICKS)
    assert set(page.clicks) <= {"thumbnail_change", "edit_save"}
    assert all("/video/" + VID + "/edit" in u or u == ys.STUDIO_URL for u in page.gotos)


@pytest.mark.parametrize("visibility", ["Scheduled", "Public"])
def test_a_scheduled_or_public_video_is_replaced(paths, card, visibility):
    page = ReplacePage(visibility=visibility)
    events, _ = _run(paths, page, card)
    assert events[-1].startswith("after:")


@pytest.mark.parametrize("visibility", ["Private", "Unlisted"])
def test_a_private_or_unlisted_video_is_refused_before_anything_is_clicked(paths, card, visibility):
    page = ReplacePage(visibility=visibility)
    events = []
    with pytest.raises(ys.StudioError, match="Scheduled or Public"):
        ys.replace_thumbnails([ys.ThumbnailJob("E42/C15/V", VID, card)], channel=None,
                              before=lambda j: events.append("before"), after=lambda j, v: events.append("after"),
                              launch=_launch_with(page))
    assert events == [] and page.clicks == [] and page.thumb_uploads == []


def test_the_pending_record_is_made_before_the_file_is_chosen(paths, card):
    page = ReplacePage()
    _, clicks_at_before = _run(paths, page, card)
    assert clicks_at_before == [[]]  # crash-safety: the ledger knows an attempt began before the first click


def test_a_lagging_cdn_is_waited_for_not_reported_as_unchanged(paths, card):
    page = ReplacePage()
    page.stale_loads = 4  # the first reloads still show the old image
    events, _ = _run(paths, page, card)
    assert events[-1] == "after:6b180d60"
    assert len([u for u in page.gotos if "/edit" in u]) >= 4  # it reloaded until the image changed


def test_an_image_that_never_changes_is_a_failure_and_no_hash_is_recorded(paths, card):
    page = ReplacePage()
    page.save_commits = False  # Save is clicked, the stored thumbnail stays the old one
    events = []
    with pytest.raises(ys.StudioError, match="did not change"):
        ys.replace_thumbnails([ys.ThumbnailJob("E42/C15/V", VID, card)], channel=None,
                              before=lambda j: events.append("before"), after=lambda j, v: events.append("after"),
                              launch=_launch_with(page))
    assert events == ["before"]  # `after` (where the hash is recorded) never ran


def test_studios_daily_thumbnail_limit_is_a_named_failure(paths, card):
    page = ReplacePage()
    page.on_thumbnail_set = lambda p: setattr(p, "body", p.body + "\nDaily custom thumbnail limit reached")
    events = []
    with pytest.raises(ys.StudioError, match="Daily custom thumbnail limit"):
        ys.replace_thumbnails([ys.ThumbnailJob("E42/C15/V", VID, card)], channel=None,
                              after=lambda j, v: events.append("after"), launch=_launch_with(page))
    assert events == []


def test_a_video_without_a_custom_thumbnail_uses_the_upload_file_control(paths, card):
    page = ReplacePage(custom=False)
    page.present.add("thumbnail_button")
    page.thumb_src = f"https://i9.ytimg.com/vi/{VID}/mq2.jpg?v=auto0001&sqp=auto"
    page.old_src = page.thumb_src
    events, _ = _run(paths, page, card)
    assert "thumbnail_button" in page.clicks and "thumbnail_change" not in page.clicks
    assert events[-1] == "after:6b180d60"


def test_the_header_image_of_another_video_is_not_accepted_as_proof(paths, card):
    page = ReplacePage()
    page.thumb_src = OLD.replace(VID, "ZZZZZZZZZZZ")
    page.old_src = page.thumb_src
    with pytest.raises(ys.StudioError, match="header image"):
        ys.replace_thumbnails([ys.ThumbnailJob("E42/C15/V", VID, card)], channel=None, launch=_launch_with(page))
    assert page.thumb_uploads == []


def test_a_header_image_with_no_v_before_the_change_is_unverifiable_and_nothing_is_touched(paths, card):
    """Why: with no v= to compare, ANY later v= would pass as 'changed' (C2). Fail closed: no click, no hash."""
    page = ReplacePage()
    page.thumb_src = f"https://i9.ytimg.com/vi/{VID}/mqdefault.jpg?sqp=x"
    page.old_src = page.thumb_src
    events = []
    with pytest.raises(ys.StudioError, match="no v="):
        ys.replace_thumbnails([ys.ThumbnailJob("E42/C15/V", VID, card)], channel=None,
                              before=lambda j: events.append("before"), after=lambda j, v: events.append("after"),
                              launch=_launch_with(page))
    assert events == [] and page.thumb_uploads == [] and page.clicks == []
