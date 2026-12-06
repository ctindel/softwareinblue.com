"""Artifact directories hold transcripts and drafts: owner-only, and not read
from a base another user could have planted.

Most tests start with NO base and a real umask, the way a first run does.
Tests that need an existing base create it through the writer (ensure), not by
hand, so the fixtures cannot hide a mode problem the writer causes.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from scripts.podcast_lib import config


@pytest.fixture(autouse=True)
def umask_022():
    old = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(old)


@pytest.fixture
def fresh_base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A base that does not exist yet, under a 755 parent like a real /tmp/sib."""
    parent = tmp_path / "sib"
    parent.mkdir()
    os.chmod(parent, 0o755)
    base = parent / "artifacts"
    monkeypatch.setattr(config, "ARTIFACTS_BASE", base)
    return base


def _mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def test_first_run_creates_private_dirs_and_the_next_command_accepts_them(fresh_base: Path) -> None:
    paths = config.ArtifactPaths.latest_or_new(46)
    paths.ensure()
    assert _mode(fresh_base) == 0o700
    assert _mode(fresh_base / "Episode46") == 0o700
    assert _mode(paths.artifacts_dir) == 0o700
    # The very next command must not refuse the directories the first one made.
    assert config.latest_run_dir(46) == paths.artifacts_dir


def test_first_run_under_a_group_writable_umask_still_makes_everything_private(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    os.umask(0o002)
    # Neither the base's parent nor the base exists: the writer must create the parent too.
    base = tmp_path / "missing-parent" / "artifacts"
    monkeypatch.setattr(config, "ARTIFACTS_BASE", base)
    paths = config.ArtifactPaths.latest_or_new(46)
    paths.ensure()
    assert _mode(base.parent) == 0o700
    assert _mode(base) == 0o700
    assert _mode(base / "Episode46") == 0o700
    assert config.latest_run_dir(46) == paths.artifacts_dir


def test_a_base_that_turns_unsafe_during_creation_is_refused(fresh_base: Path, monkeypatch) -> None:
    real_make = config.make_private_dir

    def racing_make(path: Path) -> None:
        real_make(path)
        if path == fresh_base:
            os.chmod(path, 0o755)  # another process loosens it between create and use

    monkeypatch.setattr(config, "make_private_dir", racing_make)
    with pytest.raises(config.ArtifactsBaseError, match="chmod 700"):
        config.ArtifactPaths.latest_or_new(46).ensure()


def test_existing_private_base_is_left_alone_and_accepted(fresh_base: Path) -> None:
    fresh_base.mkdir()
    os.chmod(fresh_base, 0o700)
    config.ArtifactPaths.latest_or_new(46).ensure()
    assert _mode(fresh_base) == 0o700


def test_writer_refuses_an_existing_base_that_is_not_owner_only(fresh_base: Path) -> None:
    fresh_base.mkdir()
    os.chmod(fresh_base, 0o755)
    run = fresh_base / "Episode46" / "20260101-10:00:00"
    # Called directly, so this exercises the writer's own check, not the reader's.
    with pytest.raises(config.ArtifactsBaseError, match="chmod 700"):
        config.ArtifactPaths.for_run(run).ensure()
    assert _mode(fresh_base) == 0o755  # refused, not silently changed


def test_group_or_other_access_on_the_base_is_refused_by_the_reader(fresh_base: Path) -> None:
    config.ArtifactPaths.latest_or_new(46).ensure()
    os.chmod(fresh_base, 0o750)
    with pytest.raises(config.ArtifactsBaseError, match="chmod 700"):
        config.latest_run_dir(46)


def test_run_listing_checks_the_base_too(fresh_base: Path) -> None:
    config.ArtifactPaths.latest_or_new(46).ensure()
    os.chmod(fresh_base, 0o755)
    with pytest.raises(config.ArtifactsBaseError):
        config.run_dirs(46)


def test_symlinked_base_is_refused_even_when_its_target_is_private(tmp_path: Path, fresh_base: Path) -> None:
    real = tmp_path / "elsewhere"
    real.mkdir()
    os.chmod(real, 0o700)
    fresh_base.symlink_to(real, target_is_directory=True)
    with pytest.raises(config.ArtifactsBaseError, match="is a symlink"):
        config.latest_run_dir(46)


def test_base_owned_by_another_user_is_refused(fresh_base: Path, monkeypatch) -> None:
    config.ArtifactPaths.latest_or_new(46).ensure()
    os.chmod(fresh_base.parent, 0o1755)  # the parent is fine, so the refusal must come from the base
    monkeypatch.setattr(config, "_current_uid", lambda: os.getuid() + 1)
    with pytest.raises(config.ArtifactsBaseError) as info:
        config.latest_run_dir(46)
    assert f"{fresh_base} is owned by uid" in str(info.value)


@pytest.mark.skipif(os.getuid() == 0, reason="root owns the test parent, and root is a trusted owner")
def test_base_parent_owned_by_another_user_is_refused(fresh_base: Path, monkeypatch) -> None:
    # No base yet: only the parent exists, and it belongs to someone else.
    monkeypatch.setattr(config, "_current_uid", lambda: os.getuid() + 1)
    with pytest.raises(config.ArtifactsBaseError) as info:
        config.latest_run_dir(46)
    assert f"{fresh_base.parent} is owned by uid" in str(info.value)


@pytest.mark.skipif(os.getuid() == 0, reason="root owns the test parent, and root is a trusted owner")
def test_sticky_parent_owned_by_someone_else_is_not_exempt(tmp_path: Path, monkeypatch) -> None:
    # Sticky alone is not enough: /tmp is trusted because root owns it.
    parent = tmp_path / "shared"
    parent.mkdir()
    os.chmod(parent, 0o1777)
    monkeypatch.setattr(config, "ARTIFACTS_BASE", parent / "artifacts")
    with pytest.raises(config.ArtifactsBaseError, match="writable"):
        config.latest_run_dir(46)


def test_sticky_parent_owned_by_a_trusted_owner_is_accepted(tmp_path: Path, monkeypatch) -> None:
    # Stands in for /tmp (owned by root). A test cannot create a root-owned dir.
    parent = tmp_path / "shared"
    parent.mkdir()
    os.chmod(parent, 0o1777)
    monkeypatch.setattr(config, "ARTIFACTS_BASE", parent / "artifacts")
    monkeypatch.setattr(config, "TRUSTED_PARENT_OWNERS", frozenset({0, os.getuid()}))
    config.ArtifactPaths.latest_or_new(46).ensure()
    assert config.latest_run_dir(46) is not None


def test_non_sticky_world_writable_parent_is_refused(tmp_path: Path, monkeypatch) -> None:
    parent = tmp_path / "open"
    parent.mkdir()
    os.chmod(parent, 0o777)
    monkeypatch.setattr(config, "ARTIFACTS_BASE", parent / "artifacts")
    with pytest.raises(config.ArtifactsBaseError, match="writable"):
        config.latest_run_dir(46)


def test_make_private_dir_lets_the_recheck_decide_when_a_path_appears_mid_create(tmp_path: Path, monkeypatch) -> None:
    # Another process creates the directory between our existence check and our mkdir.
    path = tmp_path / "raced"
    path.mkdir()
    os.chmod(path, 0o755)
    monkeypatch.setattr(config.os.path, "lexists", lambda p: False)
    config.make_private_dir(path)  # must not raise FileExistsError
    assert _mode(path) == 0o755  # an existing directory is left for the base check to judge

