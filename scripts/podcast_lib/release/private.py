"""Files only the current user may touch: no symlink following, ownership and mode verified."""
from __future__ import annotations

import os
import stat
from pathlib import Path


class PrivateFileError(PermissionError):
    pass


def private_dir(path: Path, *, create: bool = True) -> Path:
    """Create (0700) and verify a directory; returns its realpath. Refuses a symlink or foreign owner.

    With create=True a directory of another mode is set to 0700. With create=False (a read-only caller)
    nothing is created or changed: a missing directory, or one that is not 0700, is an error.
    """
    path = Path(path)
    if create:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    real = Path(os.path.realpath(path))
    st = os.lstat(real)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise PrivateFileError(f"{real} is not a directory owned by the current user")
    if stat.S_IMODE(st.st_mode) != 0o700:
        if not create:
            raise PrivateFileError(f"{real} must have mode 0700 (it is {oct(stat.S_IMODE(st.st_mode))}); "
                                   "refusing to read from it")
        os.chmod(real, 0o700)
    return real


def verify_fd(fd: int, path: Path) -> None:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise PrivateFileError(f"{path} must be a regular file owned by you with mode 0600")


def open_private(path: Path, flags: int) -> int:
    """open() with O_NOFOLLOW, mode 0600 on create, then fstat the result."""
    fd = os.open(path, flags | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        verify_fd(fd, path)
    except BaseException:
        os.close(fd)
        raise
    return fd


def same_file(fd: int, path: Path) -> bool:
    """Is `path` still the very file `fd` refers to (it was not swapped after we opened it)?"""
    try:
        a, b = os.fstat(fd), os.lstat(path)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)
