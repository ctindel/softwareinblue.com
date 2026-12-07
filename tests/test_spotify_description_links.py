"""Spotify's description uses the same episode.links_mentioned as the YouTube description.

Why: labelled entries ('Televerde: https://televerde.com', the Ep30/38/41/44 style) must not become a link whose
href is the whole 'Label: URL' text.
"""
from __future__ import annotations

from scripts.podcast_lib import spotify_browser


def html(links):
    return spotify_browser._episode_description_html({"episode": {"long_description": "Hook?\n\nBio.", "links_mentioned": links}})


def test_labelled_link_keeps_its_label_and_links_only_the_url():
    out = html(["Televerde: https://televerde.com"])
    assert '<li>Televerde: <a href="https://televerde.com">https://televerde.com</a></li>' in out


def test_bare_link_is_unchanged():
    assert '<li><a href="https://a.example/x">https://a.example/x</a></li>' in html(["https://a.example/x"])


def test_no_links_adds_no_links_section():
    assert "Links mentioned" not in html([])
