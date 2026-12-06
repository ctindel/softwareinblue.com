"""Copy the generated images the site links from design/generated/ into the tracked site folder.

Only SITE_IMAGES cross over. The copy is all or nothing: every source and destination is checked before any
byte is written. Bytes are compared by sha256, so an unchanged copy is left alone. Each write goes through a
temp file and one os.replace, so the site never sees a half-written image. Nothing is ever deleted, and no
link is followed, because the release commits whatever ends up in the site folder.
"""
from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from pathlib import Path

from .. import config

# The two images the site links: the podcast cover (Spotify/Apple art) and the profile picture (episode_image).
SITE_IMAGES = ("podcast-cover-3000x3000.png", "profilepic-instagram-320x320.png")
SOURCE_VARIANT = "w1"
SITE_IMAGE_ROOT = ("hugosite", "static", "img", "episode")


class SiteAssetError(RuntimeError):
    """A source is missing or the tracked destination is not safe to write. Nothing was written."""


def site_image_paths(episode_id: object) -> list[str]:
    """Repo-relative paths of the tracked copies, for the deploy's `git add` list."""
    folder = config.episode_folder_name(episode_id)
    return [f"{'/'.join(SITE_IMAGE_ROOT)}/{folder}/{SOURCE_VARIANT}/{name}" for name in SITE_IMAGES]


def _no_links(repo: Path, parts: tuple[str, ...]) -> None:
    """Every directory that exists on the way must be a real directory, never a link."""
    p = repo
    for part in parts:
        p = p / part
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            return  # nothing below here exists yet; the path is created on write
        if stat.S_ISLNK(st.st_mode):
            raise SiteAssetError(f"{p} is a symlink; refusing to read or write through it")
        if not stat.S_ISDIR(st.st_mode):
            raise SiteAssetError(f"{p} is not a directory")


def _check_source(path: Path) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise SiteAssetError(f"generated image is missing: {path}; render it first "
                             "(the thumbnails step, `python3 design/gen_sib_exports.py N SLUG`)") from None
    if stat.S_ISLNK(st.st_mode):
        raise SiteAssetError(f"{path} is a symlink; refusing to publish through it")
    if not stat.S_ISREG(st.st_mode):
        raise SiteAssetError(f"{path} is not a regular file")


def _check_destination(path: Path) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode):
        raise SiteAssetError(f"{path} is a symlink; refusing to replace through it")
    if not stat.S_ISREG(st.st_mode):
        raise SiteAssetError(f"{path} is not a regular file")


def _pairs(episode_id: object, repo: Path) -> list[tuple[str, Path, Path]]:
    """(name, source, destination) for each site image, after every check has passed."""
    folder = config.episode_folder_name(episode_id)  # ValueError for anything but an episode number
    gen = config.generated_dir(episode_id, repo) / SOURCE_VARIANT
    site = repo.joinpath(*SITE_IMAGE_ROOT, folder, SOURCE_VARIANT)
    _no_links(repo, ("design", "generated", folder, SOURCE_VARIANT))
    _no_links(repo, (*SITE_IMAGE_ROOT, folder, SOURCE_VARIANT))
    pairs = [(name, gen / name, site / name) for name in SITE_IMAGES]
    for _, src, dst in pairs:
        _check_source(src)
        _check_destination(dst)
    return pairs


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _replace(src: Path, dst: Path) -> None:
    """Write src's bytes to a temp file beside dst, then rename it over dst in one step."""
    data = src.read_bytes()
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dst.parent, prefix=f".{dst.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)  # mkstemp makes it 0600; the other site images are ordinary files
        os.replace(tmp, dst)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)  # our own temp file; the published file was never touched
        raise


def publish(episode_id: object, repo: Path, *, dry_run: bool = False) -> list[tuple[str, str]]:
    """Copy the site images for one episode. Returns (name, status): copied | unchanged | would copy."""
    pairs = _pairs(episode_id, repo)
    results = []
    for name, src, dst in pairs:
        if dst.exists() and _digest(dst) == _digest(src):
            results.append((name, "unchanged"))
        elif dry_run:
            results.append((name, "would copy"))
        else:
            _replace(src, dst)
            results.append((name, "copied"))
    return results


def is_published(episode_id: object, repo: Path) -> bool:
    """True when both tracked copies exist and match the generated sources (the step's done-check)."""
    try:
        return all(status == "unchanged" for _, status in publish(episode_id, repo, dry_run=True))
    except SiteAssetError:
        return False
