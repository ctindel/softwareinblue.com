"""Every thumbnail and cover uses the blue (cornflower) highlight, never red (owner, 2026-12-07).

Why: the 16:9 YouTube thumbnail came from the red D1 render while the square cover came from the blue D2 one.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("rel", [
    "design/gen_sib_exports.py", "design/gen_clip_thumbnails.py", "design/gen_thumbnail_gallery.py",
    "scripts/podcast_lib/commands/thumbnail.py", "scripts/podcast_lib/commands/publish_episode_youtube.py",
    "scripts/podcast_lib/episode_schema.py", "scripts/podcast_lib/release/steps.py",
    "scripts/podcast_lib/spotify_cloak.py",
])
def test_no_code_renders_or_picks_the_red_d1_variant(rel):
    # The renderer module needs macOS fonts at import, so this is pinned on the source for every platform.
    assert not re.findall(r"""["']d1["']""", (REPO / rel).read_text()), rel


def test_an_unreleased_episode_and_the_channel_defaults_set_no_badge():
    for rel in ("episodes/_defaults.yaml", "episodes/Episode46/SIB_E46_metadata.yaml"):
        data = yaml.safe_load((REPO / rel).read_text())
        assert not (data.get("youtube") or {}).get("thumbnail_badge"), rel
