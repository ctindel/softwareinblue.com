"""Per-platform limits (scripts/podcast_lib/platform_limits.py), checked before anything is posted.

Why: a clip Buffer or the platform would reject must be skipped for that platform before it is shared, and only that
platform: the other platforms still post. The numbers are the documented ones cited in the module; a test that
pins one of them is pinning what the docs said on 2026-12-10, so a change here should be a deliberate doc review.
"""
from __future__ import annotations


from scripts.podcast_lib import platform_limits as pl
from scripts.podcast_lib.clip_files import VideoInfo

VERTICAL = VideoInfo(1080, 1920, 60.0)
HORIZONTAL = VideoInfo(1920, 1080, 60.0)
MB = 1_000_000


def test_x_weights_latin_as_one_and_emoji_and_cjk_as_two():
    assert pl.weighted_length("a" * 280) == 280
    assert pl.weighted_length("é") == 1          # e-acute: inside the weight-1 range
    assert pl.weighted_length("\U0001F600") == 2      # an emoji counts 2
    assert pl.weighted_length("漢") == 2          # a CJK ideograph counts 2


def test_x_counts_each_url_as_23_however_long_it_is():
    """Why: X shortens every URL to 23 characters, so a long link must not push a post over 280 for nothing."""
    url = "https://softwareinblue.com/episodes/46/" + "x" * 200
    assert pl.weighted_length(f"see {url}") == 4 + 23
    assert pl.weighted_length(f"{url} {url}") == 23 + 1 + 23


def test_x_text_at_the_limit_passes_and_one_over_is_skipped():
    assert pl.text_reasons("x", "a" * 280) == []
    reasons = pl.text_reasons("x", "a" * 281)
    assert reasons == ["X text is 281 weighted characters; the limit is 280"]


def test_x_text_limit_is_weighted_not_counted_in_characters():
    """Why: 141 emoji are 282 weighted, over X's limit, even though they are only 141 characters."""
    assert pl.text_reasons("x", "\U0001F600" * 141) != []
    assert pl.text_reasons("x", "\U0001F600" * 140) == []


def test_instagram_caption_limit_is_2200():
    assert pl.text_reasons("instagram", "a" * 2200) == []
    assert pl.text_reasons("instagram", "a" * 2201) != []


def test_x_video_over_twenty_minutes_is_skipped_and_size_over_512mb_is_skipped():
    assert pl.media_reasons("x", VideoInfo(1080, 1920, 1200.0), 1) == []
    assert "over X's 1200 s limit" in pl.media_reasons("x", VideoInfo(1080, 1920, 1201.0), 1)[0]
    assert "byte limit" in pl.media_reasons("x", VERTICAL, 512 * MB + 1)[0]


def test_instagram_reel_needs_three_seconds_to_fifteen_minutes_and_300mb():
    assert pl.media_reasons("instagram", VERTICAL, 300 * MB) == []
    assert "under Instagram Reel's 3 s minimum" in pl.media_reasons("instagram", VideoInfo(1080, 1920, 2.0), 1)[0]
    assert "over Instagram Reel's 900 s limit" in pl.media_reasons("instagram", VideoInfo(1080, 1920, 901.0), 1)[0]
    assert "byte limit" in pl.media_reasons("instagram", VERTICAL, 300 * MB + 1)[0]


def test_instagram_accepts_horizontal_within_its_aspect_range():
    """Why: Instagram's documented aspect range is 0.01:1 to 10:1 (9:16 recommended), so a horizontal clip is allowed."""
    assert pl.media_reasons("instagram", HORIZONTAL, 1) == []


def test_facebook_reel_is_ninety_seconds_and_nine_by_sixteen():
    """Why: Facebook's reel spec table says 9 x 16 and 3 to 90 seconds; a horizontal clip is not a reel."""
    assert pl.media_reasons("facebook", VERTICAL, 1) == []
    assert "over Facebook Reel's 90 s limit" in pl.media_reasons("facebook", VideoInfo(1080, 1920, 91.0), 1)[0]
    assert "outside Facebook Reel's" in pl.media_reasons("facebook", HORIZONTAL, 1)[0]


def test_linkedin_video_is_three_seconds_to_thirty_minutes():
    assert pl.media_reasons("linkedin", HORIZONTAL, 5_000_000_000) == []
    assert "over LinkedIn's 1800 s limit" in pl.media_reasons("linkedin", VideoInfo(1920, 1080, 1801.0), 1)[0]


def test_a_platform_without_a_rule_has_no_media_reasons():
    assert pl.media_reasons("youtube", VideoInfo(1920, 1080, 10_000.0), 10**12) == []


def test_skip_reasons_combine_media_and_text_for_one_platform_only():
    long_clip = VideoInfo(1080, 1920, 1000.0)
    assert pl.skip_reasons("x", long_clip, 1, "short text") == []          # X takes 1000 s
    assert pl.skip_reasons("instagram", long_clip, 1, "short text") != []  # Instagram does not (over 900 s)
    assert pl.skip_reasons("linkedin", long_clip, 1, "short text") == []   # LinkedIn does


def test_a_bare_domain_counts_23_like_any_link_not_by_its_length():
    """Why: X shortens every link, a bare domain included (the footer's softwareinblue.com is one). Counting it by its
    18 characters let a 277-character post pass here and then X refused it at publish time (282 weighted)."""
    text = "a" * 258 + " softwareinblue.com"
    assert len(text) == 277
    assert pl.weighted_length(text) == 258 + 1 + 23
    assert pl.text_reasons("x", text) == ["X text is 282 weighted characters; the limit is 280"]
