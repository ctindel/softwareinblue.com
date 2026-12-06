"""Go grants and the one-time confirmation token, kept OUT of the repo.

One 0600 file per episode in a private per-user directory
(`~/.cache/sib-release/`; only tests pass another directory, via Context.grants_dir).
Keeping them out of the in-repo state JSON means a session that can edit the repo
cannot grant itself a go by editing a tracked/untracked file. Each grant carries the
digest of the preview it approved; a changed preview is no grant.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from .private import open_private, private_dir
from .timeutil import parse_when

TOKEN_TTL = timedelta(minutes=10)


class GrantError(Exception):
    """The grants file is unsafe (symlink, wrong owner/mode) or unreadable."""


def default_dir() -> Path:
    return Path.home() / ".cache" / "sib-release"


def digest_of(parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


class GrantStore:
    SUFFIX = "grants"

    def _default(self) -> dict[str, Any]:
        return {"grants": {}, "token": None, "children": {}}

    def __init__(self, directory: Optional[Path], episode: int) -> None:
        self.directory = Path(directory) if directory else default_dir()
        self.episode = episode

    def _path(self, *, create: bool = True) -> Path:
        try:
            return private_dir(self.directory, create=create) / f"Episode{self.episode:02d}.{self.SUFFIX}.json"
        except OSError as e:
            raise GrantError(f"grants directory {self.directory} is unsafe: {e}") from None

    def load(self) -> dict[str, Any]:
        """Read-only: creates nothing. Fails closed (GrantError) on anything unexpected."""
        if not self.directory.exists() and not self.directory.is_symlink():
            return self._default()
        path = self._path(create=False)
        if not path.exists() and not path.is_symlink():
            return self._default()
        try:
            fd = open_private(path, os.O_RDONLY)
            with os.fdopen(fd) as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            raise GrantError(f"{path} is unsafe or unreadable: {e}") from None
        if not isinstance(data, dict):
            raise GrantError(f"{path} does not hold a JSON object; refusing to guess (remove it to start clean)")
        for k, v in self._default().items():
            data.setdefault(k, v)
        self._check(data, path)
        return data

    def _check(self, data: dict[str, Any], path: Path) -> None:
        if not isinstance(data["grants"], dict) or not all(isinstance(v, dict) for v in data["grants"].values()):
            raise GrantError(f"{path}: 'grants' is malformed; refusing to guess (remove the file to start clean)")
        if data["token"] is not None and not isinstance(data["token"], dict):
            raise GrantError(f"{path}: 'token' is malformed; refusing to guess (remove the file to start clean)")
        if not isinstance(data["children"], dict) or not all(isinstance(v, dict) for v in data["children"].values()):
            raise GrantError(f"{path}: 'children' is malformed; refusing to guess (remove the file to start clean)")

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """Exclusive flock on a sibling .lock file, held across each read-modify-write. Without it two consumers
        can both read the same live child record and both be let through (SEC-L3)."""
        path = self._path()
        fd = open_private(path.with_name(path.name + ".lock"), os.O_RDWR | os.O_CREAT)
        with os.fdopen(fd, "r+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def save(self, data: dict[str, Any]) -> None:
        path = self._path()
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".grants.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    # ---- grants -------------------------------------------------------------------
    def grant(self, step: str, digest: str, now: datetime, parts: Optional[dict[str, str]] = None) -> None:
        with self._locked():
            data = self.load()
            data["grants"][step] = {"at": now.isoformat(), "digest": digest, "parts": parts or {}}
            self.save(data)

    def digest(self, step: str) -> Optional[str]:
        g = self.load()["grants"].get(step)
        return g.get("digest") if g else None

    def parts(self, step: str) -> dict[str, str]:
        g = self.load()["grants"].get(step) or {}
        return g.get("parts") or {}

    def has(self, step: str) -> bool:
        return self.digest(step) is not None

    def revoke(self, step: str) -> None:
        with self._locked():
            data = self.load()
            if data["grants"].pop(step, None) is not None:
                self.save(data)

    def granted(self) -> list[str]:
        return sorted(self.load()["grants"])

    # ---- per-start child tokens -------------------------------------------------------
    # The release engine stores only the sha256 of the token it hands to a child process, and the child
    # proves it holds the token by matching that digest. The record lives in this private grants directory,
    # not in the repo or in the environment, so a forged SIB_RELEASE_CHILD value has nothing to match.
    def issue_child(self, scope: str, token: str, now: datetime) -> None:
        """Record the digest of the one token for the next start of `scope`. Replaces any earlier one."""
        with self._locked():
            data = self.load()
            data["children"][scope] = {"sha256": hashlib.sha256(token.encode()).hexdigest(), "at": now.isoformat(),
                                       "expires_at": (now + TOKEN_TTL).isoformat()}
            self.save(data)

    def consume_child(self, scope: str, token: str, now: datetime) -> bool:
        """True (once) when `token` is the live child token for `scope`. The record is removed on success."""
        with self._locked():  # the check and the spend are one step: a second consumer finds nothing
            data = self.load()
            rec = data["children"].get(scope)
            if not rec or not token:
                return False
            try:
                if now > parse_when(rec["expires_at"]):
                    return False
                if not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), rec["sha256"]):
                    return False
            except (KeyError, TypeError, ValueError):
                raise GrantError("the child token record is malformed; remove the grants file to start clean") from None
            del data["children"][scope]
            self.save(data)
            return True

    # ---- one-time token --------------------------------------------------------------
    def mint_token(self, scope: Iterable[str], now: datetime, bind: Optional[dict[str, str]] = None) -> str:
        """`bind` maps a `go:<step>` scope to the digest of the preview the human was shown."""
        token = secrets.token_hex(16)
        with self._locked():
            data = self.load()
            data["token"] = {"sha256": hashlib.sha256(token.encode()).hexdigest(), "scope": sorted(set(scope)),
                             "bind": dict(bind or {}), "expires_at": (now + TOKEN_TTL).isoformat()}
            self.save(data)
        return token

    def token_ok(self, token: str, scope: Iterable[str], now: datetime) -> bool:
        t = self.load()["token"]
        try:
            if not t or now > parse_when(t["expires_at"]):
                return False
            if not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), t["sha256"]):
                return False
            return set(scope) <= set(t["scope"])
        except (KeyError, TypeError, ValueError):
            raise GrantError("the token record is malformed; remove the grants file to start clean") from None

    def token_bound(self, scope: str) -> Optional[str]:
        """The digest the human saw for `scope` when the token was minted (None = not bound)."""
        t = self.load()["token"] or {}
        bind = t.get("bind")
        return bind.get(scope) if isinstance(bind, dict) else None

    def consume_token(self) -> None:
        with self._locked():
            data = self.load()
            data["token"] = None
            self.save(data)


class RetroLedger(GrantStore):
    """Digest chain of retro snapshots, outside the repo so the retro (which can write in the repo) cannot forge it."""
    SUFFIX = "retro"

    def _default(self) -> dict[str, Any]:
        return {"chain": [], "open": False, "closed_tree": None}

    def _check(self, data: dict[str, Any], path: Path) -> None:
        if not isinstance(data["chain"], list) or not all(
                isinstance(c, dict) and {"gen", "sha", "link"} <= set(c) for c in data["chain"]):
            raise GrantError(f"{path}: 'chain' is malformed; refusing to guess")
        prev = ""
        for c in data["chain"]:  # the whole chain, not just its tip
            if hashlib.sha256((prev + str(c["sha"])).encode()).hexdigest() != c["link"]:
                raise GrantError(f"{path}: the retro digest chain is broken at generation {c['gen']}")
            prev = c["link"]

    def tip(self) -> Optional[dict[str, Any]]:
        chain = self.load()["chain"]
        return chain[-1] if chain else None

    def append(self, gen: int, snapshot_sha: str, now: datetime) -> None:
        with self._locked():
            data = self.load()
            prev = data["chain"][-1]["link"] if data["chain"] else ""
            link = hashlib.sha256((prev + snapshot_sha).encode()).hexdigest()
            data["chain"].append({"gen": gen, "sha": snapshot_sha, "link": link, "at": now.isoformat()})
            data["open"] = True
            self.save(data)

    def close(self, tree: Optional[str] = None) -> None:
        """End the open retro; `tree` is the digest of the retro-relevant files as they stand now."""
        with self._locked():
            data = self.load()
            data["open"] = False
            data["closed_tree"] = tree
            self.save(data)

    def closed_tree(self) -> Optional[str]:
        return self.load().get("closed_tree")
