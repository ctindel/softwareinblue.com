from __future__ import annotations

import copy
import tomllib

import pytest

from scripts.podcast_lib.release import pages
from tests.release_fakes import META


def _front(text):
    _, front, body = text.split("+++\n", 2)
    return tomllib.loads(front), body


def test_guest_page_has_the_fields_the_theme_reads():
    front, body = _front(pages.render_guest_page(META))
    assert front["Title"] == "Jenny White" and front["Type"] == "guest"
    assert front["Linkedin"] == "jenny-whitetv"                # handle, not the URL
    assert front["Thumbnail"] == "img/guest/jennywhite.png"    # relative to hugosite/static
    assert front["date"] == "2026-12-08T00:00:00-00:00"
    assert body.startswith("Jenny White runs revenue") and '"sell like a human"' in body


def test_episode_page_links_guest_video_and_short_url():
    front, body = _front(pages.render_episode_page(META, "FULL46_abcd"))
    assert front["youtube"] == "FULL46_abcd" and front["guests"] == ["jennywhite"]
    assert front["aliases"] == ["/46"] and front["episode"] == "46"
    assert front["title"] == "Episode 46 | Jenny White | CRO at Televerde"
    assert front["podcast_duration"] == "1:00:08"
    assert front["episode_image"] == "img/episode/Episode46/w1/profilepic-instagram-320x320.png"
    assert front["Description"] == "First paragraph about Jenny."
    assert front["tags"] == ["Cloud", "Technology", "Sales", "AI"]   # no duplicate "Sales"
    assert "Episode #46 of" in body and body.rstrip().endswith("https://televerde.com")


def test_quotes_in_values_do_not_break_the_front_matter():
    meta = copy.deepcopy(META)
    meta["episode"]["hugo_title"] = 'Episode 46 | Jenny "JW" White'
    front, _ = _front(pages.render_episode_page(meta, "XXXXXXXXXXX"))
    assert front["title"] == 'Episode 46 | Jenny "JW" White'


def test_missing_inputs_fail_loud_naming_the_yaml_key():
    meta = copy.deepcopy(META)
    del meta["episode"]["guest"]["bio"]
    with pytest.raises(pages.PageError, match=r"episode\.guest\.bio"):
        pages.render_guest_page(meta)
    with pytest.raises(pages.PageError, match="YouTube video id"):
        pages.render_episode_page(META, "")


def test_front_matter_values_cannot_inject_lines_or_control_characters():
    assert pages._q('a "quoted"\r\nTitle = "evil"') == '"a \\"quoted\\" Title = \\"evil\\""'
    for bad in ("x\x00y", "x\x1by", "x\x7fy"):
        with pytest.raises(pages.PageError, match="control character"):
            pages._q(bad)


def test_a_title_with_a_carriage_return_still_renders_one_line():
    meta = copy.deepcopy(META)
    meta["episode"]["hugo_title"] = "Episode 46\rtitle = \"x\""
    front, _ = _front(pages.render_episode_page(meta, "FULL46_abcd"))
    assert front["title"].startswith("Episode 46 title")


@pytest.mark.parametrize("slug", ["", "../x", "a b", "A", "a/b", None])
def test_guest_page_path_refuses_anything_but_lowercase_alphanumerics(slug):
    with pytest.raises(pages.PageError):
        pages.guest_page_path(slug)


@pytest.mark.parametrize("vid", ["short", 'x" injected = "1', "has space 11", "FULL46_abcd!"])
def test_episode_page_refuses_a_malformed_video_id(vid):
    with pytest.raises(pages.PageError, match="not a YouTube video id"):
        pages.render_episode_page(META, vid)
