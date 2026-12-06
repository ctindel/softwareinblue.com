"""Render the Hugo guest page and episode page from the metadata YAML.

Deterministic: same YAML in, same file out. Front matter shape follows
hugosite/content/guest/robertakang.md and hugosite/content/episode/episode45.md.
"""
from __future__ import annotations

import re
from typing import Any

BASE_TAGS = ["Cloud", "Technology", "Sales"]

_BOILERPLATE = """Episode #{n} of “Can I get that software in blue?”, a podcast by and for people engaged in technology sales. If you are in the technology presales, solution architecture, sales, support or professional services career paths then this show is for you!

Our website: https://softwareinblue.com

Twitter: https://twitter.com/softwareinblue

LinkedIn: https://www.linkedin.com/showcase/softwareinblue

Make sure to subscribe or follow us to get notified about our upcoming episodes:

Youtube: https://www.youtube.com/@softwareinblue

Apple Podcasts: https://podcasts.apple.com/us/podcast/can-i-get-that-software-in-blue/id1561899125

Spotify: https://open.spotify.com/show/25r9ckggqIv6rGU8ca0WP2"""


class PageError(Exception):
    """A value needed for the page is missing from the metadata YAML."""


def _q(value: Any) -> str:
    """TOML basic string. Line breaks and tabs become spaces; other control characters are refused."""
    s = re.sub(r"[\r\n\t]+", " ", str(value))
    if re.search(r"[\x00-\x1f\x7f]", s):
        raise PageError(f"control character in a front-matter value: {s[:40]!r}")
    s = s.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def _arr(values: list[Any]) -> str:
    return "[" + ", ".join(_q(v) for v in values) + "]"


def _need(d: dict[str, Any], key: str, where: str) -> Any:
    v = d.get(key)
    if v in (None, "", []):
        raise PageError(f"{where}.{key} is missing in the metadata YAML")
    return v


def guest_page_path(slug: str) -> str:
    if not re.fullmatch(r"[a-z0-9]+", slug or ""):
        raise PageError(f"guest slug {slug!r} must be lowercase letters and digits only")
    return f"hugosite/content/guest/{slug}.md"


def episode_page_path(number: int) -> str:
    return f"hugosite/content/episode/episode{number}.md"


def render_guest_page(meta: dict[str, Any]) -> str:
    ep = meta["episode"]
    g = ep.get("guest") or {}
    slug = _need(g, "slug", "episode.guest")
    photo = _need(g, "headshot_original", "episode.guest")
    handle = _need(g, "linkedin", "episode.guest").rstrip("/").rsplit("/", 1)[-1]
    lines = [
        "+++",
        f"Title = {_q(_need(g, 'full_name', 'episode.guest'))}",
        f"date = {_q(str(_need(ep, 'posting_date', 'episode')) + 'T00:00:00-00:00')}",
        f"Twitter = {_q((g.get('twitter_handle') or '').lstrip('@'))}",
        f"Website = {_q(g.get('website') or '')}",
        'Type = "guest"',
        'Facebook = ""',
        f"Linkedin = {_q(handle)}",
        'Pronouns = ""',
        'GitHub = ""',
        f"Thumbnail = {_q(photo.split('hugosite/static/', 1)[-1])}",
        'Pinterest = ""',
        'Instagram = ""',
        'YouTube = ""',
        "+++",
        _need(g, "bio", "episode.guest").strip(),
    ]
    return "\n".join(lines) + "\n"


def render_episode_page(meta: dict[str, Any], youtube_id: str) -> str:
    if not youtube_id:
        raise PageError("no YouTube video id yet; the episode page is written after the video is public")
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", youtube_id):
        raise PageError(f"{youtube_id!r} is not a YouTube video id (11 characters of A-Z a-z 0-9 _ -)")
    ep = meta["episode"]
    n = _need(ep, "number", "episode")
    long_desc = _need(ep, "long_description", "episode").strip()
    description = (ep.get("short_description") or long_desc.split("\n\n", 1)[0]).strip()
    tags = BASE_TAGS + [t for t in (ep.get("topics") or []) if t not in BASE_TAGS]
    front = [
        "+++",
        f"Description = {_q(description)}",
        f"aliases = {_arr([f'/{n}'])}",
        'author = "Chad"',
        f"date = {_q(str(_need(ep, 'posting_date', 'episode')) + 'T00:00:00-00:00')}",
        f"episode = {_q(n)}",
        f"episode_image = {_q(f'img/episode/Episode{int(n):02d}/w1/profilepic-instagram-320x320.png')}",
        'explicit = "no"',
        f"guests = {_arr([_need(ep.get('guest') or {}, 'slug', 'episode.guest')])}",
        'images = ["img/episode/default-social.jpg"]',
        "news_keywords = []",
        f"podcast_duration = {_q(_need(ep, 'duration', 'episode'))}",
        'podcast_file = ""',
        'podcast_bytes = ""',
        f"title = {_q(_need(ep, 'hugo_title', 'episode'))}",
        f"youtube = {_q(youtube_id)}",
        'categories = ["Cloud Technology"]',
        'series = ["Exploring the Cloud"]',
        f"tags = {_arr(tags)}",
        "+++",
    ]
    body = [long_desc, _BOILERPLATE.format(n=n)]
    links = ep.get("links_mentioned") or []
    if links:
        body.append("Links mentioned in the episode:")
        body.extend(str(u) for u in links)
    return "\n".join(front) + "\n" + "\n\n".join(body) + "\n"
