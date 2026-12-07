"""The commands the release engine spawns must be accepted by the REAL `podcast.py` command signatures.

Why: the engine builds argv by hand; a typo in a flag name or a dropped required argument is invisible to tests
that only fake the spawn, and shows up on the first real run (after the publish has been approved).
"""
from __future__ import annotations

from pathlib import Path

import click
import pytest
import typer.main
import yaml

from podcast import app
from scripts.podcast_lib import config
from scripts.podcast_lib.release import steps
from tests.release_fakes import FakeIO, new_state, write_meta

REPO = Path(__file__).resolve().parent.parent
GROUP = typer.main.get_command(app)


def parse(argv: list[str]) -> click.Context:
    """Parse a spawned command line the way the real CLI would (no resilient parsing: errors raise)."""
    assert argv[1] == "podcast.py", argv
    name, args = argv[2], argv[3:]
    assert name in GROUP.commands, f"podcast.py has no command {name!r}"
    return GROUP.commands[name].make_context(name, list(args), resilient_parsing=False)


@pytest.fixture
def io(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ARTIFACTS_BASE", tmp_path / "artifacts")
    io = FakeIO(tmp_path)
    write_meta(io)
    return io


def _links(io):
    p = io.repo / "episodes/Episode46/SIB_E46_metadata.yaml"
    m = yaml.safe_load(p.read_text())
    m["episode"]["links"] = {"youtube_full": "https://youtu.be/AAAAAAAAAAA",
                             "spotify": "https://open.spotify.com/episode/4rOoJ6Egrf8K2IrywzwOMk"}
    p.write_text(yaml.safe_dump(m, sort_keys=False))


def _spawned_by(io, fn, state):
    fn(io.ctx, state, True)
    assert io.spawned, "the step did not spawn anything"
    return io.spawned[-1]


def test_the_checker_itself_rejects_a_wrong_flag_and_a_missing_argument():
    with pytest.raises(click.UsageError):
        parse(["python3", "podcast.py", "publish-episode-youtube", "46", "--visibilty=public"])
    with pytest.raises(click.UsageError):
        parse(["python3", "podcast.py", "publish-episode-youtube", "--visibility=public"])
    with pytest.raises(AssertionError):
        parse(["python3", "podcast.py", "no-such-command", "46"])


def test_youtube_publish_matches_the_real_command(io):
    state = new_state(io, done=("thumbnails",), youtube_visibility="public", youtube_publish_at="2031-01-01T10:00")
    argv = _spawned_by(io, steps.youtube_publish, state)
    p = parse(argv).params
    assert p["episode"] == 46 and p["visibility"] == "public" and p["publish_at"] == "2031-01-01T10:00"
    assert p["upload"] is True  # the engine only ever starts the real upload, and only under a go
    assert str(p["video"]) == state.facts["master_video"]
    assert str(p["thumbnail"]).endswith("d2/thumbnail-youtube-1920x1080-blue.png")


def test_publish_episode_youtube_without_upload_is_a_dry_run_by_default():
    p = parse(["python3", "podcast.py", "publish-episode-youtube", "46", "--video=/v.mp4"]).params
    assert p["upload"] is False and p["dry_run"] is False and p["visibility"] == "private"


def test_spotify_publish_matches_the_real_command(io, monkeypatch):
    state = new_state(io, done=("thumbnails",), publish_at="2031-01-01T10:00")
    argv = _spawned_by(io, steps.spotify_publish, state)
    p = parse(argv).params
    assert p["episode"] == 46 and p["publish_at"] == "2031-01-01T10:00"
    assert str(p["video"]) == state.facts["master_video"]
    assert str(p["cover"]).endswith("d2/podcast-cover-3000x3000-blue.png")
    assert str(p["thumbnail"]).endswith("d2/thumbnail-youtube-1920x1080-blue.png")


def test_transcribe_matches_the_real_command(io, tmp_path):
    folder = tmp_path / "Episode46"
    folder.mkdir()
    state = new_state(io, episode_folder=str(folder), transcribe_backend="mlx")
    p = parse(_spawned_by(io, steps.transcribe, state)).params
    assert p["episode"] == str(folder) and p["backend"] == "mlx"


def test_thumbnails_calls_a_script_that_exists_with_the_episode_and_slug(io):
    state = new_state(io)
    argv = _spawned_by(io, steps.thumbnails, state)
    assert argv[1:] == ["design/gen_sib_exports.py", "46", "jennywhite"] and (REPO / argv[1]).is_file()


def test_every_podcast_command_the_step_table_names_is_registered():
    """The text of `_pending` steps names skills, not commands; every other `_podcast(...)` call is covered above.
    This guards the names themselves against a rename in podcast.py."""
    source = (REPO / "scripts/podcast_lib/release/steps.py").read_text()
    import re
    named = set(re.findall(r'_podcast\(\s*"([a-z-]+)"', source))
    assert named == {"transcribe", "publish-episode-youtube", "publish-episode-spotify"}
    assert named <= set(GROUP.commands)


def test_youtube_publish_with_an_outside_video_passes_the_video_root_to_the_real_command(io, tmp_path):
    folder = tmp_path / "Business" / "Episode46"
    folder.mkdir(parents=True)
    video = folder / "SIB_E46_Final.mp4"
    video.write_bytes(b"video bytes")
    state = new_state(io, done=("thumbnails",), master_video=str(video), episode_folder=str(folder),
                      youtube_visibility="public", youtube_publish_at="2031-01-01T10:00")
    p = parse(_spawned_by(io, steps.youtube_publish, state)).params
    assert str(p["video_root"]) == str(folder) and str(p["video"]) == str(video) and p["upload"] is True
