"""Episode metadata schema, channel defaults and the typed YouTube accessor.

Why: everything the post-processing needs lives in one per-episode file. Channel-wide YouTube settings
come from episodes/_defaults.yaml so an episode only states what differs, but the recording date is a
fact about one recording: it has NO default, because a guessed date would be published to YouTube.
"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from scripts.podcast_lib import episode_meta, episode_schema
from scripts.podcast_lib.episode_meta import EpisodeMetaError, load_episode_meta
from scripts.podcast_lib.episode_schema import YoutubeSettings, validate_metadata, youtube_settings

REPO = Path(__file__).resolve().parent.parent
DEFAULTS = REPO / "episodes" / "_defaults.yaml"
TRACKED = sorted((REPO / "episodes").glob("Episode*/SIB_E*_metadata.yaml"))

BASE = {
    "schema_version": 1,
    "episode": {"number": 46, "tagline": "Sell like a human", "tagline_highlight": "human"},
    "clips": [{"number": 1, "description": "d"}, {"number": 2, "description": "e"}],
}


def _meta(**extra) -> dict:
    m = copy.deepcopy(BASE)
    for k, v in extra.items():
        m[k] = v
    return m


def _write(tmp_path: Path, meta: dict) -> Path:
    p = tmp_path / "SIB_E46_metadata.yaml"
    p.write_text(yaml.safe_dump(meta), encoding="utf-8")
    return p


# ---- defaults file ------------------------------------------------------------------------------

def test_defaults_file_is_valid_and_has_every_youtube_field_but_publish_at_and_recorded_on():
    data = yaml.safe_load(DEFAULTS.read_text())
    assert validate_metadata(data, is_defaults=True) == []
    assert set(data["youtube"]) == set(episode_schema.YOUTUBE_FIELDS) - {"publish_at", "title", "thumbnail", "thumbnail_badge"}
    assert "recorded_on" not in (data.get("episode") or {}), "a recording date must never default"


def test_missing_key_falls_back_to_the_channel_default():
    s = youtube_settings(_meta())
    assert (s.comments, s.made_for_kids, s.age_restricted, s.category, s.language) == \
        ("off", False, False, "Science & Technology", "en-US")
    assert (s.altered_content, s.paid_promotion, s.license, s.allow_embedding, s.notify_subscribers) == \
        (False, False, "youtube", True, True)
    assert (s.automatic_chapters, s.automatic_places, s.automatic_concepts, s.shorts_remixing) == \
        (True, True, True, "allow")
    assert s.visibility == "public"


def test_episode_value_wins_over_the_default(tmp_path):
    s = youtube_settings(_meta(youtube={"comments": "hold", "made_for_kids": True, "tags": ["a", "b"]}))
    assert s.comments == "hold" and s.made_for_kids is True and s.tags == ("a", "b")
    assert s.category == "Science & Technology"  # untouched keys still default


def test_an_empty_episode_value_counts_as_missing_and_falls_back():
    s = youtube_settings(_meta(youtube={"category": "", "language": None}))
    assert (s.category, s.language) == ("Science & Technology", "en-US")


def test_a_false_episode_value_is_not_empty_and_overrides_a_true_default():
    s = youtube_settings(_meta(youtube={"allow_embedding": False, "notify_subscribers": False}))
    assert s.allow_embedding is False and s.notify_subscribers is False


def test_recorded_on_has_no_default():
    assert youtube_settings(_meta()).recorded_on is None
    assert youtube_settings(_meta()).recorded_on != "", "unset must be None, never a made-up date"
    m = _meta()
    m["episode"]["recorded_on"] = "2026-11-20"
    assert youtube_settings(m).recorded_on == "2026-11-20"


def test_custom_defaults_mapping_is_merged_under_the_episode():
    d = episode_schema.load_defaults()
    d["youtube"].update({"comments": "hold", "category": "Education"})
    s = youtube_settings(_meta(youtube={"comments": "on"}), defaults=d)
    assert s.comments == "on" and s.category == "Education"


def test_title_tags_and_thumbnail_resolve_from_the_episode_when_not_overridden():
    m = _meta()
    m["episode"].update({"hugo_title": "Episode 46 | Jenny", "topics": ["AI", "Sales"]})
    s = youtube_settings(m)
    assert s.title == "Episode 46 | Jenny"
    assert s.tags == ("AI", "Sales")
    assert s.thumbnail == "design/generated/Episode46/d2/thumbnail-youtube-1920x1080-blue.png"
    m["youtube"] = {"title": "Override", "tags": ["x"], "thumbnail": "x/y.png"}
    s = youtube_settings(m)
    assert (s.title, s.tags, s.thumbnail) == ("Override", ("x",), "x/y.png")


def test_images_thumbnail_is_used_before_the_convention_path():
    m = _meta()
    m["episode"]["images"] = {"thumbnail_youtube": "hugosite/static/img/episode/Episode46/d1/t.png"}
    assert youtube_settings(m).thumbnail == "hugosite/static/img/episode/Episode46/d1/t.png"


def test_accessor_is_a_frozen_dataclass_reachable_from_episode_meta():
    assert episode_meta.youtube_settings is youtube_settings
    s = youtube_settings(_meta())
    assert isinstance(s, YoutubeSettings)
    with pytest.raises(Exception):
        s.comments = "on"  # type: ignore[misc]


def test_publish_at_comes_from_the_episode_only():
    assert youtube_settings(_meta()).publish_at is None
    s = youtube_settings(_meta(youtube={"publish_at": "2026-12-08T10:00:00-05:00"}))
    assert s.publish_at == "2026-12-08T10:00:00-05:00"


# ---- validation ---------------------------------------------------------------------------------

@pytest.mark.parametrize("youtube,needle", [
    ({"comments": "maybe"}, "youtube.comments"),
    ({"made_for_kids": "false"}, "youtube.made_for_kids"),  # a string is truthy: refuse it
    ({"visibility": "secret"}, "youtube.visibility"),
    ({"publish_at": "2026-12-08T10:00:00"}, "youtube.publish_at"),  # no offset
    ({"publish_at": "tomorrow"}, "youtube.publish_at"),
    ({"language": "english"}, "youtube.language"),
    ({"license": "mit"}, "youtube.license"),
    ({"shorts_remixing": "yes"}, "youtube.shorts_remixing"),
    ({"tags": "a,b"}, "youtube.tags"),
    ({"description_extra": "x"}, "youtube.description_extra"),
    ({"comment": "off"}, "youtube.comment"),  # a typo is an error, not a silently ignored key
])
def test_bad_youtube_values_are_named(youtube, needle):
    errors = validate_metadata(_meta(youtube=youtube))
    assert any(needle in e for e in errors), errors


@pytest.mark.parametrize("value", ["2026-13-01", "11/20/2026", "20 Nov", 5, True])
def test_bad_recorded_on_is_rejected(value):
    m = _meta()
    m["episode"]["recorded_on"] = value
    assert any("episode.recorded_on" in e for e in validate_metadata(m))


@pytest.mark.parametrize("value", [None, "", "2026-11-20"])
def test_empty_or_iso_recorded_on_is_accepted(value):
    m = _meta()
    m["episode"]["recorded_on"] = value
    assert validate_metadata(m) == []


def test_social_copy_is_validated_per_platform_and_per_clip():
    ok = _meta(social={"episode": {"linkedin_company": "a", "linkedin_personal": "b", "youtube_community": "c"},
                       "clips": [{"number": 1, "linkedin_company": "x"}]})
    assert validate_metadata(ok) == []
    bad_platform = _meta(social={"episode": {"tiktok": "a"}})
    assert any("social.episode.tiktok" in e for e in validate_metadata(bad_platform))
    bad_type = _meta(social={"episode": {"linkedin_company": 5}})
    assert any("social.episode.linkedin_company" in e for e in validate_metadata(bad_type))
    orphan = _meta(social={"clips": [{"number": 9, "linkedin_company": "x"}]})
    assert any("social.clips" in e and "9" in e for e in validate_metadata(orphan)), "cross-reference to clips[] is checked"


def test_image_filenames_must_be_text():
    m = _meta()
    m["episode"]["images"] = {"thumbnail_youtube": 5, "site_images": "a.png"}
    errors = validate_metadata(m)
    assert any("episode.images.thumbnail_youtube" in e for e in errors)
    assert any("episode.images.site_images" in e for e in errors)


@pytest.mark.parametrize("path", TRACKED, ids=lambda p: p.parent.name)
def test_every_tracked_metadata_file_validates(path):
    assert validate_metadata(yaml.safe_load(path.read_text())) == []


# ---- enforcement in the loader ------------------------------------------------------------------

def test_loader_refuses_a_file_that_breaks_the_schema_and_names_the_key(tmp_path):
    p = _write(tmp_path, _meta(youtube={"comments": "maybe"}))
    with pytest.raises(EpisodeMetaError, match="youtube.comments"):
        load_episode_meta(p)


def test_loader_still_accepts_a_valid_file_with_the_new_blocks(tmp_path):
    m = _meta(youtube={"comments": "on"}, social={"episode": {"linkedin_company": "hi"}})
    m["episode"]["recorded_on"] = "2026-11-20"
    assert load_episode_meta(_write(tmp_path, m)).tagline == "Sell like a human"


def test_e46_tracked_file_carries_the_owner_confirmed_choices_and_recording_date():
    """Every value here was confirmed by the owner; none is a pipeline guess."""
    meta = yaml.safe_load((REPO / "episodes/Episode46/SIB_E46_metadata.yaml").read_text())
    assert meta["episode"]["recorded_on"] == "2025-12-29", "the owner confirmed 2025-12-29"
    assert meta["episode"]["links"]["spotify"] == "https://open.spotify.com/episode/25LoMVTGSoy8eWxHSrtSo2"
    s = youtube_settings(meta)
    assert (s.comments, s.made_for_kids, s.age_restricted, s.category, s.language) == \
        ("off", False, False, "Science & Technology", "en-US")
    assert (s.altered_content, s.paid_promotion, s.notify_subscribers, s.visibility) == (False, False, True, "public")


def test_unknown_top_level_and_episode_keys_are_allowed_but_unknown_youtube_and_social_keys_are_not():
    """Pinned on purpose (documented): the file carries pipeline-private keys, so only the two blocks the
    schema owns are closed to typos."""
    m = _meta()
    m["youtub"] = {"comments": "on"}
    m["episode"]["recorded_onn"] = "x"
    assert validate_metadata(m) == []
    assert validate_metadata(_meta(youtube={"commentz": "on"}))
    assert validate_metadata(_meta(social={"episod": {}}))
    assert validate_metadata(_meta(social={"episode": {"tiktok": "x"}}))
