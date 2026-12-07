"""The YouTube description is the published show template filled with the episode's own parts.

Why: the owner's rule is "copy the older episodes' template, then change only the episode-specific stuff". The
show-wide texts (boilerplate with the episode number, the social block) live in episodes/_defaults.yaml and are
edited in one place; the hook, the guest bio and the links come from the episode. The golden tests rebuild the
real published Ep45 and Ep44 descriptions from their real metadata, so a drift of the template away from what the
channel actually shows fails here.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path

import pytest
import yaml

from scripts.podcast_lib import episode_schema, youtube_description
from scripts.podcast_lib.youtube_description import DescriptionError, render

REPO = Path(__file__).resolve().parent.parent
DATA = REPO / "tests" / "data" / "youtube_description"


def load_meta(n: int) -> dict:
    return yaml.safe_load((REPO / "episodes" / f"Episode{n}" / f"SIB_E{n}_metadata.yaml").read_text())


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def base_meta(**youtube) -> dict:
    return {"episode": {"number": 46, "long_description": ""}, "youtube": {"guest_bio": "Bio text.", **youtube}}


# ---- golden: the published descriptions --------------------------------------------------------

def test_ep45_description_is_rebuilt_from_its_real_metadata():
    """Why: Ep45 is the structural reference. Whitespace is normalized (the published hook/bio paragraphs use a
    single newline where the metadata has a blank line). One intentional difference: the published text has the
    typo 'aroun the world'; the metadata, the source of truth, has 'around'."""
    published = (DATA / "ep45_published.txt").read_text().replace("takes her aroun the world", "takes her around the world")
    assert norm(render(load_meta(45)).text) == norm(published)


def test_ep45_block_order_and_blank_lines_match_the_published_shape():
    text = render(load_meta(45)).text
    order = ["How is AI being used", "Dr. Roberta Lenger Kang is", "Episode #45 of", "Our website:",
             "Spotify: https://open.spotify.com", "Links mentioned in the episode:", "https://cpet.tc.columbia.edu"]
    assert [text.index(x) for x in order] == sorted(text.index(x) for x in order)
    assert "\n\n\n" not in text and text == text.strip()


def test_ep44_labeled_links_and_plug_match_the_published_description():
    """Why: Ep44 is the labeled-links + plug variant. Differences, all in the published TEXT not the template
    (hand edits on YouTube): 'report' for 'rapport —', doubled quotes, 'learning the process', 'Book' capital."""
    published = (DATA / "ep44_published.txt").read_text()
    for old, new in (("natural report, he goes", "natural rapport — he goes"), ('""', '"'),
                     ("the learning the process", "the learning process"), ("Ian's Book", "Ian's book")):
        published = published.replace(old, new)
    assert norm(render(load_meta(44)).text) == norm(published)


# ---- the episode-specific parts for Ep46 -------------------------------------------------------

def test_ep46_has_its_number_in_the_boilerplate_and_no_chapters():
    text = render(load_meta(46)).text
    assert text.startswith("How did a sales career start inside a prison call center")
    assert 'Episode #46 of “Can I get that software in blue?”, a podcast by and for people' in text
    assert "Episode #45" not in text
    assert "Chapters" not in text and "TikTok" not in text


def test_ep46_metadata_carries_the_youtube_parts_and_flags_what_the_owner_must_confirm():
    raw = (REPO / "episodes" / "Episode46" / "SIB_E46_metadata.yaml").read_text()
    yt = yaml.safe_load(raw)["youtube"]
    assert yt["intro_hook"].endswith("full of AI?") and "Jenny White" in yt["guest_bio"]
    ep = yaml.safe_load(raw)["episode"]
    assert ep["links_mentioned"] == ["Televerde: https://televerde.com"]  # labeled: Ep30/38/41/44 style
    assert "needs owner" not in raw.split("youtube:", 1)[1].split("clips:")[0]  # the owner answered these
    assert "seven years, including just over three on the sales team" in yt["guest_bio"]  # owner confirmed


def test_ep46_description_ends_with_the_one_televerde_link_and_has_no_linkedin_profile_link():
    text = render(load_meta(46)).text
    assert text.endswith("Links mentioned in the episode:\n\nTeleverde: https://televerde.com")
    assert "jenny-whitetv" not in text


# ---- blocks: skipped, derived, required --------------------------------------------------------

def test_empty_hook_and_links_are_skipped_without_double_blank_lines():
    text = render(base_meta()).text
    assert text.startswith("Bio text.\n\nEpisode #46 of")
    assert "\n\n\n" not in text and "Links mentioned" not in text


def test_hook_and_bio_are_derived_from_long_description_when_not_set_explicitly():
    """Why: existing episodes (and intake's long-description answer) hold hook + bio in one field; the first
    paragraph is the hook only when it is a question, else the whole text is bio."""
    m = {"episode": {"number": 7, "long_description": "Why does it work?\n\nGuest bio here.\n\nMore bio."}}
    r = render(m)
    assert r.text.startswith("Why does it work?\n\nGuest bio here.\n\nMore bio.\n\nEpisode #7 of")
    m2 = {"episode": {"number": 7, "long_description": "A statement.\n\nMore."}}
    assert render(m2).text.startswith("A statement.\n\nMore.\n\nEpisode #7 of")


def test_explicit_youtube_parts_win_over_long_description():
    m = {"episode": {"number": 7, "long_description": "Old?\n\nOld bio."},
         "youtube": {"intro_hook": "New hook?", "guest_bio": "New bio."}}
    assert render(m).text.startswith("New hook?\n\nNew bio.\n\nEpisode #7")


def test_missing_guest_bio_fails_loudly_naming_the_key():
    with pytest.raises(DescriptionError, match=r"youtube\.guest_bio"):
        render({"episode": {"number": 46, "long_description": ""}})
    with pytest.raises(DescriptionError, match=r"youtube\.guest_bio"):
        render({"episode": {"number": 46}, "youtube": {"guest_bio": "   "}})


def test_missing_episode_number_fails_loudly():
    with pytest.raises(DescriptionError, match=r"episode\.number"):
        render({"episode": {}, "youtube": {"guest_bio": "x"}})


# ---- links ----------------------------------------------------------------------------------

def test_links_are_labeled_entries_separated_by_blank_lines_and_come_last():
    m = base_meta(links_mentioned=["Book: https://a.example/b", {"label": "Site", "url": "https://c.example"},
                                   "https://d.example"])
    text = render(m).text
    assert text.endswith("Links mentioned in the episode:\n\nBook: https://a.example/b\n\n"
                         "Site: https://c.example\n\nhttps://d.example")


def test_youtube_links_win_over_episode_links_mentioned():
    m = base_meta(links_mentioned=["Mine: https://m.example"])
    m["episode"]["links_mentioned"] = ["https://old.example"]
    text = render(m).text
    assert "Mine: https://m.example" in text and "old.example" not in text


def test_episode_links_mentioned_are_used_when_youtube_has_none():
    m = base_meta()
    m["episode"]["links_mentioned"] = ["https://old.example"]
    assert render(m).text.endswith("Links mentioned in the episode:\n\nhttps://old.example")


# ---- chapters ---------------------------------------------------------------------------------

CHAPTERS = [{"timestamp": "0:00", "title": "Intro"}, {"timestamp": "5:00", "title": "Topic"}]


def test_chapters_are_off_by_default_even_when_they_exist():
    """Why: no published description carries chapters; YouTube generates them (automatic_chapters)."""
    m = base_meta()
    m["chapters"] = CHAPTERS
    assert "Chapters" not in render(m).text and "0:00" not in render(m).text


def test_chapters_appear_only_when_enabled_and_present_and_before_the_links():
    m = base_meta(include_chapters=True, links_mentioned=["https://a.example"])
    m["chapters"] = CHAPTERS
    text = render(m).text
    assert "Chapters:\n0:00 - Intro\n5:00 - Topic" in text
    assert text.index("Chapters:") < text.index("Links mentioned")
    assert "Chapters" not in render(base_meta(include_chapters=True)).text


# ---- override, determinism -------------------------------------------------------------------

def test_description_override_is_used_verbatim_and_skips_the_template():
    m = base_meta(description_override="Whole text.\n\nBy hand.\n")
    r = render(m)
    assert r.text == "Whole text.\n\nBy hand." and [s for _, s in r.sources] == ["youtube.description_override"]
    assert render({"episode": {"number": 1}, "youtube": {"description_override": "x"}}).text == "x"


def test_rendering_is_deterministic():
    m = load_meta(45)
    a = render(copy.deepcopy(m))
    assert a == render(copy.deepcopy(m)) and a.text == render(m).text


# ---- templates: one place, strict ------------------------------------------------------------

def defaults(**over) -> dict:
    d = copy.deepcopy(episode_schema.load_defaults())
    d["youtube_description"].update(over)
    return d


def test_defaults_file_holds_the_show_wide_template_in_one_place():
    block = episode_schema.load_defaults()["youtube_description"]
    assert set(block) >= {"template", "boilerplate_intro", "social_block", "links_mentioned_header"}
    for ph in ("intro_hook", "guest_bio", "boilerplate_intro", "social_block", "links_mentioned_block"):
        assert "{" + ph + "}" in block["template"]
    assert "{episode_number}" in block["boilerplate_intro"]


def test_editing_the_social_block_in_the_defaults_changes_the_description():
    d = defaults(social_block="Only one place: https://example.org")
    text = render(base_meta(), d).text
    assert "Only one place: https://example.org" in text and "Our website:" not in text


def test_editing_the_boilerplate_in_the_defaults_changes_the_description():
    d = defaults(boilerplate_intro="Number {episode_number} here.")
    assert "Number 46 here." in render(base_meta(), d).text


def test_unknown_placeholder_fails_loudly_naming_it():
    d = defaults(template="{guest_bio}\n\n{typo_block}")
    with pytest.raises(DescriptionError, match="typo_block"):
        render(base_meta(), d)
    with pytest.raises(DescriptionError, match="nope"):
        render(base_meta(), defaults(boilerplate_intro="Episode {nope}"))


def test_a_missing_template_key_fails_loudly():
    d = defaults()
    del d["youtube_description"]["social_block"]
    with pytest.raises(DescriptionError, match="social_block"):
        render(base_meta(), d)


def test_the_blocks_report_where_each_came_from():
    r = render(load_meta(45))
    src = dict(r.sources)
    assert src["boilerplate_intro"].startswith("show-wide") and src["social_block"].startswith("show-wide")
    assert src["guest_bio"].startswith("derived") and src["links_mentioned_block"] == "episode.links_mentioned"
    assert dict(render(base_meta()).sources)["links_mentioned_block"].startswith("empty")


# ---- schema ----------------------------------------------------------------------------------

@pytest.mark.parametrize("youtube,bad", [
    ({"intro_hook": 5}, "youtube.intro_hook"),
    ({"guest_bio": ["a"]}, "youtube.guest_bio"),
    ({"links_mentioned": "https://x"}, "youtube.links_mentioned"),
    ({"links_mentioned": [{"label": "A"}]}, "youtube.links_mentioned"),
    ({"links_mentioned": [3]}, "youtube.links_mentioned"),
    ({"include_chapters": "yes"}, "youtube.include_chapters"),
    ({"description_override": 1}, "youtube.description_override"),
    ({"intro_hok": "typo"}, "youtube.intro_hok"),
])
def test_schema_rejects_bad_description_fields(youtube, bad):
    errors = episode_schema.validate_metadata({"youtube": youtube})
    assert any(e.startswith(bad) for e in errors), errors


def test_schema_accepts_good_description_fields():
    ok = {"intro_hook": "h?", "guest_bio": "b", "include_chapters": False, "description_override": "",
          "links_mentioned": ["A: https://a", {"label": "B", "url": "https://b"}, []][:2]}
    assert episode_schema.validate_metadata({"youtube": ok}) == []


def test_youtube_settings_still_resolves_with_description_fields_present():
    s = episode_schema.youtube_settings({"episode": {"number": 46}, "youtube": {"guest_bio": "b", "intro_hook": "h"}})
    assert s.visibility == "public"


# ---- review round 1 (F-1/F-7/F-10, F-2, F-3, F-5, F-6, F-8, F-9, F-11, F-12) ---------------------------------

CHANNEL_LINE = "Youtube: https://www.youtube.com/channel/UC8qfPUKO_rPmtvuB4nV87rg"
HUGO_LINE = "Youtube: https://www.youtube.com/@softwareinblue"


def test_ep46_description_is_byte_exact():
    """F-5: no whitespace collapsing; a changed newline or blank line in the template must fail here."""
    assert render(load_meta(46)).text == (DATA / "ep46_expected.txt").read_text(encoding="utf-8")


def test_the_youtube_line_differs_per_target_and_nothing_else_does():
    """F-1/F-7/F-10: published YouTube descriptions use the channel URL; the tracked Hugo pages (Ep40-45) use the
    @softwareinblue URL. The owner keeps both, so the target decides that one line."""
    meta = load_meta(46)
    yt, hugo = render(meta, target="youtube").text, render(meta, target="hugo").text
    assert CHANNEL_LINE in yt and HUGO_LINE not in yt
    assert HUGO_LINE in hugo and CHANNEL_LINE not in hugo
    diff = [(a, b) for a, b in zip(yt.split("\n"), hugo.split("\n")) if a != b]
    assert diff == [(CHANNEL_LINE, HUGO_LINE)] and len(yt.split("\n")) == len(hugo.split("\n"))


def test_the_default_target_is_youtube_and_an_unknown_target_fails_loudly():
    assert render(load_meta(46)).text == render(load_meta(46), target="youtube").text
    with pytest.raises(DescriptionError, match="target"):
        render(load_meta(46), target="tiktok")


def test_both_youtube_urls_live_in_the_defaults_and_the_social_block_uses_a_placeholder():
    block = episode_schema.load_defaults()["youtube_description"]
    assert set(block["youtube_url"]) == {"youtube", "hugo"}
    assert "{youtube_url}" in block["social_block"] and "youtube.com" not in block["social_block"]


def test_a_missing_per_target_url_fails_loudly():
    d = defaults()
    del d["youtube_description"]["youtube_url"]["hugo"]
    with pytest.raises(DescriptionError, match=r"youtube_url\.hugo"):
        render(base_meta(), d, target="hugo")


@pytest.mark.parametrize("n", [44, 45])
def test_generated_hugo_body_matches_the_tracked_page(n):
    """F-8: the page writer must reproduce the tracked Ep44/Ep45 pages. Only hand edits that exist in the tracked
    page text (not the template) are replaced, listed here; the @softwareinblue line now matches as it is."""
    from scripts.podcast_lib.release import pages
    tracked = (REPO / "hugosite" / "content" / "episode" / f"episode{n}.md").read_text(encoding="utf-8")
    tracked_body = tracked.split("\n+++\n", 1)[1]
    hand_edits = {45: [("takes her aroun the world", "takes her around the world")],
                  44: [("natural report, he goes", "natural rapport — he goes"), ('""', '"'),
                       ("the learning the process", "the learning process"), ("Ian's Book", "Ian's book")]}[n]
    for old, new in hand_edits:
        tracked_body = tracked_body.replace(old, new)
    generated = pages.render_episode_page(load_meta(n), "AAAAAAAAAAA").split("\n+++\n", 1)[1]
    assert HUGO_LINE in generated
    assert [ln.rstrip() for ln in generated.strip().split("\n")] == [ln.rstrip() for ln in tracked_body.strip().split("\n")]


def test_page_body_equals_the_youtube_description_except_the_youtube_line():
    from scripts.podcast_lib.release import pages
    for n in (45, 46):
        meta = load_meta(n)
        body = pages.render_episode_page(meta, "AAAAAAAAAAA").split("\n+++\n", 1)[1].rstrip("\n")
        assert body.replace(HUGO_LINE, CHANNEL_LINE) == render(meta).text and body != render(meta).text


def test_braces_in_hook_bio_links_and_chapters_render_literally():
    """F-6 (a reviewer claimed a crash; refuted): substituted values are not re-parsed."""
    m = base_meta(intro_hook="Why {x}?", guest_bio="Bio {x} and {0} and {{y}} and }{.",
                  links_mentioned=["Label {z}: https://a.example/{id}"], include_chapters=True)
    m["chapters"] = [{"timestamp": "0:00", "title": "{title}"}]
    text = render(m).text
    for s in ("Why {x}?", "Bio {x} and {0} and {{y}} and }{.", "Label {z}: https://a.example/{id}", "0:00 - {title}"):
        assert s in text


def test_a_description_over_the_youtube_limit_fails_loudly():
    """F-9: YouTube allows 5000 characters; fail at render with the count, not later at upload."""
    short = render(base_meta()).text
    pad = "x" * (episode_schema_limit() - len(short) + len("Bio text."))
    assert len(render(base_meta(guest_bio=pad)).text) == episode_schema_limit()
    with pytest.raises(DescriptionError, match=r"5001 characters.*5000"):
        render(base_meta(guest_bio=pad + "y"))
    long_page = render(base_meta(guest_bio=pad * 2), target="hugo").text  # a page has no such limit
    assert len(long_page) > 9000


def episode_schema_limit() -> int:
    return youtube_description.YOUTUBE_DESCRIPTION_MAX


def test_the_limit_applies_to_an_override_too():
    with pytest.raises(DescriptionError, match="5000"):
        render(base_meta(description_override="z" * 5001))


def test_a_question_hook_is_derived_only_when_more_text_follows():
    """F-2: the hook rule, pinned through the source labels (the joined text cannot tell them apart)."""
    q = render({"episode": {"number": 7, "long_description": "Why?\n\nBio."}})
    assert dict(q.sources)["intro_hook"].startswith("derived") and dict(q.sources)["guest_bio"].startswith("derived")
    alone = render({"episode": {"number": 7, "long_description": "Only a question?"}})
    assert dict(alone.sources)["intro_hook"] == "empty, omitted" and alone.text.startswith("Only a question?\n\nEpisode")
    stmt = render({"episode": {"number": 7, "long_description": "A statement.\n\nBio."}})
    assert dict(stmt.sources)["intro_hook"] == "empty, omitted"
    assert dict(stmt.sources)["guest_bio"].startswith("derived")


def test_an_explicit_bio_keeps_the_question_hook_of_long_description():
    """F-11: docs/podcast-episode-metadata.md says the hook falls back to long_description on its own."""
    m = {"episode": {"number": 7, "long_description": "Why?\n\nOld bio."}, "youtube": {"guest_bio": "New bio."}}
    r = render(m)
    assert r.text.startswith("Why?\n\nNew bio.\n\nEpisode #7") and "Old bio" not in r.text
    assert dict(r.sources)["intro_hook"].startswith("derived") and dict(r.sources)["guest_bio"] == "youtube.guest_bio"
    m["youtube"]["intro_hook"] = "Mine?"
    assert render(m).text.startswith("Mine?\n\nNew bio.")


@pytest.mark.parametrize("links,key", [
    ([{"label": "A"}], "youtube.links_mentioned"),
    ([{"label": "A", "url": None}], "youtube.links_mentioned"),
    ([{"url": "https://a.example"}], "youtube.links_mentioned"),
    (["Televerde"], "youtube.links_mentioned"),
    (["Televerde:"], "youtube.links_mentioned"),
    ("https://a.example", "youtube.links_mentioned"),
    ([3], "youtube.links_mentioned"),
])
def test_malformed_links_fail_loudly_naming_the_key(links, key):
    """F-3/F-12: a link without a URL must not publish as unusable text, crash, or be split per character."""
    with pytest.raises(DescriptionError, match=key.replace(".", r"\.")):
        render(base_meta(links_mentioned=links))


def test_malformed_episode_links_name_their_own_key():
    m = base_meta()
    m["episode"]["links_mentioned"] = ["Televerde"]
    with pytest.raises(DescriptionError, match=r"episode\.links_mentioned"):
        render(m)


@pytest.mark.parametrize("chapters", [[{"title": "Intro"}], [{"timestamp": "0:00"}], ["0:00 Intro"]])
def test_a_malformed_chapter_fails_loudly_when_chapters_are_on(chapters):
    m = base_meta(include_chapters=True)
    m["chapters"] = chapters
    with pytest.raises(DescriptionError, match="chapters"):
        render(m)
    m2 = base_meta()
    m2["chapters"] = chapters
    assert "Chapters" not in render(m2).text  # off by default: never looked at


def test_schema_requires_a_url_in_string_links():
    errors = episode_schema.validate_metadata({"youtube": {"links_mentioned": ["Televerde"]}})
    assert any(e.startswith("youtube.links_mentioned") for e in errors), errors
    assert episode_schema.validate_metadata({"youtube": {"links_mentioned": ["T: https://t.example", "https://u.example"]}}) == []


@pytest.mark.parametrize("bad", ["private", ["a"], 5])
def test_a_non_mapping_youtube_or_episode_value_raises_a_description_error_naming_the_key(bad):
    """F-15: the description builder must not crash with AttributeError on odd metadata."""
    with pytest.raises(DescriptionError, match=r"^youtube: must be a mapping"):
        render({"episode": {"number": 1, "long_description": "Q?\n\nBio."}, "youtube": bad})
    with pytest.raises(DescriptionError, match=r"^episode: must be a mapping"):
        render({"episode": bad, "youtube": {"guest_bio": "b"}})


def test_youtube_settings_refuses_a_non_mapping_youtube_value():
    with pytest.raises(ValueError, match="youtube: must be a mapping"):
        episode_schema.youtube_settings({"episode": {"number": 46}, "youtube": "private"})
