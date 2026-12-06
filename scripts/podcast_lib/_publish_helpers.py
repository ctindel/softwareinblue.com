"""Shared helpers used across the publish-* command modules.

Pulled out of `commands/publish_clip.py` so episode-level and clip-level
publish flows can share the same path conventions and metadata reads.
"""
from __future__ import annotations

from pathlib import Path

from scripts.podcast_lib import clip_files

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def episode_dir_default(episode_num: int) -> Path:
    """Where the source video files live. Local repo's
    `episodes/Episode<NN>/` wins if it has any video file; otherwise fall back
    to the network volume (Joanna's archive). Returns the local path
    even on miss so error messages point at the obvious location."""
    local = REPO_ROOT / "episodes" / f"Episode{episode_num:02d}"
    if clip_files.has_video(local):
        return local
    nas = (
        Path("/Volumes/Public/Backup/Chad/Business/Software_in_Blue")
        / f"Episode{episode_num}"
    )
    if nas.exists():
        return nas
    return local


def clip_paths(ep_dir: Path, episode_num: int, clip_num: int) -> tuple[Path, Path]:
    """(horizontal, vertical) clip files for one clip: SIB_E<N>_clip<I>{H,V}.<video ext>. Raises ClipFileError
    when a file is missing, ambiguous, or a symlink; see clip_files."""
    return (clip_files.clip_file(ep_dir, episode_num, clip_num, "H"),
            clip_files.clip_file(ep_dir, episode_num, clip_num, "V"))
