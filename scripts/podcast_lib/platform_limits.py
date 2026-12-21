"""Per-platform limits, checked before anything is posted.

A clip that breaks one platform's limit is skipped for that platform only (skip_reasons); the other platforms still
post. Every number below cites the official page it came from. A limit that could not be confirmed in the docs is
NOT enforced: it is listed in UNVERIFIED so the gap stays visible. Docs read 2026-12-10.

Per-platform keys: linkedin_page and linkedin_profile are both checked against the "linkedin" rules and limits.

X (Twitter), default (non-Premium) account, tweet_video:
  https://docs.x.com/x-api/media/introduction  (20 minutes, 512 MB; Premium 6 hours, 16 GB)
  https://docs.x.com/resources/fundamentals/counting-characters  (280 weighted; URL 23; emoji and CJK 2)
  https://raw.githubusercontent.com/twitter/twitter-text/master/config/v3.json  (weight ranges used below)
Instagram Reels, Graph API ig-user media:
  https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media
  (3 s to 15 min; 300 MB; aspect 0.01:1 to 10:1, 9:16 recommended; caption 2200 characters)
Facebook Reels:
  https://developers.facebook.com/docs/video-api/guides/reels-publishing
  (3 to 90 s; mp4; spec table says aspect 9 x 16; error 1363040 says 16x9 to 9x16 is accepted)
LinkedIn video (Videos API):
  https://learn.microsoft.com/linkedin/marketing/community-management/shares/videos-api
  (3 seconds to 30 minutes; maximum 5 GB)
YouTube Shorts: https://support.google.com/youtube/answer/10059070 (up to 3 minutes, vertical). The Shorts rule lives in
  clip_files.youtube_kind, which falls back to a regular video rather than skipping, so it is not repeated here.

UNVERIFIED (not enforced): X video aspect ratio; Facebook file size; LinkedIn aspect ratio; Facebook text length.

ENFORCED BUT NOT RE-CONFIRMED (open, for the owner to check): the X video maximum of 20 minutes is what the cited page
states for the default account; it was not re-read offline, and a 140 s figure reported for non-Premium accounts was
not checked against any source. The X video minimum of 0.5 s has no source cited; it is kept as it was.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from scripts.podcast_lib.clip_files import VideoInfo

# ---- X text: twitter-text v3 weights (weight 1 inside these code point ranges, 2 elsewhere) ----
X_TEXT_MAX_WEIGHTED = 280
X_URL_WEIGHT = 23
X_WEIGHT_ONE_RANGES = ((0, 4351), (8192, 8205), (8208, 8223), (8242, 8247))
# A link: a scheme URL, or a bare dotted domain with a letter tail (X counts those as links too). Over-matching is the
# safe side here: a token counted as a link is 23, the most it can be, so the check never lets a long post through.
_URL_RE = re.compile(r"https?://\S+|(?<![\w@.-])(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?![\w-])(?:/\S*)?")

# ---- Instagram caption (characters; counted as UTF-16 units here, which is never fewer than characters) ----
INSTAGRAM_CAPTION_MAX = 2200
# ---- LinkedIn post text (UTF-16 units, as buffer_client counts it): the same limit buffer_client enforces. ----
LINKEDIN_TEXT_MAX = 3000
# ---- Instagram feed image (announcements): width / height inclusive. Source: the ig-user media page above,
# 'Image Specifications: aspect ratio must be within a 4:5 to 1.91:1 range', JPEG, 8 MB maximum.
INSTAGRAM_IMAGE_ASPECT = (0.8, 1.91)


@dataclass(frozen=True)
class VideoRule:
    name: str
    min_s: float
    max_s: float
    max_bytes: Optional[int]                 # None: not verified, not enforced
    aspect: Optional[tuple[float, float]]    # width / height, inclusive; None: not verified, not enforced


RULES: dict[str, VideoRule] = {
    # X: 20 min is the cited default-account figure, not re-confirmed offline; the 0.5 s minimum has no cited source.
    "x": VideoRule("X", 0.5, 20 * 60, 512_000_000, None),
    "instagram": VideoRule("Instagram Reel", 3, 15 * 60, 300_000_000, (0.01, 10.0)),
    "facebook": VideoRule("Facebook Reel", 3, 90, None, (9 / 16 - 0.01, 9 / 16 + 0.01)),
    "linkedin": VideoRule("LinkedIn", 3, 30 * 60, 5_000_000_000, None),
}

# Channels with no table here by design (test_review_round_p44.py::test_c6_*): YouTube Shorts are decided in clip_files.
NO_RULE_CHANNELS = frozenset({"youtube"})


def _rule_key(channel_key: str) -> str:
    """linkedin_page and linkedin_profile share the LinkedIn rules."""
    return "linkedin" if channel_key.startswith("linkedin") else channel_key


def weighted_length(text: str) -> int:
    """X's weighted length: each URL counts 23, each code point counts 1 or 2 by the v3 ranges."""
    total = 0
    pos = 0
    for m in _URL_RE.finditer(text):
        total += _weigh(text[pos:m.start()]) + X_URL_WEIGHT
        pos = m.end()
    return total + _weigh(text[pos:])


def _weigh(segment: str) -> int:
    return sum(1 if any(lo <= ord(c) <= hi for lo, hi in X_WEIGHT_ONE_RANGES) else 2 for c in segment)


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def media_reasons(channel_key: str, info: VideoInfo, size_bytes: int) -> list[str]:
    """Why this clip cannot go to this platform, by its length, size and shape. Empty means it can."""
    rule = RULES.get(_rule_key(channel_key))
    if rule is None:
        if channel_key in NO_RULE_CHANNELS:
            return []
        return [f"no platform limits are defined for channel {channel_key!r}; refusing it rather than posting unchecked"]
    reasons: list[str] = []
    if info.duration_s < rule.min_s:
        reasons.append(f"{info.duration_s:.1f} s is under {rule.name}'s {rule.min_s:g} s minimum")
    if info.duration_s > rule.max_s:
        reasons.append(f"{info.duration_s:.0f} s is over {rule.name}'s {rule.max_s:.0f} s limit")
    if rule.max_bytes is not None and size_bytes > rule.max_bytes:
        reasons.append(f"{size_bytes} bytes is over {rule.name}'s {rule.max_bytes} byte limit")
    if rule.aspect is not None:
        ratio = info.width / info.height
        lo, hi = rule.aspect
        if not lo <= ratio <= hi:
            reasons.append(f"{info.width}x{info.height} (aspect {ratio:.3f}) is outside {rule.name}'s "
                           f"{lo:.3f} to {hi:.3f} range")
    return reasons


def text_reasons(channel_key: str, text: str) -> list[str]:
    """Why this text is too long for this platform. Empty means it fits (or the platform has no verified limit)."""
    if channel_key == "x":
        n = weighted_length(text)
        if n > X_TEXT_MAX_WEIGHTED:
            return [f"X text is {n} weighted characters; the limit is {X_TEXT_MAX_WEIGHTED}"]
    if channel_key == "instagram":
        n = _utf16_len(text)
        if n > INSTAGRAM_CAPTION_MAX:
            return [f"Instagram caption is {n} characters; the limit is {INSTAGRAM_CAPTION_MAX}"]
    if _rule_key(channel_key) == "linkedin":
        n = _utf16_len(text)
        if n > LINKEDIN_TEXT_MAX:
            return [f"LinkedIn text is {n} UTF-16 units; the limit is {LINKEDIN_TEXT_MAX}"]
    return []


def skip_reasons(channel_key: str, info: VideoInfo, size_bytes: int, text: str) -> list[str]:
    """Everything that makes one clip variant unpostable on one platform. Empty means post it."""
    return media_reasons(channel_key, info, size_bytes) + text_reasons(channel_key, text)
