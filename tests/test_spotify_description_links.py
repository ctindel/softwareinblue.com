"""Spotify's description uses the same episode.links_mentioned as the YouTube description.

Why: labeled entries ('Televerde: https://televerde.com', the Ep30/38/41/44 style) must not become a link whose
href is the whole 'Label: URL' text.
"""
from __future__ import annotations

from scripts.podcast_lib import spotify_browser


def html(links):
    return spotify_browser._episode_description_html({"episode": {"long_description": "Hook?\n\nBio.", "links_mentioned": links}})


def test_labeled_link_keeps_its_label_and_links_only_the_url():
    out = html(["Televerde: https://televerde.com"])
    assert '<li>Televerde: <a href="https://televerde.com">https://televerde.com</a></li>' in out


def test_bare_link_is_unchanged():
    assert '<li><a href="https://a.example/x">https://a.example/x</a></li>' in html(["https://a.example/x"])


def test_no_links_adds_no_links_section():
    assert "Links mentioned" not in html([])


def test_youtube_links_mentioned_feed_the_spotify_description_too():
    """F-4: one links list for both platforms; the youtube block wins as it does for the YouTube description."""
    out = spotify_browser._episode_description_html({
        "episode": {"long_description": "Hook?\n\nBio.", "links_mentioned": ["Old: https://old.example"]},
        "youtube": {"links_mentioned": ["Televerde: https://televerde.com"]}})
    assert "https://televerde.com" in out and "old.example" not in out


def test_a_long_spotify_description_is_warned_about_before_the_limit():
    short = spotify_browser._description_warning("<p>" + "a" * 3000 + "</p>")
    assert short is None
    msg = spotify_browser._description_warning("<p>" + "a" * 4001 + "</p>")
    assert msg and "4001" in msg and "4000" in msg


def test_the_spotify_threshold_is_exactly_4000_visible_characters():
    """F-20."""
    assert spotify_browser._description_warning("<p>" + "a" * 4000 + "</p>") is None
    assert spotify_browser._description_warning("<p>" + "a" * 4001 + "</p>")


def test_the_spotify_warning_counts_visible_characters_not_html_entities():
    """F-25: '&' is stored as '&amp;' in the HTML but is one visible character."""
    escaped = spotify_browser._html_escape("&" * 3000)  # 15000 characters of markup, 3000 visible
    assert escaped.count("&amp;") == 3000
    assert spotify_browser._description_warning("<p>" + escaped + "</p>") is None
    assert spotify_browser._description_warning("<p>" + spotify_browser._html_escape("<" * 4001) + "</p>")


def test_upload_episode_prints_the_warning_before_it_touches_the_browser(monkeypatch, capsys):
    """F-18: the wiring in upload_episode, not only the helper."""
    meta = {"episode": {"hugo_title": "T", "long_description": "Hook?\n\n" + "a" * 4100}}

    class Stop(Exception):
        pass

    def stop(*a, **k):
        raise Stop
    monkeypatch.setattr(spotify_browser, "ensure_session", lambda: None)
    monkeypatch.setattr(spotify_browser, "_load_metadata", lambda n: meta)
    monkeypatch.setattr(spotify_browser, "open_url", stop)
    import pathlib
    try:
        spotify_browser.upload_episode(46, pathlib.Path("/nonexistent.mp4"))
    except Stop:
        pass
    err = capsys.readouterr().err
    assert "[spotify] WARNING" in err and "4000" in err
