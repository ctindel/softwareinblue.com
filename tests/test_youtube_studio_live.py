"""What the live Studio Content list really looks like (read-only inspection, 2026-12-22), and what a failure
before the upload starts must and must not say or leave behind. Scripted page, no browser."""
from __future__ import annotations

import json
import re

import pytest

from scripts.podcast_lib import youtube_clips as clips
from scripts.podcast_lib import youtube_studio as ys
from tests.test_youtube_clips import CHANNEL, env, run, write_known  # noqa: F401  (env is a fixture)
from tests.test_youtube_studio import (FakeRow, _edit_page_shows, _launch_with, _spec, _studio_at_upload,  # noqa: F401
                                       paths)  # (paths is a fixture)
from tests.test_youtube_studio_clips import _channel_page, _spec_checked

TITLE = "Episode 42 | Clip 14 | Tanya Bragin | VP of Product and Marketing at ClickHouse"


def _name_matches(key: str, name: str) -> bool:
    return re.search(ys.SELECTORS[key][1], name, re.IGNORECASE) is not None


# Why: the first live run found no paginator because the driver looked for "navigate next page" while Studio's
# buttons are named "Navigate to the next page". A wrong label hides the last-page test, so the title check
# (which stops a duplicate upload) cannot run at all.
@pytest.mark.parametrize("name", ["Navigate to the next page", "Go to next page", "Next page"])
def test_the_next_page_selector_matches_the_labels_studio_uses(name):
    assert _name_matches("next_page", name)


@pytest.mark.parametrize("name", ["Navigate to the first page", "Navigate to the previous page",
                                  "Navigate to the last page", "Next", "30"])
def test_the_next_page_selector_matches_no_neighbouring_control(name):
    assert not _name_matches("next_page", name)


def _live_row(title: str, vid: str, duration: str = "2:19") -> FakeRow:
    # live shape: cell 0 is the (empty) checkbox cell; cell 1 is "<duration>\n<title>\n<description>"
    return FakeRow(hrefs=[f"/video/{vid}/edit", f"/video/{vid}/edit", f"/video/{vid}/comments"],
                   cells=["", f"{duration}\n{title}\nIn this short clip, Tanya Bragin ...", "—", "Scheduled",
                          "Dec 28, 2026\nScheduled", "0", "0"])


def test_a_title_is_found_in_the_live_row_shape_where_cell_one_starts_with_the_duration(paths):
    """Why: reading the first cell saw only the empty checkbox cell, so no existing title was ever found and the
    duplicate guard passed everything."""
    page = _channel_page([_live_row("Other", "YYYYYYYYYYY"), _live_row(TITLE, "6cW_rZWX1xM")])
    with pytest.raises(ys.TitleExists) as e:
        ys.upload_video(_spec_checked(paths, title=TITLE), launch=_launch_with(page))
    assert e.value.video_ids == ["6cW_rZWX1xM"]


def test_a_description_line_equal_to_the_title_is_not_a_match(paths):
    row = FakeRow(hrefs=["/video/YYYYYYYYYYY/edit"],
                  cells=["", f"2:19\nOther title\n{TITLE}", "—", "Public", "Dec 1, 2026\nPublished"])
    page = _channel_page([row])
    _edit_page_shows(page, visibility="Public")
    assert ys.upload_video(_spec_checked(paths, title=TITLE), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"


# ---- a failure before the upload starts -------------------------------------------------------------------

LIST_BODY = "Channel content\nVideos\nShorts\n2:19\n" + TITLE + "\nView the full episode here: https://youtu.be/OTHbF9IeQnw"


def test_a_lookup_failure_does_not_claim_a_half_created_upload_or_print_the_episode_link(paths):
    """Why: the live run failed at the title lookup, yet said an upload may be half-created and printed the
    episode link, because the Content list's own text (descriptions with youtu.be links) looked like a wizard."""
    page = _channel_page([_live_row("Other", "YYYYYYYYYYY")])
    page.present.discard("next_page")
    page.body = LIST_BODY
    with pytest.raises(ys.StudioError) as exc:
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert "half-created" not in str(exc.value) and "youtu.be" not in str(exc.value)
    assert exc.value.upload_started is False
    assert page.uploads == []


def test_a_failure_after_the_file_was_chosen_is_marked_as_started(paths):
    page = _studio_at_upload(accept_on=())  # the file is accepted but the form never appears
    with pytest.raises(ys.StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.upload_started is True and len(page.uploads) == 1


def test_a_failure_that_opens_no_page_is_marked_not_started(paths):
    def boom(profile, headless):
        raise OSError("profile busy")
    with pytest.raises(ys.StudioError) as exc:
        ys.upload_video(_spec(paths), launch=boom)
    assert exc.value.upload_started is False


# ---- the ledger after such a failure ---------------------------------------------------------------------

def test_a_failure_before_the_upload_started_releases_the_ledger_entry(env, capsys):
    def hook(spec):
        raise ys.StudioError("title-lookup-upload", "the upload tab shows no paginator")
    # the driver marks a pre-start failure; the hook does it the way upload_video does
    def marked(spec):
        try:
            hook(spec)
        except ys.StudioError as e:
            e.upload_started = False
            raise
    env.upload_hook = marked
    assert run(env) == 1
    assert clips.Ledger().get("E42/C14/V") is None
    err = capsys.readouterr().err
    assert "no paginator" in err and "nothing was uploaded" in err.lower() and "unknown" not in err


def test_a_private_test_failure_before_the_upload_leaves_no_test_entry(env):
    def hook(spec):
        e = ys.StudioError("title-lookup-upload", "no paginator")
        e.upload_started = False
        raise e
    env.upload_hook = hook
    assert clips.Ledger().entries() == {}


def test_a_failure_after_the_upload_started_stays_unknown(env):
    def hook(spec):
        e = ys.StudioError("details-form", "the form did not appear")
        e.upload_started = True
        raise e
    env.upload_hook = hook
    assert run(env) == 1
    assert clips.Ledger().get("E42/C14/V")["status"] == "unknown"


def test_an_unmarked_failure_is_treated_as_started(env):
    """Why: when it is not known whether anything was sent, the safe state is unknown, never released."""
    def hook(spec):
        raise RuntimeError("boom")
    env.upload_hook = hook
    assert run(env) == 1
    assert clips.Ledger().get("E42/C14/V")["status"] == "unknown"


def test_ctrl_c_before_the_upload_started_releases_the_entry_and_still_interrupts(env):
    def hook(spec):
        e = KeyboardInterrupt()
        e.upload_started = False
        raise e
    env.upload_hook = hook
    with pytest.raises(KeyboardInterrupt):
        run(env)
    assert clips.Ledger().get("E42/C14/V") is None


# ---- settings are named where they are missing ----------------------------------------------------------

def test_the_missing_channel_message_says_how_to_set_it(env, monkeypatch, capsys):
    monkeypatch.delenv("SIB_YOUTUBE_CHANNEL")
    assert run(env) == 2
    err = capsys.readouterr().err
    assert "scripts/podcast_lib/.env" in err and "SIB_YOUTUBE_CHANNEL=UC" in err


def test_the_missing_clip_roots_message_says_how_to_set_it(env, monkeypatch, capsys):
    monkeypatch.delenv("SIB_CLIP_ROOTS")
    assert run(env) == 2
    err = capsys.readouterr().err
    assert "SIB_CLIP_ROOTS" in err and "export SIB_CLIP_ROOTS=" in err


# ---- ledger forget ---------------------------------------------------------------------------------------

def _forget(*extra):
    return ys.main(["ledger-forget", *extra])


def test_forget_removes_an_unknown_entry_and_nothing_else(env, capsys):
    led = clips.Ledger()
    led.reserve("E42/C14/V#test", {"title": "[TEST] x"})
    led.update("E42/C14/V#test", status="unknown", detail="no paginator")
    led.reserve("E42/C13/V", {})
    led.update("E42/C13/V", status="scheduled", video_id="AAAAAAAAAAA")
    assert _forget("--key", "E42/C14/V#test") == 0
    assert set(clips.Ledger().entries()) == {"E42/C13/V"}
    assert "E42/C14/V#test" in capsys.readouterr().out


@pytest.mark.parametrize("status", ["scheduled", "private"])
def test_forget_refuses_an_entry_that_records_a_real_video(env, status, capsys):
    led = clips.Ledger()
    led.reserve("E42/C14/V", {})
    led.update("E42/C14/V", status=status, video_id="AAAAAAAAAAA")
    assert _forget("--key", "E42/C14/V") == 2
    assert clips.Ledger().get("E42/C14/V") is not None
    assert "AAAAAAAAAAA" in capsys.readouterr().err


def test_forget_of_a_missing_key_or_a_malformed_key_is_refused(env):
    assert _forget("--key", "E42/C99/V") == 2
    assert _forget("--key", "not a key") == 2


def test_forget_needs_a_key():
    with pytest.raises(SystemExit):
        _forget()


# ---- a Next click that Studio ignores ---------------------------------------------------------------------

def _footer(a: int, b: int) -> str:
    return f"Channel content\nRows per page:\n30\n{a}–{b} of about 214\nNavigate to the next page"


def _paged(first, second):
    page = _channel_page(first)
    page.enabled.add("next_page")
    page.body = _footer(1, 1)
    return page


def test_a_next_click_that_studio_ignores_is_repeated_while_the_footer_still_shows_the_same_range(paths):
    """Why: live, about 1 click in 12 produced no change at all within 60 s and the next click worked. Giving up
    there made the whole upload fail on a healthy list."""
    first, second = [_live_row("Other", "YYYYYYYYYYY")], [_live_row(TITLE, "6cW_rZWX1xM")]
    page = _paged(first, second)

    def on_click(key):
        if key == "next_page" and page.clicks.count("next_page") == 2:  # the first click is ignored
            page.rows = second
            page.body = _footer(2, 2)
            page.enabled.discard("next_page")
    page.on_click = on_click
    with pytest.raises(ys.TitleExists) as e:
        ys.upload_video(_spec_checked(paths, title=TITLE), launch=_launch_with(page))
    assert e.value.video_ids == ["6cW_rZWX1xM"] and page.clicks.count("next_page") == 2


def test_a_page_that_was_skipped_by_a_repeated_click_is_a_failure_not_a_silent_gap(paths):
    """Why: if the first click registers late and the repeat advances again, a page of titles was never read."""
    page = _paged([_live_row("Other", "YYYYYYYYYYY")], None)

    def on_click(key):
        if key == "next_page" and page.clicks.count("next_page") == 2:
            page.rows = [_live_row("Third", "XXXXXXXXXXX")]
            page.body = _footer(3, 3)  # skipped item 2
            page.enabled.discard("next_page")
    page.on_click = on_click
    with pytest.raises(ys.StudioError, match="skipped a page of"):
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert page.uploads == []


def test_a_next_click_is_never_repeated_when_the_list_has_changed(paths):
    first, second = [_live_row("Other", "YYYYYYYYYYY")], [_live_row("Another", "ZZZZZZZZZZZ")]
    page = _paged(first, second)

    def on_click(key):
        if key == "next_page":
            page.swap(second, stale=3)  # slow but it does change
            page.body = _footer(2, 2)
            page.enabled.discard("next_page")
    page.on_click = on_click
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec_checked(paths), launch=_launch_with(page))
    assert page.clicks.count("next_page") == 1


def test_hover_links_on_a_row_are_not_a_page_change(paths):
    """Why: live, the row under the mouse gains analytics, comments and share links. Read as a changed list, an
    ignored Next click looked like success and the footer still showed the old page."""
    first, second = [_live_row("Other", "YYYYYYYYYYY")], [_live_row(TITLE, "6cW_rZWX1xM")]
    hovered = FakeRow(hrefs=first[0].hrefs + ["/video/YYYYYYYYYYY/analytics/tab-overview/period-default",
                                              "https://youtube.com/shorts/YYYYYYYYYYY"], cells=first[0].cells)
    page = _paged(first, second)

    def on_click(key):
        n = page.clicks.count("next_page")
        if key == "next_page" and n == 1:
            page.rows = [hovered]  # the mouse is over the row; the click itself was ignored
        if key == "next_page" and n == 2:
            page.rows, page.body = second, _footer(2, 2)
            page.enabled.discard("next_page")
    page.on_click = on_click
    with pytest.raises(ys.TitleExists) as e:
        ys.upload_video(_spec_checked(paths, title=TITLE), launch=_launch_with(page))
    assert e.value.video_ids == ["6cW_rZWX1xM"] and page.clicks.count("next_page") == 2


# ---- review round 1 ---------------------------------------------------------------------------------------

def test_hover_links_alone_do_not_count_as_a_changed_list_when_the_footer_cannot_be_read(paths):
    """Why: with no readable footer range the row signature is the only change test. A hovered row gains links;
    that must not look like a new page (this fails when _row_signature goes back to raw hrefs)."""
    first = [_live_row("Other", "YYYYYYYYYYY")]
    hovered = FakeRow(hrefs=first[0].hrefs + ["/video/YYYYYYYYYYY/analytics/tab-overview/period-default"],
                      cells=first[0].cells)
    page = _channel_page(first)
    page.enabled.add("next_page")  # body has no footer range

    def on_click(key):
        if key == "next_page":
            page.rows = [hovered]  # the click was ignored; only the hover links appeared
            page.enabled.discard("next_page")  # so a reading of this as a new page would end the lookup and upload
    page.on_click = on_click
    with pytest.raises(ys.StudioError, match="did not change"):
        ys.upload_video(_spec_checked(paths), launch=_launch_with(page))


SHORTS_URL = f"https://studio.youtube.com/channel/{CHANNEL}/videos/short"
VIDEOS_URL = f"https://studio.youtube.com/channel/{CHANNEL}/videos/upload"


def _two_tabs(videos, shorts, edit_page=False):
    page = _channel_page(videos)
    if edit_page:
        _edit_page_shows(page, visibility="Public")  # installs its own on_goto; ours wraps it
    inner = page.on_goto

    def on_goto(url):
        inner(url)
        if url in (SHORTS_URL, VIDEOS_URL):
            page.rows = shorts if url == SHORTS_URL else videos
    page.on_goto = on_goto
    return page


def test_a_vertical_clip_is_checked_against_the_shorts_tab_only(paths):
    """Why: a clip's V Short and H video share a title; each must not block the other."""
    page = _two_tabs([_live_row(TITLE, "6cW_rZWX1xM")], [_live_row("Other", "YYYYYYYYYYY")], edit_page=True)
    res = ys.upload_video(_spec_checked(paths, title=TITLE, title_tabs=("short",)), launch=_launch_with(page))
    assert res.video_id == "AAAAAAAAAAA"
    assert VIDEOS_URL not in page.gotos and SHORTS_URL in page.gotos


def test_a_horizontal_clip_is_checked_against_the_videos_tab_only(paths):
    page = _two_tabs([_live_row("Other", "YYYYYYYYYYY")], [_live_row(TITLE, "wF10RDKVTRw")], edit_page=True)
    ys.upload_video(_spec_checked(paths, title=TITLE, title_tabs=("upload",)), launch=_launch_with(page))
    assert SHORTS_URL not in page.gotos and VIDEOS_URL in page.gotos


@pytest.mark.parametrize("tab, url", [("short", SHORTS_URL), ("upload", VIDEOS_URL)])
def test_a_same_orientation_duplicate_is_still_refused(paths, tab, url):
    page = _two_tabs([_live_row(TITLE, "6cW_rZWX1xM")] if tab == "upload" else [_live_row("O", "YYYYYYYYYYY")],
                     [_live_row(TITLE, "wF10RDKVTRw")] if tab == "short" else [_live_row("O", "YYYYYYYYYYY")])
    with pytest.raises(ys.TitleExists):
        ys.upload_video(_spec_checked(paths, title=TITLE, title_tabs=(tab,)), launch=_launch_with(page))
    assert page.uploads == []


def test_an_unknown_tab_name_is_a_spec_error(paths):
    with pytest.raises(ys.SpecError, match="tab"):
        ys.validate(_spec_checked(paths, title_tabs=("live",)))


def test_clip_upload_scopes_the_title_check_to_the_orientation_and_replace_keeps_it(env):
    assert run(env) == 0
    assert env.calls["upload"][-1].title_tabs == ("short",) and env.calls["upload"][-1].refuse_if_title_exists
    assert run(env, "--replace") == 0
    spec = env.calls["upload"][-1]
    assert spec.refuse_if_title_exists is True and spec.title_tabs == ("short",)  # --replace is the ledger only


def test_a_horizontal_clip_checks_the_videos_tab(env):
    assert run(env, orientation="H") == 0
    assert env.calls["upload"][-1].title_tabs == ("upload",)


def test_forget_needs_a_person_at_the_terminal(env, capsys):
    led = clips.Ledger()
    led.reserve("E42/C14/V#test", {})
    led.update("E42/C14/V#test", status="unknown")
    env.gate_refuses = True
    assert _forget("--key", "E42/C14/V#test") == 2
    assert clips.Ledger().get("E42/C14/V#test") is not None
    assert env.calls["gate"] and "E42/C14/V#test" in env.calls["gate"][-1]


def test_forgetting_a_pending_entry_warns_that_an_upload_may_be_running(env, capsys):
    clips.Ledger().reserve("E42/C14/V", {})
    assert _forget("--key", "E42/C14/V") == 0
    err = capsys.readouterr().err
    assert "pending" in err and "upload may be running" in err.lower()


def test_forgetting_an_unknown_entry_prints_no_running_upload_warning(env, capsys):
    led = clips.Ledger()
    led.reserve("E42/C14/V#test", {})
    led.update("E42/C14/V#test", status="unknown")
    assert _forget("--key", "E42/C14/V#test") == 0
    assert "may be running" not in capsys.readouterr().err


# Why: live 2026-12-23 the language step failed with "Show more matches 0 elements" although the page showed a
# "Show more" button. Read from the real edit page: the button's TEXT is "Show more" but its accessible name (aria-label)
# is "Show advanced settings", and Playwright matches the accessible name.
def test_the_show_more_selector_matches_the_accessible_name_studio_gives_the_button():
    assert _name_matches("show_more", "Show advanced settings")


@pytest.mark.parametrize("name", ["Show more", "Show less", "Hide advanced settings", "Show advanced settings now",
                                  "Learn more about thumbnails"])
def test_the_show_more_selector_matches_no_other_control(name):
    assert not _name_matches("show_more", name)


# Why: live 2026-12-23 the language step failed with "the language box matches 0 elements". Read from the real edit
# page with the advanced section open: the language fields are NOT comboboxes. Each is a <ytcp-dropdown-trigger
# role="button"> holding <div role="button"> (so a role lookup finds TWO elements per field), whose text is the heading
# "Title and description language" and then the shown value ("Select" while unset). A second field, "Video language",
# sits next to it and must never be matched. (Observed on the edit page; the upload dialog uses the same component,
# which is inferred.)
@pytest.mark.parametrize("text", ["Title and description language\nSelect",
                                  "Title and description language\nEnglish (United States)",
                                  "  Title and description language  Select", "Title & description language\nSelect"])
def test_the_language_box_selector_matches_the_text_of_studios_title_and_description_language_trigger(text):
    assert _name_matches("language_box", text)


@pytest.mark.parametrize("text", ["Video language\nSelect", "Caption certification\nSelect", "Recording date",
                                  "Languages", "Language and captions certification",
                                  "Select the video language before adding subtitles"])
def test_the_language_box_selector_matches_no_other_field(text):
    assert not _name_matches("language_box", text)


class _Counted:
    def __init__(self, n):
        self.n = n

    def count(self):
        return self.n

    def filter(self, has_text):
        return self


class _StudioLikePage:
    """The page as read live: a role lookup for the language field finds the trigger AND its inner div (2), no
    combobox exists (0); only the ytcp-dropdown-trigger element itself is one."""

    def get_by_role(self, role, name=None):
        return _Counted(2 if role == "button" else 0)

    def locator(self, css):
        assert css == "ytcp-dropdown-trigger"
        return _Counted(1)


def test_the_language_box_lookup_finds_exactly_one_element_on_the_real_markup():
    assert ys._loc(_StudioLikePage(), "language_box").count() == 1


# ---- a vertical clip over 3 minutes is a regular video: Studio lists it on the Videos tab (E42 clip 17 V, 5:16) -----

def _set_v_duration(env, seconds):
    env.manifest["clips"][0]["files"]["V"]["duration_s"] = seconds


@pytest.mark.parametrize("seconds, tabs", [(141.9, ("short",)), (179.9, ("short",)), (180, ("short", "upload")),
                                           (316, ("short", "upload"))])
def test_a_vertical_clip_is_checked_on_the_tabs_its_length_can_land_on(env, seconds, tabs):
    """Why: the manifest's duration_s is the length Studio sorts by (3 min and over is no Short)."""
    _set_v_duration(env, seconds)
    assert run(env) == 0
    assert env.calls["upload"][-1].title_tabs == tabs


def test_a_horizontal_clip_stays_on_the_videos_tab_whatever_its_length(env):
    assert run(env, orientation="H") == 0
    assert env.calls["upload"][-1].title_tabs == ("upload",)


def test_an_unknown_duration_checks_both_tabs(env):
    """Why: a length that is not known cannot rule the Videos tab out; fail closed."""
    import dataclasses
    plan = clips.build_plan(env.manifest, 14, "V")
    assert clips.title_tabs_for(dataclasses.replace(plan, video_duration_s=None)) == ("short", "upload")


def test_a_long_vertical_clip_is_refused_when_an_earlier_same_title_long_one_is_on_the_videos_tab(paths):
    """Why: the old check read only the Shorts tab and would upload a second copy of a 5-minute V clip."""
    page = _two_tabs([_live_row("O", "YYYYYYYYYYY")], [_live_row(TITLE, "wF10RDKVTRw")])
    with pytest.raises(ys.TitleExists) as e:
        ys.upload_video(_spec_checked(paths, title=TITLE, title_tabs=("short", "upload")), launch=_launch_with(page))
    assert e.value.video_ids == ["wF10RDKVTRw"] and page.uploads == []


def test_a_long_vertical_clip_whose_registered_h_sibling_is_on_the_videos_tab_is_not_refused(paths):
    """Why: the PR #85 exemption: the same-title H is allowed only when its id is registered to the other orientation."""
    page = _two_tabs([_live_row("O", "YYYYYYYYYYY")], [_live_row(TITLE, "wF10RDKVTRw")], edit_page=True)
    spec = _spec_checked(paths, title=TITLE, title_tabs=("short", "upload"),
                         title_ok_video_ids=frozenset({"wF10RDKVTRw"}))
    assert ys.upload_video(spec, launch=_launch_with(page)).video_id == "AAAAAAAAAAA"


def test_a_same_title_video_that_is_not_the_registered_sibling_still_refuses(paths):
    page = _two_tabs([_live_row("O", "YYYYYYYYYYY")], [_live_row(TITLE, "wF10RDKVTRw"), _live_row(TITLE, "zzzzzzzzzzz")])
    spec = _spec_checked(paths, title=TITLE, title_tabs=("short", "upload"),
                         title_ok_video_ids=frozenset({"wF10RDKVTRw"}))
    with pytest.raises(ys.TitleExists) as e:
        ys.upload_video(spec, launch=_launch_with(page))
    assert e.value.video_ids == ["zzzzzzzzzzz"]
