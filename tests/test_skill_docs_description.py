"""The skills that write or relay the YouTube description must state the same rules.

Why: the owner's instruction was "copy the older episodes' template, change only the episode-specific parts" and
"never invent the episode-specific inputs". If a skill drops the sentence, the next session writes a description
from scratch again, which is exactly what this change removed.
"""
from __future__ import annotations

from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parent.parent / ".claude" / "skills"
NAMES = ("sib-youtube-publish", "sib-spotify-publish", "sib-social-drafts", "sib-release-episode",
         "podcast-postprocessing", "sib-site-deploy")
COPY_RULE = ("Copy the previous published episode's description as the structural reference and change only "
             "the episode-specific parts.")
ASK_RULE = ("Ask the owner for missing episode-specific inputs (links mentioned, guest plug, confirmation of bio "
            "facts); never invent them.")
TEMPLATE_FILE = "episodes/_defaults.yaml"


@pytest.mark.parametrize("name", NAMES)
def test_skill_states_the_copy_the_previous_episode_rule(name):
    assert COPY_RULE in (SKILLS / name / "SKILL.md").read_text()


@pytest.mark.parametrize("name", NAMES)
def test_skill_states_the_ask_dont_invent_rule(name):
    assert ASK_RULE in (SKILLS / name / "SKILL.md").read_text()


@pytest.mark.parametrize("name", NAMES)
def test_skill_names_the_one_place_for_show_wide_text(name):
    text = (SKILLS / name / "SKILL.md").read_text()
    assert TEMPLATE_FILE in text and "youtube_description" in text
