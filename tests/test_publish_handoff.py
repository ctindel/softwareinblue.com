"""The DRAFT READY block (scripts/podcast_lib/publish_handoff.py): pure, deterministic, built from the resolved settings.

Why: the owner must click Publish (or Schedule or Save) in Studio, and must not have to hunt for the link or guess
what to check. The block is the instruction; these tests pin what it says for each kind of episode.
"""
from __future__ import annotations

import pytest

from scripts.podcast_lib.episode_schema import load_defaults, youtube_settings
from scripts.podcast_lib.publish_handoff import publish_handoff

ID = "JlMeidrCi0s"
CHANNEL = "UC8qfPUKO_rPmtvuB4nV87rg"


def _meta(youtube=None, number="46", title="Episode 46 | Jenny White", recorded_on=None):
    return {
        "episode": {"number": number, "hugo_title": title, "long_description": "Word one.\n\nWord two.",
                    "topics": ["sales"], "recorded_on": recorded_on},
        "youtube": dict(youtube or {}),
    }


def _block(youtube=None, *, video_id=ID, visibility="private", channel=CHANNEL, **kw) -> str:
    meta = _meta(youtube, **kw)
    return publish_handoff(meta, video_id, visibility, settings=youtube_settings(meta, defaults=load_defaults()),
                           channel=channel)


def test_a_public_now_draft_says_publish_and_warns_that_it_goes_live():
    """Why: 'Publish' with a public target goes live at once. The owner must see that before the click."""
    text = _block({"visibility": "public"})
    assert text.startswith("DRAFT READY FOR YOUR CLICK")
    assert f"https://studio.youtube.com/video/{ID}/edit" in text
    assert f"https://studio.youtube.com/channel/{CHANNEL}/videos/upload" in text
    assert "Final button: Publish" in text
    assert "WARNING: public goes live as soon as you press Publish" in text
    assert "Schedule" not in text.split("Final button:")[1].splitlines()[0]


def test_a_scheduled_draft_says_schedule_and_shows_the_new_york_time_dst_safe():
    """Why: the time the owner sees must be the one the schedule means, in the show's zone, in summer and in winter."""
    winter = _block({"visibility": "public", "publish_at": "2031-01-02T07:00:00-05:00"})
    assert "Final button: Schedule" in winter and "2031-01-02 07:00 EST" in winter
    summer = _block({"visibility": "public", "publish_at": "2031-07-04T10:00:00-04:00"})
    assert "2031-07-04 10:00 EDT" in summer
    utc = _block({"visibility": "public", "publish_at": "2031-07-04T14:00:00+00:00"})
    assert "2031-07-04 10:00 EDT" in utc  # the same instant, converted
    assert "WARNING: public goes live as soon as you press Publish" not in summer


def test_a_naive_publish_time_is_read_as_new_york():
    text = _block({"visibility": "public", "publish_at": "2031-01-02T07:00:00"})
    assert "2031-01-02 07:00 EST" in text


def test_a_private_draft_says_save_and_never_warns_about_going_live():
    text = _block({"visibility": "private"}, visibility="private")
    assert "Final button: Save" in text
    assert "goes live" not in text
    assert "Studio state now: private" in text


def test_an_unknown_or_invalid_video_id_omits_every_studio_link_to_the_video():
    """Why: the id is pasted into a URL. A value that is not an 11-character Studio id must never reach one."""
    for bad in [None, "", "short", "../../evil1", "AAAAAAAAAAA/x", "A" * 12]:
        text = _block({"visibility": "public"}, video_id=bad)
        assert "/video/" not in text and "youtu.be" not in text, bad
        assert "Video id: unknown" in text


def test_the_checklist_shows_the_non_default_settings_it_was_given():
    """Why: the owner checks what the metadata says, so each non-default value must appear as the value, not a default."""
    text = _block({"visibility": "public", "comments": "on", "made_for_kids": True, "tags": ["sales", "podcast"],
                   "age_restricted": True, "paid_promotion": True, "altered_content": True,
                   "allow_embedding": False, "notify_subscribers": False, "license": "creative_commons",
                   "language": "fr", "category": "Education"})
    assert "Comments: on" in text
    assert "Audience: made for kids" in text
    assert "Tags: sales, podcast" in text and "type them by hand" in text
    assert "Age restriction: on" in text
    assert "Paid promotion: on" in text and "AI disclosure (altered content): on" in text
    assert "License: creative_commons; embedding: off; notify subscribers: off" in text
    assert "Language: fr; Category: Education" in text


def test_the_default_audience_is_not_made_for_kids():
    assert "Audience: NOT made for kids" in _block({"visibility": "public"})


def test_the_recording_date_is_shown_or_flagged_as_not_set():
    assert "Recording date: NOT SET" in _block({"visibility": "public"}, recorded_on=None)
    assert "Recording date: 2026-12-05" in _block({"visibility": "public"}, recorded_on="2026-12-05")


def test_the_thumbnail_names_the_render_path_from_the_settings():
    text = _block({"visibility": "public"})
    assert "Thumbnail: upload design/generated/Episode46/d1/thumbnail-youtube-1920x1080.png" in text


def test_the_block_is_plain_ascii_within_100_columns_and_deterministic():
    """Why: it is pasted into terminals and chat. A non-ASCII title is transliterated, never printed raw."""
    title = "Episode 46 | Jénny — “White” \U0001F3B5"
    a = _block({"visibility": "public"}, title=title)
    b = _block({"visibility": "public"}, title=title)
    assert a == b
    assert a.isascii()
    assert max(len(line) for line in a.splitlines()) <= 100


def test_an_invalid_channel_omits_the_content_list_link():
    text = _block({"visibility": "public"}, channel="@softwareinblue")
    assert "/videos/upload" not in text and "Channel: not set" in text


def test_the_block_points_at_the_next_steps_and_the_read_only_check():
    text = _block({"visibility": "public"})
    assert "tell the assistant" in text and "verify-youtube 46 --video-id " + ID in text
    assert "release advance 46" in text
