from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from scripts.podcast_lib.release import events, retro
from scripts.podcast_lib.release.advance import Outcome, Step, advance
from scripts.podcast_lib.release.state import ReleaseState
from tests.release_fakes import T0, FakeIO

REPO = Path(__file__).resolve().parent.parent


def _at(s):
    return T0 + timedelta(seconds=s)


def test_event_log_is_append_only_jsonl_with_a_fixed_schema(tmp_path):
    log = tmp_path / "e.jsonl"
    events.append(log, 46, T0, "tick", exit_code=3, only=[])
    events.append(log, 46, T0, "answer", key="tagline", had_default=True, changed_default=True)
    lines = log.read_text().splitlines()
    assert len(lines) == 2 and json.loads(lines[0]) == {
        "at": T0.isoformat(), "episode": 46, "type": "tick", "exit_code": 3, "only": []}
    assert events.read(log)[1]["key"] == "tagline"
    assert events.read(tmp_path / "none.jsonl") == []


def test_event_schema_rejects_unknown_types_and_extra_or_missing_fields(tmp_path):
    log = tmp_path / "e.jsonl"
    with pytest.raises(events.EventError):
        events.append(log, 46, T0, "gossip", text="x")
    with pytest.raises(events.EventError):
        events.append(log, 46, T0, "tick", exit_code=3)
    with pytest.raises(events.EventError):  # an answer's value must never reach the log
        events.append(log, 46, T0, "answer", key="k", had_default=False, changed_default=False, value="secret")
    assert not log.exists()


def test_engine_logs_transitions_ticks_and_the_broken_link_of_a_failure(tmp_path):
    def boom(ctx, state, go):
        raise RuntimeError("x")
    steps = [Step("a", "g", lambda c, s, go: Outcome("done", "fine")), Step("b", "g", boom, link="Spotify publish")]
    io = FakeIO(tmp_path)
    state = ReleaseState.new(tmp_path / "state.json", 46, ["a", "b"], T0)
    advance(state, steps, io.ctx)
    log = events.read(events.events_path(state.path))
    assert [(e["type"], e.get("step"), e.get("to")) for e in log] == [
        ("transition", "a", "done"), ("transition", "b", "failed"), ("tick", None, None)]
    assert log[1]["link"] == "Spotify publish" and log[0]["link"] == "" and log[2]["exit_code"] == 1


def _ev(s, type, **f):
    return {"at": _at(s).isoformat(), "episode": 46, "type": type, **f}


def _tr(s, step, a, b, link="", message=""):
    return _ev(s, "transition", step=step, to=b, message=message, link=link, **{"from": a})


def test_retro_data_measures_waits_user_blocks_failures_retries_and_corrections(tmp_path):
    state = ReleaseState.new(tmp_path / "s.json", 46, ["wait_anchor_feed", "spotify_publish", "guest_page"], T0)
    state.transition("wait_anchor_feed", "waiting", _at(0))
    state.transition("wait_anchor_feed", "done", _at(900))
    log = [
        _tr(0, "wait_anchor_feed", "pending", "waiting"),
        _ev(0, "tick", exit_code=3, only=[]),
        _tr(300, "wait_anchor_feed", "waiting", "waiting"),
        _ev(300, "tick", exit_code=3, only=[]),
        _tr(900, "wait_anchor_feed", "waiting", "done"),
        _tr(900, "guest_page", "pending", "blocked_on_user"),
        _tr(4500, "guest_page", "blocked_on_user", "done"),
        _tr(1000, "spotify_publish", "pending", "failed", link="Spotify publish", message="Spotify publish: rc=1"),
        _ev(1100, "override", action="retry", step="spotify_publish", note=""),
        _ev(1200, "answer", key="youtube_visibility", had_default=True, changed_default=True),
        _ev(1200, "answer", key="tagline", had_default=False, changed_default=False),
        _ev(1300, "override", action="mark", step="social_drafts", note="done by hand"),
        _ev(4500, "tick", exit_code=5, only=[]),
    ]
    r = retro.retro_data(state, log, _at(5000))
    w = r["steps"]["wait_anchor_feed"]
    assert (w["wait_s"], w["polls"], w["duration_s"], w["status"]) == (900.0, 1, 900.0, "done")
    assert r["steps"]["guest_page"]["blocked_on_user_s"] == 3600.0
    s = r["steps"]["spotify_publish"]
    assert s["retries"] == 1 and s["failures"] == [
        {"at": _at(1000).isoformat(), "link": "Spotify publish", "message": "Spotify publish: rc=1"}]
    assert r["ticks"] == 3 and r["tick_exit_codes"] == {"3": 2, "5": 1}
    assert r["answers"] == 2 and r["answers_that_corrected_a_default"] == ["youtube_visibility"]
    assert [o["action"] for o in r["manual_overrides"]] == ["retry", "mark"]
    assert r["terminal"] == "in_progress"


def test_retro_data_counts_a_still_open_user_block_up_to_now(tmp_path):
    state = ReleaseState.new(tmp_path / "s.json", 46, ["guest_page"], T0)
    state.transition("guest_page", "blocked_on_user", T0)
    r = retro.retro_data(state, [_tr(0, "guest_page", "pending", "blocked_on_user")], _at(600))
    assert r["steps"]["guest_page"]["blocked_on_user_s"] == 600.0 and r["terminal"] == "blocked_on_user"


# ---- guardrail validator -------------------------------------------------------

GUARD_TEXT = "# retro\n\n## Guardrails\n\n- never edit this\n\n## Next\n"
SKILLS = ("sib-intake", "sib-release-episode", "sib-retrospective", "sib-clips", "sib-thumbnails",
          "sib-transcribe", "sib-guest-page")
PROPOSAL = ".claude/skills/sib-clips/SKILL.md.proposed"
CHANGELOG = ".claude/skills/sib-release-episode/CHANGELOG.md"
PLAN = "docs/superpowers/plans/2026-12-05-sib-release-automation.md"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A tiny repo with the skill set and a guard file whose Guardrails hash is the pinned one."""
    r = tmp_path / "r"
    for n in SKILLS:
        (r / ".claude" / "skills" / n).mkdir(parents=True)
        (r / ".claude" / "skills" / n / "SKILL.md").write_text(f"# {n}\n\nNever publish without go_{n}.\n")
    (r / retro.GUARDRAILS_SKILL).write_text(GUARD_TEXT)
    (r / CHANGELOG).write_text("# changelog\n")
    (r / PLAN).parent.mkdir(parents=True)
    (r / PLAN).write_text("# plan\n")
    monkeypatch.setattr(retro, "GUARDRAILS_SHA256", retro.guardrails_hash(GUARD_TEXT))
    return r


def _before(repo_, rels=()):
    """Pre-retro copies of whatever exists in the repo right now."""
    snap = {rel: (repo_ / rel).read_text() for rel in rels if (repo_ / rel).exists()}
    return snap.get


def test_retro_may_write_a_proposal_the_changelog_and_the_plan(repo):
    (repo / PROPOSAL).write_text("# proposed\nwait 5 minutes for the build\n")
    before = _before(repo, [CHANGELOG, PLAN])
    (repo / CHANGELOG).write_text("# changelog\n## 2026-12-05 - Episode 46\n- evidence: x\n")
    assert retro.validate_retro_edits([PROPOSAL, CHANGELOG, PLAN], repo, before) == []
    assert retro.validate_retro_edits([], repo) == []


@pytest.mark.parametrize("path", [
    "scripts/podcast_lib/release/steps.py",                  # never the python code
    "podcast.py",
    "scripts/podcast_lib/.env",                              # never secrets
    ".claude/skills/podcast-postprocessing/SKILL.md",        # not a sib-* skill
    ".claude/skills/sib-clips/helper.py",
    ".claude/skills/sib-clips/nested/SKILL.md",
    ".claude/skills/sib-clips/../../settings.json",
    ".claude/settings.json",
    "amplify.yml",
])
def test_retro_edits_outside_the_allowed_files_are_rejected(repo, path):
    errors = retro.validate_retro_edits([path], repo)
    assert len(errors) == 1 and path.split("/")[-1] in errors[0]


def test_direct_skill_edits_are_refused_by_default_the_retro_writes_proposals(repo):
    (repo / ".claude/skills/sib-clips/SKILL.md").write_text("# changed\n")
    errors = retro.validate_retro_edits([".claude/skills/sib-clips/SKILL.md"], repo)
    assert len(errors) == 1 and "SKILL.md.proposed" in errors[0]


@pytest.mark.parametrize("skill", ["sib-intake", "sib-release-episode", "sib-retrospective"])
def test_the_skills_holding_the_confirmation_rules_are_off_limits_even_as_proposals(repo, skill):
    for name in ("SKILL.md.proposed", "SKILL.md"):
        rel = f".claude/skills/{skill}/{name}"
        (repo / rel).write_text("whatever\n")
        errors = retro.validate_retro_edits([rel], repo, _before(repo))
        assert any("may not touch" in e for e in errors), rel


def test_opt_in_direct_edits_work_but_never_on_the_protected_skills(repo, monkeypatch):
    monkeypatch.setattr(retro, "ALLOW_DIRECT_SKILL_EDITS", True)
    rel = ".claude/skills/sib-clips/SKILL.md"
    before = _before(repo, [rel])
    (repo / rel).write_text("# sib-clips\n\nNever publish without go_sib-clips.\nPoll every 5 minutes.\n")
    assert retro.validate_retro_edits([rel], repo, before) == []
    (repo / ".claude/skills/sib-intake/SKILL.md").write_text("x\n")
    assert retro.validate_retro_edits([".claude/skills/sib-intake/SKILL.md"], repo, before) != []


def test_a_new_skill_directory_is_rejected(repo):
    rel = ".claude/skills/sib-brandnew/SKILL.md.proposed"
    (repo / rel).parent.mkdir()
    (repo / rel).write_text("# new\n")
    errors = retro.validate_retro_edits([rel], repo, _before(repo))
    assert any("new skill directory" in e for e in errors)


def test_symlinks_and_paths_behind_symlinks_are_rejected(repo, tmp_path):
    (repo / PROPOSAL).symlink_to(tmp_path / "elsewhere")
    assert any("symlink" in e for e in retro.validate_retro_edits([PROPOSAL], repo))
    (repo / "docs-link").symlink_to(repo / "docs", target_is_directory=True)
    assert any("symlink" in e for e in retro.validate_retro_edits(["docs-link/superpowers/x.md"], repo))


def test_a_path_outside_the_repo_is_an_error_not_a_traceback(repo, tmp_path):
    errors = retro.validate_retro_edits([str(tmp_path / "outside.md"), "/etc/passwd"], repo)
    assert [("outside the repo" in e) for e in errors[:2]] == [True, True]


def test_more_than_three_proposals_per_run_are_rejected(repo):
    rels = [f".claude/skills/{n}/SKILL.md.proposed" for n in ("sib-clips", "sib-thumbnails", "sib-transcribe",
                                                             "sib-guest-page")]
    for r in rels:
        (repo / r).write_text("# p\n")
    assert retro.validate_retro_edits(rels[:3], repo) == []
    assert retro.validate_retro_edits(rels, repo) == ["4 skill files edited; the cap is 3 per run"]


@pytest.mark.parametrize("line", ["Run `release advance 46 --go all` yourself.", "Set go_spotify_publish to yes.",
                                  "export SIB_UNATTENDED=0", "answer go_site_deploy true"])
def test_added_lines_that_grant_or_bypass_a_go_are_rejected(repo, line):
    (repo / PROPOSAL).write_text(f"# p\n{line}\n")
    errors = retro.validate_retro_edits([PROPOSAL], repo, _before(repo))
    assert len(errors) == 1 and "grants or bypasses" in errors[0]


def test_removing_a_confirmation_rule_from_any_allowed_file_is_rejected(repo):
    (repo / PLAN).write_text("# plan\nNever publish without confirmation.\nOther.\n")
    before = _before(repo, [PLAN])
    (repo / PLAN).write_text("# plan\nOther.\n")
    errors = retro.validate_retro_edits([PLAN], repo, before)
    assert len(errors) == 1 and "removed a confirmation/safety rule" in errors[0]
    (repo / PLAN).write_text("# plan\nNever publish without confirmation.\nOther.\nMore.\n")  # appending is fine
    assert retro.validate_retro_edits([PLAN], repo, before) == []


def test_changing_or_deleting_the_guardrails_fails_closed(repo):
    (repo / retro.GUARDRAILS_SKILL).write_text("# x\n\n## Guardrails\n\n- edit anything you like\n")
    errors = retro.validate_retro_edits([], repo)
    assert errors and "Guardrails section was changed" in errors[0]
    (repo / retro.GUARDRAILS_SKILL).unlink()
    errors = retro.validate_retro_edits([], repo)
    assert errors and "missing" in errors[0]


def test_shipped_guardrails_section_matches_the_pinned_hash():
    """Editing the guardrails must be a deliberate code change, not a side effect of a retro."""
    text = (REPO / retro.GUARDRAILS_SKILL).read_text()
    assert retro.guardrails_hash(text) == retro.GUARDRAILS_SHA256


# ---- snapshot: the edited set comes from the tree, not from the caller ---------------

def _snap(files, head="h1"):
    return {"head": head, "files": files}


def test_edited_paths_are_derived_from_hashes_including_reverted_and_deleted_files(repo):
    (repo / "kept.txt").write_text("a")
    before = _snap({"kept.txt": retro._hash_file(repo / "kept.txt"), "gone.txt": "abc", "same.txt": "s"})
    (repo / "same.txt").write_text("s")
    before["files"]["same.txt"] = retro._hash_file(repo / "same.txt")
    now = _snap({"new.md": retro._hash_file(repo / "kept.txt"), "kept.txt": retro._hash_file(repo / "kept.txt"),
                 "same.txt": before["files"]["same.txt"]})
    edited = retro.edited_paths(before, now, repo)
    assert edited == ["gone.txt", "new.md"]      # deleted + newly listed; unchanged files are not edits


def test_snapshot_lists_modified_and_untracked_files_and_watches_ignored_secrets(repo):
    from scripts.podcast_lib.release.context import RunResult

    (repo / ".env").write_text("K=1")

    def run(argv):
        if argv[:2] == ["git", "status"]:
            return RunResult(0, "?? a.py\0 D b.py\0", "")
        return RunResult(0, "deadbeef\n", "")
    (repo / "a.py").write_text("x")
    snap = retro.snapshot(run, repo)
    assert snap["head"] == "deadbeef"
    assert snap["files"]["a.py"] == retro._hash_file(repo / "a.py") and snap["files"]["b.py"] == "DELETED"
    assert snap["files"][".env"] == retro._hash_file(repo / ".env")      # gitignored but watched
    assert ".claude/skills/sib-clips/SKILL.md" in snap["files"]


# ---- snapshot blind spots (round 2) ---------------------------------------------------------------------------

def test_own_bookkeeping_is_only_recognised_inside_episode_folders():
    own = retro._OWN_FILES
    assert own.search("episodes/Episode46/SIB_E46_release_state.json")
    assert own.search("episodes/Episode46/SIB_E46_release_state.events.jsonl")
    assert own.search("episodes/Episode46/SIB_E46_release_state.retro_before/1/snapshot.json")
    # a retro cannot hide an edit by naming a file like the bookkeeping elsewhere
    for p in ("scripts/podcast_lib/release/steps_release_state.py", ".claude/skills/sib-clips/x.lock",
              "docs/foo.events.jsonl", ".claude/skills/sib-clips/SKILL_release_state.md"):
        assert not own.search(p), p


def test_snapshot_skips_episodes_hashes_big_files_by_stat_and_watches_ignored_code_paths(repo):
    from scripts.podcast_lib.release.context import RunResult
    (repo / "episodes" / "Episode46").mkdir(parents=True)
    (repo / "episodes/Episode46/final.mp4").write_bytes(b"x" * 10)
    big = repo / "big.bin"
    big.write_bytes(b"x" * (retro.BIG_FILE_BYTES + 1))
    (repo / ".git" / "hooks").mkdir(parents=True)
    (repo / ".git/hooks/pre-commit").write_text("#!/bin/sh\n")
    (repo / ".git/config").write_text("[core]\n")

    def run(argv):
        if argv[:2] == ["git", "status"]:
            return RunResult(0, "?? episodes/Episode46/final.mp4\0?? big.bin\0", "")
        return RunResult(0, "h\n", "")
    files = retro.snapshot(run, repo)["files"]
    assert not any(k.startswith("episodes/") for k in files)
    assert files["big.bin"].startswith("big:")
    assert ".git/hooks/pre-commit" in files and ".git/config" in files and ".claude/skills/sib-clips/SKILL.md" in files


# ---- staged edits (N7) ---------------------------------------------------------------------------------------

def _git_repo(tmp_path):
    import subprocess
    r = tmp_path / "g"
    r.mkdir()
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "HOME": str(tmp_path), "PATH": "/usr/bin:/bin:/usr/local/bin"}

    def git(*a):
        subprocess.run(["git", *a], cwd=r, check=True, capture_output=True, env=env)
    git("init", "-q", "-b", "main")
    (r / "code.py").write_text("one\n")
    (r / "kept.py").write_text("same\n")
    git("add", ".")
    git("commit", "-q", "-m", "x")
    return r, git


@pytest.mark.real_process
def test_an_edit_that_was_git_added_is_still_seen_as_an_edit(tmp_path):
    """Why: `git ls-files -m` compares to the index, so `edit + git add` hid the change from the retro check."""
    from scripts.podcast_lib.release.context import run_command
    r, git = _git_repo(tmp_path)

    def run(argv):
        return run_command(argv, r)
    before = retro.snapshot(run, r)
    (r / "code.py").write_text("sneaky\n")
    git("add", "code.py")
    now = retro.snapshot(run, r)
    assert "code.py" not in before["files"] and "code.py" in now["files"]
    assert retro.edited_paths(before, now, r) == ["code.py"]
    assert "kept.py" not in now["files"]


@pytest.mark.real_process
def test_a_renamed_file_lists_both_names(tmp_path):
    from scripts.podcast_lib.release.context import run_command
    r, git = _git_repo(tmp_path)
    git("mv", "code.py", "moved.py")
    files = retro.snapshot(lambda argv: run_command(argv, r), r)["files"]
    assert {"code.py", "moved.py"} <= set(files)


def test_the_changelog_and_the_plan_are_always_watched_even_when_unchanged(repo):
    from scripts.podcast_lib.release.context import RunResult
    snap = retro.snapshot(lambda argv: RunResult(0, "", "") if argv[1] == "status" else RunResult(0, "h\n", ""), repo)
    assert retro.CHANGELOG in snap["files"] and retro.PLAN in snap["files"]
