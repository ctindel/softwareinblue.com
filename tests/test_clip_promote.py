"""Model output is pending until a human promotes it. Promotion is bound to the
text that was reviewed, never overwrites a live value silently, and keeps every
live value it replaces (each under its own timestamped key)."""
from __future__ import annotations

from scripts.podcast_lib import clip_yaml


def _meta() -> dict:
    return {
        "episode": {"number": 46, "long_description": "", "tagline": "t"},
        "clips": [{"number": 1, "overlay_text": "o", "description": "d", "links": {}}],
    }


def _previous_values(owner: dict, base: str) -> list:
    """Values kept under `<base>_previous_<UTC timestamp>`, oldest first."""
    keys = sorted(k for k in owner if k.startswith(base + "_previous_"))
    return [owner[k] for k in keys]


def _review_and_items(meta, clip_number=None):
    clip_yaml.record_review(meta, clip_number=clip_number)
    return clip_yaml.pending_items(meta, clip_number=clip_number)


def test_describe_and_chapter_output_is_pending_and_never_live() -> None:
    meta = _meta()
    clip_yaml.set_long_description_pending(meta, "model text")
    clip_yaml.set_chapters_pending(meta, [{"timestamp": "00:00:00", "title": "Intro"}])
    assert meta["episode"]["long_description"] == ""
    assert "chapters" not in meta
    kinds = sorted(i.kind for i in clip_yaml.pending_items(meta))
    assert kinds == ["chapters", "long_description"]


def test_unreviewed_pending_is_flagged_and_reviewed_pending_is_not() -> None:
    meta = _meta()
    clip_yaml.set_long_description_pending(meta, "model text")
    (item,) = clip_yaml.pending_items(meta)
    assert item.reviewed is False
    clip_yaml.record_review(meta)
    (item,) = clip_yaml.pending_items(meta)
    assert item.reviewed is True


def test_changed_pending_text_loses_its_review() -> None:
    meta = _meta()
    clip_yaml.set_long_description_pending(meta, "reviewed text")
    clip_yaml.record_review(meta)
    clip_yaml.set_long_description_pending(meta, "swapped after review")
    (item,) = clip_yaml.pending_items(meta)
    assert item.reviewed is False


def test_apply_promotes_long_description_and_chapters_and_clears_pending() -> None:
    meta = _meta()
    clip_yaml.set_long_description_pending(meta, "model text")
    clip_yaml.set_chapters_pending(meta, [{"timestamp": "00:00:00", "title": "Intro"}])
    result = clip_yaml.apply_promotion(meta, _review_and_items(meta), replace=False)
    assert result.still_pending == []
    assert len(result.applied) == 2
    assert meta["episode"]["long_description"] == "model text"
    assert meta["chapters"] == [{"timestamp": "00:00:00", "title": "Intro"}]
    assert "long_description_pending" not in meta["episode"]
    assert "chapters_pending" not in meta


def test_live_long_description_is_not_overwritten_without_replace() -> None:
    meta = _meta()
    meta["episode"]["long_description"] = "hand-written"
    clip_yaml.set_long_description_pending(meta, "model text")
    result = clip_yaml.apply_promotion(meta, _review_and_items(meta), replace=False)
    assert meta["episode"]["long_description"] == "hand-written"
    assert any("long_description" in s for s in result.still_pending)
    assert meta["episode"]["long_description_pending"] == "model text"  # still pending
    assert meta["episode"]["long_description_pending_reviewed_sha256"]  # review kept


def test_replace_keeps_the_old_live_long_description_under_a_timestamped_key() -> None:
    meta = _meta()
    meta["episode"]["long_description"] = "hand-written"
    clip_yaml.set_long_description_pending(meta, "model text")
    clip_yaml.apply_promotion(meta, _review_and_items(meta), replace=True)
    assert meta["episode"]["long_description"] == "model text"
    assert _previous_values(meta["episode"], "long_description") == ["hand-written"]
    assert "long_description_previous" not in meta["episode"]


def test_replace_twice_keeps_the_original_hand_written_text() -> None:
    meta = _meta()
    meta["episode"]["long_description"] = "hand-written"
    clip_yaml.set_long_description_pending(meta, "model one")
    clip_yaml.apply_promotion(meta, _review_and_items(meta), replace=True)
    clip_yaml.set_long_description_pending(meta, "model two")
    clip_yaml.apply_promotion(meta, _review_and_items(meta), replace=True)
    assert meta["episode"]["long_description"] == "model two"
    assert _previous_values(meta["episode"], "long_description") == ["hand-written", "model one"]


def test_drafts_differing_from_a_hand_edit_are_reported_and_kept_pending() -> None:
    meta = _meta()
    meta["clips"][0]["drafts"] = {"x": "hand-edited tweet"}
    clip_yaml.set_pending_drafts(meta, clip_number=1, drafts={"x": "model tweet", "tiktok": "tt"})
    result = clip_yaml.apply_promotion(meta, _review_and_items(meta, 1), replace=False)
    c1 = meta["clips"][0]
    assert c1["drafts"] == {"x": "hand-edited tweet", "tiktok": "tt"}
    assert c1["drafts_pending"] == {"x": "model tweet"}
    assert any("x" in s and "differs" in s for s in result.still_pending)
    assert result.applied == ["Clip 1: drafts: tiktok"]


def test_partial_promotion_keeps_the_review_of_what_remains() -> None:
    # The remaining text is a subset of what the human reviewed, so it stays reviewed.
    meta = _meta()
    meta["clips"][0]["drafts"] = {"x": "hand-edited tweet"}
    clip_yaml.set_pending_drafts(meta, clip_number=1, drafts={"x": "model tweet", "tiktok": "tt"})
    clip_yaml.apply_promotion(meta, _review_and_items(meta, 1), replace=False)
    (item,) = clip_yaml.pending_items(meta, clip_number=1)
    assert item.value == {"x": "model tweet"}
    assert item.reviewed is True


def test_drafts_replace_keeps_the_old_draft_under_a_timestamped_key() -> None:
    meta = _meta()
    meta["clips"][0]["drafts"] = {"x": "hand-edited tweet"}
    clip_yaml.set_pending_drafts(meta, clip_number=1, drafts={"x": "model tweet"})
    clip_yaml.apply_promotion(meta, _review_and_items(meta, 1), replace=True)
    c1 = meta["clips"][0]
    assert c1["drafts"] == {"x": "model tweet"}
    assert _previous_values(c1, "drafts") == [{"x": "hand-edited tweet"}]


def test_record_review_only_marks_the_items_it_is_given() -> None:
    meta = _meta()
    clip_yaml.set_long_description_pending(meta, "episode text")
    clip_yaml.set_pending_drafts(meta, clip_number=1, drafts={"x": "tw"})
    items = clip_yaml.pending_items(meta)
    only_clip = [i for i in items if i.kind == "drafts"]
    clip_yaml.record_items(meta, only_clip)
    reviewed = {i.label: i.reviewed for i in clip_yaml.pending_items(meta)}
    assert reviewed == {"Full Episode: long_description": False, "Clip 1: drafts": True}


def test_pending_items_for_one_clip_excludes_episode_level_output() -> None:
    meta = _meta()
    clip_yaml.set_long_description_pending(meta, "model text")
    clip_yaml.set_pending_drafts(meta, clip_number=1, drafts={"x": "tw"})
    items = clip_yaml.pending_items(meta, clip_number=1)
    assert [i.kind for i in items] == ["drafts"]


def test_null_pending_and_drafts_keys_are_tolerated() -> None:
    meta = _meta()
    meta["clips"][0]["drafts_pending"] = None
    meta["episode"]["long_description_pending"] = None
    assert clip_yaml.pending_items(meta) == []


def test_clip_numbers_match_with_surrounding_spaces() -> None:
    meta = _meta()
    meta["clips"][0]["number"] = " 1 "
    clip_yaml.set_pending_drafts(meta, clip_number=1, drafts={"x": "tw"})
    assert [i.label for i in clip_yaml.pending_items(meta, clip_number=1)] == ["Clip 1: drafts"]


def test_content_digest_is_stable_for_equal_values() -> None:
    assert clip_yaml.content_digest({"a": "1"}) == clip_yaml.content_digest({"a": "1"})
    assert clip_yaml.content_digest({"a": "1"}) != clip_yaml.content_digest({"a": "2"})


def test_unreviewed_partial_promotion_pops_the_stale_review_key() -> None:
    # The review recorded for an earlier text must not vouch for what is still pending now.
    meta = _meta()
    clip = meta["clips"][0]
    clip["drafts"] = {"x": "hand-edited tweet"}
    clip["drafts_pending"] = {"x": "model tweet", "tiktok": "tt"}
    clip["drafts_pending_reviewed_sha256"] = "stale-digest"
    items = clip_yaml.pending_items(meta, clip_number=1)
    assert items and not items[0].reviewed
    result = clip_yaml.apply_promotion(meta, items, replace=False)
    assert clip["drafts_pending"] == {"x": "model tweet"}  # tiktok went live, x is kept pending
    assert result.still_pending
    assert "drafts_pending_reviewed_sha256" not in clip


def test_keep_previous_adds_a_suffix_when_two_replacements_share_a_timestamp(monkeypatch) -> None:
    from datetime import datetime, timezone

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 2, 3, 4, 5, 6, tzinfo=timezone.utc)

    monkeypatch.setattr(clip_yaml, "datetime", _Frozen)
    owner: dict = {}
    clip_yaml._keep_previous(owner, "long_description", "first")
    clip_yaml._keep_previous(owner, "long_description", "second")
    base = "long_description_previous_20260102T030405000006Z"
    assert sorted(owner) == [base, base + "_2"]
    assert owner[base] == "first"
    assert owner[base + "_2"] == "second"

