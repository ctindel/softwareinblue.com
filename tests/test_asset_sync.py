"""Local copy of an episode's generated assets, and the sync's shared rules (paths, ledger, lock, discovery).

Why: the generated tree can be the only copy of hours of work. The local archive must never lose a file, never write
through a symlink or outside its root, and a dry run must change nothing, so the person can read what --go would do.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer
from typer.testing import CliRunner

from scripts.podcast_lib import asset_sync
from scripts.podcast_lib.commands import sync_assets
from scripts.podcast_lib.asset_sync import SyncFailed, SyncRefused


def _no_drive(*args, **kwargs):
    raise AssertionError("a local-only test reached gws")


@pytest.fixture
def env(monkeypatch, tmp_path):
    gen_root = tmp_path / "design" / "generated"
    gen_root.mkdir(parents=True)
    local = tmp_path / "SIB-archive"
    monkeypatch.setattr(asset_sync, "REPO_ROOT", tmp_path)
    monkeypatch.setenv(asset_sync.LOCAL_ROOT_ENV, str(local))
    return SimpleNamespace(gen_root=gen_root, local=local, home=tmp_path / "home")


def make_gen(env, files: dict[str, bytes], episode: str = "46") -> Path:
    root = env.gen_root / f"Episode{episode}"
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def local_run(**kw) -> int:
    return sync_assets.run("46", local=True, drive=False, go=True, runner=_no_drive, **kw)


def target(env, episode: str = "46") -> Path:
    return env.local / f"Episode{episode}" / "generated"


def test_episode_folder_follows_the_archive_naming():
    """Why: the local archive and Drive both name episodes Episode<NN>; 23.5 is a real episode id."""
    assert asset_sync.episode_folder("46") == "Episode46"
    assert asset_sync.episode_folder("4") == "Episode04"
    assert asset_sync.episode_folder("23.5") == "Episode23.5"
    with pytest.raises(SyncRefused):
        asset_sync.episode_folder("../46")


def test_default_drive_root_is_software_in_blue_and_env_overrides_it(monkeypatch):
    """Why: the root id is the Elastic Drive folder the owner approved; an override must be a valid Drive id."""
    monkeypatch.delenv(asset_sync.DRIVE_ROOT_ENV, raising=False)
    assert asset_sync.drive_root_id() == "1uccCx2q1uPETCdTJ7rqxPy4pIN-9eS_Y"
    monkeypatch.setenv(asset_sync.DRIVE_ROOT_ENV, "rootABC_-1")
    assert asset_sync.drive_root_id() == "rootABC_-1"
    monkeypatch.setenv(asset_sync.DRIVE_ROOT_ENV, "../etc")
    with pytest.raises(SyncRefused):
        asset_sync.drive_root_id()


def test_local_copy_copies_new_files_and_leaves_identical_ones_alone(env):
    """Why: rewriting an identical file churns the archive's backups for nothing; the skip is by size, then sha256."""
    make_gen(env, {"a1/x.png": b"one", "y.json": b"{}"})
    assert local_run() == 0
    assert (target(env) / "a1" / "x.png").read_bytes() == b"one"
    before = (target(env) / "y.json").stat().st_mtime_ns
    assert local_run() == 0
    assert (target(env) / "y.json").stat().st_mtime_ns == before


def test_same_size_different_content_is_replaced(env):
    """Why: equal size proves nothing; sha256 decides, so an edited file of the same length still reaches the archive."""
    make_gen(env, {"x.png": b"AAAA"})
    assert local_run() == 0
    make_gen(env, {"x.png": b"BBBB"})
    assert local_run() == 0
    assert (target(env) / "x.png").read_bytes() == b"BBBB"
    assert not [p for p in target(env).iterdir() if p.name.startswith(".sync-")]


def test_local_sync_never_deletes(env):
    """Why: a file dropped from the generated tree may be the only copy left; the sync is one-way and never deletes."""
    root = make_gen(env, {"keep.txt": b"k", "gone.txt": b"g"})
    assert local_run() == 0
    (target(env) / "extra.txt").write_bytes(b"only copy here")
    (root / "gone.txt").unlink()
    assert local_run() == 0
    assert (target(env) / "extra.txt").read_bytes() == b"only copy here"
    assert (target(env) / "gone.txt").read_bytes() == b"g"


def test_ds_store_is_never_copied(env):
    """Why: Finder metadata is not an asset; copying it would put machine noise into the archive and Drive."""
    make_gen(env, {"a.txt": b"a", ".DS_Store": b"finder"})
    assert local_run() == 0
    assert (target(env) / "a.txt").exists()
    assert not (target(env) / ".DS_Store").exists()


def test_symlink_in_the_source_is_refused_and_nothing_is_copied(env, tmp_path, capsys):
    """Why: a symlink can point at a file outside the generated tree (credentials, another episode); refuse it."""
    root = make_gen(env, {"a.txt": b"a"})
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"not ours")
    (root / "link.txt").symlink_to(outside)
    assert local_run() == 1
    assert not (target(env) / "a.txt").exists()
    assert "local_copy" in capsys.readouterr().err


def test_a_symlink_at_the_destination_is_never_written_through(env, tmp_path):
    """Why: writing through a planted symlink would overwrite whatever it points at, outside the archive."""
    make_gen(env, {"x.txt": b"new"})
    target(env).mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"old")
    (target(env) / "x.txt").symlink_to(outside)
    assert local_run() == 1
    assert outside.read_bytes() == b"old"


def test_paths_that_escape_the_root_are_refused(tmp_path):
    """Why: a relative path from anywhere other than the scanner must never resolve outside the archive root."""
    root = tmp_path / "root"
    root.mkdir()
    for rel in ("../evil.txt", "a/../../evil.txt", "/etc/passwd", "a//b", ""):
        with pytest.raises(SyncFailed) as e:
            asset_sync.safe_join(root, rel)
        assert e.value.link == "local_copy"


def test_dry_run_writes_nothing_and_calls_nothing(env, capsys):
    """Why: the default must be safe to run at any time; a dry run that makes a folder or a ledger is a real run."""
    make_gen(env, {"a.txt": b"a"})
    assert sync_assets.run("46", local=True, drive=True, go=False, runner=_no_drive) == 0
    assert not env.local.exists()
    assert not (env.home / ".config" / "sib-buffer").exists()
    assert "dry run" in capsys.readouterr().out


def test_missing_or_empty_generated_dir_is_refused(env):
    """Why: a wrong or empty folder would otherwise sync to nothing and report success."""
    assert local_run() == 2
    (env.gen_root / "Episode46").mkdir()
    assert local_run() == 2
    assert not env.local.exists()


def test_discover_lists_canonical_episode_folders_only(env):
    """Why: --all must pick up real episodes and ignore stray files, but never guess at a misnamed folder."""
    for name in ("Episode46", "Episode23.5", "notes", "Episode09"):
        (env.gen_root / name).mkdir()
    (env.gen_root / "README.md").write_text("x")
    assert asset_sync.discover_episodes() == ["09", "23.5", "46"]


def test_discover_refuses_an_episode_folder_that_is_a_symlink(env, tmp_path):
    """Why: a symlinked episode folder would sync files from wherever it points."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (env.gen_root / "Episode46").symlink_to(elsewhere)
    with pytest.raises(SyncFailed) as e:
        asset_sync.discover_episodes()
    assert e.value.link == "local_copy"


def test_all_stops_at_the_first_failing_episode(env):
    """Why: a broken episode must not let later episodes sync around it; the person fixes it and reruns."""
    root = make_gen(env, {"a.txt": b"a"}, episode="23.5")
    (root / "link.txt").symlink_to(root / "a.txt")
    make_gen(env, {"b.txt": b"b"}, episode="46")
    assert sync_assets.run(None, local=True, drive=False, go=True, runner=_no_drive) == 1
    assert not (env.local / "Episode46").exists()


def test_all_with_no_generated_root_is_refused(env):
    """Why: --all against a missing root must say so, not report that nothing needed syncing."""
    env.gen_root.rmdir()
    assert sync_assets.run(None, local=True, drive=False, go=True, runner=_no_drive) == 2


def test_ledger_is_0600_and_a_loose_ledger_is_refused(env):
    """Why: the ledger holds Drive file ids; a copy other users can read is refused, never trusted."""
    asset_sync.write_ledger("Episode46", {"a.txt": {"sha256": "x", "size": 1, "md5": "y", "drive_file_id": "z"}})
    path = asset_sync.ledger_path("Episode46")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    path.chmod(0o644)
    with pytest.raises(SyncRefused):
        asset_sync.read_ledger("Episode46")


def test_a_second_run_is_refused_while_one_holds_the_lock(env):
    """Why: two runs writing the same ledger could each drop the other's entries."""
    make_gen(env, {"a.txt": b"a"})
    with asset_sync.run_lock():
        assert local_run() == 2
    assert not (target(env) / "a.txt").exists()


def test_command_refuses_conflicting_scopes_and_all_with_an_episode(env):
    """Why: the flags must say exactly what runs; a contradictory invocation changes nothing."""
    app = typer.Typer()
    app.command()(sync_assets.command)
    cli = CliRunner()
    assert cli.invoke(app, ["46", "--local-only", "--drive-only"]).exit_code == 2
    assert cli.invoke(app, ["46", "--all"]).exit_code == 2
    assert cli.invoke(app, []).exit_code == 2


def test_asset_sync_and_publish_agree_on_the_generated_dir(env):
    # publish-site-assets reads renders from config.generated_dir; sync-assets must upload the very same folder,
    # or a render could be published to the site yet never reach the archive.
    from scripts.podcast_lib import config
    for ep in ("46", "23.5", "2"):
        assert asset_sync._generated_dir(ep) == config.generated_dir(ep, repo=env.gen_root.parent.parent)
    assert asset_sync._generated_dir("23.5").name == "Episode23.5"


def test_all_discovery_uses_the_same_root_as_generated_dir(env):
    make_gen(env, {"a.png": b"x"}, episode="46")
    assert asset_sync._generated_dir("46").parent == env.gen_root
    assert asset_sync.discover_episodes() == ["46"]


def test_a_local_copy_that_does_not_match_its_source_is_never_renamed_into_place(env, monkeypatch, capsys):
    """Why: a short or corrupt write must never become the archive's copy; the sha256 check after the copy is the only
    thing that stops it, so this test fails if that check is removed."""
    make_gen(env, {"x.png": b"GOOD-BYTES"})
    real_chmod = os.chmod

    def corrupt_after_copy(path, mode, *args, **kwargs):
        real_chmod(path, mode, *args, **kwargs)
        Path(path).write_bytes(b"BAD!-BYTES")  # the temp copy is damaged after it was written, same length

    monkeypatch.setattr(asset_sync.os, "chmod", corrupt_after_copy)
    assert local_run() == 1
    err = capsys.readouterr().err
    assert "local_copy" in err and "x.png" in err
    assert not (target(env) / "x.png").exists()
    assert not [p for p in target(env).iterdir() if p.name.startswith(".sync-")]


def test_all_discovers_only_canonical_episode_folders_and_ignores_look_alikes(env):
    """Why: --all must sync real episodes only; a near-miss name such as Episode1x, a lowercase episode05, or a plain
    file called Episode05 is not an episode folder, so it is skipped and nothing is synced from it."""
    for name in ("Episode46", "Episode1x", "notes"):
        (env.gen_root / name).mkdir()
    (env.gen_root / "Episode05").write_text("a file, not an episode folder")
    assert asset_sync.discover_episodes() == ["46"]


def test_all_ignores_a_lowercase_episode_folder(env):
    """Why: episode05 is not the Episode<NN> form the archive and Drive use; it is skipped, never renamed or synced.
    (Kept apart from the file named Episode05 above: on a case-insensitive disk the two names are one entry.)"""
    make_gen(env, {"a.txt": b"a"}, episode="46")
    (env.gen_root / "episode05").mkdir()
    assert asset_sync.discover_episodes() == ["46"]


def test_all_refuses_a_non_canonical_episode_number_and_writes_nothing(env):
    """Why: Episode5 or Episode046 would map to a differently named folder (Episode05, Episode46); the whole --all run
    refuses before anything is copied, so the person can rename the folder on purpose."""
    make_gen(env, {"a.txt": b"a"}, episode="46")
    for bad in ("Episode5", "Episode046"):
        (env.gen_root / bad).mkdir()
        (env.gen_root / bad / "b.txt").write_bytes(b"b")
        with pytest.raises(SyncRefused):
            asset_sync.discover_episodes()
        assert sync_assets.run(None, local=True, drive=False, go=True, runner=_no_drive) == 2
        assert not env.local.exists()
        (env.gen_root / bad / "b.txt").unlink()
        (env.gen_root / bad).rmdir()


def test_all_never_touches_a_symlinked_episode_folder_target(env, tmp_path):
    """Why: a symlinked Episode folder can point at any directory; --all must refuse it and leave that target exactly
    as it was, with nothing copied anywhere."""
    make_gen(env, {"a.txt": b"a"}, episode="46")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_bytes(b"not ours")
    (env.gen_root / "Episode47").symlink_to(outside)
    assert sync_assets.run(None, local=True, drive=False, go=True, runner=_no_drive) == 1
    assert sorted(p.name for p in outside.iterdir()) == ["keep.txt"]
    assert (outside / "keep.txt").read_bytes() == b"not ours"
    assert not env.local.exists()


@pytest.mark.parametrize("link_at", ["episode", "generated"])
def test_a_symlink_in_the_local_destination_is_refused_and_nothing_is_written_outside(env, tmp_path, capsys, link_at):
    """Why: the archive's Episode<NN> or generated folder can be a symlink to another directory; a copy through it
    would write outside the archive. The destination's own folders are checked, not only what is below them."""
    make_gen(env, {"x.txt": b"new"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_bytes(b"not ours")
    env.local.mkdir(parents=True)
    if link_at == "episode":
        (env.local / "Episode46").symlink_to(outside)
    else:
        (env.local / "Episode46").mkdir()
        (env.local / "Episode46" / "generated").symlink_to(outside)
    assert local_run() == 1
    assert "local_copy" in capsys.readouterr().err
    assert sorted(p.name for p in outside.iterdir()) == ["keep.txt"]
    assert (outside / "keep.txt").read_bytes() == b"not ours"


def test_a_symlinked_archive_root_is_still_the_owners_choice_and_syncs(env, tmp_path):
    """Why: the archive root is where the owner keeps the archive (possibly on another disk behind a link); only
    folders inside it are refused. This pins that boundary so the symlink check cannot silently widen."""
    real = tmp_path / "real-archive"
    real.mkdir()
    env.local.symlink_to(real)
    make_gen(env, {"x.txt": b"new"})
    assert local_run() == 0
    assert (real / "Episode46" / "generated" / "x.txt").read_bytes() == b"new"


def test_a_symlinked_generated_folder_that_stays_inside_the_archive_is_still_refused(env):
    """Why: a link can point at a sibling folder that is still inside the archive root; the root check alone would
    accept it, so the symlink check is what keeps a copy from landing in the wrong episode's folder."""
    make_gen(env, {"x.txt": b"new"})
    sibling = env.local / "Episode99" / "generated"
    sibling.mkdir(parents=True)
    (env.local / "Episode46").mkdir()
    (env.local / "Episode46" / "generated").symlink_to(sibling)
    assert local_run() == 1
    assert list(sibling.iterdir()) == []
