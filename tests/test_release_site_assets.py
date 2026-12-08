"""`podcast publish-site-assets`: the only two generated images the site uses are copied into the tracked tree.

Why: the rest of the renders stay out of git. The copy is all or nothing, never deletes, and never follows a link,
because the release commits whatever lands in the site folder.
"""
from __future__ import annotations

import os

import pytest
from typer.testing import CliRunner

from podcast import app
from scripts.podcast_lib import config

NAMES = ("podcast-cover-3000x3000.png", "profilepic-instagram-320x320.png")
GEN = "design/generated/Episode46/w1"
runner = CliRunner()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    gen = root / GEN
    gen.mkdir(parents=True)
    for n in NAMES:
        (gen / n).write_bytes(b"generated " + n.encode())
    return root


def site(root, name, episode="Episode46"):
    return root / "hugosite/static/img/episode" / episode / "w1" / name


def gen_file(root, name, episode="Episode46", variant="w1"):
    return root / "design/generated" / episode / variant / name


def test_publish_copies_the_two_images_the_site_uses_from_the_generated_w1(repo):
    """Why: the site links only these two files; copying the other variants would commit design leftovers."""
    from scripts.podcast_lib.release import site_assets

    assert site_assets.publish(46, repo) == [(n, "copied") for n in NAMES]
    for n in NAMES:
        assert site(repo, n).read_bytes() == gen_file(repo, n).read_bytes()
    assert sorted(p.name for p in site(repo, "x").parent.iterdir()) == sorted(NAMES)


def test_a_second_run_is_a_no_op_that_does_not_touch_the_files(repo):
    """Why: a retried release must not rewrite an unchanged image, which would dirty git for nothing."""
    from scripts.podcast_lib.release import site_assets

    site_assets.publish(46, repo)
    before = {n: (os.stat(site(repo, n)).st_ino, os.stat(site(repo, n)).st_mtime_ns) for n in NAMES}
    assert site_assets.publish(46, repo) == [(n, "unchanged") for n in NAMES]
    assert {n: (os.stat(site(repo, n)).st_ino, os.stat(site(repo, n)).st_mtime_ns) for n in NAMES} == before


def test_a_same_size_but_different_published_copy_is_replaced(repo):
    """Why: a size or mtime check would keep a stale cover of the same length; the bytes decide."""
    from scripts.podcast_lib.release import site_assets

    site_assets.publish(46, repo)
    dst = site(repo, NAMES[0])
    dst.write_bytes(b"X" * len(dst.read_bytes()))
    assert site_assets.publish(46, repo)[0] == (NAMES[0], "copied")
    assert dst.read_bytes() == gen_file(repo, NAMES[0]).read_bytes()


def test_a_missing_generated_image_is_named_and_nothing_is_copied(repo):
    """Why: a half-published pair is worse than none; the Episode46 profile picture is not rendered yet, and the
    failure must say so instead of silently shipping the cover alone."""
    from scripts.podcast_lib.release import site_assets

    gen_file(repo, NAMES[1]).unlink()
    with pytest.raises(site_assets.SiteAssetError, match="profilepic-instagram-320x320.png"):
        site_assets.publish(46, repo)
    assert not site(repo, NAMES[0]).exists()


def test_the_copy_comes_from_the_w1_variant_and_no_other(repo):
    """Why: episode_image points at the w1 render; a d2 render with the same file name is a different picture."""
    from scripts.podcast_lib.release import site_assets

    for n in NAMES:
        gen_file(repo, n, variant="d2").parent.mkdir(parents=True, exist_ok=True)
        gen_file(repo, n, variant="d2").write_bytes(b"d2 wrong variant")
    site_assets.publish(46, repo)
    assert site(repo, NAMES[0]).read_bytes() == gen_file(repo, NAMES[0]).read_bytes() != b"d2 wrong variant"


def test_a_symlinked_generated_image_is_refused_and_nothing_is_copied(repo, tmp_path):
    """Why: a link would let any file on this machine be published under the site's name."""
    from scripts.podcast_lib.release import site_assets

    secret = tmp_path / "elsewhere.png"
    secret.write_bytes(b"not an image")
    gen_file(repo, NAMES[0]).unlink()
    gen_file(repo, NAMES[0]).symlink_to(secret)
    with pytest.raises(site_assets.SiteAssetError, match="symlink"):
        site_assets.publish(46, repo)
    assert not site(repo, NAMES[0]).exists()


def test_a_symlinked_published_file_is_refused_and_its_target_is_untouched(repo, tmp_path):
    """Why: replacing through a link would overwrite whatever it points at, outside the site tree."""
    from scripts.podcast_lib.release import site_assets

    target = tmp_path / "outside.png"
    target.write_bytes(b"outside")
    site(repo, NAMES[0]).parent.mkdir(parents=True)
    site(repo, NAMES[0]).symlink_to(target)
    with pytest.raises(site_assets.SiteAssetError, match="symlink"):
        site_assets.publish(46, repo)
    assert target.read_bytes() == b"outside"


def test_a_symlinked_site_folder_is_refused(repo, tmp_path):
    """Why: a linked folder would send the copy wherever the link points, including outside the repo."""
    from scripts.podcast_lib.release import site_assets

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (repo / "hugosite/static/img/episode/Episode46").mkdir(parents=True)
    (repo / "hugosite/static/img/episode/Episode46/w1").symlink_to(elsewhere)
    with pytest.raises(site_assets.SiteAssetError, match="symlink"):
        site_assets.publish(46, repo)
    assert not any(elsewhere.iterdir())


def test_a_failed_write_leaves_the_published_file_as_it_was(repo, monkeypatch):
    """Why: the site must never see a half-written image; the swap is one rename, so a failure keeps the old bytes."""
    from scripts.podcast_lib.release import site_assets

    site_assets.publish(46, repo)
    old = site(repo, NAMES[0]).read_bytes()
    gen_file(repo, NAMES[0]).write_bytes(b"new render, longer than before")

    def disk_full(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(site_assets.os, "replace", disk_full)
    with pytest.raises(OSError, match="disk full"):
        site_assets.publish(46, repo)
    assert site(repo, NAMES[0]).read_bytes() == old
    assert sorted(p.name for p in site(repo, "x").parent.iterdir()) == sorted(NAMES)  # no temp file left behind


def test_nothing_else_in_the_site_folder_is_deleted(repo, monkeypatch):
    """Why: the step only adds or refreshes its two files; an old render or a hand-made image stays put."""
    from scripts.podcast_lib.release import site_assets

    folder = site(repo, NAMES[0]).parent
    folder.mkdir(parents=True)
    (folder / "old-cover-1000x1000.png").write_bytes(b"keep me")
    (folder / "notes.txt").write_text("keep")
    site_assets.publish(46, repo)
    gen_file(repo, NAMES[0]).write_bytes(b"changed render")

    def no_delete(*args, **kwargs):
        raise AssertionError("publish-site-assets must not delete anything")

    for name in ("unlink", "remove", "rmdir"):
        monkeypatch.setattr(site_assets.os, name, no_delete)
    site_assets.publish(46, repo)  # refreshes an existing file
    assert (folder / "old-cover-1000x1000.png").read_bytes() == b"keep me"
    assert (folder / "notes.txt").read_text() == "keep"


def test_a_dry_run_reports_what_would_change_and_writes_nothing(repo):
    """Why: the person can see the copy before it lands in the tree that the release commits."""
    from scripts.podcast_lib.release import site_assets

    assert site_assets.publish(46, repo, dry_run=True) == [(n, "would copy") for n in NAMES]
    assert not site(repo, NAMES[0]).exists()


def test_a_half_episode_publishes_into_its_own_folder(repo):
    """Why: the folder name must match the tracked one exactly (Episode23.5 is not Episode23)."""
    from scripts.podcast_lib.release import site_assets

    for n in NAMES:
        (repo / "design/generated/Episode23.5/w1").mkdir(parents=True, exist_ok=True)
        (repo / "design/generated/Episode23.5/w1" / n).write_bytes(b"half")
    site_assets.publish("23.5", repo)
    assert site(repo, NAMES[0], episode="Episode23.5").read_bytes() == b"half"


def test_the_command_copies_then_reports_unchanged(repo, monkeypatch):
    """Why: the operator-facing command runs the same publish as the release step, and its second run is a no-op."""
    monkeypatch.setattr(config, "REPO_ROOT", repo)
    r = runner.invoke(app, ["publish-site-assets", "46"])
    assert r.exit_code == 0 and "copied" in r.output
    r = runner.invoke(app, ["publish-site-assets", "46"])
    assert r.exit_code == 0 and "unchanged" in r.output


def test_the_command_dry_run_writes_nothing(repo, monkeypatch):
    """Why: --dry-run is how a person checks the copy before it is made."""
    monkeypatch.setattr(config, "REPO_ROOT", repo)
    r = runner.invoke(app, ["publish-site-assets", "46", "--dry-run"])
    assert r.exit_code == 0 and "would copy" in r.output and not site(repo, NAMES[0]).exists()


def test_the_command_refuses_a_missing_image_with_exit_2_and_its_path(repo, monkeypatch):
    """Why: a refused publish must be loud and nonzero, so a script or a person cannot read it as success."""
    monkeypatch.setattr(config, "REPO_ROOT", repo)
    gen_file(repo, NAMES[1]).unlink()
    r = runner.invoke(app, ["publish-site-assets", "46"])
    assert r.exit_code == 2 and NAMES[1] in r.output
