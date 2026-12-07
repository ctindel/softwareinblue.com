"""A Spotify upload carries the same description as YouTube, as HTML paragraphs with links, at most 4000 characters.

Why: Spotify used to get its own shorter text (no boilerplate, no social block), so the two platforms differed.
"""
from __future__ import annotations

import html as html_lib
import pathlib
import re

import pytest

from scripts.podcast_lib import spotify_browser, spotify_cloak_upload as up, youtube_description

META = {"episode": {"number": 46, "long_description": "Hook?\n\nBio & <more> \"quoted\".",
                    "links_mentioned": ["Televerde: https://televerde.com"]}}


def visible(html: str) -> str:
    paragraphs = re.findall(r"<p>(.*?)</p>", html, re.S)
    assert "".join(f"<p>{p}</p>" for p in paragraphs) == html  # paragraphs and nothing else
    return "\n\n".join(html_lib.unescape(re.sub(r"<[^>]+>", "", p.replace("<br>", "\n"))) for p in paragraphs)


def test_spotify_text_is_the_youtube_description():
    out = up.build_description(META)
    assert visible(out) == youtube_description.render(META, target="youtube").text
    assert "Episode #46 of" in out and "Our website:" in out


def test_urls_are_links_and_text_is_escaped():
    out = up.build_description(META)
    assert '<p>Televerde: <a href="https://televerde.com">https://televerde.com</a></p>' in out
    assert 'Bio &amp; &lt;more&gt; "quoted".' in out


def test_youtube_links_mentioned_win_as_they_do_on_youtube():
    meta = {"episode": META["episode"], "youtube": {"links_mentioned": ["New: https://new.example"]}}
    out = up.build_description(meta)
    assert "https://new.example" in out and "televerde.com" not in out


@pytest.mark.parametrize("text,want", [
    ("See https://a.example/x.", 'See <a href="https://a.example/x">https://a.example/x</a>.'),
    ("(https://a.example/?a=1&b=2)",
     '(<a href="https://a.example/?a=1&amp;b=2">https://a.example/?a=1&amp;b=2</a>)'),
    ("https://en.wikipedia.org/wiki/A_(b)",
     '<a href="https://en.wikipedia.org/wiki/A_(b)">https://en.wikipedia.org/wiki/A_(b)</a>'),
    ("one\ntwo", "one<br>two"),
])
def test_conversion_details(text, want):
    assert youtube_description.to_spotify_html(text) == f"<p>{want}</p>"


def test_the_limit_is_exactly_4000_visible_characters_entities_counting_once():
    for ch in ("a", "&", "<"):
        assert youtube_description.spotify_problem(youtube_description.to_spotify_html(ch * 4000)) is None
        msg = youtube_description.spotify_problem(youtube_description.to_spotify_html(ch * 4001))
        assert msg and "4001" in msg and "4000" in msg


def test_a_missing_guest_bio_is_an_error_not_an_empty_description():
    with pytest.raises(youtube_description.DescriptionError, match="guest_bio"):
        up.build_description({"episode": {"number": 46}})


def test_the_old_agent_browser_uploader_uses_the_same_text_and_refuses_when_too_long(monkeypatch):
    meta = {"episode": {"number": 46, "hugo_title": "T", "long_description": "Hook?\n\n" + "a" * 4100}}

    def boom(*a, **k):
        raise AssertionError("the browser must not be touched")
    monkeypatch.setattr(spotify_browser, "ensure_session", lambda: None)
    monkeypatch.setattr(spotify_browser, "_load_metadata", lambda n: meta)
    monkeypatch.setattr(spotify_browser, "open_url", boom)
    with pytest.raises(RuntimeError, match="4000"):
        spotify_browser.upload_episode(46, pathlib.Path("/nonexistent.mp4"))
    assert not hasattr(spotify_browser, "_episode_description_html")
