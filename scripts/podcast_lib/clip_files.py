"""The one place that finds a clip's video file, checks its container, size and shape.

A clip file is SIB_E<N>_clip<I>{V,H}.<ext>, where <ext> is any video container in VIDEO_EXTS. Discovery requires
exactly one match per variant and refuses symlinks and non-files. Buffer takes only BUFFER_EXTS; anything else
must be transcoded first, and that check runs before any upload. Upload size is capped at MAX_UPLOAD_BYTES.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from scripts.podcast_lib.secrets_env import subprocess_env

VIDEO_EXTS = ("mp4", "mov", "m4v", "avi", "webm", "mkv", "mxf", "mpg", "mpeg", "wmv", "flv", "ts")
BUFFER_EXTS = ("mp4", "mov", "m4v", "avi", "webm")
MIME_BY_EXT = {
    "mp4": "video/mp4", "mov": "video/quicktime", "m4v": "video/x-m4v", "avi": "video/x-msvideo",
    "webm": "video/webm", "mkv": "video/x-matroska", "mxf": "application/mxf", "mpg": "video/mpeg",
    "mpeg": "video/mpeg", "wmv": "video/x-ms-wmv", "flv": "video/x-flv", "ts": "video/mp2t",
}
VARIANTS = ("V", "H")
MAX_UPLOAD_BYTES = 1024 ** 3  # 1 GiB: the limit for hosting a clip on Drive for Buffer to fetch
SHORT_MAX_S = 180             # a YouTube Short (vertical or square) is at most 3 minutes here
REGULAR_MAX_S = 15 * 60       # Buffer's regularVideo limit
FFPROBE_TIMEOUT_S = 60
_EXT = "|".join(VIDEO_EXTS)


class ClipFileError(ValueError):
    """A clip file is missing, ambiguous, a symlink, the wrong container, or too big. The message names the file."""


class ClipMissingError(ClipFileError):
    """No local file for this clip variant (as opposed to an ambiguous or unsafe one)."""


class FFProbeError(ValueError):
    """ffprobe is missing or could not read the clip."""


@dataclass(frozen=True)
class VideoInfo:
    width: int
    height: int
    duration_s: float


def clip_name_pattern(episode: int, clip: int, variant: str) -> re.Pattern[str]:
    """SIB_E<N>_clip<I><V|H>.<video ext>: exact case for the name, any case for the extension."""
    return re.compile(rf"SIB_E{episode}_clip{clip}{variant}\.(?i:{_EXT})")


def clip_file(ep_dir: Path, episode: int, clip: int, variant: str) -> Path:
    """The one file for clip `clip`, variant V or H, in `ep_dir`. Raises ClipFileError on none, several, or a symlink."""
    if variant not in VARIANTS:
        raise ClipFileError(f"variant must be V or H, not {variant!r}")
    if not ep_dir.is_dir():
        raise ClipFileError(f"episode folder {ep_dir} is missing")
    pattern = clip_name_pattern(episode, clip, variant)
    hits: list[Path] = []
    for entry in os.scandir(ep_dir):
        if not pattern.fullmatch(entry.name):
            continue
        if entry.is_symlink():
            raise ClipFileError(f"{entry.name} is a symlink; refusing it (put the real file in the episode folder)")
        if not entry.is_file(follow_symlinks=False):
            raise ClipFileError(f"{entry.name} is not a regular file")
        hits.append(Path(entry.path))
    expected = f"SIB_E{episode}_clip{clip}{variant}.<{'|'.join(VIDEO_EXTS)}>"
    if not hits:
        raise ClipMissingError(f"no {variant} file for clip {clip} of episode {episode} in {ep_dir}; expected {expected}")
    if len(hits) > 1:
        names = ", ".join(sorted(p.name for p in hits))
        raise ClipFileError(f"{len(hits)} files match clip {clip} {variant} in {ep_dir} ({names}); keep one")
    return hits[0]


def clip_pair(ep_dir: Path, episode: int, clip: int) -> tuple[Path, Path]:
    """(H, V) for one clip. Both must exist and be unambiguous."""
    return clip_file(ep_dir, episode, clip, "H"), clip_file(ep_dir, episode, clip, "V")


def has_video(ep_dir: Path) -> bool:
    return ep_dir.is_dir() and any(
        p.suffix.lower().lstrip(".") in VIDEO_EXTS for p in ep_dir.iterdir() if p.is_file())


def ext_of(name: str) -> str:
    return Path(name).suffix.lower().lstrip(".")


def require_buffer_format(name: str | Path) -> None:
    """Refuse a container Buffer does not take. Takes a file name (local or Drive) or a path."""
    ext = ext_of(str(name))
    if ext not in BUFFER_EXTS:
        raise ClipFileError(f"{Path(str(name)).name} is .{ext}, which Buffer does not take "
                            f"({', '.join(BUFFER_EXTS)}); it needs transcoding to one of those first")


def mime_for(name: str | Path) -> str:
    return MIME_BY_EXT[ext_of(str(name))]


def check_size_bytes(size: int, name: str) -> None:
    if size > MAX_UPLOAD_BYTES:
        raise ClipFileError(f"{name} is {size} bytes; Drive hosting takes at most {MAX_UPLOAD_BYTES} bytes "
                            "(1 GiB). Make a smaller export first")


def check_upload_size(path: Path) -> int:
    size = path.stat().st_size
    check_size_bytes(size, path.name)
    return size


def _digest(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_of(path: Path) -> str:
    return _digest(path, "sha256")


def md5_of(path: Path) -> str:
    return _digest(path, "md5")


def probe_video(path: Path, *, run: Optional[Callable[..., subprocess.CompletedProcess]] = None) -> VideoInfo:
    """Width, height and duration from ffprobe. Missing or unreadable ffprobe is an error, never a guess."""
    runner = run or subprocess.run
    argv = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
            "-of", "json", str(path)]
    try:
        proc = runner(argv, capture_output=True, text=True, env=subprocess_env(), timeout=FFPROBE_TIMEOUT_S,
                      stdin=subprocess.DEVNULL)
    except FileNotFoundError as e:
        raise FFProbeError("ffprobe is not installed (brew install ffmpeg); cannot read the clip's length and shape") from e
    except subprocess.TimeoutExpired as e:
        raise FFProbeError(f"ffprobe timed out reading {path.name}") from e
    if proc.returncode != 0:
        raise FFProbeError(f"ffprobe could not read {path.name}: {(proc.stderr or '').strip()[-200:]}")
    try:
        data = json.loads(proc.stdout)
        stream = data["streams"][0]
        info = VideoInfo(int(stream["width"]), int(stream["height"]), float(data["format"]["duration"]))
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise FFProbeError(f"ffprobe output for {path.name} has no usable width, height and duration") from e
    if info.width <= 0 or info.height <= 0 or info.duration_s <= 0:
        raise FFProbeError(f"ffprobe reports an empty video for {path.name}")
    return info


def youtube_kind(variant: str, info: VideoInfo) -> tuple[str, str]:
    """('short' | 'regularVideo', reason). An H file is always regularVideo. A V (or vertical/square) file of
    180 seconds or less is a short. Anything longer than 15 minutes is refused: over the Buffer limit."""
    vertical = info.height >= info.width
    if info.duration_s > REGULAR_MAX_S:
        raise ClipFileError(f"{variant} clip is {info.duration_s:.0f}s, over Buffer regularVideo limit "
                            f"({REGULAR_MAX_S // 60} minutes)")
    if variant == "H":
        return "regularVideo", "horizontal (H) file"
    if not vertical:
        return "regularVideo", f"V file is horizontal ({info.width}x{info.height})"
    if info.duration_s > SHORT_MAX_S:
        return "regularVideo", f"over {SHORT_MAX_S}s, so not a Short"
    return "short", f"vertical or square ({info.width}x{info.height}), {info.duration_s:.0f}s <= {SHORT_MAX_S}s"
