"""Durable per-episode release state.

One JSON file per episode, next to the metadata YAML:
`episodes/Episode<NN>/SIB_E<NN>_release_state.json`. It is the only memory the
release has between ticks, so every transition is validated, appended to
`history`, and saved atomically.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from .grants import GrantStore
from .private import open_private, same_file
from .redact import redact

SCHEMA_VERSION = 1
STATUSES = ("pending", "running", "waiting", "blocked", "blocked_on_user", "done", "failed")
_OPEN = ("pending", "running", "waiting", "blocked", "blocked_on_user")
CMD = "python3 -m scripts.podcast_lib.release"  # canonical form until `release` is registered in podcast.py
REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent


class StateError(Exception):
    """Invalid state file or illegal transition."""


class StateBusy(StateError):
    """Another release process holds the state lock."""


@contextlib.contextmanager
def lock(path: Path) -> Iterator[None]:
    """Single-instance lock for one episode's state: held for a whole command.

    flock is released by the kernel when the process dies, so a crashed tick
    never leaves a stale lock behind.
    """
    path = Path(path)
    lock_path = path.with_name(path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = open_private(lock_path, os.O_RDWR | os.O_CREAT)  # no symlink following, owner/mode checked
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise StateBusy(f"busy: another release command is running for {path.name} "
                            f"(lock {lock_path}); try again in a minute") from None
        if not same_file(fd, lock_path):  # the lock file was swapped while we opened it
            raise StateError(f"{lock_path} was replaced while locking; refusing to continue")
        yield
    finally:
        os.close(fd)  # closing the descriptor drops the flock


def state_path(episode: int, root: Path = REPO_ROOT) -> Path:
    return root / "episodes" / f"Episode{episode:02d}" / f"SIB_E{episode:02d}_release_state.json"


def _blank_step() -> dict[str, Any]:
    return {"status": "pending", "message": "", "attempts": 0, "started_at": None,
            "first_wait_at": None, "next_check_at": None, "finished_at": None, "pid": None}


class ReleaseState:
    def __init__(self, path: Path, data: dict[str, Any], grants_dir: Optional[Path] = None) -> None:
        self.path = Path(path)
        self.data = data
        data.pop("go", None)  # grants used to live here; an in-repo grant is no grant
        self.grants_dir = grants_dir

    @classmethod
    def new(cls, path: Path, episode: int, step_names: Iterable[str], now: datetime,
            grants_dir: Optional[Path] = None) -> "ReleaseState":
        return cls(path, {
            "schema_version": SCHEMA_VERSION, "episode": episode,
            "created_at": now.isoformat(), "updated_at": now.isoformat(),
            "facts": {},
            "steps": {n: _blank_step() for n in step_names},
            "history": [],
        }, grants_dir)

    @classmethod
    def load(cls, path: Path, step_names: Optional[Iterable[str]] = None,
             grants_dir: Optional[Path] = None) -> "ReleaseState":
        path = Path(path)
        if not path.exists():
            raise StateError(f"No release state at {path}. Run `{CMD} init EPISODE` first.")
        try:
            data = json.loads(path.read_text())
        except (ValueError, OSError) as e:
            raise StateError(f"{path} cannot be read ({type(e).__name__}: {e}). It is not valid JSON; restore it "
                             "(git, or a backup) or remove it and run `init` again if nothing else was recorded") from None
        if not isinstance(data, dict) or not isinstance(data.get("steps", {}), dict):
            raise StateError(f"{path} is not a release state file")
        if data.get("schema_version") != SCHEMA_VERSION:
            raise StateError(f"{path}: unsupported schema_version {data.get('schema_version')!r}")
        for n in step_names or ():
            data["steps"].setdefault(n, _blank_step())
        return cls(path, data, grants_dir)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Unique temp name (mkstemp, mode 0600) so two writers never share a tmp file.
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=f".{self.path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(self.data, indent=2) + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
            raise

    @property
    def facts(self) -> dict[str, Any]:
        return self.data["facts"]

    def step(self, name: str) -> dict[str, Any]:
        try:
            return self.data["steps"][name]
        except KeyError:
            raise StateError(f"Unknown step: {name}") from None

    def status(self, name: str) -> str:
        return self.step(name)["status"]

    def transition(self, name: str, status: str, now: datetime, message: str = "", **fields: Any) -> None:
        st = self.step(name)
        if status not in STATUSES:
            raise StateError(f"Unknown status: {status}")
        old = st["status"]
        if old not in _OPEN or status == "pending":
            raise StateError(
                f"Step {name} is {old}; it cannot become {status}. Use `{CMD} retry`.")
        ts = now.isoformat()
        message = redact(message)
        st["status"], st["message"] = status, message
        st["attempts"] += 1
        st["started_at"] = st["started_at"] or ts
        if status in ("waiting", "running"):
            st["first_wait_at"] = st["first_wait_at"] or ts
        if status in ("done", "failed"):
            st["finished_at"] = ts
            st["next_check_at"] = None
        st.update(fields)
        self._log(name, old, status, message, ts)

    def mark_done(self, name: str, now: datetime, message: str) -> None:
        """A human says the step is done outside the engine: allowed from any status but done.

        (`transition` refuses to leave failed, which is exactly the state `mark` is told to fix.)
        """
        st = self.step(name)
        old = st["status"]
        if old == "done":
            raise StateError(f"Step {name} is already done.")
        ts = now.isoformat()
        message = redact(message)
        st["status"], st["message"] = "done", message
        st["attempts"] += 1
        st["started_at"] = st["started_at"] or ts
        st["finished_at"], st["next_check_at"] = ts, None
        st["needs"] = []
        self.revoke_go(name)  # a grant is for one start; marking done spends it too
        self._log(name, old, "done", message, ts)

    def started(self, name: str) -> bool:
        """Did the step already act outside (pid recorded, even unconfirmed, plus its attempt time)?

        Derived from the records `_detached` and `site_deploy` write BEFORE the side effect, never
        from `status`: a step reset to pending by hand has no pid and so is not "started".
        """
        return bool(self.step(name).get("pid")) and bool(self.facts.get(f"{name}_attempted_at"))

    def reset(self, name: str, now: datetime, *, force: bool = False) -> None:
        st = self.step(name)
        old = st["status"]
        if old == "done" and not force:
            raise StateError(f"Step {name} is done; pass --force to run it again.")
        self.data["steps"][name] = _blank_step()
        # A retry needs a fresh go: an old grant must not publish again unseen.
        self.revoke_go(name)
        self._log(name, old, "pending", "reset", now.isoformat())

    @property
    def grants(self) -> GrantStore:
        return GrantStore(self.grants_dir, self.data["episode"])

    def grant_go(self, names: Iterable[str], digests: dict[str, str], now: datetime,
                 parts: Optional[dict[str, dict[str, str]]] = None) -> None:
        """Record a grant per step with the digest of the preview that was approved."""
        for n in names:
            self.step(n)
            self.grants.grant(n, digests[n], now, (parts or {}).get(n))

    def go_parts(self, name: str) -> dict[str, str]:
        return self.grants.parts(name)

    def has_go(self, name: str) -> bool:
        return self.grants.has(name)

    def go_digest(self, name: str) -> Optional[str]:
        return self.grants.digest(name)

    def revoke_go(self, name: str) -> None:
        self.grants.revoke(name)

    def _log(self, step: str, old: str, new: str, message: str, ts: str) -> None:
        self.data["updated_at"] = ts
        hist = self.data["history"]
        if hist and new in ("waiting", "running", "blocked", "blocked_on_user") and (
                (hist[-1]["step"], hist[-1]["from"], hist[-1]["to"], hist[-1]["message"])
                == (step, old, new, message)):
            hist[-1]["count"] = hist[-1].get("count", 1) + 1  # collapse repeated identical polls
            hist[-1]["last_at"] = ts
            return
        hist.append({"at": ts, "step": step, "from": old, "to": new, "message": message})
