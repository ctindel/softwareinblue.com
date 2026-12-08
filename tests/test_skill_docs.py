"""Doc consistency for the release skills: a skill whose loop can reach the `sync_assets` step must say so where it
tells the agent to stop on exit 1.

Why: `sync_assets` is non-blocking, but `advance` exits 1 for any failed step. A skill that stops on exit 1 with no
exception would turn a Drive problem after a good deploy into a stopped site publish. The skills that can reach the
step are computed from the code (the `--only` selection of each `advance` line), not listed by hand.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts.podcast_lib.release import steps
from scripts.podcast_lib.release.advance import select

REPO = Path(__file__).resolve().parent.parent
SKILLS = sorted((REPO / ".claude" / "skills").glob("sib-*/SKILL.md"))
EXCEPTION = "`sync_assets` alone"  # the marker every exit-1 stop row of an affected skill must carry
ADVANCE = re.compile(r"release advance\b")
ONLY = re.compile(r"--only\s+([\w-]+)")


def reaches_sync(text: str) -> bool:
    for line in text.splitlines():
        if not ADVANCE.search(line):
            continue
        only = ONLY.findall(line)
        if not only or "sync_assets" in {s.name for s in select(steps.build_steps(), only)}:
            return True
    return False


def stop_rows(text: str) -> list[str]:
    """The exit-code table rows for exit 1 (the rows that tell the agent what to do on a failure)."""
    return [ln for ln in text.splitlines() if ln.startswith("| 1 |")]


def affected() -> list[Path]:
    return [p for p in SKILLS if reaches_sync(p.read_text()) and stop_rows(p.read_text())]


def test_the_skills_that_can_reach_sync_assets_are_found_from_the_code():
    """Why: the check must not pass by finding nothing. The two loops that run `advance` over the publish-site group
    or the whole table are the ones that can see a sync failure."""
    names = {p.parent.name for p in affected()}
    assert {"sib-publish-site", "sib-release-episode"} <= names


@pytest.mark.parametrize("path", affected(), ids=lambda p: p.parent.name)
def test_every_exit_1_stop_row_of_an_affected_skill_has_the_sync_assets_exception(path):
    """Why: without the exception the agent stops, and a Drive failure stops the publish. With it, the agent relays the
    failure loudly and keeps polling the other steps."""
    rows = stop_rows(path.read_text())
    assert rows
    for row in rows:
        assert EXCEPTION in row, f"{path.parent.name}: exit 1 row has no sync_assets exception: {row[:90]}"


HANDOFF_RULE = ("MANDATORY: whenever a draft is ready for the owner's click, the assistant MUST print the DRAFT READY "
                "block (the review URL, the checklist, what to click, and what happens next)")
HANDOFF_SKILLS = ["sib-youtube-publish", "sib-publish-episode", "sib-release-episode"]


@pytest.mark.parametrize("skill", HANDOFF_SKILLS)
def test_the_handoff_rule_is_mandatory_in_each_skill_that_can_hand_over_a_draft(skill):
    """Why: the owner must not hunt for the Studio link. A skill without the rule lets the assistant ask instead."""
    text = (REPO / ".claude" / "skills" / skill / "SKILL.md").read_text()
    assert HANDOFF_RULE in text, f"{skill}: the mandatory DRAFT READY rule is missing"
    assert "must not ask the owner to find the link" in text, skill


def test_the_postprocessing_skill_carries_the_handoff_rule_too():
    text = (REPO / ".claude" / "skills" / "podcast-postprocessing" / "SKILL.md").read_text()
    assert HANDOFF_RULE in text
