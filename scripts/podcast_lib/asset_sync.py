"""One-way sync of an episode's generated assets: the local archive, then the Elastic Drive.

Source: the episode's generated dir (design/generated/Episode<NN>). Two targets, both one-way and never deleting:
- LOCAL: ~/Documents/Business/Software_in_Blue/Episode<NN>/generated/ (SIB_LOCAL_ASSET_ROOT overrides the root).
  A file is copied when it is missing or its sha256 differs (size first). Writes go to a temp file that is renamed.
- DRIVE: Software_in_Blue/Episode<NN>/generated/ (nested folders mirror nested dirs), through gws with the Elastic
  account, the same gws runner drive_share uses. Each upload is verified: the size and md5 Drive stores must equal the
  local file, or the run stops before the ledger records it. The ledger is one 0600 JSON per episode under
  ~/.config/sib-buffer/asset-ledgers/, written atomically after each file, so a killed run resumes where it stopped.

Drive copies are PRIVATE. This module never changes a permission and never calls the public-share code.

Dry run is the default: it reads the source and the ledger and prints what --go would copy and upload. It makes no
gws call and writes nothing. Its Drive count comes from the ledger alone; the real run also looks at Drive by name.

A broken link stops the run at once and is named: plan (a refusal while planning, from the release step), local_copy,
drive_auth, drive_folder, drive_upload:<relpath>,
verify:<relpath>, or ledger. Exit codes: 0 done or dry run; 1 failed (link named); 2 refused (nothing changed).
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import mimetypes
import os
import re
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from scripts.podcast_lib import config, drive_share
from scripts.podcast_lib.release.private import PrivateFileError, open_private, private_dir

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
LOCAL_ROOT_ENV = "SIB_LOCAL_ASSET_ROOT"
DEFAULT_LOCAL_ROOT = "~/Documents/Business/Software_in_Blue"
DRIVE_ROOT_ENV = "SIB_DRIVE_ASSET_ROOT_ID"
DRIVE_ROOT_ID = "1uccCx2q1uPETCdTJ7rqxPy4pIN-9eS_Y"  # "Software_in_Blue", owned by ctindel@elastic.co
ACCOUNTS = ("gws-elastic-ctindel", "gws-gmail-ctindel")  # the second is used only with --allow-fallback-account
GENERATED_SUBDIR = "generated"
RETRIES = 5
BACKOFF_CAP_S = 60
CHUNK = 1 << 20
SKIP_NAMES = frozenset({".DS_Store"})
EPISODE_ID = re.compile(r"(\d+)(\.\d+)?")
EPISODE_DIR = re.compile(r"Episode(\d+(?:\.\d+)?)")
TRANSIENT = re.compile(r"\b429\b|\b5\d\d\b|rate.?limit|too many requests|backend error|internal error|timed out|"
                       r"temporar", re.IGNORECASE)
PERMISSION = drive_share._PERMISSION_ERROR  # the same 403 / forbidden detail drive_share falls back on

Runner = Callable[..., Any]


class SyncFailed(Exception):
    """A broken link (exit 1). `link` names it; the run stops there and the ledger keeps what was recorded."""

    def __init__(self, link: str, message: str) -> None:
        super().__init__(f"{link}: {message}")
        self.link = link


class SyncRefused(Exception):
    """Nothing was changed (exit 2): bad arguments, an unsafe state, or another sync holds the lock."""


class SyncBusy(SyncRefused):
    """Another sync holds the run lock. Nothing was changed; the release engine waits and tries again."""


@dataclass(frozen=True)
class Digest:
    size: int
    sha256: str
    md5: str


@dataclass(frozen=True)
class Source:
    rel: str          # posix path under generated/, e.g. "a1/SIB_E46.png"
    path: Path
    digest: Digest

    @property
    def name(self) -> str:
        return self.rel.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class LocalCopy:
    source: Source
    dest: Path


# ---- naming and roots ----------------------------------------------------------------

def episode_folder(episode: str) -> str:
    """Episode<NN>, the name the local archive and Drive both use. 23.5 keeps its decimal part."""
    m = EPISODE_ID.fullmatch(str(episode).strip())
    if not m:
        raise SyncRefused(f"{episode!r} is not an episode number (46, or 23.5)")
    return f"Episode{int(m.group(1)):02d}{m.group(2) or ''}"


def _generated_dir(episode: str) -> Path:
    """The episode's generated dir: the same config.generated_dir publish-site-assets reads from."""
    return config.generated_dir(episode_folder(episode)[len("Episode"):], repo=REPO_ROOT)


def generated_root() -> Path:
    """The folder holding every Episode<NN> generated dir (the parent of generated_dir, so --all agrees with it)."""
    return _generated_dir("0").parent


def local_root() -> Path:
    return Path(os.environ.get(LOCAL_ROOT_ENV) or DEFAULT_LOCAL_ROOT).expanduser()


def local_target(folder: str) -> Path:
    """<archive>/<Episode<NN>>/generated. Refused when the Episode or generated folder is a symlink, or when it resolves
    outside the archive root. The archive root itself is the owner's configured location and may be a link."""
    archive = local_root()
    episode_dir = archive / folder
    target = episode_dir / GENERATED_SUBDIR
    for part in (episode_dir, target):
        if part.is_symlink():
            raise SyncFailed("local_copy", f"{part.relative_to(archive).as_posix()} is a symlink; refused")
    real_root = os.path.realpath(archive)
    if os.path.commonpath([os.path.realpath(target), real_root]) != real_root:
        raise SyncFailed("local_copy", f"{folder}/{GENERATED_SUBDIR} resolves outside the archive root; refused")
    return target


def drive_root_id() -> str:
    fid = os.environ.get(DRIVE_ROOT_ENV) or DRIVE_ROOT_ID
    if not drive_share.FILE_ID.fullmatch(fid):
        raise SyncRefused(f"{DRIVE_ROOT_ENV} is not a Drive folder id")
    return fid


def discover_episodes() -> list[str]:
    """Episode ids (for --all) from the Episode<NN> folders under the generated root, in numeric order."""
    root = generated_root()
    if root.is_symlink() or not root.is_dir():
        raise SyncRefused("the generated folder is not a directory; nothing to discover")
    found: list[str] = []
    for entry in sorted(root.iterdir()):
        m = EPISODE_DIR.fullmatch(entry.name)
        if not m:
            continue
        if entry.is_symlink():
            raise SyncFailed("local_copy", f"{entry.name} is a symlink; refused")
        if entry.name != episode_folder(m.group(1)):
            raise SyncRefused(f"{entry.name} is not in the Episode<NN> form")
        if entry.is_dir():
            found.append(m.group(1))
    return sorted(found, key=float)


def safe_join(root: Path, rel: str) -> Path:
    """root/rel, refusing any rel that escapes root and any symlink on the way: a write never goes through one."""
    parts = rel.split("/")
    if not rel or rel.startswith("/") or any(p in ("", ".", "..") or "\\" in p for p in parts):
        raise SyncFailed("local_copy", f"{rel!r} escapes the asset root; refused")
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink():
            raise SyncFailed("local_copy", f"{path.relative_to(root).as_posix()} is a symlink; refused")
    real_root = os.path.realpath(root)
    if os.path.commonpath([os.path.realpath(path), real_root]) != real_root:
        raise SyncFailed("local_copy", f"{rel!r} resolves outside the asset root; refused")
    return path


# ---- source ----------------------------------------------------------------------------

def digest_of(path: Path) -> Digest:
    sha, md5, size = hashlib.sha256(), hashlib.md5(), 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            sha.update(chunk)
            md5.update(chunk)
            size += len(chunk)
    return Digest(size, sha.hexdigest(), md5.hexdigest())


def _walk(directory: Path, prefix: str, out: list[tuple[str, Path]]) -> None:
    with os.scandir(directory) as it:
        entries = sorted(it, key=lambda e: e.name)
    for entry in entries:
        if entry.name in SKIP_NAMES:
            continue
        rel = prefix + entry.name
        if entry.is_symlink():
            raise SyncFailed("local_copy", f"{rel} is a symlink; refused")
        if entry.is_dir(follow_symlinks=False):
            _walk(Path(entry.path), rel + "/", out)
        elif entry.is_file(follow_symlinks=False):
            out.append((rel, Path(entry.path)))
        else:
            raise SyncFailed("local_copy", f"{rel} is neither a file nor a directory; refused")


def scan_source(gen: Path) -> list[Source]:
    """Every file under the generated dir, sorted, with its digest. Symlinks anywhere in it are refused."""
    if gen.is_symlink() or not gen.is_dir():
        raise SyncRefused(f"{gen.name} is not a directory (or is a symlink)")
    found: list[tuple[str, Path]] = []
    _walk(gen, "", found)
    return [Source(rel, path, digest_of(path)) for rel, path in found]


# ---- local copy --------------------------------------------------------------------------

def _up_to_date_local(dest: Path, want: Digest, rel: str) -> bool:
    if dest.is_symlink():
        raise SyncFailed("local_copy", f"{rel} is a symlink; refused")
    if not dest.exists():
        return False
    if not dest.is_file():
        raise SyncFailed("local_copy", f"{rel} is not a plain file; refused")
    if dest.stat().st_size != want.size:
        return False
    return digest_of(dest).sha256 == want.sha256


def plan_local(sources: list[Source], target: Path) -> list[LocalCopy]:
    """The files whose archive copy is missing or different. Read-only."""
    copies: list[LocalCopy] = []
    for src in sources:
        dest = safe_join(target, src.rel)
        if not _up_to_date_local(dest, src.digest, src.rel):
            copies.append(LocalCopy(src, dest))
    return copies


def copy_local(copies: list[LocalCopy]) -> None:
    """Copy each file through a temp file in its own folder, check the copy's sha256, then rename it into place."""
    for c in copies:
        try:
            c.dest.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=c.dest.parent, prefix=".sync-", suffix=".tmp")
        except OSError as e:
            raise SyncFailed("local_copy", f"cannot prepare {c.source.rel}: {scrub(str(e.strerror or e))}") from e
        try:
            with os.fdopen(fd, "wb") as out, open(c.source.path, "rb") as src:
                for chunk in iter(lambda: src.read(CHUNK), b""):
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            os.chmod(tmp, 0o644)
            if digest_of(Path(tmp)).sha256 != c.source.digest.sha256:
                raise SyncFailed("local_copy", f"copy of {c.source.rel} does not match its source; not kept")
            os.replace(tmp, c.dest)
        except BaseException as e:
            Path(tmp).unlink(missing_ok=True)
            if isinstance(e, OSError):
                raise SyncFailed("local_copy", f"{c.source.rel}: {scrub(str(e.strerror or e))}") from e
            raise


# ---- ledger and lock -------------------------------------------------------------------------

def _state_dir() -> Path:
    return Path.home() / ".config" / "sib-buffer"


def ledger_path(folder: str) -> Path:
    return _state_dir() / "asset-ledgers" / f"{folder}.json"


def read_ledger(folder: str) -> dict[str, dict[str, Any]]:
    """relpath -> {sha256, size, md5, drive_file_id}. Empty when there is none yet; refused when not private."""
    path = ledger_path(folder)
    if not path.exists():
        return {}
    try:
        fd = open_private(path, os.O_RDONLY)
    except (PrivateFileError, OSError) as e:
        raise SyncRefused(f"{path.name} is not a private file (a regular file, owned by you, mode 0600); "
                          "fix its mode by hand") from None
    with os.fdopen(fd) as f:
        try:
            data = json.load(f)
        except ValueError:
            raise SyncRefused(f"{path.name} is not valid JSON; fix or move it by hand") from None
    if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
        raise SyncRefused(f"{path.name} does not hold a relpath-to-entry mapping; fix or move it by hand")
    return data


def write_ledger(folder: str, data: dict[str, dict[str, Any]]) -> None:
    """Atomic: a temp file (0600) in the same folder, fsynced, then renamed over the ledger."""
    directory = private_dir(ledger_path(folder).parent)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=f".{folder}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, directory / f"{folder}.json")
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@contextmanager
def run_lock() -> Iterator[None]:
    """One --go run at a time. Held for the whole run; a second one is refused, not queued."""
    state = private_dir(_state_dir())
    fd = os.open(state / "asset-sync.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    lock = os.fdopen(fd, "a")
    try:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise SyncBusy("another asset sync is running (it holds the lock); wait for it to finish") from e
        yield
    finally:
        lock.close()


# ---- drive ------------------------------------------------------------------------------------

def _gws_runner(args: list[str], *, timeout: int, account: str, cwd: Optional[str] = None) -> Any:
    return drive_share._gws(args, timeout=timeout, account=account, cwd=cwd)


def _new_id(made: dict[str, Any]) -> str:
    return drive_share._check_id(made.get("id", ""))


def _same_content(found: dict[str, Any], want: Digest) -> bool:
    return str(found.get("size")) == str(want.size) and found.get("md5Checksum") == want.md5


class DriveClient:
    """The gws calls of one run: the account chain, bounded retries on 429 and 5xx, and a per-run folder cache.

    Folder listings are cached and dropped after any transient error, so a retried step looks again before it creates
    anything. That is what stops a retry from making a second copy of a file the first try already stored."""

    def __init__(self, *, runner: Optional[Runner], sleep: Callable[[float], None], allow_fallback: bool) -> None:
        self._runner = _gws_runner if runner is None else runner
        self._sleep = sleep
        self._allow_fallback = allow_fallback
        self._index = 0
        self._children: dict[str, list[dict[str, Any]]] = {}
        self._dirs: dict[tuple[str, ...], str] = {}

    def call(self, args: list[str], timeout: int = drive_share.GWS_TIMEOUT_S, cwd: Optional[str] = None) -> Any:
        """One gws call as the current account, run in `cwd` (None: the scratch dir). A permission refusal moves to
        the next account only with --allow-fallback-account, and the account that works is kept for the rest of the
        run."""
        while True:
            account = ACCOUNTS[self._index]
            try:
                return self._runner(args, timeout=timeout, account=account, cwd=cwd)
            except drive_share.DriveError as e:
                nxt = self._index + 1
                if nxt < len(ACCOUNTS) and PERMISSION.search(str(e)):
                    if not self._allow_fallback:
                        raise drive_share.DriveError(
                            f"{account} refused ({str(e)[:160]}); rerun with --allow-fallback-account to try "
                            f"{ACCOUNTS[nxt]}") from None
                    print(f"{account} refused; falling back to {ACCOUNTS[nxt]} (--allow-fallback-account given)",
                          file=sys.stderr)
                    self._index = nxt
                    continue
                raise

    def _retrying(self, link: str, fn: Callable[[], Any]) -> Any:
        """Run fn; retry transient errors (429, 5xx, timeouts) with capped backoff. Anything else breaks `link`."""
        attempt = 0
        while True:
            try:
                return fn()
            except drive_share.DriveError as e:
                if not TRANSIENT.search(str(e)) or attempt >= RETRIES:
                    raise SyncFailed(link, scrub(str(e))[:300]) from None  # scrub first: a cut can split a path
                delay = min(2 ** attempt, BACKOFF_CAP_S)
                print(f"{link}: transient error, retry in {delay}s ({scrub(str(e))[:120]})", file=sys.stderr)
                self._children.clear()
                self._sleep(delay)
                attempt += 1

    def probe_root(self) -> None:
        meta = self.call(["drive", "files", "get", "--params", json.dumps(
            {"fileId": drive_root_id(), "fields": "id,name,mimeType"})])
        if meta.get("mimeType") != drive_share.FOLDER_MIME:
            raise SyncFailed("drive_folder", f"{DRIVE_ROOT_ENV} does not name a folder")

    def _kids(self, folder_id: str) -> list[dict[str, Any]]:
        if folder_id not in self._children:
            drive_share._check_id(folder_id)
            kids: list[dict[str, Any]] = []
            token: Optional[str] = None
            while True:
                params: dict[str, Any] = {
                    "q": f"'{folder_id}' in parents and trashed = false",
                    "fields": "nextPageToken,files(id,name,mimeType,size,md5Checksum)"}
                if token:
                    params["pageToken"] = token
                page = self.call(["drive", "files", "list", "--params", json.dumps(params)])
                kids.extend(page.get("files", []))
                token = page.get("nextPageToken")
                if not token:
                    break
            self._children[folder_id] = kids
        return self._children[folder_id]

    def _child(self, parent: str, name: str, *, folder: bool) -> Optional[dict[str, Any]]:
        hits = [k for k in self._kids(parent)
                if k.get("name") == name and (k.get("mimeType") == drive_share.FOLDER_MIME) == folder]
        if len(hits) > 1:
            raise SyncFailed("drive_folder", f"{len(hits)} Drive items named {name!r} under one folder; "
                                             "resolve them by hand")
        return hits[0] if hits else None

    def dir_id(self, parts: tuple[str, ...]) -> str:
        """The Drive folder at parts (parts[0] is the Episode folder), created when missing and never duplicated."""
        if parts not in self._dirs:
            parent = drive_root_id() if len(parts) == 1 else self.dir_id(parts[:-1])
            found = self._child(parent, parts[-1], folder=True)
            if found:
                fid = found["id"]
            else:
                made = self.call(["drive", "files", "create", "--json", json.dumps(
                    {"name": parts[-1], "mimeType": drive_share.FOLDER_MIME, "parents": [parent]})])
                fid = _new_id(made)
                self._kids(parent).append({"id": fid, "name": parts[-1], "mimeType": drive_share.FOLDER_MIME})
            self._dirs[parts] = fid
        return self._dirs[parts]

    def _put(self, parent: Optional[str], item: Source, known: Optional[str]) -> tuple[str, str]:
        """Upload or update one file. Returns (Drive id, 'adopted' | 'updated' | 'created').

        Without a known id, Drive is asked by name first: an identical file is adopted (nothing sent), a different one
        is updated in place. Only a name Drive does not have is created."""
        if known is None:
            found = self._child(parent or "", item.name, folder=False)
            if found:
                if _same_content(found, item.digest):
                    return found["id"], "adopted"
                known = found["id"]
        mime = mimetypes.guess_type(item.name)[0] or "application/octet-stream"
        timeout = drive_share.upload_timeout(item.digest.size)
        cwd, upload = drive_share.upload_location(item.path)
        if known is not None:
            self.call(["drive", "files", "update", "--params", json.dumps({"fileId": known}),
                       "--upload", upload, "--upload-content-type", mime], timeout=timeout, cwd=cwd)
            return known, "updated"
        made = self.call(["drive", "files", "create", "--json", json.dumps({"name": item.name, "parents": [parent]}),
                          "--upload", upload, "--upload-content-type", mime], timeout=timeout, cwd=cwd)
        return _new_id(made), "created"

    def sync_file(self, folder: str, item: Source, entry: Optional[dict[str, Any]]) -> dict[str, Any]:
        """Upload or update one file and verify what Drive stored. Returns the ledger entry for it."""
        rel = item.rel
        known = (entry or {}).get("drive_file_id") or None
        parent: Optional[str] = None
        if known is None:
            parts = (folder, GENERATED_SUBDIR, *rel.split("/")[:-1])
            parent = self._retrying("drive_folder", lambda: self.dir_id(parts))
        fid, action = self._retrying(f"drive_upload:{rel}", lambda: self._put(parent, item, known))
        if action == "adopted":
            md5 = item.digest.md5
        else:
            meta = self._retrying(f"verify:{rel}", lambda: self._meta(fid))
            if str(meta.get("size")) != str(item.digest.size) or meta.get("md5Checksum") != item.digest.md5:
                raise SyncFailed(f"verify:{rel}", f"Drive stored size {meta.get('size')} md5 "
                                                  f"{meta.get('md5Checksum')}; local is {item.digest.size} md5 "
                                                  f"{item.digest.md5}. Not recorded; the Drive copy is left as it is")
            md5 = meta["md5Checksum"]
        return {"sha256": item.digest.sha256, "size": item.digest.size, "md5": md5, "drive_file_id": fid}

    def _meta(self, fid: str) -> dict[str, Any]:
        return self.call(["drive", "files", "get", "--params", json.dumps(
            {"fileId": fid, "fields": "id,size,md5Checksum"})])


def up_to_date(entry: Optional[dict[str, Any]], item: Source) -> bool:
    return bool(entry) and entry.get("sha256") == item.digest.sha256 and bool(entry.get("drive_file_id"))


def sync_drive(folder: str, sources: list[Source], ledger: dict[str, dict[str, Any]], client: DriveClient,
               persist: Callable[[dict[str, dict[str, Any]]], None]) -> int:
    """Upload what the ledger does not hold for the same sha256; record each file as soon as it is verified."""
    changed = 0
    for item in sources:
        entry = ledger.get(item.rel)
        if up_to_date(entry, item):
            continue
        ledger[item.rel] = client.sync_file(folder, item, entry)
        try:
            persist(ledger)
        except OSError as e:
            raise SyncFailed("ledger", f"could not write the ledger after {item.rel} ({scrub(str(e.strerror or e))}); the Drive "
                                       "file exists but is not recorded") from e
        print(f"  uploaded {item.rel} ({item.digest.size} bytes)")
        changed += 1
    return changed


# ---- the command ----------------------------------------------------------------------------

_ABS_TOKEN = re.compile(r"(?<![\w.~>])/[^\s'\"),;:]*")


def scrub(text: str) -> str:
    """A message with this machine's paths removed. The generated, archive and repo roots and the home folder become
    <generated>, <archive>, <repo> and ~; any other absolute path becomes <path>. Every message that leaves this module
    (a failed step, the CLI, the progress lines) goes through here, so none names a local folder."""
    roots = [(str(generated_root()), "<generated>"), (str(local_root()), "<archive>"),
             (str(REPO_ROOT), "<repo>"), (str(Path.home()), "~")]
    for raw, placeholder in sorted(roots, key=lambda r: -len(r[0])):
        if raw and raw != "/":
            text = text.replace(raw, placeholder)
    return _ABS_TOKEN.sub("<path>", text)


def _say(line: str) -> None:
    print(scrub(line))


def _mb(n: int) -> str:
    return f"{n / 1_000_000:.1f} MB"


@dataclass(frozen=True)
class EpisodePlan:
    """Everything one episode's run needs, checked and read before any write (see plan_episode)."""
    folder: str
    gen: Path
    sources: list[Source]
    copies: Optional[list[LocalCopy]]          # None when the local target was not requested
    ledger: Optional[dict[str, dict[str, Any]]]  # None when the Drive target was not requested


def plan_episode(episode: str, *, local: bool, drive: bool) -> EpisodePlan:
    """All the checks that can refuse an episode: its id, its source tree, the local destination, the Drive root id
    and the Drive ledger. Reads only, so a refusal anywhere in --all leaves the archive and Drive untouched."""
    folder = episode_folder(episode)
    gen = _generated_dir(episode)
    sources = scan_source(gen)
    if not sources:
        raise SyncRefused(f"{gen.name} holds no files; nothing to sync")
    copies = plan_local(sources, local_target(folder)) if local else None
    ledger = None
    if drive:
        drive_root_id()
        ledger = read_ledger(folder)
    return EpisodePlan(folder, gen, sources, copies, ledger)


def apply_episode(plan: EpisodePlan, *, local: bool, drive: bool, go: bool, allow_fallback: bool,
                  runner: Optional[Runner], sleep: Callable[[float], None]) -> None:
    """Copy and upload one planned episode. Only called after every episode's plan succeeded."""
    folder, sources = plan.folder, plan.sources
    _say(f"{folder}: {len(sources)} files, {_mb(sum(s.digest.size for s in sources))} in {plan.gen}")
    if local and plan.copies is not None:
        copies = plan.copies
        _say(f"  local: copy {len(copies)} file(s) ({_mb(sum(c.source.digest.size for c in copies))}); "
              f"{len(sources) - len(copies)} already identical -> {local_root() / folder / GENERATED_SUBDIR}")
        if go and copies:
            copy_local(copies)
            _say(f"  local: copied {len(copies)} file(s)")
    if drive and plan.ledger is not None:
        ledger = plan.ledger
        todo = [s for s in sources if not up_to_date(ledger.get(s.rel), s)]
        _say(f"  drive: upload {len(todo)} file(s) ({_mb(sum(s.digest.size for s in todo))}); "
              f"{len(sources) - len(todo)} up to date by ledger -> Software_in_Blue/{folder}/{GENERATED_SUBDIR}/")
        if go and todo:
            client = DriveClient(runner=runner, sleep=sleep, allow_fallback=allow_fallback)
            client._retrying("drive_auth", client.probe_root)
            done = sync_drive(folder, sources, ledger, client, persist=lambda data: write_ledger(folder, data))
            _say(f"  drive: {done} file(s) uploaded or updated; ledger {ledger_path(folder)}")


def _planned(episode: str) -> EpisodePlan:
    """plan_episode for the release engine: a refusal there names its link `plan`, so the stored failure says where
    it broke. Nothing was written, and the message carries no absolute path."""
    try:
        return plan_episode(episode, local=True, drive=True)
    except SyncRefused as e:
        raise SyncFailed("plan", str(e)) from None


def sync_episode(episode: str, *, go: bool, runner: Optional[Runner] = None,
                 sleep: Callable[[float], None] = time.sleep) -> EpisodePlan:
    """One episode, local and Drive: what `sync-assets <N> --go` does for it. The release engine calls this.

    Every check runs first, under the run lock, so a refusal writes nothing. Without `go` it only plans. Raises
    SyncBusy (another sync holds the lock), or SyncFailed whose `link` names the broken link (`plan` for a planning
    refusal)."""
    if not go:
        return _planned(episode)
    with run_lock():
        plan = _planned(episode)
        apply_episode(plan, local=True, drive=True, go=True, allow_fallback=False, runner=runner, sleep=sleep)
    return plan
