"""Generated design renders live in one gitignored place, named like the tracked episode folders.

Why: the renders are regenerable; the website only needs the two images the publish step copies. A writer or
reader that keeps using the tracked folder would put renders back into git.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.podcast_lib import config
from scripts.podcast_lib.commands import publish_episode_youtube as pub

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "design"))

import gen_clip_thumbnails as gct  # noqa: E402


@pytest.mark.parametrize("episode_id, folder", [
    (2, "Episode02"), ("02", "Episode02"), (45, "Episode45"), ("45", "Episode45"), ("23.5", "Episode23.5"),
])
def test_generated_dir_uses_the_tracked_folder_name_under_design_generated(tmp_path, episode_id, folder):
    """Why: the path names the episode the same way the tracked folder does, so the publish step maps files 1:1."""
    assert config.generated_dir(episode_id, tmp_path) == tmp_path / "design" / "generated" / folder


@pytest.mark.parametrize("bad", ["", "../x", "46/../../etc", "Episode46", "4 6", "46.5.1", "-3"])
def test_an_id_that_is_not_an_episode_number_is_refused(tmp_path, bad):
    """Why: the id becomes a directory name, so anything but a number is a traversal or a typo that writes elsewhere."""
    with pytest.raises(ValueError):
        config.generated_dir(bad, tmp_path)


@pytest.mark.real_process  # asks the real git; the conftest guard refuses subprocesses otherwise
def test_generated_output_is_git_ignored():
    """Why: the renders are regenerable; if git stopped ignoring them they would be committed by accident."""
    p = config.generated_dir(46, REPO) / "w1" / "podcast-cover-3000x3000.png"
    assert subprocess.run(["git", "check-ignore", "-q", str(p)], cwd=REPO).returncode == 0


def test_clip_cards_are_rendered_under_the_generated_folder_not_the_tracked_one(tmp_path):
    """Why: clip cards are renders too; a writer that keeps the tracked root puts them back in git."""
    exp = SimpleNamespace(EPISODE_DIR=tmp_path / "tracked", OUT_DIR=tmp_path / "generated")
    assert gct.clip_dir(exp, None, 1, 2) == tmp_path / "generated" / "clips" / "clip1" / "q2"


def test_youtube_upload_takes_its_default_thumbnail_from_the_generated_folder(tmp_path, monkeypatch):
    """Why: the thumbnails step writes the file the upload reads; the tracked copy is no longer where it lives."""
    monkeypatch.setattr(pub, "REPO_ROOT", tmp_path)
    assert pub._default_thumbnail(46) == tmp_path / "design" / "generated" / "Episode46" / "d2" \
        / "thumbnail-youtube-1920x1080-blue.png"


def test_spotify_takes_its_cover_and_thumbnail_from_the_generated_folder(tmp_path, monkeypatch):
    """Why: the Spotify publish uploads the D2 cover and the D2 thumbnail the thumbnails step rendered."""
    from scripts.podcast_lib import spotify_cloak as sc
    monkeypatch.setattr(sc, "REPO", tmp_path)
    gen = tmp_path / "design" / "generated" / "Episode46"
    assert sc.cover_path(46) == gen / "d2" / "podcast-cover-3000x3000-blue.png"
    assert sc.thumbnail_path(46) == gen / "d2" / "thumbnail-youtube-1920x1080-blue.png"
