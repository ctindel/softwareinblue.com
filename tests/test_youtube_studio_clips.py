"""The page-level parts of the clip upload: category, the id hook, the title lookup. Scripted page, no browser."""
from __future__ import annotations

import hashlib
import os
from types import SimpleNamespace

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
    _stale = 0
    _old: list = []
    _rows: list = []

    @property
    def rows(self):
        if self._stale > 0:
            self._stale -= 1
            return self._old
        return self._rows

    @rows.setter
    def rows(self, value):
        self._rows = value

    def swap(self, rows, stale: int) -> None:
        """The next `stale` reads of the list still show the old rows, as a page that is still loading would."""
        self._old, self._rows, self._stale = self._rows, rows, stale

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
    page.__dict__.update({k: v for k, v in base.__dict__.items()
                          if k not in ("language_options", "combobox_names", "rows")})
    page.keyboard = type(base.keyboard)(page)  # the copied keyboard still belongs to `base`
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


def _edit_page_stores_category(page: ClipPage, label: str) -> None:
    """The fresh edit page: the stored category sits in ytcp-form-select#category behind 'Show advanced settings'."""
    on_goto, on_click = page.on_goto, page.on_click

    def goto(url: str) -> None:
        on_goto(url)
        if "/edit" in url:
            page.present.add("category_stored")
            page.values["category_stored"] = label
            page.visible.discard("category_stored")

    def click(key: str) -> None:
        on_click(key)
        if key == "show_more":
            page.visible.add("category_stored")
    page.on_goto, page.on_click = goto, click


def test_a_category_that_the_edit_page_stores_is_not_reported_as_skipped(paths, capsys):
    """Why: Studio's upload dialog offers no Category box, but the video still gets the category (the channel
    default). Reporting 'NOT set' sent the owner to fix 25 videos by hand that were already right (Episode 42, then
    E29-E33 on 2026-12-24); the read back on the edit page is the evidence, so it decides."""
    page = _studio(category_box=False)
    _edit_page_shows(page, visibility="Public")
    _edit_page_stores_category(page, CATEGORY)
    res = ys.upload_video(_spec(paths, category=CATEGORY), launch=_launch_with(page))
    assert res.skipped == ()
    assert "read back on the edit page" in capsys.readouterr().err


def test_a_different_stored_category_stays_reported_as_skipped(paths):
    """Why: only a stored value equal to the wanted label clears the note; any other value is still 'not set'."""
    page = _studio(category_box=False)
    _edit_page_shows(page, visibility="Public")
    _edit_page_stores_category(page, "Entertainment")
    res = ys.upload_video(_spec(paths, category=CATEGORY), launch=_launch_with(page))
    assert res.skipped == ("category",)


def test_a_stored_category_that_cannot_be_read_as_one_value_keeps_the_note(paths, capsys):
    """Why: the note may only be dropped on evidence. An empty read, no category control, or several controls
    (which one is the video's?) are not evidence, so each keeps 'category NOT set' for the owner to check."""
    cases = {"empty text": lambda pg: pg.values.__setitem__("category_stored", ""),
             "missing selector": lambda pg: (pg.present.discard("category_stored"),
                                             pg.visible.discard("category_stored")),
             "multiple matches": lambda pg: pg.counts.__setitem__("category_stored", 2)}
    for name, break_page in cases.items():
        page = _studio(category_box=False)
        _edit_page_shows(page, visibility="Public")
        _edit_page_stores_category(page, CATEGORY)
        on_click = page.on_click

        def click(key, on_click=on_click, page=page, break_page=break_page):
            on_click(key)
            if key == "show_more":
                break_page(page)
        page.on_click = click
        res = ys.upload_video(_spec(paths, category=CATEGORY), launch=_launch_with(page))
        assert res.skipped == ("category",), name
        assert "category NOT set" in capsys.readouterr().err, name


def test_confirming_the_stored_category_never_fails_or_clicks_it_when_no_note_was_added():
    """Why: enforces the guarantee in StudioPage._confirm_stored_category ('never a failure, never a click on the
    control'). With a label set but 'category' not in skipped (the box existed and was set), a matching stored
    value must neither raise (list.remove on a missing item) nor change skipped nor click the control."""
    page = _studio()
    page.present.add("category_stored")
    page.visible.add("category_stored")
    page.values["category_stored"] = CATEGORY
    driver = SimpleNamespace(page=page, skipped=[])
    ys.StudioPage._confirm_stored_category(driver, CATEGORY)
    assert driver.skipped == []
    assert page.clicks == []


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


# ---- review round 1 -------------------------------------------------------------------------

SHORTS = f"https://studio.youtube.com/channel/{CHANNEL}/videos/short"
VIDEOS = f"https://studio.youtube.com/channel/{CHANNEL}/videos/upload"


def _tabs_page(videos, shorts, shorts_url=None):
    page = _channel_page(videos)

    def on_goto(url):
        if url == SHORTS:
            page.rows = shorts
            if shorts_url:
                page.url = shorts_url
        elif url == VIDEOS:
            page.rows = videos
    page.on_goto = on_goto
    return page


def test_a_duplicate_title_in_the_shorts_tab_is_found(paths):
    page = _tabs_page([_row("Other", "YYYYYYYYYYY")], [_row("Episode 46 | Jenny White", "SSSSSSSSSSS")])
    with pytest.raises(ys.TitleExists) as e:
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert e.value.video_ids == ["SSSSSSSSSSS"] and page.uploads == []
    assert SHORTS in page.gotos and VIDEOS in page.gotos


def test_the_same_video_listed_on_both_tabs_is_reported_once(paths):
    row = _row("Episode 46 | Jenny White", "SSSSSSSSSSS")
    page = _tabs_page([row], [row])
    with pytest.raises(ys.TitleExists) as e:
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert e.value.video_ids == ["SSSSSSSSSSS"]


def test_a_tab_that_cannot_be_read_stops_the_upload_loudly(paths):
    page = _tabs_page([_row("Other", "YYYYYYYYYYY")], [])  # the Shorts tab shows no rows
    with pytest.raises(ys.StudioError, match="Content list"):
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert page.uploads == []
    page = _tabs_page([_row("Other", "YYYYYYYYYYY")], [_row("x", "XXXXXXXXXXX")],
                      shorts_url="https://studio.youtube.com/channel/UCOTHEROTHEROTHEROTHER1/videos/short")
    with pytest.raises(ys.StudioError, match="not on channel"):
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert page.uploads == []


def test_after_next_page_the_driver_waits_for_the_rows_to_change(paths):
    first, second = [_row("Other", "YYYYYYYYYYY")], [_row("Episode 46 | Jenny White", "ZZZZZZZZZZZ")]
    page = _channel_page(first)
    page.enabled.add("next_page")

    def on_click(key):
        if key == "next_page":
            page.swap(second, stale=6)  # still shows page one for a few reads
            page.enabled.discard("next_page")
    page.on_click = on_click
    with pytest.raises(ys.TitleExists) as e:
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert e.value.video_ids == ["ZZZZZZZZZZZ"]


def test_a_next_page_that_never_changes_the_list_is_a_failure(paths):
    page = _channel_page([_row("Other", "YYYYYYYYYYY")])
    page.enabled.add("next_page")  # clicking does nothing: the same rows stay
    with pytest.raises(ys.StudioError, match="did not change"):
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert page.uploads == []


def test_the_clip_file_is_hashed_again_just_before_it_is_given_to_the_browser(paths):
    data = paths["video"].read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    page = _studio()
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths, video_sha256=sha), launch=_launch_with(page))
    assert page.uploads
    page2 = _studio()
    paths["video"].write_bytes(b"z" * len(data))  # same size, other bytes
    with pytest.raises(ys.StudioError, match="sha256"):
        ys.upload_video(_spec(paths, video_sha256=sha), launch=_launch_with(page2))
    assert page2.uploads == []


# ---- review round 2 -------------------------------------------------------------------------

def _many_rows(n):
    return [_row(f"Other {i}", f"{i:011d}") for i in range(n)]


def test_a_full_page_with_no_next_button_fails_instead_of_reading_one_page(paths):
    page = _channel_page(_many_rows(30))
    page.present.discard("next_page")  # the selector found nothing at all
    with pytest.raises(ys.StudioError, match="paginator"):
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert page.uploads == []


def test_a_short_page_with_no_paginator_at_all_also_fails(paths):
    page = _channel_page([_row("Other", "YYYYYYYYYYY")])
    page.present.discard("next_page")
    with pytest.raises(ys.StudioError, match="paginator"):
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))


def test_a_disabled_next_button_is_the_last_page_and_the_lookup_completes(paths):
    page = _channel_page(_many_rows(30))  # next_page is present but not enabled
    _edit_page_shows(page, visibility="Public")
    assert ys.upload_video(_spec_checked(paths), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"


def _checked_for(path, sha):
    st = os.lstat(path)
    return ys.CheckedVideo(path, st.st_dev, st.st_ino, st.st_size, sha)


def test_the_rehash_reads_through_one_descriptor_opened_without_following_symlinks(paths, monkeypatch):
    data = paths["video"].read_bytes()
    checked = _checked_for(paths["video"], hashlib.sha256(data).hexdigest())
    flags = []
    real_open = os.open

    def spy(path, f, *a, **kw):
        flags.append(f)
        return real_open(path, f, *a, **kw)
    monkeypatch.setattr(ys.os, "open", spy)
    ys.recheck_video(checked)
    assert flags and all(f & os.O_NOFOLLOW for f in flags)


def test_the_rehash_refuses_a_file_swapped_for_a_symlink(paths):
    data = paths["video"].read_bytes()
    checked = _checked_for(paths["video"], hashlib.sha256(data).hexdigest())
    other = paths["tmp"] / "other.mp4"
    other.write_bytes(data)
    paths["video"].unlink()
    paths["video"].symlink_to(other)
    with pytest.raises(ys.StudioError):
        ys.recheck_video(checked)


def test_the_rehash_refuses_when_the_descriptors_identity_changes_while_hashing(paths, monkeypatch):
    data = paths["video"].read_bytes()
    checked = _checked_for(paths["video"], hashlib.sha256(data).hexdigest())
    real = os.fstat
    calls = {"n": 0}

    def fake(fd):
        st = real(fd)
        calls["n"] += 1
        if calls["n"] >= 2:  # the after-hash look: the file grew
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid,
                                   st.st_size + 1, 0, 0, 0))
        return st
    monkeypatch.setattr(ys.os, "fstat", fake)
    with pytest.raises(ys.StudioError, match="changed"):
        ys.recheck_video(checked)
    assert calls["n"] >= 2  # looked before and after


# ---- orientation-aware title check: a clip's V and H share one title on purpose ------------------

def _sibling_run(paths, rows, ok):
    page = _channel_page(rows)
    _edit_page_shows(page, visibility="Public")
    spec = _spec_checked(paths, title_ok_video_ids=frozenset(ok))
    return page, spec


def test_a_same_title_row_that_is_the_registered_other_orientation_does_not_block(paths):
    page, spec = _sibling_run(paths, [_row("Episode 46 | Jenny White", "VVVVVVVVVVV")], {"VVVVVVVVVVV"})
    assert ys.upload_video(spec, launch=_launch_with(page)).video_id == "AAAAAAAAAAA"


def test_a_same_title_row_with_an_unregistered_id_still_blocks(paths):
    page, spec = _sibling_run(paths, [_row("Episode 46 | Jenny White", "UUUUUUUUUUU")], {"VVVVVVVVVVV"})
    with pytest.raises(ys.TitleExists) as e:
        ys.upload_video(spec, launch=_launch_with(page))
    assert e.value.video_ids == ["UUUUUUUUUUU"] and page.uploads == []


def test_two_same_title_rows_with_only_one_registered_still_block(paths):
    page, spec = _sibling_run(paths, [_row("Episode 46 | Jenny White", "VVVVVVVVVVV"),
                                      _row("Episode 46 | Jenny White", "UUUUUUUUUUU")], {"VVVVVVVVVVV"})
    with pytest.raises(ys.TitleExists) as e:
        ys.upload_video(spec, launch=_launch_with(page))
    assert e.value.video_ids == ["UUUUUUUUUUU"] and page.uploads == []


def test_a_row_whose_id_cannot_be_read_still_blocks_even_with_a_registered_sibling(paths):
    row = FakeRow(hrefs=[], cells=["Episode 46 | Jenny White\nAdd description", "Public", "Dec 1, 2026"])
    page, spec = _sibling_run(paths, [row], {"VVVVVVVVVVV"})
    with pytest.raises(ys.TitleExists) as e:
        ys.upload_video(spec, launch=_launch_with(page))
    assert e.value.video_ids == ["unknown-id"]
