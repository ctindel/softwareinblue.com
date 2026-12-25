"""RSS parsing and the Podtrac-feed verification.

Chain being checked: Spotify publish -> Anchor RSS -> Amplify build
(curl + xsltproc with hugosite/anchor-podtrac-rss-transform.xsl) -> live
https://www.softwareinblue.com/anchor_podtrac_rss.xml. The XSL is an identity
copy except that it rewrites each enclosure URL to a dts.podtrac.com redirect,
so item count, guid and title must be identical on both sides.
"""
from __future__ import annotations

import re
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Collection, Mapping, Optional

ANCHOR_RSS_URL = "https://anchor.fm/s/554c0a2c/podcast/rss"
PODTRAC_RSS_URL = "https://www.softwareinblue.com/anchor_podtrac_rss.xml"
YOUTUBE_CHANNEL_FEED_URL = "https://www.youtube.com/feeds/videos.xml?channel_id=UC8qfPUKO_rPmtvuB4nV87rg"
PODTRAC_PREFIX = "https://dts.podtrac.com/redirect"

_ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
_ATOM = "{http://www.w3.org/2005/Atom}"
_YT = "{http://www.youtube.com/xml/schemas/2015}"
_PODCAST = "{https://podcastindex.org/namespace/1.0}"


_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")


class FeedError(Exception):
    """The document is not a parsable RSS feed."""


def valid_video_id(value: object) -> bool:
    return isinstance(value, str) and _VIDEO_ID.fullmatch(value) is not None


def video_id_from_url(url: str) -> Optional[str]:
    """Video id of a youtu.be/<id> or youtube.com/watch?v=<id> link, if it is a valid one."""
    u = urllib.parse.urlparse(url.strip())
    host = (u.hostname or "").lower().removeprefix("www.")
    if host == "youtu.be":
        vid = u.path.strip("/")
    elif host in ("youtube.com", "m.youtube.com"):
        vid = (urllib.parse.parse_qs(u.query).get("v") or [""])[0]
    else:
        return None
    return vid if valid_video_id(vid) else None


class BrokenLink(str, Enum):
    SPOTIFY_PUBLISH = "Spotify publish"
    ANCHOR_FEED = "Anchor feed"
    AMPLIFY_BUILD = "Amplify build"
    XSLTPROC = "xsltproc"


@dataclass(frozen=True)
class FeedItem:
    title: str
    guid: str
    enclosure_url: str
    episode: Optional[str]
    transcripts: tuple[str, ...] = ()  # urls of the item's <podcast:transcript> tags


@dataclass(frozen=True)
class Verification:
    ok: bool
    broken_link: Optional[BrokenLink]
    message: str


def parse_feed(xml_text: str) -> list[FeedItem]:
    # A feed never needs a DTD; refusing it closes entity-expansion tricks outright.
    if re.search(r"<!(DOCTYPE|ENTITY)", xml_text, re.I):
        raise FeedError("feed contains a DOCTYPE/ENTITY declaration; refusing to parse it")
    try:
        channel = ET.fromstring(xml_text).find("channel")
    except ET.ParseError as e:
        raise FeedError(f"not XML: {e}") from None
    if channel is None:
        raise FeedError("no <channel> element")
    items = []
    for it in channel.findall("item"):
        enc = it.find("enclosure")
        items.append(FeedItem(
            title=(it.findtext("title") or "").strip(),
            guid=(it.findtext("guid") or "").strip(),
            enclosure_url=enc.get("url", "") if enc is not None else "",
            episode=(it.findtext(_ITUNES + "episode") or "").strip() or None,
            transcripts=tuple(t.get("url", "") for t in it.findall(_PODCAST + "transcript")),
        ))
    return items


def find_episode(items: list[FeedItem], number: int, guest_name: Optional[str] = None, *,
                 exclude_guids: Optional[Collection[str]] = None) -> Optional[FeedItem]:
    """Match on <itunes:episode>; fall back to the guest name in the title.

    `exclude_guids` are the items that existed before the release (the baseline);
    they can never be "the new episode", so a returning guest's older numberless
    item does not satisfy the gate. The Hugo title is never used: Spotify titles
    are rewritten by hand.
    """
    skip = set(exclude_guids or ())
    cands = [it for it in items if it.guid not in skip]
    for it in cands:
        if it.episode == str(number):
            return it
    if guest_name:
        needle = guest_name.casefold()
        for it in cands:
            if it.episode is None and needle in it.title.casefold():
                return it
    return None


def _fail(link: BrokenLink, message: str) -> Verification:
    return Verification(False, link, f"{link.value}: {message}")


def verify_podtrac(
    *,
    anchor_xml: str,
    podtrac_xml: str,
    episode: int,
    baseline_count: int,
    guest_name: Optional[str] = None,
    spotify_published: bool = True,
    local_transform_xml: Optional[str] = None,
    build_started_at: Optional[datetime] = None,
    anchor_ready_at: Optional[datetime] = None,
    baseline_guids: Optional[Collection[str]] = None,
    expect_transcript_url: Optional[str] = None,
    expect_transcripts: Optional[Mapping[str, str]] = None,
) -> Verification:
    """Does the live Podtrac feed contain the new episode? If not, which link broke.

    `local_transform_xml` is the output of running the repo's XSL locally over
    `anchor_xml` (None = not run). It separates a transform fault from a build
    or serving fault.
    """
    expected = baseline_count + 1
    try:
        anchor = parse_feed(anchor_xml)
    except FeedError as e:
        return _fail(BrokenLink.ANCHOR_FEED, f"{ANCHOR_RSS_URL} is not a valid feed ({e})")
    a = find_episode(anchor, episode, guest_name, exclude_guids=baseline_guids)
    if a is None:
        if not spotify_published:
            return _fail(BrokenLink.SPOTIFY_PUBLISH, f"episode {episode} was never published to Spotify")
        return _fail(BrokenLink.ANCHOR_FEED,
                     f"episode {episode} is not in {ANCHOR_RSS_URL} although Spotify publish reported success")
    if len(anchor) != expected:
        return _fail(BrokenLink.ANCHOR_FEED,
                     f"expected {expected} items (baseline {baseline_count} + 1), found {len(anchor)}")

    local: Optional[list[FeedItem]] = None
    local_bad = False
    if local_transform_xml is not None:
        try:
            local = parse_feed(local_transform_xml)
        except FeedError:
            local_bad = True

    try:
        pod = parse_feed(podtrac_xml)
    except FeedError as e:
        if local_bad:
            return _fail(BrokenLink.XSLTPROC, f"the transform does not produce a valid feed ({e})")
        return _fail(BrokenLink.AMPLIFY_BUILD, f"{PODTRAC_RSS_URL} is not a valid feed ({e})")

    p = next((it for it in pod if it.guid == a.guid), None)
    if p is None:
        if local_bad or (local is not None and all(it.guid != a.guid for it in local)):
            return _fail(BrokenLink.XSLTPROC,
                         f"running the XSL locally over the Anchor feed drops episode {episode} ('{a.title}')")
        if build_started_at and anchor_ready_at and build_started_at < anchor_ready_at:
            return _fail(BrokenLink.AMPLIFY_BUILD,
                         f"the build started before the Anchor feed had episode {episode}; rebuild needed")
        return _fail(BrokenLink.AMPLIFY_BUILD,
                     f"live {PODTRAC_RSS_URL} is stale: episode {episode} ('{a.title}') is in the Anchor feed "
                     f"but not in the live file ({len(pod)} items); build artifact not served or CloudFront cache")
    if len(pod) != expected:
        if local is not None and len(local) != expected:
            return _fail(BrokenLink.XSLTPROC, f"transform yields {len(local)} items, expected {expected}")
        return _fail(BrokenLink.AMPLIFY_BUILD,
                     f"live Podtrac feed has {len(pod)} items, expected {expected} (baseline {baseline_count} + 1)")
    if p.title != a.title:
        return _fail(BrokenLink.XSLTPROC, f"title differs: Anchor '{a.title}' vs Podtrac '{p.title}'")
    tail = a.enclosure_url.split("://", 1)[-1]
    if not p.enclosure_url.startswith(PODTRAC_PREFIX) or not p.enclosure_url.endswith("/" + tail):
        return _fail(BrokenLink.XSLTPROC,
                     f"enclosure of episode {episode} is not a dts.podtrac.com redirect to the Anchor file: "
                     f"{p.enclosure_url}")
    if expect_transcript_url and expect_transcript_url not in p.transcripts:
        have = ", ".join(p.transcripts) or "none"
        if local is not None and all(expect_transcript_url not in it.transcripts for it in local if it.guid == a.guid):
            return _fail(BrokenLink.XSLTPROC,
                         f"the transform adds no podcast:transcript {expect_transcript_url} to episode {episode} "
                         f"(manifest not committed or guid mismatch)")
        return _fail(BrokenLink.AMPLIFY_BUILD,
                     f"live Podtrac feed has no podcast:transcript {expect_transcript_url} on episode {episode} "
                     f"(found: {have}); build artifact stale or CloudFront cache")
    missing = [(g, u) for g, u in sorted((expect_transcripts or {}).items())
               if not any(it.guid == g and u in it.transcripts for it in pod)]
    if missing:  # a malformed manifest at build time ships a valid feed with the earlier tags gone
        names = ", ".join(f"{g} ({u})" for g, u in missing)
        if local is not None and any(it.guid == g and u in it.transcripts for it in local for g, u in missing):
            return _fail(BrokenLink.AMPLIFY_BUILD,
                         f"live Podtrac feed lacks the podcast:transcript tag for {len(missing)} listed episode(s): "
                         f"{names}; build artifact stale or CloudFront cache")
        return _fail(BrokenLink.XSLTPROC,
                     f"the feed is missing the podcast:transcript tag for {len(missing)} episode(s) listed in "
                     f"transcripts.xml: {names}; check the manifest is well-formed XML and the guids match")
    return Verification(True, None,
                        f"live Podtrac feed has episode {episode} ('{p.title}'), {len(pod)} items, Podtrac enclosure")


def find_youtube_video(feed_xml: str, title: str) -> Optional[str]:
    """Video id of the public video with exactly this title (whitespace-insensitive)."""
    if re.search(r"<!(DOCTYPE|ENTITY)", feed_xml, re.I):
        return None
    try:
        root = ET.fromstring(feed_xml)
    except ET.ParseError:
        return None
    want = " ".join(title.split())
    for entry in root.findall(_ATOM + "entry"):
        if " ".join((entry.findtext(_ATOM + "title") or "").split()) == want:
            vid = entry.findtext(_YT + "videoId")
            return vid if valid_video_id(vid) else None
    return None
