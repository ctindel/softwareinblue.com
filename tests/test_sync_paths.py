"""No local path leaves the asset sync: not in a failed step's message, not in a done message, not in the CLI output.

Why: `release status` and the logs are read by people and pasted into chat. An absolute path names this machine's
folders. Each leak site below was a real message (found by grep, and by review rounds 1 and 2). Every case checks the
stored step message and the CLI output; a case with a known broken link also checks that the link is named.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from scripts.podcast_lib import asset_sync, config
from scripts.podcast_lib.commands import sync_assets as cmd
from scripts.podcast_lib.release import steps
from scripts.podcast_lib.release.steps import build_steps
from scripts.podcast_lib.release.advance import advance
from tests.release_fakes import FakeIO, isolate_asset_sync, new_state
from tests.test_release_steps import SYNC_INPUTS

ABS = re.compile(r"(^|[\s'\"(:=,])/\S")  # an absolute path token: a slash at the start of a word


def assert_no_local_path(text: str, tmp_path: Path) -> None:
    assert str(tmp_path) not in text, text
    assert str(Path.home()) not in text, text
    assert not ABS.search(text), text


@pytest.fixture
def io(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ARTIFACTS_BASE", tmp_path / "artifacts")
    return FakeIO(tmp_path)


@pytest.fixture
def drive(io, monkeypatch, tmp_path):
    return isolate_asset_sync(io, monkeypatch, tmp_path)


def _archive(tmp_path: Path) -> Path:
    return tmp_path / "archive" / "Episode46" / "generated"


def _archive_symlink(io, tmp_path, monkeypatch):
    _archive(tmp_path).mkdir(parents=True)
    (_archive(tmp_path) / "d2").mkdir()
    target = tmp_path / "elsewhere.png"
    target.write_bytes(b"x")
    (_archive(tmp_path) / "d2" / "thumbnail-youtube-1920x1080-blue.png").symlink_to(target)


def _archive_directory(io, tmp_path, monkeypatch):
    (_archive(tmp_path) / "d2" / "thumbnail-youtube-1920x1080-blue.png").mkdir(parents=True)


def _archive_subfolder_is_file(io, tmp_path, monkeypatch):
    _archive(tmp_path).mkdir(parents=True)
    (_archive(tmp_path) / "d2").write_bytes(b"not a folder")


def _state_folder_is_a_file(io, tmp_path, monkeypatch):
    """The sync's state folder exists as a plain file: creating it fails with an OSError that carries the path."""
    (Path.home() / ".config").mkdir(parents=True)
    (Path.home() / ".config" / "sib-buffer").write_bytes(b"not a folder")


def _generated_root_is_a_link(io, tmp_path, monkeypatch):
    real = tmp_path / "elsewhere-generated"
    real.mkdir()
    (io.repo / "design").mkdir(parents=True, exist_ok=True)
    (io.repo / "design" / "generated").symlink_to(real, target_is_directory=True)


def _episode_folder_is_a_link(io, tmp_path, monkeypatch):
    root = io.repo / "design" / "generated"
    root.mkdir(parents=True)
    real = tmp_path / "elsewhere-episode"
    real.mkdir()
    (root / "Episode46").symlink_to(real, target_is_directory=True)


def _generated_folder_empty(io, tmp_path, monkeypatch):
    (io.repo / "design" / "generated" / "Episode46").mkdir(parents=True)


def _ledger_write_fails(io, tmp_path, monkeypatch):
    def full_disk(folder, data):
        raise OSError(f"no space left on device: {tmp_path / 'ledger' / (folder + '.json')}")  # no errno: the path is in the text
    monkeypatch.setattr(asset_sync, "write_ledger", full_disk)


# (case id, setup, fragment the message must carry, the episode for the CLI call or None for --all discovery).
# The fragment is the relative form of the message, with its link: a leak would replace it with a placeholder.
CASES = [
    ("archive_file_is_a_link", _archive_symlink,
     "local_copy: d2/thumbnail-youtube-1920x1080-blue.png is a symlink; refused", "46"),
    ("archive_file_is_a_folder", _archive_directory,
     "local_copy: d2/thumbnail-youtube-1920x1080-blue.png is not a plain file; refused", "46"),
    ("archive_folder_is_a_file", _archive_subfolder_is_file,
     "local_copy: cannot prepare d2/podcast-cover-3000x3000-blue.png", "46"),
    ("state_folder_is_a_file", _state_folder_is_a_file, "FileExistsError: File exists", "46"),
    ("generated_root_is_a_link", _generated_root_is_a_link, "the generated folder is not a directory", None),
    ("episode_folder_is_a_link", _episode_folder_is_a_link, "local_copy: Episode46 is a symlink; refused", None),
    ("generated_folder_empty", _generated_folder_empty, "Episode46 holds no files", "46"),
    ("ledger_write_fails", _ledger_write_fails, "ledger: could not write the ledger after d2/podcast-cover-3000x3000-blue.png",
     "46"),
]
# the sites that raise a SyncFailed/SyncRefused from sync_episode itself (the layer below the step wrapper)
INNER = {"archive_file_is_a_link", "archive_file_is_a_folder", "archive_folder_is_a_file", "generated_folder_empty",
         "ledger_write_fails"}


@pytest.mark.parametrize("name, setup, fragment, cli_episode", CASES, ids=[c[0] for c in CASES])
def test_no_local_path_reaches_the_step_message_or_the_cli_output(io, drive, tmp_path, monkeypatch, capsys,
                                                                  name, setup, fragment, cli_episode):
    """Why: each case is a real refusal or failure at one leak site. The step message and the CLI output for the same
    condition must carry the relative message (the link and the name, no path) and show no absolute path."""
    setup(io, tmp_path, monkeypatch)
    # the empty-folder case must not get render files from new_state, so it skips them (media=False)
    state = new_state(io, done=SYNC_INPUTS, media=name != "generated_folder_empty")
    out = steps.sync_assets(io.ctx, state, True)
    assert_no_local_path(out.message, tmp_path)
    if cli_episode is not None:
        assert fragment in out.message, out.message
    capsys.readouterr()
    cmd.run(cli_episode, local=True, drive=True, go=cli_episode is not None, runner=drive, sleep=lambda s: None)
    captured = capsys.readouterr()
    assert_no_local_path(captured.out + captured.err, tmp_path)
    assert fragment in captured.out + captured.err, captured.err


@pytest.mark.parametrize("name, setup, fragment, cli_episode",
                         [c for c in CASES if c[0] in INNER], ids=sorted(INNER))
def test_the_sync_itself_raises_no_local_path_at_this_site(io, drive, tmp_path, monkeypatch,
                                                           name, setup, fragment, cli_episode):
    """Why: the step wrapper scrubs as a second layer, so a site-level check through the step alone would pass even
    with the site fixed or not. This calls the sync directly and checks the exception that leaves it: the relative
    message and no path."""
    setup(io, tmp_path, monkeypatch)
    new_state(io, done=SYNC_INPUTS, media=name != "generated_folder_empty")
    with pytest.raises((asset_sync.SyncFailed, asset_sync.SyncRefused)) as raised:
        asset_sync.sync_episode("46", go=True, runner=drive, sleep=lambda s: None)
    text = str(raised.value)
    assert fragment in text, text
    assert_no_local_path(text, tmp_path)


def test_a_successful_sync_stores_no_local_path_in_its_done_message(io, drive, tmp_path):
    """Why: the progress lines of a real run name the archive and the ledger. They are stored as the done message, so
    they must be scrubbed too, not only the failures."""
    state = new_state(io, done=SYNC_INPUTS)
    out = steps.sync_assets(io.ctx, state, True)
    assert out.status == "done", out.message
    assert_no_local_path(out.message, tmp_path)
    assert "<archive>" in out.message or "<generated>" in out.message, out.message


def test_an_unknown_error_is_labelled_unexpected_and_its_path_is_dropped(io, monkeypatch, tmp_path):
    """Why: an exception the step did not expect (an OSError carries the file it failed on) must not pass through raw.
    It is labelled `unexpected` with its type, and only the OS error text is kept, never the filename."""
    secret = tmp_path / "home" / "work" / "secret.png"

    def boom(episode, *, go, **_):
        raise OSError(13, "Permission denied", str(secret))
    monkeypatch.setattr(asset_sync, "sync_episode", boom)
    state = new_state(io, done=SYNC_INPUTS)
    out = steps.sync_assets(io.ctx, state, True)
    assert out.message == "sync-assets: unexpected: PermissionError: Permission denied", out.message
    assert_no_local_path(out.message, tmp_path)


def test_the_cli_turns_an_unknown_error_into_a_labelled_exit_1_without_a_path(io, drive, tmp_path, monkeypatch, capsys):
    """Why: a stray OSError from the CLI would print a traceback that names the file. It must instead exit 1 with a
    labelled, scrubbed line."""
    secret = tmp_path / "home" / "work" / "secret.png"

    def boom(*args, **kwargs):
        raise OSError(13, "Permission denied", str(secret))
    monkeypatch.setattr(asset_sync, "plan_episode", boom)
    assert cmd.run("46", local=True, drive=True, go=False, runner=drive) == 1
    err = capsys.readouterr().err
    assert "failed: unexpected PermissionError: Permission denied" in err
    assert_no_local_path(err, tmp_path)


def test_the_cli_scrubs_a_refusal_that_carries_a_path(io, drive, tmp_path, monkeypatch, capsys):
    """Why: a refusal from any check that names a folder must still not print it. The CLI scrubs what it prints."""
    def refuse(*args, **kwargs):
        raise asset_sync.SyncRefused(f"the folder {tmp_path / 'x'} is wrong")
    monkeypatch.setattr(asset_sync, "discover_episodes", refuse)
    assert cmd.run(None, local=True, drive=True, go=False, runner=drive) == 2
    err = capsys.readouterr().err
    assert "refused: the folder <path> is wrong" in err
    assert_no_local_path(err, tmp_path)


def test_an_os_error_while_planning_reaches_the_status_labelled_and_scrubbed(io, drive, tmp_path, monkeypatch):
    """Why: the engine checks "already done?" by planning first. An OS error there must not reach the status through the
    engine's generic handler (which prints the raw message): it is labelled and scrubbed like any other failure."""
    def unreadable(*args, **kwargs):
        raise OSError(f"cannot read {tmp_path / 'home' / 'ledger.json'}")
    monkeypatch.setattr(asset_sync, "plan_episode", unreadable)
    state = new_state(io, done=SYNC_INPUTS)
    r = advance(state, build_steps(), io.ctx, only=["sync_assets"])
    message = r.steps[0]["message"]
    assert message.startswith("sync-assets: unexpected: OSError"), message
    assert_no_local_path(message, tmp_path)



def test_the_step_scrubs_a_path_that_a_future_error_carries(io, monkeypatch, tmp_path):
    """Why: the step is the last layer before the status. A sync error that names a path, from a site not yet fixed,
    must still be stored without it."""
    def leaky(episode, *, go, **_):
        raise asset_sync.SyncFailed("drive_upload:d1/x.png", f"403 forbidden at {tmp_path / 'home' / 'x.png'}")
    monkeypatch.setattr(asset_sync, "sync_episode", leaky)
    out = steps.sync_assets(io.ctx, new_state(io, done=SYNC_INPUTS), True)
    assert out.status == "failed" and "drive_upload:d1/x.png" in out.message, out.message
    assert_no_local_path(out.message, tmp_path)


def test_the_step_scrubs_a_path_in_progress_text_it_stores(io, monkeypatch, tmp_path):
    """Why: the done message is the progress text of the run. A printed path from a future line must not be stored."""
    def chatty(episode, *, go, **_):
        print(f"copied into {tmp_path / 'archive' / 'x'}")
    monkeypatch.setattr(asset_sync, "sync_episode", chatty)
    out = steps.sync_assets(io.ctx, new_state(io, done=SYNC_INPUTS), True)
    assert out.status == "done", out.message
    assert_no_local_path(out.message, tmp_path)


def test_a_transient_drive_error_is_printed_relative_not_with_its_paths(io, drive, tmp_path, capsys):
    """Why: the retry line prints the start of the Drive error to stderr, and so to logs. Such text can carry a local
    path (a gws error once named the absolute upload path). The repo root, the home folder and the generated folder
    must all print as placeholders."""
    new_state(io, done=SYNC_INPUTS)
    gen_file = io.repo / "design" / "generated" / "Episode46" / "d2" / "t.png"
    drive.fail_next.append(("drive files create", f"503 backend error: {io.repo}/x {Path.home()}/y {gen_file}"))
    asset_sync.sync_episode("46", go=True, runner=drive, sleep=lambda s: None)
    err = capsys.readouterr().err
    assert "transient error, retry in" in err, err
    assert "<repo>/x" in err and "~/y" in err and "<generated>/Episode46/d2/t.png" in err, err
    assert_no_local_path(err, tmp_path)


# ---- F-15 and F-16: interrupts pass through, and the CLI scrubs its generic handler --------------------

def test_a_keyboard_interrupt_or_exit_in_the_sync_is_never_a_failed_step(io, drive, monkeypatch):
    """Why: Ctrl-C or a SystemExit during a long sync must stop the run, not be stored as a failed step. The step
    wrapper catches Exception only, so both pass through it."""
    state = new_state(io, done=SYNC_INPUTS)
    for exc in (KeyboardInterrupt(), SystemExit(3)):
        def interrupted(episode, *, go, **_):
            raise exc
        monkeypatch.setattr(asset_sync, "sync_episode", interrupted)
        with pytest.raises(type(exc)):
            steps.sync_assets(io.ctx, state, True)


def test_the_done_probe_lets_an_interrupt_through(io, monkeypatch):
    """Why: the probe runs before every step. An interrupt during it must not be swallowed as "not done"."""
    state = new_state(io, done=SYNC_INPUTS)

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt()
    monkeypatch.setattr(asset_sync, "plan_episode", interrupted)
    with pytest.raises(KeyboardInterrupt):
        steps._sync_done(io.ctx, state)


def test_the_cli_lets_an_interrupt_or_exit_through(io, drive, monkeypatch):
    """Why: the CLI's catch-all turns an unknown error into exit 1. An interrupt or an exit must still end the command."""
    new_state(io, done=SYNC_INPUTS)  # the renders must exist, or planning refuses before any apply
    for exc in (KeyboardInterrupt(), SystemExit(3)):
        def interrupted(plan, **_):
            raise exc
        monkeypatch.setattr(asset_sync, "apply_episode", interrupted)  # the CLI applies a plan itself
        with pytest.raises(type(exc)):
            cmd.run("46", local=True, drive=True, go=True, runner=drive, sleep=lambda s: None)


@pytest.mark.parametrize("error", [
    lambda secret: OSError(f"cannot read {secret}"),
    lambda secret: RuntimeError(f"bad input at {secret}"),
], ids=["oserror_without_strerror", "other_exception"])
def test_the_cli_scrubs_a_path_in_an_unexpected_error_text(io, drive, tmp_path, monkeypatch, capsys, error):
    """Why: the CLI's catch-all prints the error's text. An OSError with no strerror, or any other exception, can carry
    a path in that text. The printed line must not."""
    secret = tmp_path / "home" / "work" / "secret.png"

    def boom(*args, **kwargs):
        raise error(secret)
    monkeypatch.setattr(asset_sync, "plan_episode", boom)
    assert cmd.run("46", local=True, drive=True, go=False, runner=drive) == 1
    err = capsys.readouterr().err
    assert "failed: unexpected " in err and "~/work/secret.png" in err, err
    assert_no_local_path(err, tmp_path)


def test_a_failed_drive_call_raises_its_text_without_a_path(io, drive, tmp_path):
    """Why: the failure text of a broken link is scrubbed before it is cut to 300 characters. Checked at the layer that
    raises it, not only through the step's second scrub."""
    new_state(io, done=SYNC_INPUTS)
    gen_file = io.repo / "design" / "generated" / "Episode46" / "d2" / "t.png"
    drive.fail_next.append(("drive files create", f"400 bad request for {gen_file}"))
    with pytest.raises(asset_sync.SyncFailed) as raised:
        asset_sync.sync_episode("46", go=True, runner=drive, sleep=lambda s: None)
    assert str(raised.value).startswith("drive_folder: "), str(raised.value)  # the first call is a folder create
    assert "<generated>/Episode46/d2/t.png" in str(raised.value), str(raised.value)
    assert_no_local_path(str(raised.value), tmp_path)
