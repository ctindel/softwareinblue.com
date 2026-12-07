"""The D-series file names carry the highlight color, and consumers use those names."""
from pathlib import Path

from scripts.podcast_lib import spotify_cloak
from scripts.podcast_lib.commands.publish_episode_youtube import _default_thumbnail
from scripts.podcast_lib.render_names import render_filename

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_only_d_variants_carry_a_color():
    assert render_filename("d1", "x") == "x-red.png"
    assert render_filename("d2", "x") == "x-blue.png"
    assert render_filename("w1", "x") == "x.png"


def test_publishers_use_the_blue_renders():
    thumbnail = ("d2", "thumbnail-youtube-1920x1080-blue.png")
    assert _default_thumbnail(41).parts[-2:] == thumbnail
    assert spotify_cloak.thumbnail_path(41).parts[-2:] == thumbnail
    assert spotify_cloak.cover_path(41).parts[-2:] == ("d2", "podcast-cover-3000x3000-blue.png")


def test_no_committed_d_render_keeps_a_colorless_name():
    static = REPO_ROOT / "hugosite" / "static" / "img"
    for variant, color in (("d1", "red"), ("d2", "blue")):
        assert [p for p in static.rglob(f"{variant}/*.png") if not p.stem.endswith(f"-{color}")] == []
