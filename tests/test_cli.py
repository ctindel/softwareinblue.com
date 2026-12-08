from __future__ import annotations

from typer.testing import CliRunner

from podcast import app

runner = CliRunner()


def test_help_shows_all_subcommands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for sub in [
        "transcribe", "subtitle", "label", "status",
        "moments", "thumbnail", "describe", "linkedin", "chapters",
        "clips", "quotes", "clip-thumbnail", "posts",
        "publish-episode-youtube", "publish-episode-spotify",
        "publish-clip-youtube", "publish-clip-socials",
        "sync-assets", "publish-site-assets",
    ]:
        assert sub in result.stdout, f"Missing subcommand in help: {sub}"


def test_release_group_is_registered_on_podcast_cli() -> None:
    # The release engine is also run as `python3 -m scripts.podcast_lib.release`; podcast.py must expose
    # the same Typer sub-app so `podcast release ...` cannot silently drift from it.
    top = runner.invoke(app, ["--help"])
    assert top.exit_code == 0
    assert "release" in top.stdout

    sub = runner.invoke(app, ["release", "--help"])
    assert sub.exit_code == 0
    for cmd in ["init", "status", "advance", "intake", "answer"]:
        assert cmd in sub.stdout, f"Missing release subcommand in help: {cmd}"


def test_moments_stub_exits_zero(tmp_path) -> None:
    (tmp_path / "Episode99").mkdir()
    result = runner.invoke(app, ["moments", str(tmp_path / "Episode99")])
    assert result.exit_code == 0
    assert "not implemented yet" in result.stdout


def test_status_on_missing_folder_exits_2(tmp_path) -> None:
    result = runner.invoke(app, ["status", str(tmp_path / "Episode404")])
    assert result.exit_code == 2
