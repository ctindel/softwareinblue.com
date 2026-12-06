"""Atomic, locked, symlink-aware writes for the metadata YAML."""
from __future__ import annotations

import fcntl
import os
import stat
from pathlib import Path

import pytest
import yaml

from scripts.podcast_lib import clip_yaml, yaml_io


def test_write_keeps_the_original_file_mode(tmp_path: Path) -> None:
    p = tmp_path / "SIB_E46_metadata.yaml"
    p.write_text("a: 1\n")
    os.chmod(p, 0o640)
    clip_yaml.save_metadata(p, {"a": 2})
    assert stat.S_IMODE(p.stat().st_mode) == 0o640


def test_write_through_a_symlink_updates_the_real_file_and_keeps_the_link(tmp_path: Path) -> None:
    real = tmp_path / "real" / "SIB_E46_metadata.yaml"
    real.parent.mkdir()
    real.write_text("a: 1\n")
    link = tmp_path / "SIB_E46_metadata.yaml"
    link.symlink_to(real)
    clip_yaml.save_metadata(link, {"a": 2})
    assert link.is_symlink()
    assert yaml.safe_load(real.read_text()) == {"a": 2}


def test_failed_replace_leaves_no_temp_file_and_keeps_the_original(tmp_path: Path, monkeypatch) -> None:
    p = tmp_path / "SIB_E46_metadata.yaml"
    p.write_text("a: 1\n")

    def boom(src, dst):
        raise OSError("replace failed")

    monkeypatch.setattr(yaml_io.os, "replace", boom)
    with pytest.raises(OSError):
        clip_yaml.save_metadata(p, {"a": 2})
    assert p.read_text() == "a: 1\n"
    assert [x.name for x in tmp_path.iterdir()] == [p.name]


def test_update_holds_an_exclusive_lock_on_a_sidecar_while_it_runs(tmp_path: Path) -> None:
    p = tmp_path / "SIB_E46_metadata.yaml"
    clip_yaml.save_metadata(p, {"episode": {"number": 46}})
    seen = {}

    def fn(meta):
        fd = os.open(str(p) + ".lock", os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # must fail: the update holds the lock
            seen["second_lock"] = "acquired"
        except BlockingIOError:
            seen["second_lock"] = "blocked"
        finally:
            os.close(fd)

    clip_yaml.update_metadata(p, fn)
    assert seen["second_lock"] == "blocked"


def test_load_metadata_rejects_a_yaml_list_instead_of_a_mapping(tmp_path: Path) -> None:
    p = tmp_path / "SIB_E46_metadata.yaml"
    p.write_text("- a\n- b\n")
    with pytest.raises(ValueError, match="not a YAML mapping"):
        clip_yaml.load_metadata(p)


def test_atomic_text_write_replaces_in_one_step(tmp_path: Path) -> None:
    target = tmp_path / "clips.json"
    target.write_text("old")
    yaml_io.atomic_write_text(target, "new")
    assert target.read_text() == "new"
    assert [x.name for x in tmp_path.iterdir()] == ["clips.json"]


def test_lock_sits_next_to_the_real_file_when_the_path_is_a_symlink(tmp_path: Path) -> None:
    real = tmp_path / "SIB_E46_metadata.yaml"
    real.write_text("episode: {}\n")
    link = tmp_path / "link.yaml"
    link.symlink_to(real)
    yaml_io.update_yaml(link, lambda data: None)
    assert (tmp_path / "SIB_E46_metadata.yaml.lock").exists()
    assert not (tmp_path / "link.yaml.lock").exists()
