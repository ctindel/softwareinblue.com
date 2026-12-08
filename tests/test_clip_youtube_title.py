"""The YouTube title of every clip (16:9 and vertical Short) follows the channel's published format:
`Episode N | Clip M | Guest Name | Title at Company`.

Why: viewers browse the channel by episode and clip number, and the full episode is titled
`Episode N | Guest Name | Title at Company` (episode.hugo_title). A clip titled from its overlay text
breaks that series. YouTube caps titles at 100 characters, so an over-long title is refused with a
message naming the field to shorten; a silently cut title would publish a wrong guest title.
"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from scripts.podcast_lib.posting import clip_youtube_title
from tests.release_fakes import META


def _meta(**guest) -> dict:
    m = copy.deepcopy(META)
    m["episode"]["guest"].update(guest)
    m["clips"] = [{"number": 4, "overlay_text": "An overlay that must not be the title"}]
    return m


def test_title_is_episode_clip_guest_and_short_title():
    m = _meta(full_name="Tanya Bragin", short_title="VP of Product and Marketing at ClickHouse")
    m["episode"]["number"] = 42
    assert clip_youtube_title(m, 4) == "Episode 42 | Clip 4 | Tanya Bragin | VP of Product and Marketing at ClickHouse"


def test_title_part_matches_the_full_episode_title():
    """The clip title is the episode's hugo_title with `Clip M` inserted after the episode number."""
    m = _meta()
    assert clip_youtube_title(m, 4) == m["episode"]["hugo_title"].replace("Episode 46 |", "Episode 46 | Clip 4 |")


def test_title_never_comes_from_the_overlay_text():
    assert "overlay" not in clip_youtube_title(_meta(), 4)


def test_title_over_100_characters_is_refused_not_truncated():
    with pytest.raises(ValueError, match=r"101 .*limit is 100.*short_title"):
        clip_youtube_title(_meta(short_title="x" * (101 - len("Episode 46 | Clip 4 | Jenny White | "))), 4)


def test_title_of_exactly_100_characters_is_allowed():
    t = clip_youtube_title(_meta(short_title="x" * (100 - len("Episode 46 | Clip 4 | Jenny White | "))), 4)
    assert len(t) == 100


@pytest.mark.parametrize("field", ["full_name", "short_title"])
def test_missing_guest_field_is_refused(field):
    with pytest.raises(ValueError, match=field):
        clip_youtube_title(_meta(**{field: "  "}), 4)


def test_unknown_clip_is_refused():
    with pytest.raises(ValueError, match="clip 9"):
        clip_youtube_title(_meta(), 9)


def test_limit_counts_utf16_units_like_youtube_not_python_characters():
    """F-3: an emoji is 2 UTF-16 units. 99 Python characters with one emoji are 100 units (allowed);
    one more character is 101 units and refused even though len() would say 100."""
    prefix = "Episode 46 | Clip 4 | Jenny White | "
    fits = "\U0001F600" + "x" * (98 - len(prefix))
    assert len(clip_youtube_title(_meta(short_title=fits), 4)) == 99
    over = fits + "x"
    assert len(prefix + over) == 100  # len() alone would let this through
    with pytest.raises(ValueError, match=r"101 .*limit is 100"):
        clip_youtube_title(_meta(short_title=over), 4)


REPO = Path(__file__).resolve().parent.parent


def _episodes_with_clips() -> list[Path]:
    paths = sorted(REPO.glob("episodes/Episode*/SIB_E*_metadata.yaml"))
    with_clips = [p for p in paths if (yaml.safe_load(p.read_text()) or {}).get("clips")]
    assert with_clips, "no tracked episode has clips; this test would check nothing"
    return with_clips


@pytest.mark.parametrize("path", _episodes_with_clips(), ids=lambda p: p.parent.name)
def test_every_tracked_clip_title_fits_youtubes_100_limit(path):
    """publish-clip-youtube refuses an over-long title at posting time; catch it here instead, per episode,
    so the owner shortens guest.short_title before a clip is due."""
    meta = yaml.safe_load(path.read_text())
    for clip in meta["clips"]:
        clip_youtube_title(meta, clip["number"])  # raises with the title and its length when over 100


def test_ep45_short_title_is_the_owner_chosen_value():
    """Owner decision (PR 32): the Ep45 clip titles were 107-108 characters with the long short_title."""
    meta = yaml.safe_load((REPO / "episodes/Episode45/SIB_E45_metadata.yaml").read_text())
    assert meta["episode"]["guest"]["short_title"] == "CPET Director at Columbia Teachers College"
    assert clip_youtube_title(meta, 12) == \
        "Episode 45 | Clip 12 | Dr. Roberta Lenger Kang | CPET Director at Columbia Teachers College"
