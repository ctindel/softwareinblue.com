"""Cutaway art is re-render source material: a clip timeline whose Loaders point at a temp or scratchpad folder
renders black once that folder is cleaned (Ep 46: 146 PNGs lost). These tests pin the rule that every Loader path
resolves to a file under Episode<N>/editor/source/cutaways/, is listed in the manifest with the right hash, and has a
NAS (and optionally Drive) copy."""
from __future__ import annotations

import hashlib
import json

import pytest

from scripts.podcast_lib import cutaway_check as cc


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _make(root, ep, rel, data=b"png"):
    p = root / f"Episode{ep}" / "editor" / "source" / "cutaways" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _manifest(root, ep, rows):
    d = root / f"Episode{ep}" / "editor" / "source" / "cutaways"
    lines = [",".join(cc.MANIFEST_COLUMNS)]
    for clip, file, data in rows:
        lines.append(f"{clip},{file},1.0,3.0,{_sha(data)},{len(data)},generated,prompt")
    (d / cc.MANIFEST_NAME).write_text("\n".join(lines) + "\n")


@pytest.fixture
def world(tmp_path):
    arc, nas = tmp_path / "arc", tmp_path / "nas"
    p = _make(arc, 46, "c1/cut_C1_01.png")
    _make(nas, 46, "c1/cut_C1_01.png")
    _manifest(arc, 46, [(1, "c1/cut_C1_01.png", b"png")])
    return arc, nas, p


def test_clean_archive_passes(world):
    arc, nas, p = world
    assert cc.check(46, [str(p)], arc, nas_root=nas) == []


@pytest.mark.parametrize("bad", [
    "/private/tmp/claude-501/x/scratchpad/viral/c1/cut/cut_C1_img.png",
    "/tmp/cut.png",
    "/var/folders/ab/T/cut.png",
    "/Users/me/scratchpad/cut.png",
])
def test_temp_or_scratchpad_path_fails_even_if_the_file_exists(world, bad):
    arc, nas, _ = world
    problems = cc.check(46, [bad], arc, nas_root=nas)
    assert any("temp or scratchpad" in x for x in problems)


def test_path_outside_the_archive_cutaways_dir_fails(world, tmp_path):
    arc, nas, _ = world
    other = tmp_path / "elsewhere" / "cut.png"
    other.parent.mkdir()
    other.write_bytes(b"png")
    assert any("not under" in x for x in cc.check(46, [str(other)], arc, nas_root=nas))


def test_other_episodes_cutaways_dir_is_not_accepted(world):
    arc, nas, _ = world
    p = _make(arc, 47, "c1/a.png")
    assert any("not under" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_missing_file_fails(world):
    arc, nas, p = world
    p.unlink()
    assert any("missing" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_missing_nas_copy_fails(world):
    arc, nas, p = world
    (nas / "Episode46/editor/source/cutaways/c1/cut_C1_01.png").unlink()
    assert any("NAS" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_nas_copy_with_different_hash_fails(world):
    arc, nas, p = world
    (nas / "Episode46/editor/source/cutaways/c1/cut_C1_01.png").write_bytes(b"other")
    assert any("NAS" in x and "differs" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_drive_copy_checked_only_when_a_drive_root_is_given(world, tmp_path):
    arc, nas, p = world
    assert cc.check(46, [str(p)], arc, nas_root=nas) == []
    problems = cc.check(46, [str(p)], arc, nas_root=nas, drive_root=tmp_path / "drive")
    assert any("Drive" in x for x in problems)


def test_file_not_in_manifest_fails(world):
    arc, nas, _ = world
    q = _make(arc, 46, "c1/extra.png")
    _make(nas, 46, "c1/extra.png")
    assert any("manifest" in x for x in cc.check(46, [str(q)], arc, nas_root=nas))


def test_manifest_hash_mismatch_fails(world):
    arc, nas, p = world
    p.write_bytes(b"changed")
    assert any("sha256" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_missing_manifest_fails(world):
    arc, nas, p = world
    (arc / "Episode46/editor/source/cutaways" / cc.MANIFEST_NAME).unlink()
    assert any("manifest" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_empty_loader_list_is_not_a_pass(world):
    arc, nas, _ = world
    assert cc.check(46, [], arc, nas_root=nas)


def test_cli_exit_codes_and_loader_json_shapes(world, tmp_path, capsys):
    arc, nas, p = world
    f = tmp_path / "loaders.json"
    f.write_text(json.dumps([{"timeline": "SIB_E46_clip1V", "path": str(p)}]))
    args = ["--episode", "46", "--loaders", str(f), "--archive-root", str(arc), "--nas-root", str(nas)]
    assert cc.main(args) == 0
    f.write_text(json.dumps([{"timeline": "SIB_E46_clip1V", "path": "/tmp/x.png"}]))
    assert cc.main(args) == 1
    assert "SIB_E46_clip1V" in capsys.readouterr().out
