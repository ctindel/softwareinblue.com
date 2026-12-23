"""The clip quote gate: a clip is not built, scheduled or published until its quote is approved and its cards exist.

The tests encode WHY: the owner's rule is "all clips should have a quote picked out before the clip itself is even
built". The 2026-12-22 audit found 82 of 166 clips with no recorded quote and 14 with no card, and nothing that refused
them. So a missing piece must refuse (never pass silently), the message must name the piece and every refused clip,
and the only way past is an explicit flag.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from scripts.podcast_lib import clip_quote_gate as gate

pytestmark = pytest.mark.quote_gate

CARDS = ("short-tiktok-1080x1920-blue.png", "thumbnail-youtube-1920x1080-blue.png")


def card_dir(repo: Path, ep: int, n: int) -> Path:
    return repo / "hugosite/static/img/episode" / f"Episode{ep:02d}" / f"Clip{n}" / "d2"


def add_cards(repo: Path, ep: int, n: int, names=CARDS) -> None:
    d = card_dir(repo, ep, n)
    d.mkdir(parents=True, exist_ok=True)
    for name in names:
        (d / name).write_bytes(b"png")


def good(n: int = 1, **over) -> dict:
    return {"number": n, "overlay_text": "Cameras will not solve it", "overlay_highlight": "will not solve", **over}


def test_a_clip_with_an_approved_quote_and_both_cards_passes(tmp_path):
    add_cards(tmp_path, 43, 1)
    assert gate.clip_problems({"clips": [good()]}, 43, 1, tmp_path) == []


def test_a_missing_quote_is_named(tmp_path):
    add_cards(tmp_path, 43, 1)
    (p,) = gate.clip_problems({"clips": [{"number": 1}]}, 43, 1, tmp_path)
    assert "overlay_text" in p


def test_a_clip_with_quote_and_cards_but_no_highlight_passes(tmp_path):
    """Why: no YAML stores the highlight today, so requiring it would block correctly carded clips (E42 clip 14)."""
    add_cards(tmp_path, 43, 1)
    assert gate.clip_problems({"clips": [good(overlay_highlight="")]}, 43, 1, tmp_path) == []
    assert gate.clip_problems({"clips": [{"number": 1, "overlay_text": "Short quote"}]}, 43, 1, tmp_path) == []


def test_a_highlight_over_six_words_is_refused_when_present(tmp_path):
    add_cards(tmp_path, 43, 1)
    (p,) = gate.clip_problems({"clips": [good(overlay_text="a b c d e f g h", overlay_highlight="a b c d e f g")]},
                              43, 1, tmp_path)
    assert "6 words" in p


def test_a_highlight_that_is_not_in_the_quote_is_refused(tmp_path):
    """Why: the card painter only highlights a verbatim substring, so anything else paints no highlight."""
    add_cards(tmp_path, 43, 1)
    (p,) = gate.clip_problems({"clips": [good(overlay_highlight="will always solve")]}, 43, 1, tmp_path)
    assert "verbatim" in p


def test_a_quote_over_45_characters_is_refused_but_45_passes(tmp_path):
    add_cards(tmp_path, 43, 1)
    ok = "x" * 40 + " abcd"
    assert gate.clip_problems({"clips": [good(overlay_text=ok, overlay_highlight="abcd")]}, 43, 1, tmp_path) == []
    (p,) = gate.clip_problems({"clips": [good(overlay_text=ok + "e", overlay_highlight="abcd")]}, 43, 1, tmp_path)
    assert "46" in p and "45" in p


def test_each_missing_card_is_named_by_file(tmp_path):
    add_cards(tmp_path, 43, 1, names=CARDS[:1])
    (p,) = gate.clip_problems({"clips": [good()]}, 43, 1, tmp_path)
    assert CARDS[1] in p and CARDS[0] not in p


def test_a_clip_that_is_not_in_the_metadata_is_refused(tmp_path):
    add_cards(tmp_path, 43, 2)
    (p,) = gate.clip_problems({"clips": [good(1)]}, 43, 2, tmp_path)
    assert "no clip 2" in p


def write_episode(repo: Path, ep: int, clips: list) -> None:
    import yaml
    d = repo / "episodes" / f"Episode{ep:02d}"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"SIB_E{ep:02d}_metadata.yaml").write_text(yaml.safe_dump({"episode": {"number": ep}, "clips": clips}))


def test_require_lists_every_refused_clip_including_legacy_episodes_with_no_data(tmp_path):
    """Why: a legacy episode with no quotes must not pass silently, and the refusal is the to-do list."""
    write_episode(tmp_path, 43, [good(1), {"number": 2}])
    add_cards(tmp_path, 43, 1)
    with pytest.raises(gate.QuoteGateError) as e:
        gate.require([(43, 1), (43, 2), (29, 3)], tmp_path)
    text = str(e.value)
    assert "E43 clip 2" in text and "E29 clip 3" in text and "E43 clip 1" not in text
    assert "--allow-missing-quote" in text


def test_require_passes_when_every_clip_passes(tmp_path):
    write_episode(tmp_path, 43, [good(1)])
    add_cards(tmp_path, 43, 1)
    gate.require([(43, 1)], tmp_path)


def test_the_override_lets_it_through_but_still_says_what_was_skipped(tmp_path, capsys):
    gate.require([(29, 3)], tmp_path, allow=True)
    assert "E29 clip 3" in capsys.readouterr().err


def test_given_metadata_is_used_instead_of_the_file(tmp_path):
    add_cards(tmp_path, 43, 1)
    gate.require([(43, 1)], tmp_path, meta={"clips": [good(1)]})
    with pytest.raises(gate.QuoteGateError):
        gate.require([(43, 1)], tmp_path, meta={"clips": [{"number": 1}]})
