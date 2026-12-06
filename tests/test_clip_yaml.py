"""Metadata YAML cache. The YAML is hand-edited and shared with other commands:
sheet data must never silently overwrite a value the user already wrote, and a
write must never lose an edit made while a slow model call was running."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from scripts.podcast_lib import clip_yaml, yaml_io
from scripts.podcast_lib.clips_sheet import ClipDef, ClipSheetError


def _meta() -> dict:
    return {
        "episode": {"number": 46, "long_description": "", "links": {"youtube_full": "https://youtu.be/x"}},
        "clips": [
            {
                "number": 1,
                # Unquoted HH:MM:SS is read back as a string by PyYAML.
                "timestamp_start": "00:05:02",
                "timestamp_end": "00:06:36",
                "quote_starts_with": "old start",
                "quote_ends_with": "",
                "description": "hand-written description",
                "overlay_text": "",
                "links": {"youtube": ""},
            },
        ],
    }


def _clip(number: int, **kw) -> ClipDef:
    base = dict(number=number, start_s=302.0, end_s=396.0, start_quote="new start",
                end_quote="new end", description="sheet desc", overlay="sheet overlay")
    base.update(kw)
    return ClipDef(**base)


def test_cache_fills_missing_keys_and_keeps_user_values() -> None:
    meta = _meta()
    warnings = clip_yaml.cache_clips(meta, [_clip(1)])
    c1 = meta["clips"][0]
    assert c1["description"] == "hand-written description"  # user wins
    assert c1["overlay_text"] == "sheet overlay"            # empty → filled
    assert c1["quote_ends_with"] == "new end"               # empty → filled
    assert c1["quote_starts_with"] == "old start"          # differs → kept, warned
    assert any("quote_starts_with" in w for w in warnings)


def test_cache_accepts_sexagesimal_int_timestamps_without_warning() -> None:
    meta = _meta()
    meta["clips"][0]["timestamp_start"] = 302  # what PyYAML yields for an unquoted 00:05:02
    warnings = clip_yaml.cache_clips(meta, [_clip(1)])
    assert not any("timestamp" in w for w in warnings)


def test_cache_appends_new_clip_with_publisher_shape() -> None:
    meta = _meta()
    clip_yaml.cache_clips(meta, [_clip(2, start_s=3600.0 + 5.0, end_s=3600.0 + 65.0)])
    new = meta["clips"][1]
    assert new["number"] == 2
    assert new["timestamp_start"] == "01:00:05"
    assert new["timestamp_end"] == "01:01:05"
    assert set(new["links"]) == {"youtube", "posted_tiktok", "posted_linkedin", "posted_twitter"}


def test_mixed_string_and_int_clip_numbers_merge_without_duplicates() -> None:
    meta = _meta()
    meta["clips"][0]["number"] = "1"  # hand-typed quoted number
    clip_yaml.cache_clips(meta, [_clip(1), _clip(2, start_s=400.0, end_s=410.0)])
    assert [c["number"] for c in meta["clips"]] == [1, 2]


def test_pending_drafts_are_stored_apart_from_published_drafts() -> None:
    meta = _meta()
    clip_yaml.set_pending_drafts(meta, clip_number=1, drafts={"x": "tweet"})
    c1 = meta["clips"][0]
    assert c1["drafts_pending"] == {"x": "tweet"}
    assert "drafts" not in c1






def test_set_drafts_on_clip_keeps_other_fields() -> None:
    meta = _meta()
    clip_yaml.set_drafts(meta, clip_number=1, drafts={"x": "tweet", "linkedin": "post"})
    c1 = meta["clips"][0]
    assert c1["drafts"] == {"x": "tweet", "linkedin": "post"}
    assert c1["description"] == "hand-written description"


def test_set_drafts_tolerates_a_null_drafts_key() -> None:
    meta = _meta()
    meta["clips"][0]["drafts"] = None  # `drafts:` with nothing after it
    clip_yaml.set_drafts(meta, clip_number=1, drafts={"x": "tweet"})
    assert meta["clips"][0]["drafts"] == {"x": "tweet"}


def test_set_drafts_on_episode_merges_platform_keys() -> None:
    meta = _meta()
    clip_yaml.set_drafts(meta, clip_number=None, drafts={"x": "one"})
    clip_yaml.set_drafts(meta, clip_number=None, drafts={"tiktok": "two"})
    assert meta["episode"]["drafts"] == {"x": "one", "tiktok": "two"}


def test_clip_defs_prefer_yaml_values_over_the_sheet() -> None:
    meta = _meta()
    meta["clips"][0]["overlay_text"] = "Hand-written overlay"
    meta["clips"][0]["timestamp_start"] = 303  # sexagesimal int read by PyYAML
    (c1,) = clip_yaml.clip_defs_from_meta(meta)
    assert c1.start_s == 303.0
    assert c1.overlay == "Hand-written overlay"
    assert c1.start_quote == "old start"


def test_clip_defs_missing_timestamp_is_a_loud_error() -> None:
    meta = _meta()
    meta["clips"][0]["timestamp_end"] = ""
    with pytest.raises(ClipSheetError, match="timestamp_end"):
        clip_yaml.clip_defs_from_meta(meta)






def test_file_round_trip_preserves_timestamp_strings(tmp_path: Path) -> None:
    p = tmp_path / "SIB_E46_metadata.yaml"
    meta = _meta()
    clip_yaml.cache_clips(meta, [_clip(1)])
    clip_yaml.save_metadata(p, meta)
    reloaded = clip_yaml.load_metadata(p)
    assert reloaded["clips"][0]["timestamp_start"] == "00:05:02"
    assert yaml.safe_load(p.read_text())["clips"][0]["number"] == 1


def test_round_trip_past_ten_hours_keeps_timestamp_a_string(tmp_path: Path) -> None:
    # "10:00:05" would read back as a sexagesimal int if it were written unquoted.
    p = tmp_path / "SIB_E46_metadata.yaml"
    meta = _meta()
    clip_yaml.cache_clips(meta, [_clip(2, start_s=36005.0, end_s=36065.0)])
    clip_yaml.save_metadata(p, meta)
    reloaded = clip_yaml.load_metadata(p)
    new = next(c for c in reloaded["clips"] if c["number"] == 2)
    assert new["timestamp_start"] == "10:00:05"
    assert new["timestamp_end"] == "10:01:05"


def test_save_is_atomic_when_the_dump_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p = tmp_path / "SIB_E46_metadata.yaml"
    p.write_text("episode:\n  number: 46\n")

    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(yaml_io.yaml, "safe_dump", boom)
    with pytest.raises(RuntimeError):
        clip_yaml.save_metadata(p, _meta())
    assert p.read_text() == "episode:\n  number: 46\n"
    assert [x.name for x in tmp_path.iterdir()] == [p.name]  # no temp file left behind


def test_update_metadata_rereads_so_an_edit_made_during_a_slow_call_survives(tmp_path: Path) -> None:
    p = tmp_path / "SIB_E46_metadata.yaml"
    clip_yaml.save_metadata(p, _meta())
    stale = clip_yaml.load_metadata(p)          # what the command read at startup

    # Another editor saves while the model call runs.
    hand = clip_yaml.load_metadata(p)
    hand["clips"][0]["description"] = "edited by hand during the model call"
    clip_yaml.save_metadata(p, hand)

    clip_yaml.update_metadata(p, lambda m: clip_yaml.set_pending_drafts(
        m, clip_number=1, drafts={"x": "tweet"}))
    final = clip_yaml.load_metadata(p)
    assert final["clips"][0]["description"] == "edited by hand during the model call"
    assert final["clips"][0]["drafts_pending"] == {"x": "tweet"}
    assert stale["clips"][0]["description"] == "hand-written description"


def test_empty_yaml_file_is_rejected_not_treated_as_empty_mapping(tmp_path: Path) -> None:
    p = tmp_path / "SIB_E46_metadata.yaml"
    p.write_text("")
    with pytest.raises(ValueError, match="empty"):
        clip_yaml.load_metadata(p)


@pytest.mark.parametrize("raw,expected", [(" 4 ", 4), (4, 4), ("12", 12)])
def test_clip_numbers_accept_integers_and_padded_digit_strings(raw, expected) -> None:
    assert clip_yaml.coerce_clip_number(raw) == expected


@pytest.mark.parametrize("raw", [True, 4.7, 4.0, float("inf"), "4.0", "inf", "x", "", None, -1])
def test_clip_numbers_reject_bools_floats_and_non_integers(raw) -> None:
    with pytest.raises(ClipSheetError):
        clip_yaml.coerce_clip_number(raw)
