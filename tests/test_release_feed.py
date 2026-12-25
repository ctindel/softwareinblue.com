from __future__ import annotations

import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest

from scripts.podcast_lib.release import feed
from scripts.podcast_lib.release.feed import BrokenLink, verify_podtrac
from tests.release_fakes import T0, anchor_items, podtrac, rss

BASE = 47
XSL = Path(__file__).resolve().parent.parent / "hugosite" / "anchor-podtrac-rss-transform.xsl"


def _verify(anchor, pod, **kw):
    kw.setdefault("spotify_published", True)
    return verify_podtrac(anchor_xml=rss(anchor), podtrac_xml=rss(pod), episode=46,
                          baseline_count=BASE, guest_name="Jenny White", **kw)


def test_parse_reads_title_guid_enclosure_and_episode_number():
    items = feed.parse_feed(rss(anchor_items(2, newest=46)))
    assert len(items) == 3
    assert items[0].episode == "46" and items[0].guid == "guid-46"
    assert items[0].enclosure_url.startswith("https://anchor.fm/")


def test_malformed_feed_raises_feed_error():
    with pytest.raises(feed.FeedError):
        feed.parse_feed("<html>502 Bad Gateway")


def test_episode_is_matched_by_itunes_episode_not_by_hugo_title():
    """Spotify titles are rewritten; the Hugo title never appears in the feed."""
    items = feed.parse_feed(rss(anchor_items(3, newest=46)))
    assert feed.find_episode(items, 46).guid == "guid-46"
    assert feed.find_episode(items, 99) is None


def test_episode_without_number_tag_is_matched_by_guest_name():
    its = anchor_items(3, newest=46)
    del its[0]["episode"]
    items = feed.parse_feed(rss(its))
    assert feed.find_episode(items, 46) is None
    assert feed.find_episode(items, 46, guest_name="jenny white").guid == "guid-46"


def test_ok_when_count_is_baseline_plus_one_title_matches_and_enclosure_is_podtrac():
    a = anchor_items(BASE, newest=46)
    v = _verify(a, podtrac(a))
    assert v.ok and v.broken_link is None


def test_spotify_publish_named_when_episode_absent_and_publish_not_done():
    a = anchor_items(BASE)
    v = _verify(a, podtrac(a), spotify_published=False)
    assert not v.ok and v.broken_link is BrokenLink.SPOTIFY_PUBLISH


def test_anchor_feed_named_when_publish_done_but_feed_lacks_episode():
    a = anchor_items(BASE)
    v = _verify(a, podtrac(a))
    assert v.broken_link is BrokenLink.ANCHOR_FEED


def test_anchor_feed_named_when_item_count_is_not_baseline_plus_one():
    """Episode present but an old item vanished: the feed itself is wrong."""
    a = anchor_items(BASE - 1, newest=46)
    v = _verify(a, podtrac(a))
    assert v.broken_link is BrokenLink.ANCHOR_FEED and "48" in v.message and "47" in v.message


def test_unparsable_anchor_feed_is_an_anchor_fault():
    v = verify_podtrac(anchor_xml="<oops", podtrac_xml=rss([]), episode=46, baseline_count=BASE)
    assert v.broken_link is BrokenLink.ANCHOR_FEED


def test_amplify_named_when_build_ran_before_anchor_had_the_episode():
    a = anchor_items(BASE, newest=46)
    v = _verify(a, podtrac(anchor_items(BASE)),
                build_started_at=T0, anchor_ready_at=T0 + timedelta(minutes=1))
    assert v.broken_link is BrokenLink.AMPLIFY_BUILD and "before" in v.message


def test_amplify_named_when_local_transform_is_fine_but_live_file_is_stale():
    a = anchor_items(BASE, newest=46)
    v = _verify(a, podtrac(anchor_items(BASE)), local_transform_xml=rss(podtrac(a)),
                build_started_at=T0 + timedelta(minutes=5), anchor_ready_at=T0)
    assert v.broken_link is BrokenLink.AMPLIFY_BUILD and "stale" in v.message


def test_xsltproc_named_when_the_local_transform_also_drops_the_episode():
    a = anchor_items(BASE, newest=46)
    stale = rss(podtrac(anchor_items(BASE)))
    v = _verify(a, podtrac(anchor_items(BASE)), local_transform_xml=stale)
    assert v.broken_link is BrokenLink.XSLTPROC


def test_xsltproc_named_when_title_differs_for_the_same_guid():
    a = anchor_items(BASE, newest=46)
    p = podtrac(a)
    p[0] = {**p[0], "title": "Something else"}
    assert _verify(a, p).broken_link is BrokenLink.XSLTPROC


def test_xsltproc_named_when_enclosure_is_not_a_podtrac_redirect():
    """Apple would still play it, but downloads would bypass Podtrac measurement."""
    a = anchor_items(BASE, newest=46)
    p = podtrac(a)
    p[0] = {**p[0], "url": a[0]["url"]}
    v = _verify(a, p)
    assert v.broken_link is BrokenLink.XSLTPROC and "dts.podtrac.com" in v.message


def test_xsltproc_named_when_podtrac_redirect_points_at_a_different_file():
    a = anchor_items(BASE, newest=46)
    p = podtrac(a)
    p[0] = {**p[0], "url": "https://dts.podtrac.com/redirect.m4a/anchor.fm/other.mp3"}
    assert _verify(a, p).broken_link is BrokenLink.XSLTPROC


def test_podtrac_count_mismatch_is_amplify_unless_local_transform_reproduces_it():
    a = anchor_items(BASE, newest=46)
    short = podtrac(a)[:-1]
    assert _verify(a, short).broken_link is BrokenLink.AMPLIFY_BUILD
    assert _verify(a, short, local_transform_xml=rss(short)).broken_link is BrokenLink.XSLTPROC


def test_unparsable_live_podtrac_file():
    a = anchor_items(BASE, newest=46)
    v = verify_podtrac(anchor_xml=rss(a), podtrac_xml="<html>404", episode=46, baseline_count=BASE)
    assert v.broken_link is BrokenLink.AMPLIFY_BUILD
    v = verify_podtrac(anchor_xml=rss(a), podtrac_xml="<html>404", episode=46, baseline_count=BASE,
                       local_transform_xml="")
    assert v.broken_link is BrokenLink.XSLTPROC


@pytest.mark.skipif(shutil.which("xsltproc") is None, reason="xsltproc not installed")
@pytest.mark.real_process
def test_verification_accepts_the_output_of_the_real_xsl(tmp_path):
    """Guards the checker against drifting from hugosite/anchor-podtrac-rss-transform.xsl."""
    a = anchor_items(BASE, newest=46)
    src = tmp_path / "anchor.xml"
    src.write_text(rss(a))
    out = subprocess.run(["xsltproc", str(XSL), str(src)], capture_output=True, text=True, check=True)
    v = verify_podtrac(anchor_xml=rss(a), podtrac_xml=out.stdout, episode=46, baseline_count=BASE)
    assert v.ok, v.message


YT = """<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">
<entry><yt:videoId>CLIP1_abcdef</yt:videoId><title>Episode 46 | Clip 1 | Jenny White | CRO at Televerde</title></entry>
<entry><yt:videoId>FULL46_abcd</yt:videoId><title>Episode 46 |  Jenny White | CRO at Televerde</title></entry>
</feed>"""


def test_youtube_id_found_by_exact_title_ignoring_clips_and_whitespace():
    assert feed.find_youtube_video(YT, "Episode 46 | Jenny White | CRO at Televerde") == "FULL46_abcd"
    assert feed.find_youtube_video(YT, "Episode 47 | Someone") is None
    assert feed.find_youtube_video("<html>", "x") is None


def test_feeds_with_a_doctype_or_entities_are_refused_outright():
    evil = '<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY a "aaaa">]><rss><channel><item><title>&a;</title></item></channel></rss>'
    with pytest.raises(feed.FeedError, match="DOCTYPE"):
        feed.parse_feed(evil)
    assert feed.find_youtube_video(evil, "x") is None


def test_baseline_items_can_never_be_the_new_episode():
    items = [feed.FeedItem("Old chat with Jenny White", "g-old", "", None),
             feed.FeedItem("Selling to Humans, Jenny White", "g-new", "", None)]
    assert feed.find_episode(items, 46, "Jenny White").guid == "g-old"                    # legacy behaviour
    assert feed.find_episode(items, 46, "Jenny White", exclude_guids={"g-old"}).guid == "g-new"
    assert feed.find_episode(items, 46, "Jenny White", exclude_guids={"g-old", "g-new"}) is None


def test_video_ids_are_exactly_eleven_url_safe_characters():
    assert feed.valid_video_id("dQw4w9WgXcQ") and feed.valid_video_id("a-_B1234567")
    for bad in ("short", "dQw4w9WgXcQ1", "dQw4w9WgXc!", "", None, 12345678901):
        assert not feed.valid_video_id(bad)


def test_video_id_is_parsed_from_real_urls_only():
    assert feed.video_id_from_url("https://youtu.be/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert feed.video_id_from_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=5s") == "dQw4w9WgXcQ"
    assert feed.video_id_from_url("https://evil.example/watch?v=dQw4w9WgXcQ") is None
    assert feed.video_id_from_url("https://www.youtube.com/watch?v=bad") is None
    assert feed.video_id_from_url("") is None


def test_the_feed_parser_skips_a_channel_entry_with_a_malformed_video_id():
    bad = YT.replace("FULL46_abcd", "bad id!")
    assert feed.find_youtube_video(bad, "Episode 46 | Jenny White | CRO at Televerde") is None


# ---- transcript tag in the Podtrac feed ---------------------------------------------------------

TR_URL = "https://www.softwareinblue.com/transcripts/episode46.vtt"


def _with_tag(items, url=TR_URL):
    return [{**it, "transcript": url} if it["guid"] == "guid-46" else it for it in items]


def test_parse_reads_the_transcript_urls_of_an_item():
    items = feed.parse_feed(rss(_with_tag(anchor_items(2, newest=46))))
    assert items[0].transcripts == (TR_URL,) and items[1].transcripts == ()


def test_verification_requires_the_expected_transcript_tag_on_the_new_episode():
    a = anchor_items(BASE, newest=46)
    ok = _verify(a, _with_tag(podtrac(a)), expect_transcript_url=TR_URL)
    assert ok.ok, ok.message
    missing = _verify(a, podtrac(a), expect_transcript_url=TR_URL)
    assert not missing.ok and "transcript" in missing.message
    wrong = _verify(a, _with_tag(podtrac(a), "https://elsewhere/x.vtt"), expect_transcript_url=TR_URL)
    assert not wrong.ok


def test_a_missing_tag_is_blamed_on_the_build_when_the_local_transform_has_it_and_on_xsltproc_when_not():
    a = anchor_items(BASE, newest=46)
    local_has = rss(_with_tag(podtrac(a)))
    v = _verify(a, podtrac(a), expect_transcript_url=TR_URL, local_transform_xml=local_has)
    assert v.broken_link is BrokenLink.AMPLIFY_BUILD
    v = _verify(a, podtrac(a), expect_transcript_url=TR_URL, local_transform_xml=rss(podtrac(a)))
    assert v.broken_link is BrokenLink.XSLTPROC


def test_without_an_expected_transcript_the_check_is_unchanged():
    a = anchor_items(BASE, newest=46)
    assert _verify(a, podtrac(a)).ok


def test_verification_requires_every_listed_transcript_not_only_the_new_episode():
    """Why: if transcripts.xml is malformed at build time the feed is still valid but all earlier tags vanish (S2)."""
    a = anchor_items(BASE, newest=46)
    old = "https://www.softwareinblue.com/transcripts/episode1003.vtt"
    expect = {"guid-46": TR_URL, "guid-old-3": old}
    only_new = _verify(a, _with_tag(podtrac(a)), expect_transcripts=expect)
    assert not only_new.ok and "guid-old-3" in only_new.message and old in only_new.message
    both = [{**it, "transcript": old} if it["guid"] == "guid-old-3" else it for it in _with_tag(podtrac(a))]
    assert _verify(a, both, expect_transcripts=expect).ok
    assert _verify(a, podtrac(a), expect_transcripts={}).ok
