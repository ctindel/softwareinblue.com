"""Atomic, locked YAML access for the per-episode metadata file.

Shared by clip_yaml and fetch_show_notes. Kept free of package-relative imports
because spotify_cloak imports fetch_show_notes as a top-level module.

- Writes go to a temp file in the same directory, get the original file's mode
  (fchmod on the open descriptor), and replace the target in one step. A symlink
  is resolved first, so the real file is replaced and the link is kept.
- `update_yaml` holds an exclusive flock on `<file>.lock` across the whole
  read-modify-write, so two commands cannot interleave their writes.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import stat
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar

import yaml

T = TypeVar("T")


def dump_metadata(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=4096)


def load_mapping(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{path} is empty or not a YAML mapping")
    return data


def atomic_write_text(path: Path, text: str) -> None:
    """Replace `path` (following symlinks) with `text` in one rename."""
    target = Path(os.path.realpath(path))
    mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o644
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.fchmod(f.fileno(), mode)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_name)
        raise


def write_yaml_atomic(path: Path, data: Any) -> None:
    atomic_write_text(path, dump_metadata(data))  # dump first: a failure touches nothing


@contextlib.contextmanager
def locked_yaml(path: Path) -> Iterator[None]:
    """Hold the exclusive lock for `path` for the whole block. Inside it, read with load_mapping and write with
    write_yaml_atomic: calling update_yaml again would try to take the same lock a second time and hang."""
    # Lock next to the real file, so a symlinked path and the target share one lock.
    with open(os.path.realpath(path) + ".lock", "a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def update_yaml(path: Path, fn: Callable[[dict[str, Any]], T]) -> T:
    """Lock, re-read, apply `fn`, write atomically. Nothing is written if `fn` raises."""
    with locked_yaml(path):
        data = load_mapping(path)
        result = fn(data)
        write_yaml_atomic(path, data)
        return result
