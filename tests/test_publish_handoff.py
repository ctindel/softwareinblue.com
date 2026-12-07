"""The DRAFT READY block (scripts/podcast_lib/publish_handoff.py): pure, deterministic, built from the resolved settings.

Why: the owner must click Publish (or Schedule or Save) in Studio, and must not have to hunt for the link or guess
what to check. The block is the instruction; these tests pin what it says for each kind of episode.
"""
from __future__ import annotations

from scripts.podcast_lib.episode_schema import load_defaults, youtube_settings
from datetime import datetime, timezone

import pytest

from scripts.podcast_lib.publish_handoff import publish_handoff, show_time

ID = "JlMeidrCi0s"
CHANNEL = "UC8qfPUKO_rPmtvuB4nV87rg"


def _meta(youtube=None, number="46", title="Episode 46 | Jenny White", recorded_on=None):
    return {
        "episode": {"number": number, "hugo_title": title, "long_description": "Word one.\n\nWord two.",
                    "topics": ["sales"], "recorded_on": recorded_on},
        "youtube": dict(youtube or {}),
    }


def _block(youtube=None, *, video_id=ID, visibility="private", channel=CHANNEL, extra=None, **kw) -> str:
    meta = _meta(youtube, **kw)
    return publish_handoff(meta, video_id, visibility, settings=youtube_settings(meta, defaults=load_defaults()),
                           channel=channel, **(extra or {}))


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
    assert "Language: fr (set by this run; check it); Category: Education" in text


def test_the_default_audience_is_not_made_for_kids():
    assert "Audience: NOT made for kids" in _block({"visibility": "public"})


def test_the_recording_date_is_shown_or_flagged_as_not_set():
    assert "Recording date: NOT SET" in _block({"visibility": "public"}, recorded_on=None)
    assert "Recording date: 2026-12-05" in _block({"visibility": "public"}, recorded_on="2026-12-05")


def test_the_thumbnail_names_the_render_path_from_the_settings():
    text = _block({"visibility": "public"})
    assert "Thumbnail: upload design/generated/Episode46/d2/thumbnail-youtube-1920x1080-blue.png" in text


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
    assert "/videos/upload" not in text and "Content list: not shown" in text


def test_the_block_points_at_the_next_steps_and_the_read_only_check():
    text = _block({"visibility": "public"})
    assert "tell the assistant" in text and "verify-youtube 46 --video-id " + ID in text
    assert "release advance 46" in text


# ---- PR 18 round 1 (F-2, F-3, F-4, F-5, F-10, F-11, F-12, F-13, F-14, F-15 and the surviving mutants of F-6) -------

def test_an_empty_description_is_a_failed_check_not_present_zero_characters():
    """Why (F-2, F-10): a blank description must be flagged, never approved as 'present'."""
    for body in ["", "   "]:
        text = _block({"visibility": "public"}, extra={"description": body})
        assert "MISSING: the description is empty" in text, repr(body)
        assert "present, 0 characters" not in text
    meta = _meta({"visibility": "public"})
    settings = youtube_settings(meta, defaults=load_defaults())
    meta["episode"]["long_description"] = None  # the metadata has no description at all
    text = publish_handoff(meta, ID, "private", settings=settings, channel=CHANNEL)
    assert "MISSING: the description is empty" in text


def test_the_description_length_is_the_text_the_run_used():
    """Why (F-2, m23): the count is of the description the upload uses, not a constant."""
    text = _block({"visibility": "public"}, extra={"description": "x" * 783})
    assert "Description: present, 783 characters" in text
    other = _block({"visibility": "public"}, extra={"description": "x" * 7})
    assert "present, 7 characters" in other


def test_the_thumbnail_and_title_are_the_ones_the_run_used():
    """Why (F-3): a --thumbnail or title override must show in the checklist, not the metadata's default."""
    text = _block({"visibility": "public"},
                  extra={"thumbnail": "/elsewhere/custom.png", "title": "Override Title"})
    assert "Thumbnail: upload /elsewhere/custom.png" in text
    assert "Title: Override Title" in text and "Episode 46: Override Title" in text


def test_a_title_override_in_the_metadata_youtube_block_is_the_title_shown():
    """Why (m32): settings.title is the title the owner sees when there is no run override."""
    text = _block({"visibility": "public", "title": "Metadata Override"})
    assert "Title: Metadata Override" in text


def test_a_missing_episode_number_is_a_question_mark_not_46():
    settings = youtube_settings(_meta({"visibility": "public"}), defaults=load_defaults())
    meta = _meta({"visibility": "public"})
    del meta["episode"]["number"]  # the settings need a number; the block's own fallback is what is tested
    text = publish_handoff(meta, ID, "private", settings=settings, channel=CHANNEL)
    assert text.splitlines()[2].startswith("Episode ?: ")


def test_a_long_title_and_a_long_tag_keep_the_width_and_the_words():
    """Why (F-4, F-13): wrap at word boundaries; a token that cannot break is split, never left over 100 columns."""
    title = " ".join(["Episode"] * 22)  # 153 characters with spaces
    tag = "t" * 120
    text = _block({"visibility": "public", "tags": [tag]}, extra={"title": title})
    assert max(len(line) for line in text.splitlines() if "://" not in line) <= 100
    assert "t" * 120 in "".join(text.split())  # the whole tag is shown, wrapped or split, never dropped
    assert "Episode Episode Episode" in text  # the title's words are intact across the wrap


def test_a_url_is_never_split_even_when_it_is_longer_than_the_width():
    """Why (F-4, F-13): a link split across lines is not a link. URLs stay whole; the rule is documented."""
    text = _block({"visibility": "public"}, video_id=ID)
    for line in text.splitlines():
        if "studio.youtube.com" in line:
            assert line.count("https://") == 1 and line.endswith(("/edit", "/videos/upload"))


def test_a_hyphenated_word_at_the_width_is_not_broken_at_its_hyphen():
    """Why (m12): prose wraps at spaces only; a hyphenated word stays on one line."""
    title = "x" * 90 + " well-known-thing and more words to wrap"
    text = _block({"visibility": "public"}, extra={"title": title})
    assert not any(line.rstrip().endswith("-") for line in text.splitlines())


def test_accents_and_fullwidth_letters_fold_to_ascii_letters_not_question_marks():
    """Why (m8, m9): 'Jenny' stays 'Jenny'; fullwidth 'Episode' is 'Episode', not dropped or replaced with '?'."""
    text = _block({"visibility": "public"}, extra={"title": "J\u00e9nny \uff25pisode"})
    assert "Episode 46: Jenny Episode" in text and "?" not in text


def test_an_unlisted_draft_is_publish_and_says_so_is_assumed():
    """Why (F-12, m3): unlisted is published with the same button; the block must say it is not verified live."""
    text = _block({"visibility": "unlisted"}, visibility="private")
    assert "Final button: Publish" in text and "assumed" in text
    assert "Set Visibility to unlisted" in text


def test_the_step_text_follows_the_target_and_the_schedule_time():
    """Why (m25, m26): step 3 names the planned visibility, and a scheduled step 3 names the time."""
    assert "Set Visibility to public" in _block({"visibility": "public"})
    sched = _block({"visibility": "public", "publish_at": "2031-01-02T07:00:00-05:00"})
    assert "Choose Schedule (not Public), set the date and time to 2031-01-02 07:00 EST, then press Schedule" in " ".join(sched.split())
    assert "Set Visibility to public" not in sched


def test_the_studio_state_line_is_the_visibility_the_run_left_it_at():
    """Why (m27): private and public are different states; the line must not be hardcoded."""
    assert "Studio state now: private" in _block({"visibility": "public"}, visibility="private")
    assert "Studio state now: public" in _block({"visibility": "public"}, visibility="public")


def test_a_publish_time_in_the_past_warns_that_studio_will_publish_now():
    """Why (F-5): with an injected clock, a time already gone is said plainly."""
    now = datetime(2031, 1, 3, 12, 0, tzinfo=timezone.utc)
    text = _block({"visibility": "public", "publish_at": "2031-01-02T07:00:00-05:00"}, extra={"now": now})
    assert "WARNING: publish_at is in the past: Studio will publish immediately" in text
    future = _block({"visibility": "public", "publish_at": "2031-01-02T07:00:00-05:00"},
                    extra={"now": datetime(2030, 1, 1, tzinfo=timezone.utc)})
    assert "publish_at is in the past" not in future


def test_without_a_clock_the_past_check_is_skipped():
    text = _block({"visibility": "public", "publish_at": "2001-01-02T07:00:00-05:00"})
    assert "publish_at is in the past" not in text


def test_a_naive_publish_time_is_read_as_new_york_by_the_display_helper():
    """Why (F-11, m14): the schema refuses a naive time for the settings (pinned below); the display helper, if it is
    ever given one, reads it as New York, not UTC."""
    assert show_time("2031-01-02T07:00:00") == "2031-01-02 07:00 EST"


def test_a_naive_publish_time_is_refused_by_the_settings_so_the_block_is_never_built_from_it():
    """Why (F-11): the rejection is the guard. The CLI turns it into a stderr note (pinned in the CLI tests)."""
    meta = _meta({"visibility": "public", "publish_at": "2031-01-02T07:00:00"})
    with pytest.raises(ValueError, match="UTC offset"):
        youtube_settings(meta, defaults=load_defaults())


def test_the_record_location_is_stated_and_the_next_step_changes_with_it():
    """Why (F-14): after a recorded upload the block must not promise a recording that already happened, and must
    say where the id is."""
    done = _block({"visibility": "public"}, extra={"recorded": True})
    assert "Recorded: yes" in done and "episode.links.youtube_full" in done and "youtube field" in done
    assert "then records the id" not in done
    not_yet = _block({"visibility": "public"}, extra={"recorded": False})
    assert "Recorded: no" in not_yet and "then records the id" in not_yet


def test_the_private_draft_steps_follow_the_edit_draft_wizard_and_end_with_save():
    """Why (F-12, F-15): the review link is the draft page. Edit draft opens the wizard; a private draft ends with Save."""
    text = _block({"visibility": "private"}, visibility="private")
    assert "Edit draft" in text and "draft state" in text and "Next" in text
    assert "Final button: Save" in text and "Press Save" in text
    assert "Done" not in text.split("What to do:")[1].split("Checklist")[0]


def test_the_public_draft_steps_end_with_publish_after_the_visibility_step():
    text = _block({"visibility": "public"})
    steps = text.split("What to do:")[1].split("Checklist")[0]
    assert steps.index("Edit draft") < steps.index("Next") < steps.index("Set Visibility") < steps.index("Press Publish")


def test_a_url_longer_than_the_width_inside_a_wrapped_line_is_never_split():
    """Why (F-4, F-13, m3, m21): a line that holds a link is kept whole even when it is over 100 columns, so the
    link can be copied. Only other over-long tokens are split."""
    url = "https://example.com/" + "p" * 130
    text = _block({"visibility": "public"}, extra={"title": f"See {url} for the notes"})
    assert url in text
    assert any(url in line for line in text.splitlines())


def test_a_line_without_a_url_is_still_held_to_the_width():
    text = _block({"visibility": "public"}, extra={"title": " ".join(["Word"] * 40)})
    assert all(len(line) <= 100 for line in text.splitlines() if "://" not in line)


# ---- PR 18 round 2 (F-16, F-23, F-19, F-22 and the wording the owner reads before clicking) -----------------------

def test_a_private_target_with_a_publish_time_is_a_loud_conflict_not_a_guess():
    """Why (F-16): Studio cannot schedule a private video. Naming a button would make the owner guess which setting wins."""
    text = _block({"visibility": "private", "publish_at": "2031-01-02T07:00:00-05:00"}, visibility="private")
    assert "CONFLICT" in text and "decide before you click" in text
    steps = text.split("What to do:")[1].split("Checklist")[0]
    assert "Press" not in steps and "Set Visibility" not in steps
    assert "Final button: none until the conflict is resolved" in text


def test_a_scheduled_public_step_names_schedule_not_public():
    """Why (F-23): Public goes live at once. The step must say to choose Schedule and press Schedule."""
    text = _block({"visibility": "public", "publish_at": "2031-07-04T10:00:00-04:00"})
    steps = " ".join(text.split("What to do:")[1].split("Checklist")[0].split())
    assert "Choose Schedule (not Public), set the date and time to 2031-07-04 10:00 EDT, then press Schedule" in steps
    assert "Publish" not in steps


def test_the_scheduled_checklist_line_says_schedule_not_public_now():
    text = _block({"visibility": "public", "publish_at": "2031-07-04T10:00:00-04:00"})
    assert "Visibility: scheduled public at 2031-07-04 10:00 EDT (choose Schedule, not Public)" in text
    assert "Final button: Schedule" in text


def test_an_unfoldable_character_shows_as_a_question_mark_so_the_title_differs_visibly():
    """Why (F-19): a title in Japanese or an emoji must not silently lose its characters."""
    text = _block({"visibility": "public"}, extra={"title": "\u65e5\u672c\u8a9e Episode 46 \U0001F3B5"})
    assert "Episode 46: ??? Episode 46 ?" in text


def test_a_combining_accent_folds_to_its_base_letter():
    text = _block({"visibility": "public"}, extra={"title": "Cafe\u0301 Talk"})
    assert "Episode 46: Cafe Talk" in text


@pytest.mark.parametrize("length, word", [(1, "character"), (2, "characters"), (0, None)],
                         ids=["one", "two", "zero"])
def test_the_description_count_is_pluralised_correctly(length, word):
    text = _block({"visibility": "public"}, extra={"description": "x" * length})
    if word is None:
        assert "MISSING: the description is empty" in text
    else:
        assert f"Description: present, {length} {word} (the description" in text  # the word, exactly


def test_the_after_click_line_names_the_button_pressed():
    """Why: the owner reads 'After you press X' just before clicking X. A conflict is the only case without a button."""
    assert "After you press Schedule: tell the assistant" in " ".join(
        _block({"visibility": "public", "publish_at": "2031-01-02T07:00:00-05:00"}).split())
    assert "After you press Save: tell the assistant" in " ".join(_block({"visibility": "private"}, visibility="private").split())
    assert "After the conflict is resolved" in " ".join(
        _block({"visibility": "private", "publish_at": "2031-01-02T07:00:00-05:00"}, visibility="private").split())


def test_the_block_has_no_double_blank_lines():
    """Why: a private draft has no warning, and the spacing must not leave two blank lines in a row."""
    text = _block({"visibility": "private"}, visibility="private")
    assert "\n\n\n" not in text


def test_the_language_line_says_to_set_it_by_hand_when_the_run_did_not_set_it():
    """Why (F-4/F-7): no language was resolved, so the run skipped the step; the owner must be told to do it."""
    text = _block({"visibility": "public"}, extra={"language_set": False})
    assert "Language: NOT set by this run: set it by hand" in text
    assert "set by this run; check it" not in text
