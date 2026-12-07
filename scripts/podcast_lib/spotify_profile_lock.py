"""One Chrome at a time on the shared Spotify profile (~/.cloak-profiles/spotify-creators).

Two browsers on one persistent profile corrupt it or fight over the singleton lock. Every script that launches the
profile takes this exclusive, non-blocking flock first and fails loudly when it is busy.
"""
from __future__ import annotations

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path

EXIT_NOT_LOGGED_IN = 75  # exit code of the uploader when the saved profile is logged out (youtube uses 75 too)
DEFAULT_LOCK = Path.home() / ".cloak-profiles" / "spotify-creators.lock"


class ProfileBusy(RuntimeError):
    pass


@contextmanager
def profile_lock(path: Path = DEFAULT_LOCK):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise ProfileBusy(f"another Spotify browser script is using the saved profile (lock {path}); "
                          "wait for it to finish or close it, then run again") from None
    try:
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
