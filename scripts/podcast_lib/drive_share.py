"""Host clip files on Google Drive as direct download links for Buffer.

Hosting: the Drive folder `Software_in_Blue` (owned by ctindel@elastic.co), through the `gws` CLI. The accounts
are tried in the order of SIB_DRIVE_GWS_CONFIGS (default: gmail, then elastic); the next one is used only with
--allow-fallback-account. Each episode gets a subfolder `Episode<NN>`, looked up before it is created. Files are
uploaded once (looked up by name under the episode folder, and checked by size, md5 and owner before reuse) and
then made anyone-with-the-link readers, with discovery off (allowFileDiscovery false).

PERMANENT: a shared file stays world-readable. Nothing revokes it after a post. The only way back is
`unshare <file id>`. Every share is recorded (file id, permission id, URL) in a 0600 ledger under
~/.config/sib-buffer/shares.json, changes made under a flock, so the list is never lost.

Exposure is gated: sharing needs a person at a terminal (outbound.require_approval), checked before any Drive
call. Dry run is the default for the CLI.

UNVERIFIED: whether Workspace external-sharing policy lets the elastic.co owner make files public (only a real
share tests that); and whether Buffer's fetcher gets the file through the drive.usercontent.google.com direct
link (large files may come back as an HTML interstitial). `probe` shows what Drive returns: it passes only when
the response is video/*, never when it is HTML.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import urllib.parse
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

import httpx

from scripts.podcast_lib import buffer_client as bc
from scripts.podcast_lib import clip_files, outbound
from scripts.podcast_lib._publish_helpers import episode_dir_default
from scripts.podcast_lib.release.private import open_private, private_dir
from scripts.podcast_lib.release.redact import redact

HOST_FOLDER_ID = "1uccCx2q1uPETCdTJ7rqxPy4pIN-9eS_Y"   # "Software_in_Blue"
HOST_OWNER = "ctindel@elastic.co"
GWS_CONFIGS_ENV = "SIB_DRIVE_GWS_CONFIGS"  # comma list of gws config dir names under ~/.config, tried in order
DEFAULT_GWS_CONFIGS = "gws-gmail-ctindel,gws-elastic-ctindel"  # gmail first (an editor on the host folder), then elastic
LEDGER_PATH = Path("~/.config/sib-buffer/shares.json").expanduser()
GWS_TIMEOUT_S = 300
UPLOAD_BYTES_PER_EXTRA_S = 512 * 1024  # upload timeout grows 1 s per 512 KiB (about 2 MB/s is the floor)
FOLDER_MIME = "application/vnd.google-apps.folder"
VARIANTS = clip_files.VARIANTS
DIRECT_URL = "https://drive.usercontent.google.com/download?id={id}&export=download&confirm=t"
FILE_ID = re.compile(r"[A-Za-z0-9_-]{1,200}")


class DriveError(RuntimeError):
    """A Drive or ledger step failed. Messages are scrubbed; no tokens or raw CLI output are included."""


@dataclass(frozen=True)
class SharedFile:
    file_id: str
    permission_id: str
    url: str


def _check_id(file_id: str) -> str:
    if not FILE_ID.fullmatch(file_id or ""):
        raise DriveError(f"{file_id!r} is not a Drive file id (letters, digits, - and _ only)")
    return file_id


def _q(text: str) -> str:
    """A value inside a Drive query string literal: backslash and single quote escaped."""
    return text.replace("\\", "\\\\").replace("'", "\\'")


def upload_timeout(size: int) -> int:
    return GWS_TIMEOUT_S + size // UPLOAD_BYTES_PER_EXTRA_S


# ---- gws -----------------------------------------------------------------------------

def gws_accounts() -> list[str]:
    """The gws config dir names to try, in order. Each is a Google account the user has authorised."""
    names = [n.strip() for n in (os.environ.get(GWS_CONFIGS_ENV) or DEFAULT_GWS_CONFIGS).split(",") if n.strip()]
    if not names:
        raise DriveError(f"{GWS_CONFIGS_ENV} names no gws config")
    return names


def _config_dir(account: str) -> Path:
    return Path("~/.config").expanduser() / account


def _gws(args: list[str], timeout: int = GWS_TIMEOUT_S, account: Optional[str] = None,
         cwd: Optional[Path] = None) -> Any:
    """Run `gws <args>` as `account` (default: the first in the chain) and parse its JSON.

    The env carries only PATH, HOME, USER and the config dir. It runs in a fresh temp directory: gws writes a stray
    download.html into its working directory on some calls, and that must never land in the repo. `cwd` names the
    working directory instead, for an --upload, which gws accepts only inside its working directory."""
    account = account or gws_accounts()[0]
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
           "USER": os.environ.get("USER", ""),
           "GOOGLE_WORKSPACE_CLI_CONFIG_DIR": str(_config_dir(account))}
    try:
        with tempfile.TemporaryDirectory(prefix="gws-") as scratch:
            proc = subprocess.run(["gws", *args], capture_output=True, text=True, env=env,
                                  cwd=scratch if cwd is None else cwd,
                                  stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise DriveError(f"gws {' '.join(args[:3])} timed out") from e
    except OSError as e:
        raise DriveError(f"cannot run gws: {type(e).__name__}") from e
    if proc.returncode != 0:
        tail = redact((proc.stderr or proc.stdout).strip())[-300:]
        raise DriveError(f"gws {' '.join(args[:3])} failed: {tail}")
    text = proc.stdout.strip()
    if not text:
        return {}
    try:
        return json.loads(text[text.index("{") if "{" in text else 0:])
    except ValueError as e:
        raise DriveError(f"gws {' '.join(args[:3])} returned non-JSON output") from e


# Matches the answer's detail, never the command name ("permissions create" must not count as a permission error).
_PERMISSION_ERROR = re.compile(r"\b403\b|forbidden|permission denied|insufficient|not allowed|unauthori", re.IGNORECASE)


def share_account() -> str:
    """The gws account that makes the share, and so the account the approval names. One source of truth."""
    return gws_accounts()[0]


def _gws_share(args: list[str], *, allow_fallback: bool = False) -> tuple[Any, str]:
    """Run a sharing call as the first account. On a permission (403) refusal the next account is tried only with
    `allow_fallback` (the person passed --allow-fallback-account); otherwise the refusal is the answer. Any other
    error stops at once. Returns (answer, the account that did it)."""
    names = gws_accounts()
    for i, account in enumerate(names):
        try:
            return _gws(args, account=account), account
        except DriveError as e:
            if i + 1 < len(names) and _PERMISSION_ERROR.search(str(e)):
                if not allow_fallback:
                    raise DriveError(f"{account} cannot share this file ({str(e)[:160]}). The next account, "
                                     f"{names[i + 1]}, is used only with --allow-fallback-account. Nothing shared.") from e
                print(f"{account} cannot share this file; falling back to {names[i + 1]} "
                      "(--allow-fallback-account given)", file=sys.stderr)
                continue
            raise
    raise DriveError("no gws account is configured")  # pragma: no cover - gws_accounts is never empty


def _find_one(parent: str, name: str, mime: Optional[str] = None) -> Optional[dict[str, Any]]:
    _check_id(parent)
    q = f"'{parent}' in parents and name = '{_q(name)}' and trashed = false"
    if mime:
        q += f" and mimeType = '{_q(mime)}'"
    fields = "files(id,name,mimeType,size,md5Checksum,modifiedTime,ownedByMe)"
    data = _gws(["drive", "files", "list", "--params", json.dumps({"q": q, "fields": fields})])
    matches = data.get("files", [])
    if len(matches) > 1:
        raise DriveError(f"{len(matches)} Drive items named {name!r} under one folder; resolve by hand")
    return matches[0] if matches else None


def ensure_episode_folder(episode: int, *, create: bool) -> Optional[str]:
    """The Episode<NN> folder under the host folder. Created only with create=True; never duplicated."""
    name = f"Episode{episode:02d}"
    found = _find_one(HOST_FOLDER_ID, name, FOLDER_MIME)
    if found:
        return _check_id(found.get("id", ""))
    if not create:
        return None
    made = _gws(["drive", "files", "create", "--json", json.dumps(
        {"name": name, "mimeType": FOLDER_MIME, "parents": [HOST_FOLDER_ID]})])
    return _check_id(made.get("id", ""))


def upload_location(path: Path) -> tuple[str, str]:
    """(working directory, --upload value) for one local file. gws takes --upload only for a path inside its working
    directory (an absolute path is refused), so the directory is the file's real parent and the value is ./<basename>.
    The ./ also keeps a name that starts with '-' from being read as a flag."""
    return os.path.realpath(path.parent), f"./{path.name}"


def ensure_uploaded(local: Path, folder_id: str, *, expect_md5: Optional[str] = None,
                    mime: Optional[str] = None) -> str:
    """The Drive id of `local` under `folder_id`. Reused only when size, md5 and owner all match this file.

    `expect_md5` is the md5 the person approved: a local file that changed since is refused before any upload (D).
    After an upload the md5 Drive stores must equal the local md5, or the file is not shared. `mime` names the type
    of a file that is not a clip video (a thumbnail); without it the file must be a video Buffer takes."""
    if not local.is_file() or local.is_symlink():
        raise DriveError(f"local file missing or not a plain file: {local.name}")
    if mime is None:
        clip_files.require_buffer_format(local)
    size = clip_files.check_upload_size(local)
    md5 = clip_files.md5_of(local)
    if expect_md5 and md5 != expect_md5:
        raise DriveError(f"{local.name} changed since the approval (md5 approved {expect_md5}, now {md5}); "
                         "nothing uploaded or shared. Re-run the plan and approve again")
    found = _find_one(folder_id, local.name)
    if found:
        same = str(found.get("size")) == str(size) and found.get("md5Checksum") == md5
        if not same or found.get("ownedByMe") is not True:
            raise DriveError(f"{local.name} already exists in the Episode folder but is not this file "
                             "(size, md5 or owner differ); resolve it in Drive by hand")
        return _check_id(found.get("id", ""))
    cwd, upload = upload_location(local)
    made = _gws(["drive", "files", "create",
                 "--json", json.dumps({"name": local.name, "parents": [folder_id]}),
                 "--upload", upload, "--upload-content-type", mime or clip_files.mime_for(local)],
                timeout=upload_timeout(size), cwd=cwd)
    file_id = _check_id(made.get("id", ""))
    stored = _drive_meta(file_id).get("md5Checksum")
    if stored != md5:
        raise DriveError(f"Drive stored {local.name} with md5 {stored}, not the local {md5}; not shared. "
                         "Delete the Drive copy by hand and re-run")
    return file_id


def direct_url(file_id: str) -> str:
    return DIRECT_URL.format(id=_check_id(file_id))


@dataclass(frozen=True)
class ClipRef:
    """One clip file: a local file to upload (local set), or a file already in the Episode folder (drive_id set).

    `expect` is what the approval showed (size, md5, modifiedTime). A share re-reads Drive and refuses if the file
    changed since then. Drive-only refs have no local md5, so the md5 comes from Drive."""
    name: str
    size: int
    md5: Optional[str]
    modified: Optional[str]
    local: Optional[Path] = None
    drive_id: Optional[str] = None
    mime: Optional[str] = None
    owned_by_me: Optional[bool] = None
    owner: Optional[str] = None  # the first owner's email, as Drive reports it

    @property
    def expect(self) -> dict[str, Any]:
        return {"size": str(self.size), "md5Checksum": self.md5, "modifiedTime": self.modified}

    def describe(self) -> str:
        where = f"local {self.local}" if self.local else f"Drive file {self.drive_id}"
        return f"{self.name} ({where}, {self.size} bytes, md5 {self.md5}, modified {self.modified})"


def _drive_meta(file_id: str) -> dict[str, Any]:
    return _gws(["drive", "files", "get", "--params", json.dumps({
        "fileId": _check_id(file_id),
        "fields": "id,name,mimeType,size,md5Checksum,modifiedTime,ownedByMe,videoMediaMetadata"})])


def drive_clip(episode: int, clip: int, variant: str, *, allow_foreign_owner: bool = False) -> ClipRef:
    """The clip file already in Drive under Episode<NN> (no upload, no local copy needed).

    Exactly one video file named SIB_E<N>_clip<I><V|H>.<ext> must exist there, at most 1 GB."""
    folder = ensure_episode_folder(episode, create=False)
    if folder is None:
        raise clip_files.ClipFileError(f"no local clip file and no Episode{episode:02d} folder in Drive")
    pattern = clip_files.clip_name_pattern(episode, clip, variant)
    data = _gws(["drive", "files", "list", "--params", json.dumps({
        "q": f"'{_q(folder)}' in parents and name contains '{_q(f'SIB_E{episode}_clip{clip}{variant}.')}' "
             "and trashed = false",
        "fields": "files(id,name,mimeType,size,md5Checksum,modifiedTime,ownedByMe,owners(emailAddress))"})])
    hits = [f for f in data.get("files", []) if pattern.fullmatch(f.get("name", ""))]
    if not hits:
        raise clip_files.ClipFileError(f"no local file and no Drive file for clip {clip} {variant} of episode "
                                       f"{episode} in Episode{episode:02d}")
    if len(hits) > 1:
        raise clip_files.ClipFileError(f"{len(hits)} Drive files match clip {clip} {variant}: "
                                       f"{', '.join(sorted(h['name'] for h in hits))}; keep one")
    f = hits[0]
    name = f["name"]
    clip_files.require_buffer_format(name)
    if not str(f.get("mimeType", "")).startswith("video/") and clip_files.ext_of(name) not in clip_files.VIDEO_EXTS:
        raise clip_files.ClipFileError(f"{name} in Drive is not a video file (mimeType {f.get('mimeType')})")
    size = int(f.get("size") or 0)
    clip_files.check_size_bytes(size, name)
    owners = [o.get("emailAddress") for o in f.get("owners") or [] if isinstance(o, dict)]
    owner = owners[0] if owners else None
    if f.get("ownedByMe") is not True and not allow_foreign_owner:
        raise clip_files.ClipFileError(
            f"{name} in Drive is owned by {owner or 'someone else'}, not by this gws account; it is refused. "
            "Pass --allow-foreign-owner to use it anyway (it becomes public under that owner's Drive)")
    return ClipRef(name=name, size=size, md5=f.get("md5Checksum"), modified=f.get("modifiedTime"),
                   drive_id=_check_id(f["id"]), mime=f.get("mimeType"), owned_by_me=f.get("ownedByMe"), owner=owner)


def clip_ref(episode: int, clip: int, variant: str, *, allow_foreign_owner: bool = False) -> ClipRef:
    """The local file when there is one (uploaded later if needed), else the Drive file. Ambiguous or
    symlinked local files fail here; they are never silently replaced by the Drive copy."""
    try:
        path = clip_file(episode, clip, variant)
    except clip_files.ClipMissingError:
        return drive_clip(episode, clip, variant, allow_foreign_owner=allow_foreign_owner)
    clip_files.require_buffer_format(path)
    size = clip_files.check_upload_size(path)
    return ClipRef(name=path.name, size=size, md5=clip_files.md5_of(path), modified=None, local=path)


def video_info(ref: ClipRef) -> clip_files.VideoInfo:
    """Width, height, duration. Local file: ffprobe (fails loud if missing). Drive-only: Drive's own metadata."""
    if ref.local is not None:
        return clip_files.probe_video(ref.local)
    meta = _drive_meta(ref.drive_id or "").get("videoMediaMetadata") or {}
    try:
        return clip_files.VideoInfo(int(meta["width"]), int(meta["height"]), int(meta["durationMillis"]) / 1000)
    except (KeyError, TypeError, ValueError) as e:
        raise clip_files.FFProbeError(f"{ref.name} is not on this machine and Drive reports no video width, height "
                                      "and duration for it yet; put the file here to probe it") from e


# ---- the ledger (0600, under a 0700 dir, changed under a flock) ----------------------

@contextmanager
def _ledger_lock() -> Iterator[None]:
    private_dir(LEDGER_PATH.parent)
    with open(LEDGER_PATH.parent / "shares.lock", "a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def _ledger_read() -> list[dict[str, Any]]:
    if not LEDGER_PATH.exists():
        return []
    fd = open_private(LEDGER_PATH, os.O_RDONLY)
    with os.fdopen(fd) as f:
        try:
            data = json.load(f)
        except ValueError as e:
            raise DriveError(f"{LEDGER_PATH} is not valid JSON; fix or move it by hand") from e
    if not isinstance(data, list):
        raise DriveError(f"{LEDGER_PATH} does not hold a list; fix or move it by hand")
    return data


def _ledger_write(entries: list[dict[str, Any]]) -> None:
    private_dir(LEDGER_PATH.parent)
    fd, tmp = tempfile.mkstemp(dir=LEDGER_PATH.parent, prefix=".shares.", suffix=".tmp")
    os.close(fd)
    os.chmod(tmp, 0o600)
    try:
        with open(tmp, "w") as f:
            json.dump(entries, f, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, LEDGER_PATH)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def ledger_entries() -> list[dict[str, Any]]:
    with _ledger_lock():
        return _ledger_read()


def _ledger_put(entry: dict[str, Any]) -> None:
    with _ledger_lock():
        entries = [e for e in _ledger_read() if e.get("file_id") != entry["file_id"]]
        entries.append(entry)
        _ledger_write(entries)


def _ledger_drop(file_id: str) -> None:
    with _ledger_lock():
        _ledger_write([e for e in _ledger_read() if e.get("file_id") != file_id])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---- share / unshare ----------------------------------------------------------------

def _check_unchanged(file_id: str, expect: dict[str, Any]) -> None:
    now = _drive_meta(file_id)
    for key in ("size", "md5Checksum", "modifiedTime"):
        if expect.get(key) is not None and str(now.get(key)) != str(expect[key]):
            raise DriveError(f"Drive file {file_id} changed since the approval ({key}: approved {expect[key]}, "
                             f"now {now.get(key)}); nothing shared. Re-run the plan and approve again")


def share(file_id: str, *, expect: Optional[dict[str, Any]] = None, allow_fallback: bool = False,
          approved_unattended: bool = False) -> SharedFile:
    """Make a file anyone-with-the-link reader, discovery off. Gated. Idempotent: a recorded share is returned.

    `expect` (size, md5Checksum, modifiedTime from the approved plan) is checked against Drive FIRST, before the
    ledger is trusted (CR-M3). A recorded share is verified: its permission must still be on the file in Drive.
    The ledger gets the entry (no permission id) before the Drive call, and the permission id after it, so a crash
    between the two leaves a visible record rather than an unlisted public file."""
    _check_id(file_id)
    if expect:
        _check_unchanged(file_id, expect)
    with _ledger_lock():
        entry = next((e for e in _ledger_read() if e.get("file_id") == file_id and e.get("permission_id")), None)
    if entry is not None:
        _verify_permission_exists(file_id, entry)
        return SharedFile(file_id, entry["permission_id"], entry.get("url") or direct_url(file_id))
    if not approved_unattended:
        outbound.require_approval(f"making Drive file {file_id} public (anyone with the link), via gws account "
                                  f"{share_account()}")
    url = direct_url(file_id)
    _ledger_put({"file_id": file_id, "permission_id": None, "url": url, "created_at": _now(),
                 "expect": expect or {}})
    try:
        perm, account = _gws_share(["drive", "permissions", "create", "--params", json.dumps({"fileId": file_id}),
                                    "--json", json.dumps({"role": "reader", "type": "anyone",
                                                          "allowFileDiscovery": False})],
                                   allow_fallback=allow_fallback)
    except DriveError as e:
        raise DriveError(f"{e}. If the file is not yours, its owner must allow editors to share it, or the owner "
                         "must make it public; the ledger entry is kept without a permission") from None
    if not perm.get("id"):
        raise DriveError(f"Drive did not return a permission id for {file_id}; the ledger entry is kept, check Drive")
    print(f"shared {file_id} via account {account}", file=sys.stderr)
    _ledger_put({"file_id": file_id, "permission_id": perm["id"], "url": url, "created_at": _now(),
                 "expect": expect or {}, "account": account})
    return SharedFile(file_id, perm["id"], url)


def _verify_permission_exists(file_id: str, entry: dict[str, Any]) -> None:
    """A recorded share must still be on the file in Drive, checked with the account that made it."""
    perms = _gws(["drive", "permissions", "list", "--params", json.dumps({"fileId": file_id})],
                 account=entry.get("account"))
    if entry["permission_id"] not in {p.get("id") for p in perms.get("permissions") or []}:
        raise DriveError(f"the recorded public permission {entry['permission_id']} for {file_id} is gone in Drive; "
                         "nothing shared again. Check Drive, then `unshare` the file to clear the ledger entry")


def _remove_anyone_permissions(file_id: str) -> list[tuple[str, str]]:
    """Delete every anyone-with-the-link permission on the file, each with the account that lists it.
    Used when the ledger has no permission id (the share call's answer was lost)."""
    removed: list[tuple[str, str]] = []
    for account in gws_accounts():
        try:
            perms = _gws(["drive", "permissions", "list", "--params", json.dumps({"fileId": file_id})],
                         account=account)
        except DriveError as e:
            print(f"warning: {account} could not list permissions for {file_id} ({str(e)[:120]})", file=sys.stderr)
            continue
        for p in perms.get("permissions") or []:
            if p.get("type") == "anyone":
                _gws(["drive", "permissions", "delete", "--params",
                      json.dumps({"fileId": file_id, "permissionId": p["id"]})], account=account)
                removed.append((account, p["id"]))
    return removed


def hosted_id(url: str) -> str:
    """The Drive file id inside a direct URL this module made."""
    ids = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("id") or []
    return _check_id(ids[0] if ids else "")


def hint_after_failure(urls: list[str]) -> str:
    """Printed when a run fails after files were made public: they stay public until someone unshares them."""
    if not urls:
        return ""
    lines = ["files already made public on Drive (they stay public; nothing revokes them):"]
    for url in urls:
        fid = hosted_id(url)
        lines.append(f"  {fid}: python3 -m scripts.podcast_lib.drive_share unshare {fid}")
    return "\n".join(lines)


class HostedButUnplayable(DriveError):
    """The file was made public, but its URL did not probe as video. `url` lets the caller report it."""

    def __init__(self, message: str, url: str) -> None:
        super().__init__(message)
        self.url = url


def host_ref(ref: ClipRef, episode: int, *, allow_fallback: bool = False, approved_unattended: bool = False) -> str:
    """The direct URL for a clip ref, verified playable before any Buffer post uses it (E).

    A local file must still have the md5 the person approved (D); it is uploaded if needed and shared. A Drive file
    is shared with its approved metadata checked first. Either way the URL must probe as video/* (not HTML)."""
    if ref.local is not None:
        if ref.md5 and clip_files.md5_of(ref.local) != ref.md5:
            raise DriveError(f"{ref.local.name} changed since the approval (md5 approved {ref.md5}); nothing shared. "
                             "Re-run the plan and approve again")
        url = shared_url(ref.local, episode, expect_md5=ref.md5, allow_fallback=allow_fallback,
                         approved_unattended=approved_unattended)
    else:
        url = share(ref.drive_id or "", expect=ref.expect, allow_fallback=allow_fallback,
                    approved_unattended=approved_unattended).url
    try:
        verify_playable(url)
    except DriveError as e:
        raise HostedButUnplayable(str(e), url) from None
    return url


def unshare(file_id: str, *, i_know: bool = False) -> None:
    """Remove the anyone-with-the-link permission this tool created.

    Refused while Buffer holds scheduled posts that use the file, and when Buffer cannot be asked at all, unless
    `i_know` (CR-L4). With a recorded permission id the recorded account removes it. Without one (the share's answer
    was lost) every anyone-permission on the file is removed, each with the account that lists it (F)."""
    _check_id(file_id)
    refs = _scheduled_refs(file_id)
    if refs is None and not i_know:
        raise DriveError("Buffer could not be asked whether scheduled posts use this file, so unsharing could break "
                         "them. Re-run with --i-know to unshare anyway")
    if refs and not i_know:
        raise DriveError(f"{len(refs)} scheduled Buffer post(s) use this file ({', '.join(refs)}); unsharing breaks "
                         "them. Re-run with --i-know to unshare anyway")
    with _ledger_lock():
        entry = next((e for e in _ledger_read() if e.get("file_id") == file_id), None)
    if entry is not None and entry.get("permission_id"):
        account = entry.get("account")
        if not account:
            raise DriveError(f"the ledger does not say which account made the share of {file_id}; "
                             "remove it in Drive by hand")
        _gws(["drive", "permissions", "delete", "--params", json.dumps(
            {"fileId": file_id, "permissionId": entry["permission_id"]})], account=account)
    else:
        if not _remove_anyone_permissions(file_id):
            raise DriveError(f"no recorded share for {file_id} and no anyone-permission in Drive; nothing to remove")
    _ledger_drop(file_id)


def shared_url(local: Path, episode: int, *, expect_md5: Optional[str] = None, allow_fallback: bool = False,
               approved_unattended: bool = False) -> str:
    """Gate first, then upload if needed, share if needed, return the direct URL. `approved_unattended` is only
    for the unattended clip commands, which have run their own fail-closed checks (unattended.py)."""
    if not approved_unattended:
        outbound.require_approval(f"hosting {local.name} publicly on {HOST_OWNER}'s Drive for Buffer, via gws account "
                                  f"{share_account()}")
    folder = ensure_episode_folder(episode, create=True)
    if folder is None:  # pragma: no cover - create=True always returns an id
        raise DriveError("episode folder missing")
    file_id = ensure_uploaded(local, folder, expect_md5=expect_md5)
    return share(file_id, expect={"md5Checksum": expect_md5} if expect_md5 else None,
                 approved_unattended=approved_unattended,
                 allow_fallback=allow_fallback).url


# ---- probe (read only, no Buffer) ---------------------------------------------------

_FILENAME = re.compile(r"""filename\*?=(?:UTF-8'')?"?([^";]+)"?""", re.IGNORECASE)


PLAYABLE_HOSTS = frozenset({"drive.usercontent.google.com", "drive.google.com"})


def _check_host(url: str) -> None:
    """Refuse any probe target that is not https on a Drive host. Checked on every request, redirects included (SEC-L7)."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or (parts.hostname or "") not in PLAYABLE_HOSTS:
        raise DriveError(f"probe fetches only https links on {', '.join(sorted(PLAYABLE_HOSTS))}; refused "
                         f"{parts.scheme}://{parts.hostname or '?'}")


def probe(url: str, *, transport: Optional[httpx.BaseTransport] = None) -> dict[str, Any]:
    """Ask for the first 1 KB of the URL and report what Drive returned. ok only for video/* (not HTML)."""
    _check_host(url)
    with httpx.Client(follow_redirects=True, timeout=60, transport=transport,
                      event_hooks={"request": [lambda request: _check_host(str(request.url))]}) as c:
        with c.stream("GET", url, headers={"Range": "bytes=0-1023"}) as r:
            ctype = r.headers.get("content-type", "")
            head = next(r.iter_bytes(), b"")[:512]  # one chunk only: a probe never downloads the file
            status = r.status_code
            final = str(r.url)
            disposition = r.headers.get("content-disposition", "")
            content_range = r.headers.get("content-range", "")
            content_length = r.headers.get("content-length", "")
    html = head.lstrip()[:15].lower().startswith((b"<!doctype", b"<html")) or "html" in ctype
    m = _FILENAME.search(disposition)
    ok = status in (200, 206) and ctype.startswith("video/") and not html
    return {"status": status, "content_type": ctype, "content_range": content_range,
            "content_length": content_length, "filename": m.group(1) if m else "",
            "final_url": final.split("?")[0], "html_instead_of_video": html, "ok": ok}


def verify_playable(url: str, *, transport: Optional[httpx.BaseTransport] = None) -> dict[str, Any]:
    """E: a URL is used for a post only if it probes as video/*. HTML (Drive's interstitial) is a failure."""
    report = probe(url, transport=transport)
    if not report["ok"]:
        raise DriveError(f"Drive did not return a video for this link: status {report['status']}, content-type "
                         f"{report['content_type'] or 'none'}, content-length {report['content_length'] or 'none'}, "
                         f"html {report['html_instead_of_video']}. Nothing was posted. The file stays public: "
                         "check it in Drive, and `unshare` it if it should not be")
    return report


# ---- CLI ------------------------------------------------------------------------------

def clip_file(episode: int, clip: int, variant: str) -> Path:
    """The one clip file for (episode, clip, variant). ClipFileError when missing, ambiguous or a symlink."""
    return clip_files.clip_file(episode_dir_default(episode), episode, clip, variant)


def _parse_variants(text: str) -> list[str]:
    out = [v.strip().upper() for v in text.split(",") if v.strip()]
    if not out or any(v not in VARIANTS for v in out):
        raise SystemExit(f"--variants must be a comma list of {', '.join(VARIANTS)}")
    return out


def _posts_on_every_account(statuses: list[str]) -> list[dict]:
    """Posts with these statuses on every Buffer account. A Drive file may be scheduled on either account, so a
    missing key or an unreadable account raises BufferError: the caller must not guess that nothing uses the file."""
    posts: list[dict] = []
    for account in bc.ACCOUNTS:
        with bc.BufferClient(bc.load_key(account=account)) as client:
            org_id, _ = bc.resolve_org(client)
            posts += client.list_posts(org_id, status=statuses)
    return posts


def _scheduled_refs(file_id: str) -> Optional[list[str]]:
    """Ids of scheduled Buffer posts (either account) whose media is this file's direct URL. None when Buffer could
    not be asked."""
    url = direct_url(file_id)
    try:
        posts = _posts_on_every_account(["scheduled"])
    except bc.BufferError as e:
        print(f"warning: could not check Buffer for scheduled posts ({redact(str(e))})", file=sys.stderr)
        return None
    return [str(p.get("id")) for p in posts if url in json.dumps(p, sort_keys=True)]


def sweep(*, apply: bool = False) -> list[str]:
    """Ledger entries whose public link is used only by published Buffer posts: candidates to unshare.

    Dry run unless `apply`. Refuses (DriveError) when Buffer cannot be asked, so nothing is guessed. Returns the ids."""
    entries = ledger_entries()
    if not entries:
        print("ledger is empty; nothing to sweep")
        return []
    try:
        sent = _posts_on_every_account(["sent"])
        scheduled = _posts_on_every_account(["scheduled"])
    except bc.BufferError as e:
        raise DriveError(f"could not ask Buffer which posts use these files: {redact(str(e))}") from None
    candidates: list[str] = []
    for entry in entries:
        fid = entry.get("file_id") or ""
        url = entry.get("url") or direct_url(fid)
        used_by_sent = any(url in json.dumps(p, sort_keys=True) for p in sent)
        used_by_scheduled = any(url in json.dumps(p, sort_keys=True) for p in scheduled)
        if used_by_sent and not used_by_scheduled:
            candidates.append(fid)
            print(f"candidate: {fid} (every Buffer post that uses it is published)")
    if not apply:
        print("dry run: nothing unshared. Add --apply to unshare the candidates.")
        return candidates
    for fid in candidates:
        unshare(fid)
        print(f"unshared {fid}")
    return candidates


def _main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m scripts.podcast_lib.drive_share")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="List the local files that would be uploaded and made public (dry run).")
    p.add_argument("episode", type=int)
    p.add_argument("--clips", required=True, help="Comma list of clip numbers.")
    p.add_argument("--variants", default="V,H")
    s = sub.add_parser("share", help="Upload and make public. Needs --share and a person at the terminal.")
    s.add_argument("episode", type=int)
    s.add_argument("--clips", required=True)
    s.add_argument("--variants", default="V,H")
    s.add_argument("--share", action="store_true")
    s.add_argument("--allow-fallback-account", action="store_true",
                   help="If the first gws account is refused (403), try the next one.")
    u = sub.add_parser("unshare", help="Remove the public link this tool created for a Drive file id.")
    u.add_argument("file_id")
    u.add_argument("--i-know", action="store_true",
                   help="Unshare even if Buffer has scheduled posts that use the file, or Buffer cannot be asked.")
    sw = sub.add_parser("sweep", help="List ledger entries whose Buffer posts are all published (dry run).")
    sw.add_argument("--apply", action="store_true", help="Unshare the listed entries.")
    pr = sub.add_parser("probe", help="Check a direct URL returns video/* (read only; Drive hosts only).")
    pr.add_argument("url")
    args = ap.parse_args(argv)
    try:
        return _run(args)
    except DriveError as e:
        print(f"refused: {redact(str(e))}", file=sys.stderr)
        return 2


def _run(args: argparse.Namespace) -> int:
    if args.cmd == "probe":
        report = probe(args.url)
        print(json.dumps(report, indent=1))
        return 0 if report["ok"] else 1
    if args.cmd == "sweep":
        sweep(apply=args.apply)
        return 0
    if args.cmd == "unshare":
        refs = _scheduled_refs(_check_id(args.file_id))
        if refs:
            print(f"warning: Buffer has {len(refs)} scheduled post(s) using this file: {', '.join(refs)}.",
                  file=sys.stderr)
        unshare(args.file_id, i_know=args.i_know)
        print(f"unshared {args.file_id}")
        return 0

    clips = [int(c) for c in args.clips.split(",") if c.strip()]
    variants = _parse_variants(args.variants)
    print(f"Drive folder: Software_in_Blue/Episode{args.episode:02d} (owner {HOST_OWNER}; files become public links)")
    print(f"shared by gws account {share_account()}"
          f"{' (falls back to the next account only with --allow-fallback-account)' if args.allow_fallback_account else ''}")
    files = []
    for c in clips:
        for v in variants:
            try:
                path = clip_file(args.episode, c, v)
                clip_files.require_buffer_format(path)
                size = clip_files.check_upload_size(path)
            except clip_files.ClipFileError as e:
                print(f"refused: {e}", file=sys.stderr)
                return 2
            files.append((c, v, path))
            print(f"  clip {c} {v}: {path.name} {size} bytes")
    if args.cmd == "plan" or not args.share:
        print("dry run: nothing uploaded or shared. Add --share (needs a person at the terminal) to do it.")
        return 0
    try:
        outbound.require_approval("sharing clip files publicly on Drive")
    except Exception as e:  # HumanGateError
        print(f"refused: {redact(str(e))}", file=sys.stderr)
        return 2
    done: list[str] = []
    try:
        for c, v, path in files:
            url = shared_url(path, args.episode, allow_fallback=args.allow_fallback_account)
            done.append(url)
            print(f"clip {c} {v}: {url}")
    except DriveError as e:
        print(f"refused: {redact(str(e))}", file=sys.stderr)
        if done:
            print(hint_after_failure(done), file=sys.stderr)
        return 2
    return 0



