"""Guest name and title on the A/C/W thumbnails (design/gen_sib_exports.py).

Why: the title was parsed from the Hugo episode title. Episode 20 has two guests, and the old title
"Episode 20 | Rory Trifon, ... | Bobby Zeik, Artist | Art and NFTs" put "Bobby Zeik, Artist | Art and NFTs"
under Rory Trifon's name; after the titles moved to "#20 ... — Rory Trifon & Bobby Zeik" it printed the
slug "rorytrifon". The owner chose Rory Trifon for Episode 20's art, so his own title (from his guest page)
lives in episode.guest of the metadata YAML, and the generator must prefer it for that guest only.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "design"))


@pytest.fixture(scope="module")
def gct():
    if not Path("/System/Library/Fonts/SFNS.ttf").exists():
        pytest.skip("SF Pro (SFNS.ttf) is macOS-only")
    import gen_clip_thumbnails
    return gen_clip_thumbnails


def test_episode20_rory_gets_his_own_title(gct) -> None:
    exp = gct.load_exports("20", "rorytrifon")
    assert exp.GUEST_NAME == "Rory Trifon"
    assert exp.GUEST_TITLE == "President of the Estate of Richard Bernstein"
    assert exp.GUEST_TITLE_SHORT == "President, Richard Bernstein Estate"
    assert "Bobby" not in exp.GUEST_TITLE + exp.GUEST_TITLE_SHORT


def test_episode20_metadata_title_is_not_given_to_the_other_guest(gct) -> None:
    # Why: episode.guest describes one guest; rendering the episode for Bobby Zeik must not call him
    # President of the Richard Bernstein Estate.
    exp = gct.load_exports("20", "bobbyzeik")
    assert exp.GUEST_NAME == "Bobby Zeik"
    assert "Bernstein" not in exp.GUEST_TITLE + exp.GUEST_TITLE_SHORT


def test_metadata_guest_title_wins_over_the_hugo_title(gct) -> None:
    # Episode 45 has both; the metadata values are the curated ones.
    exp = gct.load_exports("45", "robertakang")
    assert exp.GUEST_TITLE == exp.EPISODE_META.guest.full_title
    assert exp.GUEST_TITLE_SHORT == exp.EPISODE_META.guest.short_title
