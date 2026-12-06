"""Centralized paths and default parameters for the podcast pipeline."""
from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional


ARTIFACTS_BASE = Path(os.environ.get("SIB_ARTIFACTS_BASE", "/tmp/sib/artifacts"))


class ArtifactsBaseError(ValueError):
    """The artifacts base is not private to the current user."""


# Owners whose directories may sit above the base: root (e.g. /tmp, which is
# root-owned and sticky). A sticky directory owned by anyone else is not exempt.
TRUSTED_PARENT_OWNERS = frozenset({0})


def _current_uid() -> int:
    return os.getuid()


def check_artifacts_base() -> None:
    """Refuse an artifacts base that is not private to the current user.

    An EXISTING base is checked with lstat: it must be a real directory owned by
    the current user, mode 700 (a symlink is refused, not followed). Its parent
    must be owned by the current user or a trusted owner, and must not be
    writable by others unless it is sticky AND trusted-owned (how /tmp is set up).
    A missing base is created at 0700 by the writer; the writer re-runs this check
    after creating it.
    """
    base = ARTIFACTS_BASE
    try:
        st = os.lstat(base)
    except FileNotFoundError:
        _check_parent(base)
        return
    if stat.S_ISLNK(st.st_mode):
        raise ArtifactsBaseError(f"{base} is a symlink; refusing to follow it. "
                                 "Point SIB_ARTIFACTS_BASE at a real directory.")
    if not stat.S_ISDIR(st.st_mode):
        raise ArtifactsBaseError(f"{base} is not a directory")
    if st.st_uid != _current_uid():
        raise ArtifactsBaseError(f"{base} is owned by uid {st.st_uid}, not the current user; "
                                 "refusing to read or write artifacts there")
    if st.st_mode & 0o077:
        raise ArtifactsBaseError(f"{base} must be owner-only (mode 700); run `chmod 700 {base}`")
    _check_parent(base)


def _check_parent(base: Path) -> None:
    """The parent of the base, checked whether or not the base exists yet."""
    parent = base.parent
    try:
        pst = os.lstat(parent)
    except FileNotFoundError:
        return
    if pst.st_uid != _current_uid() and pst.st_uid not in TRUSTED_PARENT_OWNERS:
        raise ArtifactsBaseError(f"{parent} is owned by uid {pst.st_uid}; the artifacts base "
                                 "must sit under a directory you or root own")
    trusted_sticky = bool(pst.st_mode & stat.S_ISVTX) and pst.st_uid in TRUSTED_PARENT_OWNERS
    if pst.st_mode & 0o022 and not trusted_sticky:
        raise ArtifactsBaseError(f"{parent} is group- or world-writable and not a sticky root-owned "
                                 f"directory, so {base} could be swapped out from under the pipeline")


def make_private_dir(path: Path) -> None:
    """Create `path` at mode 0700 if it does not exist. Only directories this call
    creates are changed (chmod, because the umask strips bits from a plain mkdir);
    an existing directory is left as it is. Ancestors use default modes."""
    if os.path.lexists(path):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        return  # created by someone else since the check; the re-check decides
    os.chmod(path, 0o700)


RUN_TIMESTAMP_FORMAT = "%Y%m%d-%H:%M:%S"

ARTIFACTS_DIRNAME = "artifacts"
AUDIO_FILENAME = "audio.wav"
TRANSCRIPT_JSON = "transcript.json"
TRANSCRIPT_RAW_JSON = "transcript.raw.json"
TRANSCRIPT_ALIGNED_JSON = "transcript.aligned.json"
TRANSCRIPT_SRT = "transcript.srt"
TRANSCRIPT_VTT = "transcript.vtt"
TRANSCRIPT_TXT = "transcript.txt"
TRANSCRIPT_MD = "transcript.md"
SPEAKERS_JSON = "speakers.json"
METADATA_JSON = "metadata.json"

DEFAULT_MODEL = "large-v3"
DEFAULT_MIN_SPEAKERS = 2
DEFAULT_MAX_SPEAKERS = 4
DEFAULT_BACKEND = "whisperx"

# Audio extraction
TARGET_SAMPLE_RATE = 16000
TARGET_CHANNELS = 1

# Subtitle cue limits
MAX_CUE_SECONDS = 3.0
MAX_CUE_WORDS = 7

# Whisper initial_prompt token cap. Whisper's prompt is ~224 tokens.
PROMPT_TOKEN_BUDGET = 200  # secret-guard: allow (token-count setting, not a secret)

# Fuzzy correction threshold (rapidfuzz ratio, 0-100). Higher = stricter.
FUZZY_MATCH_THRESHOLD = 88


def episode_number_from_folder(folder: Path) -> int:
    """Extract the episode number from a folder name like 'Episode45' → 45."""
    m = re.search(r"(\d+)", folder.name)
    if not m:
        raise ValueError(
            f"Cannot extract episode number from folder '{folder.name}'. "
            f"Expected name like 'Episode45'."
        )
    return int(m.group(1))


def _episode_run_root(episode_num: int) -> Path:
    """The directory containing all timestamped runs for one episode."""
    return ARTIFACTS_BASE / f"Episode{episode_num}"


def run_dirs(episode_num: int) -> list[Path]:
    """All run directories for the episode, newest first."""
    check_artifacts_base()
    root = _episode_run_root(episode_num)
    if not root.exists():
        return []
    return sorted((p for p in root.iterdir() if p.is_dir()), reverse=True)


def latest_run_dir(episode_num: int) -> Optional[Path]:
    """Return the most recent run directory for the episode, or None if no runs."""
    runs = run_dirs(episode_num)
    return runs[0] if runs else None


def new_run_dir(episode_num: int, *, when: Optional[datetime] = None) -> Path:
    """Allocate a new timestamped run dir under /tmp/sib/artifacts/EpisodeNN/."""
    when = when or datetime.now()
    return _episode_run_root(episode_num) / when.strftime(RUN_TIMESTAMP_FORMAT)


@dataclass(frozen=True)
class ArtifactPaths:
    """Resolved artifact paths for one transcribe run.

    `artifacts_dir` is the timestamped run directory under
    `/tmp/sib/artifacts/Episode<N>/<YYYYMMDD-HH:MM:SS>/`.
    """
    artifacts_dir: Path

    @classmethod
    def for_run(cls, run_dir: Path) -> "ArtifactPaths":
        return cls(artifacts_dir=run_dir)

    @classmethod
    def latest_or_new(cls, episode_num: int, *, force_new: bool = False) -> "ArtifactPaths":
        """If a previous run dir exists and has no final transcript.json,
        resume into it. Otherwise allocate a new timestamped dir.
        Pass force_new=True to always allocate a new dir.
        """
        if not force_new:
            latest = latest_run_dir(episode_num)
            if latest is not None and not (latest / TRANSCRIPT_JSON).exists():
                return cls(artifacts_dir=latest)
        return cls(artifacts_dir=new_run_dir(episode_num))

    @property
    def audio(self) -> Path:
        return self.artifacts_dir / AUDIO_FILENAME

    @property
    def transcript_json(self) -> Path:
        return self.artifacts_dir / TRANSCRIPT_JSON

    @property
    def transcript_raw(self) -> Path:
        return self.artifacts_dir / TRANSCRIPT_RAW_JSON

    @property
    def transcript_aligned(self) -> Path:
        return self.artifacts_dir / TRANSCRIPT_ALIGNED_JSON

    @property
    def transcript_srt(self) -> Path:
        return self.artifacts_dir / TRANSCRIPT_SRT

    @property
    def transcript_vtt(self) -> Path:
        return self.artifacts_dir / TRANSCRIPT_VTT

    @property
    def transcript_txt(self) -> Path:
        return self.artifacts_dir / TRANSCRIPT_TXT

    @property
    def transcript_md(self) -> Path:
        return self.artifacts_dir / TRANSCRIPT_MD

    @property
    def speakers(self) -> Path:
        return self.artifacts_dir / SPEAKERS_JSON

    @property
    def metadata(self) -> Path:
        return self.artifacts_dir / METADATA_JSON

    def ensure(self) -> None:
        """Create the run dir (and the base and Episode dirs above it) for writing.
        Refuses first if an existing base is not private."""
        check_artifacts_base()
        make_private_dir(ARTIFACTS_BASE.parent)
        make_private_dir(ARTIFACTS_BASE)
        check_artifacts_base()  # after creating: closes the window where another user could swap it
        make_private_dir(self.artifacts_dir.parent)
        make_private_dir(self.artifacts_dir)


REPO_ROOT = Path(__file__).resolve().parents[2]


def episode_folder_name(episode_id: object) -> str:
    """The folder name the tracked episode images use: Episode02, Episode45, Episode23.5.

    Only a plain number (optionally with one decimal part) is accepted, so the name can never
    carry a separator or a `..` into a path.
    """
    s = str(episode_id).strip()
    if not re.fullmatch(r"[0-9]+(\.[0-9]+)?", s):
        raise ValueError(f"episode id {str(episode_id)[:20]!r} must be a number like 46 or 23.5")
    head, dot, tail = s.partition(".")
    return f"Episode{int(head):02d}" + (f".{tail}" if dot else "")


def generated_dir(episode_id: object, repo: Optional[Path] = None) -> Path:
    """Where an episode's generated design renders go: design/generated/<EpisodeFolder>/ (gitignored).

    Only the images the site links are copied from here into the tracked site folder
    (`podcast publish-site-assets`).
    """
    root = REPO_ROOT if repo is None else repo
    return root / "design" / "generated" / episode_folder_name(episode_id)
