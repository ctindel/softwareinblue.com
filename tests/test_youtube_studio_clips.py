"""The page-level parts of the clip upload: category, the id hook, the title lookup. Scripted page, no browser."""
from __future__ import annotations

import pytest

from scripts.podcast_lib import youtube_studio as ys
from tests.test_youtube_studio import (FakeOption, FakePage, FakeRow, _edit_page_shows, _launch_with,
                                       _signed_in_studio, _spec, paths)  # noqa: F401  (paths is a fixture)

CHANNEL = "UC8qfPUKO_rPmtvuB4nV87rg"
CATEGORY = "Science & Technology"


class CategoryOption(FakeOption):
    """An option click sets whichever combobox was opened last, so the language and the category both work."""

    def click(self) -> None:
        self.page.clicks.append("option")
        self.page.values[self.page.open_box] = self._matches()[0]


class ClipPage(FakePage):
    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self.open_box = "language_box"
        self.language_options.append(CATEGORY)
        self.combobox_names["category_box"] = "Category"
        self.skipped_say: list[str] = []

    def get_by_role(self, role, name=None):
        if role == "option":
            return CategoryOption(self, name)
        return super().get_by_role(role, name)


def _studio(category_box: bool = True) -> ClipPage:
    base = _signed_in_studio()
    page = ClipPage(base.url)
    page.__dict__.update({k: v for k, v in base.__dict__.items() if k not in ("language_options", "combobox_names")})
    page.language_options = ["English (United States)", "English", CATEGORY]
    page.combobox_names = {"language_box": "Title and description language", "video_language_box": "Video language",
                           "schedule_time": "Time", "category_box": "Category"}
    if category_box:
        page.present.add("category_box")

    def on_click(key: str) -> None:
        if key in ("language_box", "category_box"):
            page.open_box = key
        if key == "show_more" and category_box:
            page.visible.add("category_box")
    page.on_click = on_click
    return page


def test_the_category_is_chosen_and_read_back_when_studio_shows_the_box(paths):
    page = _studio()
    _edit_page_shows(page, visibility="Public")
    res = ys.upload_video(_spec(paths, category=CATEGORY), launch=_launch_with(page))
    assert page.values["category_box"] == CATEGORY and res.skipped == ()
    assert page.values["language_box"] == "English (United States)"  # the language step is unharmed


def test_no_category_box_means_the_category_is_skipped_and_reported_not_guessed(paths, capsys):
    page = _studio(category_box=False)
    _edit_page_shows(page, visibility="Public")
    res = ys.upload_video(_spec(paths, category=CATEGORY), launch=_launch_with(page))
    assert res.skipped == ("category",)
    assert "category NOT set" in capsys.readouterr().err
    assert "category_box" not in page.values


def test_a_category_option_that_is_not_there_stops_the_run_with_a_snapshot(paths):
    page = _studio()
    page.language_options.remove(CATEGORY)
    with pytest.raises(ys.StudioError, match="category"):
        ys.upload_video(_spec(paths, category=CATEGORY), launch=_launch_with(page))
    assert page.clicks.count("visibility_public") == 0  # nothing was published past the failed step


def test_without_a_category_the_box_is_not_touched(paths):
    page = _studio()
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert "category_box" not in page.clicks


def test_the_video_id_hook_runs_when_the_id_is_read_and_before_the_read_back(paths):
    page = _studio()
    _edit_page_shows(page, visibility="Public")
    seen = []
    ys.upload_video(_spec(paths, on_video_id=lambda vid: seen.append((vid, list(page.gotos)))),
                    launch=_launch_with(page))
    assert seen and seen[0][0] == "AAAAAAAAAAA"
    assert not any("/edit" in g for g in seen[0][1])  # the read-back navigation had not happened yet


# ---- title lookup on the channel -------------------------------------------------------------

def _row(title: str, vid: str) -> FakeRow:
    return FakeRow(hrefs=[f"/video/{vid}/edit"], cells=[f"{title}\nAdd description", "Public", "Dec 1, 2026"])


def _channel_page(rows):
    page = _studio()
    page.rows = rows
    page.present.add("next_page")
    return page


def _spec_checked(paths, **kw):
    return _spec(paths, channel=CHANNEL, refuse_if_title_exists=True, **kw)


def test_a_title_already_on_the_channel_stops_before_any_file_is_chosen(paths):
    page = _channel_page([_row("Episode 46 | Jenny White", "ZZZZZZZZZZZ"), _row("Other", "YYYYYYYYYYY")])
    with pytest.raises(ys.TitleExists) as e:
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert e.value.video_ids == ["ZZZZZZZZZZZ"]
    assert page.uploads == [] and "create_button" not in page.clicks
    assert f"https://studio.youtube.com/channel/{CHANNEL}/videos/upload" in page.gotos


def test_a_title_that_only_looks_similar_does_not_block(paths):
    page = _channel_page([_row("Episode 46 | Jenny White (copy)", "ZZZZZZZZZZZ")])
    _edit_page_shows(page, visibility="Public")
    assert ys.upload_video(_spec_checked(paths), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"


def test_every_page_of_the_content_list_is_read(paths):
    first = [_row("Other", "YYYYYYYYYYY")]
    second = [_row("Episode 46 | Jenny White", "ZZZZZZZZZZZ")]
    page = _channel_page(first)
    page.enabled.add("next_page")

    def on_click(key: str) -> None:
        if key == "next_page":
            page.rows = second
            page.enabled.discard("next_page")
    page.on_click = on_click
    with pytest.raises(ys.TitleExists):
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert page.uploads == []


def test_an_unreadable_content_list_refuses_instead_of_assuming_the_title_is_free(paths):
    page = _channel_page([])
    with pytest.raises(ys.StudioError, match="Content list"):
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert page.uploads == []


def test_the_title_check_needs_the_channel(paths):
    with pytest.raises(ys.SpecError, match="channel"):
        ys.validate(_spec(paths, refuse_if_title_exists=True, channel=None))


def test_without_the_check_the_list_is_never_opened(paths):
    page = _channel_page([_row("Episode 46 | Jenny White", "ZZZZZZZZZZZ")])
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths, channel=CHANNEL), launch=_launch_with(page))
    assert not any("videos/upload" in g for g in page.gotos)
