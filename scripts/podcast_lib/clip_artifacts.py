"""Shared plumbing for the clip/copy commands: run-dir artifacts, metadata
lookup, the link map that `{LINK:key}` tokens resolve against, and the
provenance (slice hash) and archiving rules for generated files."""
from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

import yaml

from . import config
from .config import ArtifactPaths, episode_number_from_folder
from .posting import metadata_path
from .clip_transcript import load_transcript_words, transcript_turns, Word
from .clip_yaml import coerce_clip_number, load_metadata
from .clips_sheet import ClipSheetError
from .yaml_io import atomic_write_text

CLIPS_JSON = "clips.json"
DRAFTS_JSON = "drafts.json"
QUOTES_JSON = "quotes.json"
SLICE_HASH_KEY = "slice_sha256"
_EPISODE_ARG = re.compile(r"(?:Episode)?[0-9]+")


class PipelineError(Exception):
    """A precondition for a clip/copy command is missing. Commands exit 2."""


def episode_number(arg: str) -> int:
    name = Path(arg).name
    if not _EPISODE_ARG.fullmatch(name):
        raise PipelineError(f"episode must be a whole number like 46 or Episode46, got {arg!r}")
    try:
        return episode_number_from_folder(Path(name))
    except ValueError as e:
        raise PipelineError(str(e)) from e


def _check_artifacts_base() -> None:
    """Refuse to read or write artifacts under a base another user can reach."""
    try:
        config.check_artifacts_base()
    except config.ArtifactsBaseError as e:
        raise PipelineError(str(e)) from e


class ArtifactsMissing(PipelineError):
    """Nothing to read yet: no transcribe run, or no clips.json. Not a failure for
    `thumbnail`, which then skips the clip cards; anything else is a PipelineError."""


def require_run_dir(ep: int) -> Path:
    """The newest run for the episode that has a transcript.json. Runs newer
    than that (failed or in progress) are skipped, and the choice is printed."""
    _check_artifacts_base()
    runs = config.run_dirs(ep)
    if not runs:
        raise ArtifactsMissing(f"No transcribe run for Episode {ep} under the artifacts base. "
                            "Run `podcast transcribe` first.")
    for run in runs:
        if (run / config.TRANSCRIPT_JSON).exists():
            print(f"transcript run: {run}", file=sys.stderr)
            return run
    raise PipelineError(f"Episode {ep} has {len(runs)} run dir(s) under {config.ARTIFACTS_BASE}, "
                        "but none contains transcript.json. Rerun `podcast transcribe`.")


def clips_dir(run_dir: Path) -> Path:
    return run_dir / "clips"


def clip_dir(run_dir: Path, clip_number: int) -> Path:
    return clips_dir(run_dir) / f"clip{clip_number}"


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(obj, indent=2, ensure_ascii=False))


def read_json(path: Path) -> Any:
    return json.loads(path.read_text())


def slice_hash(text: str) -> str:
    """Fingerprint of the transcript slice a generated file was made from."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def slice_changed_message(path: Path, current_hash: str) -> Optional[str]:
    """Warning text when a generated file was made from a different slice."""
    if not path.exists():
        return None
    stored = read_json(path).get(SLICE_HASH_KEY)
    if stored and stored != current_hash:
        return (f"transcript slice changed since {path.name} was written; "
                "rerun with --force to regenerate")
    return None


def archive_existing(path: Path) -> Optional[Path]:
    """Move an existing generated file aside as <name>.<timestamp>.json."""
    if not path.exists():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    dest = path.with_name(f"{path.stem}.{stamp}{path.suffix}")
    path.rename(dest)
    return dest


def load_slices(run_dir: Path) -> list[dict[str, Any]]:
    path = clips_dir(run_dir) / CLIPS_JSON
    if not path.exists():
        raise ArtifactsMissing(f"{path} missing. Run `podcast clips <episode>` first.")
    try:
        slices = read_json(path)["clips"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise PipelineError(f"{path} is not valid JSON with a clips list ({e}); rerun `podcast clips`") from e
    for s in slices:
        try:
            s["number"] = coerce_clip_number(s.get("number"))
        except ClipSheetError as e:
            raise PipelineError(f"{path}: {e}") from e
    return slices


def find_slice(slices: list[dict[str, Any]], clip_number: Optional[int]) -> list[dict[str, Any]]:
    if clip_number is None:
        return slices
    picked = [s for s in slices if s["number"] == clip_number]
    if not picked:
        raise PipelineError(f"clip {clip_number} is not in the parsed clip sheet")
    return picked


def transcript_for(run_dir: Path) -> tuple[list[Word], float]:
    paths = ArtifactPaths.for_run(run_dir)
    if not paths.transcript_json.exists():
        raise PipelineError(f"No transcript.json in {run_dir}")
    words = load_transcript_words(paths.transcript_json, paths.speakers)
    duration = max((w.end for w in words), default=0.0)
    return words, duration


def episode_turns_text(words: list[Word]) -> list[tuple[str, float, str]]:
    return transcript_turns(words, 0.0, float("inf"))


def metadata_file(ep: int) -> Path:
    return metadata_path(ep)


def load_meta(ep: int) -> Optional[dict[str, Any]]:
    path = metadata_file(ep)
    if not path.exists():
        return None
    try:
        meta = load_metadata(path)
    except yaml.YAMLError as e:
        raise PipelineError(f"{path} is not valid YAML: {e}") from e
    except ValueError as e:
        raise PipelineError(str(e)) from e
    return meta


def require_meta(ep: int) -> dict[str, Any]:
    meta = load_meta(ep)
    if meta is None:
        raise PipelineError(
            f"Metadata YAML missing: {metadata_file(ep)}. This step needs guest/episode "
            "fields from it; create the YAML first.")
    if not isinstance(meta.get("episode"), dict):
        raise PipelineError(f"{metadata_file(ep)} has no `episode:` mapping")
    return meta


def check_clips_in_yaml(meta: dict[str, Any], numbers: Iterable[int]) -> None:
    """Fail before any model call if a selected clip has no YAML entry to store
    its output under."""
    have = {str(c.get("number", "")).strip() for c in meta.get("clips") or []}
    missing = [n for n in numbers if str(n) not in have]
    if missing:
        listing = ", ".join(str(n) for n in missing)
        raise PipelineError(f"clip {listing} is in the clip artifacts but not in the metadata "
                            "YAML; run `podcast clips <episode>` to cache it first")


def clip_entry(meta: dict[str, Any], number: int) -> Optional[dict[str, Any]]:
    return next((c for c in meta.get("clips") or [] if str(c.get("number", "")).strip() == str(number)), None)


def guest_context(meta: dict[str, Any]) -> dict[str, Any]:
    ep = meta["episode"]
    g = ep.get("guest") or {}
    return {
        "guest_name": g.get("full_name", ""),
        "guest_title": g.get("short_title") or g.get("full_title", ""),
        "hosts": [h for h in ep.get("hosts") or []],
        "tagline": ep.get("tagline", ""),
    }


def handles_from_meta(meta: dict[str, Any]) -> frozenset[str]:
    """@handles the YAML already names (guest and show templates). Only these
    may appear in model copy."""
    found = set(re.findall(r"@([A-Za-z0-9_.]{1,50})\b", str(meta.get("templates") or {})))
    guest = str(((meta.get("episode") or {}).get("guest") or {}).get("twitter_handle") or "").strip()
    if re.fullmatch(r"@?[A-Za-z0-9_.]{1,50}", guest):
        found.add(guest.lstrip("@"))
    return frozenset(found)


def link_map(meta: dict[str, Any], clip_number: Optional[int] = None) -> dict[str, str]:
    """Keys a `{LINK:key}` token may use. Empty values are dropped so the model
    is never offered a link that does not exist (publish refuses TBD links)."""
    ep = meta["episode"]
    links = ep.get("links") or {}
    out = {
        "youtube_full": links.get("youtube_full", ""),
        "spotify": links.get("spotify", ""),
        "apple_podcasts": links.get("apple_podcasts", ""),
        "guest_linkedin": (ep.get("guest") or {}).get("linkedin", ""),
    }
    if clip_number is not None:
        clip = clip_entry(meta, clip_number) or {}
        out["clip_youtube"] = (clip.get("links") or {}).get("youtube", "")
    return {k: str(v).strip() for k, v in out.items() if v and str(v).strip()}
