"""No "NEW" badge unless asked for, next to the blue-only rule pinned in test_render_names.py (owner, 2026-12-07).
"""
from __future__ import annotations

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent


def test_an_unreleased_episode_and_the_channel_defaults_set_no_badge():
    for rel in ("episodes/_defaults.yaml", "episodes/Episode46/SIB_E46_metadata.yaml"):
        data = yaml.safe_load((REPO / rel).read_text())
        assert not (data.get("youtube") or {}).get("thumbnail_badge"), rel
