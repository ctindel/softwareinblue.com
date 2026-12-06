from __future__ import annotations

import json
import os
from datetime import timedelta

import pytest

from scripts.podcast_lib.release import state as state_mod

from scripts.podcast_lib.release.state import ReleaseState, StateBusy, StateError
from tests.release_fakes import T0

STEPS = ["a", "b"]


def _new(tmp_path):
    return ReleaseState.new(tmp_path / "ep" / "state.json", 46, STEPS, T0, grants_dir=tmp_path / "grants")


def test_new_state_starts_every_step_pending(tmp_path):
    s = _new(tmp_path)
    assert [s.status(n) for n in STEPS] == ["pending", "pending"]
    assert s.data["episode"] == 46 and s.data["schema_version"] == 1


def test_state_survives_a_restart(tmp_path):
    """The whole point of the file: a new process sees exactly what the old one knew."""
    s = _new(tmp_path)
    s.facts["youtube_id"] = "abc"
    s.transition("a", "waiting", T0, "not yet", next_check_at="2026-12-05T15:05:00+00:00")
    s.grant_go(["b"], {"b": "d1"}, T0)
    s.save()
    r = ReleaseState.load(s.path, STEPS, tmp_path / "grants")
    assert r.status("a") == "waiting"
    assert r.step("a")["next_check_at"] == "2026-12-05T15:05:00+00:00"
    assert r.facts["youtube_id"] == "abc"
    assert r.has_go("b") and not r.has_go("a")


def test_save_is_atomic_a_crash_during_replace_keeps_the_old_file_and_leaves_no_tmp(tmp_path, monkeypatch):
    """The state file is the only memory between ticks; a failed save must not corrupt or litter it."""
    s = _new(tmp_path)
    s.facts["v"] = "old"
    s.save()
    s.facts["v"] = "new"

    def boom(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr("os.replace", boom)
    with pytest.raises(OSError):
        s.save()
    monkeypatch.undo()
    assert json.loads(s.path.read_text())["facts"]["v"] == "old"
    assert [p.name for p in s.path.parent.iterdir()] == ["state.json"]


def test_state_file_is_private(tmp_path):
    s = _new(tmp_path)
    s.save()
    assert oct(s.path.stat().st_mode & 0o777) == "0o600"


def test_every_save_uses_a_different_temp_file_name(tmp_path, monkeypatch):
    """Two writers must never share a temp name (a fixed `.tmp` would let them clobber each other)."""
    s = _new(tmp_path)
    names = []
    real = os.replace

    def spy(src, dst):
        names.append(os.path.basename(src))
        return real(src, dst)
    monkeypatch.setattr(os, "replace", spy)
    s.save()
    s.save()
    assert len(names) == 2 and names[0] != names[1] and all(n.endswith(".tmp") for n in names)


def test_the_lock_file_is_opened_without_following_symlinks(tmp_path):
    path = tmp_path / "ep" / "state.json"
    path.parent.mkdir()
    (tmp_path / "elsewhere").write_text("x")
    (path.parent / "state.json.lock").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError):
        with state_mod.lock(path):
            pass


def test_grants_are_not_in_the_state_file_and_an_old_in_repo_go_is_ignored(tmp_path):
    s = _new(tmp_path)
    s.grant_go(["a"], {"a": "d"}, T0)
    s.save()
    assert "go" not in json.loads(s.path.read_text())
    legacy = json.loads(s.path.read_text())
    legacy["go"] = {"b": T0.isoformat()}
    s.path.write_text(json.dumps(legacy))
    r = ReleaseState.load(s.path, STEPS, tmp_path / "grants")
    assert r.has_go("a") and not r.has_go("b")


def test_lock_refuses_a_second_holder_and_frees_on_exit(tmp_path):
    path = tmp_path / "ep" / "state.json"
    with state_mod.lock(path):
        with pytest.raises(StateBusy):
            with state_mod.lock(path):
                pass
    with state_mod.lock(path):  # released
        pass


def test_reset_revokes_the_go_grant_so_a_retry_needs_a_fresh_yes(tmp_path):
    s = _new(tmp_path)
    s.grant_go(["a"], {"a": "d1"}, T0)
    s.transition("a", "failed", T0, "boom")
    s.reset("a", T0)
    assert not s.has_go("a")


def test_repeated_identical_polls_are_collapsed_in_history(tmp_path):
    s = _new(tmp_path)
    for i in range(50):
        s.transition("a", "waiting", T0 + timedelta(seconds=i), "not yet")
    assert len(s.data["history"]) == 2  # pending->waiting, then one collapsed waiting->waiting
    assert s.data["history"][1]["count"] == 49
    s.transition("a", "done", T0, "ok")
    assert s.data["history"][-1]["to"] == "done"


def test_transition_messages_are_redacted_before_they_are_stored(tmp_path):
    s = _new(tmp_path)
    s.transition("a", "failed", T0, "push to https://bob:hunter2@github.com/x failed; SPOTIFY_2FA_CODE=123456")
    msg = s.step("a")["message"]
    assert "hunter2" not in msg and "123456" not in msg
    assert "hunter2" not in json.dumps(s.data)


def test_done_step_cannot_be_reopened_by_a_normal_transition(tmp_path):
    """A published episode must never silently become 'pending' and publish twice."""
    s = _new(tmp_path)
    s.transition("a", "done", T0)
    for status in ("pending", "running", "waiting", "failed"):
        with pytest.raises(StateError):
            s.transition("a", status, T0)


def test_failed_step_needs_explicit_retry(tmp_path):
    s = _new(tmp_path)
    s.transition("a", "failed", T0, "boom")
    with pytest.raises(StateError):
        s.transition("a", "running", T0)
    s.reset("a", T0)
    assert s.status("a") == "pending" and s.step("a")["pid"] is None


def test_reset_of_done_step_requires_force(tmp_path):
    s = _new(tmp_path)
    s.transition("a", "done", T0)
    with pytest.raises(StateError):
        s.reset("a", T0)
    s.reset("a", T0, force=True)
    assert s.status("a") == "pending"


def test_every_transition_is_kept_in_history(tmp_path):
    s = _new(tmp_path)
    s.transition("a", "waiting", T0, "first")
    s.transition("a", "done", T0, "second")
    assert [(h["from"], h["to"], h["message"]) for h in s.data["history"]] == [
        ("pending", "waiting", "first"), ("waiting", "done", "second"),
    ]


def test_first_wait_at_is_set_once_so_timeouts_measure_total_wait(tmp_path):
    s = _new(tmp_path)
    s.transition("a", "waiting", T0)
    later = T0.replace(hour=16)
    s.transition("a", "waiting", later)
    assert s.step("a")["first_wait_at"] == T0.isoformat()
    assert s.step("a")["attempts"] == 2


def test_unknown_step_and_status_are_rejected(tmp_path):
    s = _new(tmp_path)
    with pytest.raises(StateError):
        s.transition("nope", "done", T0)
    with pytest.raises(StateError):
        s.transition("a", "finished", T0)
    with pytest.raises(StateError):
        s.grant_go(["nope"], {"nope": "d"}, T0)


def test_load_adds_steps_introduced_after_the_file_was_written(tmp_path):
    s = _new(tmp_path)
    s.save()
    r = ReleaseState.load(s.path, STEPS + ["c"])
    assert r.status("c") == "pending"


def test_load_missing_file_fails_loud(tmp_path):
    with pytest.raises(StateError, match="release init"):
        ReleaseState.load(tmp_path / "nope.json", STEPS)


def test_a_lock_file_swapped_while_locking_is_refused(tmp_path, monkeypatch):
    """Someone replaced the lock file after we opened it: the flock we hold guards a file nobody else uses."""
    path = tmp_path / "ep" / "state.json"
    lock_path = path.parent / "state.json.lock"
    real_flock = state_mod.fcntl.flock

    def swap(fd, op):
        real_flock(fd, op)
        lock_path.unlink()
        lock_path.write_text("")
        os.chmod(lock_path, 0o600)
    monkeypatch.setattr(state_mod.fcntl, "flock", swap)
    with pytest.raises(state_mod.StateError, match="replaced"):
        with state_mod.lock(path):
            pass
