"""The Drive side of the asset sync, against a fake gws runner. Nothing here reaches the real CLI or Drive.

Why: the sync puts an episode's generated work into the Elastic Drive. Each test below is one way that could go wrong:
a second copy after a retry, a kill, or a lost ledger; an upload that is silently wrong; a re-upload of unchanged
files; a permission change that would make a file public; a stop that is not at the first failure.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from scripts.podcast_lib import asset_sync
from scripts.podcast_lib.commands import sync_assets
from scripts.podcast_lib.drive_share import DriveError, FOLDER_MIME

ROOT = "rootSIB"
GWS_WRITES = ("drive files create", "drive files update")
ELASTIC, GMAIL = "gws-elastic-ctindel", "gws-gmail-ctindel"


def mentions(args: list[str], word: str) -> bool:
    """Does a gws argument mention `word`? The --upload value is a local path (it can carry a test name), so it is skipped."""
    skip = {i + 1 for i, a in enumerate(args) if a == "--upload"}
    return any(word in a.lower() for i, a in enumerate(args) if i not in skip)


def gws_upload_bytes(args: list[str], cwd: Optional[str]) -> bytes:
    """Read the --upload file the way gws does, or fail with gws's own error.

    Seen with `gws drive files create --dry-run`: an absolute --upload path, or one that resolves outside the working
    directory, is refused with error[validation]; a value starting with '-' is parsed as a flag and refused.
    A run with no directory of its own (cwd None) is the scratch dir, so any absolute path is outside it."""
    raw = args[args.index("--upload") + 1]
    if raw.startswith("-"):
        raise DriveError("gws drive files create failed: error[validation]: error: unexpected argument "
                         f"'{raw[:2]}' found")
    if cwd is None or os.path.isabs(raw):
        raise DriveError(f"gws drive files create failed: error[validation]: --upload '{raw}' resolves to "
                         f"'{raw}' which is outside the current directory")
    base = Path(cwd).resolve()
    target = (base / raw).resolve()
    if not target.is_relative_to(base):
        raise DriveError(f"gws drive files create failed: error[validation]: --upload '{raw}' resolves to "
                         f"'{target}' which is outside the current directory")
    return target.read_bytes()


class Killed(BaseException):
    """A simulated kill of the run. BaseException, so no handler in the sync can swallow it."""


class FakeDrive:
    """A fake gws. Keeps Drive records, answers the calls asset_sync makes, and injects the faults each test names."""

    def __init__(self) -> None:
        self.files: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[list[str], Optional[str]]] = []
        self.runs: list[tuple[list[str], Optional[str], Optional[str]]] = []  # (argv, account, cwd) of every call
        self.fail_next: list[tuple[str, str]] = []      # (verb prefix, message); each entry fails one matching call
        self.fail_names: set[str] = set()                # create of these names is refused (400)
        self.lost_reply_names: set[str] = set()          # create stores the file, then answers 503
        self.corrupt_names: set[str] = set()             # stored once with a wrong md5
        self.kill_after_stores: Optional[int] = None     # Killed after the Nth stored upload, before the reply
        self.refuse_accounts: set[str] = set()           # writes from these accounts are refused (403)
        self._n = 0
        self._stores = 0
        self.add("Software_in_Blue", None, FOLDER_MIME, None, fid=ROOT)

    def add(self, name: str, parent: Optional[str], mime: str, data: Optional[bytes], *,
            fid: Optional[str] = None, md5: Optional[str] = None) -> str:
        if fid is None:
            self._n += 1
            fid = f"id{self._n:04d}"
        self.files[fid] = {"id": fid, "name": name, "mimeType": mime,
                           "parents": [parent] if parent else [], "data": data,
                           "md5": md5 or (hashlib.md5(data).hexdigest() if data is not None else None)}
        return fid

    def folder(self, name: str, parent: str) -> str:
        return self.add(name, parent, FOLDER_MIME, None)

    def file(self, name: str, parent: str, data: bytes) -> str:
        return self.add(name, parent, "application/octet-stream", data)

    def named(self, name: str) -> list[str]:
        return [f["id"] for f in self.files.values() if f["name"] == name]

    def writes(self) -> list[list[str]]:
        return [args for args, _ in self.calls if " ".join(args[:3]) in GWS_WRITES]

    def __call__(self, args, timeout=None, account=None, cwd=None):
        args = list(args)
        self.calls.append((args, account))
        self.runs.append((args, account, cwd))
        if mentions(args, "permission") or mentions(args, "anyone"):
            raise AssertionError(f"a permission call reached gws: {args[:3]}")
        verb = " ".join(args[:3])
        for i, (prefix, message) in enumerate(self.fail_next):
            if verb.startswith(prefix):
                del self.fail_next[i]
                raise DriveError(f"gws {verb} failed: {message}")
        if verb == "drive files list":
            return self._list(args)
        if verb == "drive files get":
            return self._get(args)
        if verb == "drive files create":
            return self._create(args, account, cwd)
        if verb == "drive files update":
            return self._update(args, account, cwd)
        raise AssertionError(f"unexpected gws call: {verb}")

    @staticmethod
    def _param(args: list[str]) -> dict[str, Any]:
        return json.loads(args[args.index("--params") + 1])

    def _view(self, f: dict[str, Any]) -> dict[str, Any]:
        size = None if f["data"] is None else str(len(f["data"]))
        return {"id": f["id"], "name": f["name"], "mimeType": f["mimeType"], "size": size, "md5Checksum": f["md5"]}

    def _list(self, args):
        q = self._param(args)["q"]
        parent = re.match(r"'([^']+)' in parents", q).group(1)
        return {"files": [self._view(f) for f in self.files.values() if parent in f["parents"]]}

    def _get(self, args):
        fid = self._param(args)["fileId"]
        if fid not in self.files:
            raise DriveError("gws drive files get failed: 404 not found")
        return self._view(self.files[fid])

    def _refused(self, account: Optional[str], verb: str) -> None:
        if account in self.refuse_accounts:
            raise DriveError(f"gws {verb} failed: 403 forbidden: insufficient permissions")

    def _create(self, args, account, cwd):
        body = json.loads(args[args.index("--json") + 1])
        self._refused(account, "drive files create")
        parent = body.get("parents", [None])[0]
        if "--upload" not in args:
            return {"id": self.folder(body["name"], parent)}
        name = body["name"]
        if name in self.fail_names:
            raise DriveError("gws drive files create failed: 400 bad request")
        mime = args[args.index("--upload-content-type") + 1]
        data = gws_upload_bytes(args, cwd)
        md5 = "0" * 32 if name in self.corrupt_names else None
        self.corrupt_names.discard(name)
        fid = self.add(name, parent, mime, data, md5=md5)
        self._stores += 1
        if self.kill_after_stores == self._stores:
            raise Killed(f"killed after storing {name}")
        if name in self.lost_reply_names:
            self.lost_reply_names.discard(name)
            raise DriveError("gws drive files create failed: 503 backend error")
        return {"id": fid}

    def _update(self, args, account, cwd):
        self._refused(account, "drive files update")
        fid = self._param(args)["fileId"]
        data = gws_upload_bytes(args, cwd)
        self.files[fid]["data"] = data
        self.files[fid]["md5"] = hashlib.md5(data).hexdigest()
        return {"id": fid}


@pytest.fixture
def env(monkeypatch, tmp_path):
    gen_root = tmp_path / "design" / "generated"
    gen_root.mkdir(parents=True)
    monkeypatch.setattr(asset_sync, "REPO_ROOT", tmp_path)
    monkeypatch.setenv(asset_sync.LOCAL_ROOT_ENV, str(tmp_path / "SIB-archive"))
    monkeypatch.setenv(asset_sync.DRIVE_ROOT_ENV, ROOT)
    return SimpleNamespace(gen_root=gen_root, home=tmp_path / "home")


@pytest.fixture
def drive() -> FakeDrive:
    return FakeDrive()


def make_gen(env, files: dict[str, bytes], episode: str = "46") -> Path:
    root = env.gen_root / f"Episode{episode}"
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def seed_generated(drive: FakeDrive) -> str:
    """Episode46/generated already in Drive, so a test can focus on the files."""
    ep = drive.folder("Episode46", ROOT)
    return drive.folder("generated", ep)


def go(drive: FakeDrive, *, sleeps: Optional[list] = None, allow_fallback: bool = False, dry: bool = False) -> int:
    return sync_assets.run("46", local=False, drive=True, go=not dry, runner=drive, allow_fallback_account=allow_fallback,
                          sleep=(sleeps if sleeps is not None else []).append)


def ledger() -> dict[str, dict[str, Any]]:
    return asset_sync.read_ledger("Episode46")


def episode_child(drive: FakeDrive, parent: str, name: str) -> list[str]:
    return [f["id"] for f in drive.files.values() if parent in f["parents"] and f["name"] == name]


def test_dry_run_makes_no_gws_call_and_writes_no_ledger(env, drive):
    """Why: the dry run is the approval view; it must not touch Drive or record anything."""
    make_gen(env, {"a.txt": b"a"})
    assert go(drive, dry=True) == 0
    assert drive.calls == []
    assert not asset_sync.ledger_path("Episode46").exists()


def test_first_run_mirrors_the_tree_and_records_each_file_only_after_its_md5_matches(env, drive):
    """Why: the Drive copy must be the same tree, nested folders included, and a ledger entry is written only for a
    file whose Drive size and md5 equal the local ones (the entry is what a later run trusts)."""
    make_gen(env, {"a.txt": b"alpha", "a1/b.png": b"bravo-bytes", "c.json": b"{}"})
    assert go(drive) == 0
    ep = episode_child(drive, ROOT, "Episode46")
    assert len(ep) == 1
    gen = episode_child(drive, ep[0], "generated")
    assert len(gen) == 1
    a1 = episode_child(drive, gen[0], "a1")
    assert len(a1) == 1
    entries = ledger()
    assert set(entries) == {"a.txt", "a1/b.png", "c.json"}
    for rel, entry in entries.items():
        parent = a1[0] if rel.startswith("a1/") else gen[0]
        fid = episode_child(drive, parent, rel.split("/")[-1])[0]
        data = drive.files[fid]["data"]
        assert entry == {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
                         "md5": hashlib.md5(data).hexdigest(), "drive_file_id": fid}


def test_a_second_run_with_no_change_makes_no_gws_call_at_all(env, drive):
    """Why: a re-run after success must cost nothing; re-uploading unchanged files is the bug the ledger exists to stop."""
    make_gen(env, {"a.txt": b"a", "b.txt": b"b"})
    assert go(drive) == 0
    drive.calls.clear()
    assert go(drive) == 0
    assert drive.calls == []


def test_only_the_changed_file_is_updated_in_place(env, drive):
    """Why: an edit must replace that one Drive file (same id, no second copy); every other file is left alone."""
    make_gen(env, {"a.txt": b"one", "b.txt": b"two"})
    assert go(drive) == 0
    before = {k: v["drive_file_id"] for k, v in ledger().items()}
    make_gen(env, {"a.txt": b"one, now longer"})
    drive.calls.clear()
    assert go(drive) == 0
    writes = drive.writes()
    assert len(writes) == 1 and writes[0][:3] == ["drive", "files", "update"]
    assert json.loads(writes[0][writes[0].index("--params") + 1])["fileId"] == before["a.txt"]
    assert {k: v["drive_file_id"] for k, v in ledger().items()} == before
    assert drive.files[before["a.txt"]]["data"] == b"one, now longer"


def test_a_file_whose_drive_md5_is_wrong_fails_at_verify_and_is_not_recorded(env, drive, capsys):
    """Why: a file Drive stored differently from what was sent is not a backup; the run stops and does not record it."""
    seed_generated(drive)
    drive.corrupt_names.add("b.txt")
    make_gen(env, {"a.txt": b"a", "b.txt": b"b", "c.txt": b"c"})
    assert go(drive) == 1
    assert "verify:b.txt" in capsys.readouterr().err
    assert set(ledger()) == {"a.txt"}
    assert drive.named("c.txt") == []


def test_a_kill_mid_run_resumes_without_a_duplicate_or_a_second_upload(env, drive):
    """Why: the initial sync is ~2.8 GB; a kill must cost at most the file in flight, never a duplicate copy."""
    seed_generated(drive)
    make_gen(env, {"a.txt": b"a", "b.txt": b"b", "c.txt": b"c"})
    drive.kill_after_stores = 2
    with pytest.raises(Killed):
        go(drive)
    assert set(ledger()) == {"a.txt"}
    drive.kill_after_stores = None
    drive.calls.clear()
    assert go(drive) == 0
    assert len(drive.named("b.txt")) == 1
    assert len(drive.named("c.txt")) == 1
    assert [w[:3] for w in drive.writes()] == [["drive", "files", "create"]]
    assert set(ledger()) == {"a.txt", "b.txt", "c.txt"}


def test_a_lost_reply_after_a_stored_upload_is_adopted_not_duplicated(env, drive):
    """Why: a timeout after Drive stored the file must not lead to a second copy on the retry."""
    seed_generated(drive)
    drive.lost_reply_names.add("a.txt")
    make_gen(env, {"a.txt": b"a"})
    assert go(drive, sleeps=[]) == 0
    assert len(drive.named("a.txt")) == 1
    assert len(drive.writes()) == 1
    assert ledger()["a.txt"]["drive_file_id"] == drive.named("a.txt")[0]


def test_a_lost_ledger_adopts_identical_drive_files_instead_of_copying_them_again(env, drive):
    """Why: a deleted state file must not make the next run duplicate a whole episode in Drive."""
    make_gen(env, {"a.txt": b"a", "b.txt": b"b"})
    assert go(drive) == 0
    asset_sync.ledger_path("Episode46").unlink()
    drive.calls.clear()
    assert go(drive) == 0
    assert drive.writes() == []
    assert len(drive.named("a.txt")) == 1
    assert set(ledger()) == {"a.txt", "b.txt"}


def test_a_lost_ledger_updates_a_changed_file_in_place(env, drive):
    """Why: with no ledger, a changed file must still replace its own Drive copy and not add a second one."""
    make_gen(env, {"a.txt": b"a"})
    assert go(drive) == 0
    asset_sync.ledger_path("Episode46").unlink()
    make_gen(env, {"a.txt": b"a, changed"})
    drive.calls.clear()
    assert go(drive) == 0
    assert [w[:3] for w in drive.writes()] == [["drive", "files", "update"]]
    assert len(drive.named("a.txt")) == 1


def test_an_ambiguous_episode_folder_refuses_before_any_write(env, drive, capsys):
    """Why: two Episode46 folders means we cannot know which one is the episode; guessing splits the archive."""
    drive.folder("Episode46", ROOT)
    drive.folder("Episode46", ROOT)
    make_gen(env, {"a.txt": b"a"})
    assert go(drive) == 1
    assert "drive_folder" in capsys.readouterr().err
    assert drive.writes() == []


def test_a_missing_episode_folder_is_created_once(env, drive):
    """Why: the first sync of an episode creates its folder; a second folder with the same name is the bug to avoid."""
    make_gen(env, {"a.txt": b"a", "b.txt": b"b"})
    assert go(drive) == 0
    assert len(episode_child(drive, ROOT, "Episode46")) == 1
    assert len(drive.named("generated")) == 1


def test_duplicate_names_in_one_drive_folder_refuse(env, drive, capsys):
    """Why: two same-named files in one folder make the file's identity unclear; refuse rather than pick one."""
    gen = seed_generated(drive)
    drive.file("a.txt", gen, b"x")
    drive.file("a.txt", gen, b"y")
    make_gen(env, {"a.txt": b"a"})
    assert go(drive) == 1
    assert "drive_folder" in capsys.readouterr().err
    assert drive.writes() == []


def test_no_permission_call_is_ever_made(env, drive):
    """Why: Drive copies stay private; a permission change would publish the generated work. The fake fails loudly on
    any permission call, and this checks the whole run's calls once more."""
    make_gen(env, {"a.txt": b"a", "a1/b.png": b"b"})
    assert go(drive) == 0
    assert drive.calls
    assert not any(mentions(args, "permission") or mentions(args, "share") or mentions(args, "anyone")
                   for args, _ in drive.calls)


def test_rate_limit_and_server_errors_are_retried_with_backoff(env, drive):
    """Why: the first sync is thousands of calls; a 429 or 503 must wait and try again rather than stop the run."""
    seed_generated(drive)
    drive.fail_next = [("drive files create", "429 Too Many Requests"), ("drive files create", "503 backend error")]
    make_gen(env, {"a.txt": b"a"})
    sleeps: list[float] = []
    assert go(drive, sleeps=sleeps) == 0
    assert sleeps == [1, 2]
    assert len(drive.named("a.txt")) == 1


def test_a_persistent_server_error_is_bounded_and_names_the_upload_link(env, drive, capsys):
    """Why: retries are bounded so a broken Drive ends the run loudly, and the message says which file stopped it."""
    seed_generated(drive)
    drive.fail_next = [("drive files create", "500 internal error")] * 50
    make_gen(env, {"a.txt": b"a"})
    sleeps: list[float] = []
    assert go(drive, sleeps=sleeps) == 1
    assert "drive_upload:a.txt" in capsys.readouterr().err
    assert len(sleeps) == asset_sync.RETRIES
    creates = [c for c, _ in drive.calls if c[:3] == ["drive", "files", "create"]]
    assert len(creates) == asset_sync.RETRIES + 1


def test_an_auth_failure_names_drive_auth_and_writes_nothing(env, drive, capsys):
    """Why: a bad login is found by the first call; the link name tells the person the account, not the file."""
    drive.fail_next = [("drive files get", "401 invalid credentials")]
    make_gen(env, {"a.txt": b"a"})
    assert go(drive) == 1
    assert "drive_auth" in capsys.readouterr().err
    assert drive.writes() == []


def test_a_permission_refusal_stops_unless_the_fallback_is_given(env, drive, capsys):
    """Why: the second account is a different person's Drive identity; it is used only when the person says so."""
    seed_generated(drive)
    drive.refuse_accounts = {ELASTIC}
    make_gen(env, {"a.txt": b"a"})
    assert go(drive) == 1
    assert "--allow-fallback-account" in capsys.readouterr().err
    assert {acct for _, acct in drive.calls} == {ELASTIC}


def test_the_fallback_account_is_used_only_with_the_flag(env, drive):
    """Why: with the flag the upload proceeds as the second account, and the run keeps that account afterwards."""
    seed_generated(drive)
    drive.refuse_accounts = {ELASTIC}
    make_gen(env, {"a.txt": b"a", "b.txt": b"b"})
    assert go(drive, allow_fallback=True) == 0
    assert len(drive.named("a.txt")) == 1 and len(drive.named("b.txt")) == 1
    accepted = [acct for args, acct in drive.calls if args[:3] == ["drive", "files", "create"]]
    assert accepted[-1] == GMAIL
    assert accepted.count(GMAIL) >= 2


def test_a_failed_upload_stops_the_run_and_keeps_what_was_recorded(env, drive, capsys):
    """Why: the first failure ends the run; later files are not tried, and progress made before it is kept."""
    seed_generated(drive)
    drive.fail_names = {"b.txt"}
    make_gen(env, {"a.txt": b"a", "b.txt": b"b", "c.txt": b"c"})
    assert go(drive) == 1
    assert "drive_upload:b.txt" in capsys.readouterr().err
    assert set(ledger()) == {"a.txt"}
    assert drive.named("c.txt") == []


def test_a_ledger_write_failure_is_named_and_leaves_the_old_ledger_whole(env, drive, monkeypatch, capsys):
    """Why: the ledger is the resume point; a failed replace must leave the previous, parseable ledger in place."""
    seed_generated(drive)
    make_gen(env, {"a.txt": b"a"})
    assert go(drive) == 0
    make_gen(env, {"b.txt": b"b"})
    real_replace = os.replace

    def fail_ledger_replace(src, dst, *a, **k):
        if str(dst).endswith(".json"):
            raise OSError("disk full")
        return real_replace(src, dst, *a, **k)

    monkeypatch.setattr(asset_sync.os, "replace", fail_ledger_replace)
    assert go(drive) == 1
    assert "ledger" in capsys.readouterr().err
    monkeypatch.setattr(asset_sync.os, "replace", real_replace)
    assert set(ledger()) == {"a.txt"}


def test_the_ledger_is_private_and_lives_in_the_state_dir_not_the_repo(env, drive):
    """Why: the ledger holds Drive file ids; it belongs in the owner's private state dir, never in the repository."""
    make_gen(env, {"a.txt": b"a"})
    assert go(drive) == 0
    path = asset_sync.ledger_path("Episode46")
    assert path.is_relative_to(env.home / ".config" / "sib-buffer")
    real_repo = Path(asset_sync.__file__).resolve().parents[2]  # REPO_ROOT is patched to tmp_path by the fixture
    assert not path.is_relative_to(real_repo)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_the_probe_and_writes_use_the_elastic_account_first(env, drive):
    """Why: the Elastic account owns the host folder; the run starts there, so the approval names the right account."""
    make_gen(env, {"a.txt": b"a"})
    assert go(drive) == 0
    assert asset_sync.ACCOUNTS[0] == ELASTIC
    assert {acct for _, acct in drive.calls} == {ELASTIC}


def corrupt_ledger(folder: str = "Episode46") -> None:
    path = asset_sync.ledger_path(folder)
    asset_sync.write_ledger(folder, {})
    path.write_text("{not json")  # the file keeps its 0600 mode; its content is not a ledger


def archive_files(env) -> list[Path]:
    root = env.home.parent / "SIB-archive"
    return [p for p in root.rglob("*") if p.is_file()] if root.exists() else []


def test_a_corrupt_drive_ledger_refuses_before_any_local_copy(env, drive, capsys):
    """Why: with --go and both targets, the ledger is read and validated before the first byte reaches the local
    archive. A refusal after a local copy would exit 2 with 'nothing changed' while files had in fact been written."""
    make_gen(env, {"a.txt": b"a", "b/c.txt": b"c"})
    corrupt_ledger()
    assert sync_assets.run("46", local=True, drive=True, go=True, runner=drive, sleep=[].append) == 2
    assert "not valid JSON" in capsys.readouterr().err
    assert archive_files(env) == []
    assert drive.calls == []


def test_an_all_run_with_a_bad_later_ledger_writes_no_local_file_for_the_earlier_episode(env, drive):
    """Why: --all validates every episode before it copies any, so episode 46's bad ledger cannot leave episode 23.5
    half-synced on the local archive."""
    make_gen(env, {"a.txt": b"a"}, episode="23.5")
    make_gen(env, {"b.txt": b"b"}, episode="46")
    corrupt_ledger("Episode46")
    assert sync_assets.run(None, local=True, drive=True, go=True, runner=drive, sleep=[].append) == 2
    assert archive_files(env) == []
    assert drive.calls == []


def test_a_bad_drive_root_refuses_before_any_local_copy(env, drive, monkeypatch):
    """Why: the Drive root id is an argument of the Drive target; a malformed one must refuse the run before the local
    copy, not after it."""
    make_gen(env, {"a.txt": b"a"})
    monkeypatch.setenv(asset_sync.DRIVE_ROOT_ENV, "../etc")
    assert sync_assets.run("46", local=True, drive=True, go=True, runner=drive, sleep=[].append) == 2
    assert archive_files(env) == []
    assert drive.calls == []


def test_local_only_does_not_read_the_ledger_at_all(env, drive):
    """Why: --local-only is a separate target; a corrupt Drive ledger must not block or change a local-only copy."""
    make_gen(env, {"a.txt": b"a"})
    corrupt_ledger()
    assert sync_assets.run("46", local=True, drive=False, go=True, runner=drive, sleep=[].append) == 0
    assert [p.name for p in archive_files(env)] == ["a.txt"]
    assert drive.calls == []


def upload_runs(drive: FakeDrive) -> list[tuple[list[str], Optional[str]]]:
    """(argv, cwd) of every gws call that sends a file (create or update)."""
    return [(args, cwd) for args, _, cwd in drive.runs if "--upload" in args]


def test_create_runs_from_the_file_parent_with_a_relative_upload_argument(env, drive):
    """Why: gws takes --upload only for a path inside its working directory, so the upload runs from the file's own
    folder (its real, resolved path) and names the file as ./<basename>. An absolute path is refused by gws."""
    make_gen(env, {"a1/b.png": b"bravo"})
    assert go(drive) == 0
    creates = [(a, c) for a, c in upload_runs(drive) if a[:3] == ["drive", "files", "create"]]
    assert len(creates) == 1
    argv, cwd = creates[0]
    assert cwd == os.path.realpath(env.gen_root / "Episode46" / "a1")
    assert argv[argv.index("--upload") + 1] == "./b.png"


def test_update_runs_from_the_file_parent_with_a_relative_upload_argument(env, drive):
    """Why: the update path sends the same file bytes and is refused by the same gws rule, so it gets the same cwd
    and relative argument as create."""
    make_gen(env, {"a1/b.png": b"one"})
    assert go(drive) == 0
    make_gen(env, {"a1/b.png": b"one, now longer"})
    drive.runs.clear()
    assert go(drive) == 0
    updates = [(a, c) for a, c in upload_runs(drive) if a[:3] == ["drive", "files", "update"]]
    assert len(updates) == 1
    argv, cwd = updates[0]
    assert cwd == os.path.realpath(env.gen_root / "Episode46" / "a1")
    assert argv[argv.index("--upload") + 1] == "./b.png"


def test_no_gws_argument_is_an_absolute_path(env, drive):
    """Why: an absolute path in any argv is the form gws refuses when it is outside the working directory; the run
    must never send one, for uploads or for any other call."""
    make_gen(env, {"a.txt": b"a", "a1/b.png": b"b"})
    assert go(drive) == 0
    assert drive.runs
    for argv, _, _ in drive.runs:
        assert not [a for a in argv if os.path.isabs(a)], argv[:3]


def test_calls_without_an_upload_keep_gws_in_its_scratch_directory(env, drive):
    """Why: list, get and folder create never read a local file; they stay in the scratch directory (cwd None, which
    drive_share maps to a fresh temp dir), so a stray gws output file cannot land in the source tree."""
    make_gen(env, {"a.txt": b"a"})
    assert go(drive) == 0
    plain = [cwd for args, _, cwd in drive.runs if "--upload" not in args]
    assert plain
    assert all(cwd is None for cwd in plain)


def test_a_file_whose_name_starts_with_a_dash_is_uploaded_as_a_path_not_a_flag(env, drive):
    """Why: a bare -rf.png is read by gws as a flag and refused. The ./ form makes it a path, so the file uploads."""
    make_gen(env, {"-rf.png": b"dash"})
    assert go(drive) == 0
    (argv, _), = upload_runs(drive)
    assert argv[argv.index("--upload") + 1] == "./-rf.png"
    assert len(drive.named("-rf.png")) == 1
    assert ledger()["-rf.png"]["drive_file_id"] == drive.named("-rf.png")[0]


def test_a_run_passes_gws_upload_validation_for_create_and_update(env, drive):
    """Why: regression for the first real run, which failed with gws's 'outside the current directory' validation error
    on the absolute --upload path. The fake enforces gws's rule on every upload, so this run fails on the old code."""
    seed_generated(drive)
    make_gen(env, {"a1/b.png": b"one"})
    assert go(drive) == 0
    make_gen(env, {"a1/b.png": b"one, changed"})
    assert go(drive) == 0
    assert [a[:3] for a, _ in upload_runs(drive)] == [["drive", "files", "create"], ["drive", "files", "update"]]
