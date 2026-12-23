"""The record of an episode's finished clips, and the Asana clip tasks healed from it.

    python3 -m scripts.podcast_lib.clip_manifest build N --spec SPEC.json --media-dir DIR --out OUTDIR  # file only
    python3 -m scripts.podcast_lib.clip_manifest publish N --spec SPEC.json [--go]     # producer's last step
    python3 -m scripts.podcast_lib.clip_manifest reconcile [--episode N] [--apply]    # anyone, any time

`publish` builds the manifest from the V and H files and the spec, uploads the finals to Drive (folder
Software_in_Blue/Episode<N>, never shared), pushes the manifest to the `clip-manifests` branch and creates the
Asana tasks. `reconcile` needs no input: it reads every manifest on that branch and creates whatever Asana lacks.
Both are dry runs unless --go / --apply, and both are safe to repeat.

`build` measures the clip files and writes only OUTDIR/episodes/Episode<N>/SIB_E<N>_clips_manifest.json (merged with
one already there): it never uploads, pushes or touches Asana.

Files per clip (the reader is maggie/mcp-servers/sib-social/server.py manifest_problem()):
  files.V, files.H          both required (V and H both post to YouTube and the LinkedIn company page):
                            {name, bytes, sha256, duration_s, width, height}
  files.V_90s, files.V_140s optional shortened V cuts (in short/ or the episode folder): {name, bytes, sha256,
                            duration_s}, width and height optional
`name` is the file's real name. The NAS names are irregular (SIB_E29_CLIP3H.mp4, SIB_E30_Clip2H.mp4, SIB_E33_4H.mp4,
E34_5h.mp4, .mov for E42 and E45), so build and validate accept those; ext in mov, mp4, m4v. KNOWN MISMATCH: the
reader's manifest_problem() only accepts SIB_E<N>_clip<n><V|H>.(mov|mp4|m4v) and rejects the irregular names.

The manifest is episodes/Episode<N>/SIB_E<N>_clips_manifest.json. The repo is public, so validate() refuses any
field it does not know, any link outside the show's public sites, and anything shaped like a file id, token or
email. The branch holds only manifests, so pushing it never builds the website.

reconcile is CREATE ONLY: it never edits, moves or completes a task that exists.

Spec (what the clip producer writes; guest fields default to the episode metadata YAML):
    {"guest": str, "guest_title": str, "youtube_full": str,
     "clips": [{"clip": int, "title": str, "description": str, "thumbnail": file name (optional),
                "post_date": "YYYY-MM-DD" (optional),
                "copy": {"youtube": {"title", "text"}, "linkedin_page": {"text"}, "x": {"text"},
                         "instagram": {"text"}, "facebook": {"text"}}}]}
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Sequence, TextIO
from urllib.parse import parse_qs, unquote, urlsplit

import yaml

from scripts.podcast_lib import asana_tracking as at
from scripts.podcast_lib import clip_files, clip_quote_gate, drive_share, platform_limits
from scripts.podcast_lib.asana_client import AsanaClient, AsanaError, load_token
from scripts.podcast_lib.clip_files import VideoInfo, probe_video
from scripts.podcast_lib.release.timeutil import SHOW_ZONE
from scripts.podcast_lib.secrets_env import load_nonsecret_env, subprocess_env

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ENV_PATH = Path(__file__).resolve().parent / ".env"
BRANCH = "clip-manifests"
REMOTE = "origin"
SCHEMA = "sib-clips-manifest"
VERSION = 1
PLATFORMS = ("youtube", "linkedin_page", "x", "instagram", "facebook")  # never the personal LinkedIn profile
VARIANTS = ("V", "H")                       # both required
OPTIONAL_FILES = ("V_90s", "V_140s")           # shortened V cuts, optional
FILE_KEYS = VARIANTS + OPTIONAL_FILES
MANIFEST_EXTS = ("mov", "mp4", "m4v")          # what the reader accepts
SHORT_DIR = "short"
GWS_CONFIG_ENV = "SIB_CLIP_GWS_CONFIG"   # the one gws config dir name (under ~/.config) finals are uploaded with
THUMBNAIL_MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg"}
NO_SKIP = (date(1, 1, 1), date(1, 1, 1))
YOUTUBE_TITLE_MAX = 100

PUBLIC_HOSTS = ("youtube.com", "youtu.be", "softwareinblue.com", "open.spotify.com", "podcasts.apple.com",
                "twitter.com", "x.com", "linkedin.com", "instagram.com", "tiktok.com")
# The show's own public ids, in the approved footer: the YouTube channel, the Spotify show and the Apple podcast.
# Exactly these three; any other id in the same shape is still refused.
SHOW_PUBLIC_IDS = ("UC8qfPUKO_rPmtvuB4nV87rg", "25r9ckggqIv6rGU8ca0WP2", "id1561899125")
YOUTUBE_QUERY = frozenset({"v", "t", "list", "si"})
_URL = re.compile(r"https?://[^\s<>\"']+")
_HOSTING = re.compile(r"(?:drive|docs)\.google\.com|googleusercontent|amazonaws\.com|cloudfront\.net|dropbox|1drv\.ms",
                      re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[A-Za-z]{2,}")
_SECRET = re.compile(r"sk-[\w-]{16,}|gh[pousr]_\w{20,}|github_pat_\w+|AIza[\w-]{20,}|ya29\.[\w-]+|xox[abprs]-[\w-]+|"
                     r"AKIA[0-9A-Z]{16}|hf_[A-Za-z0-9]{20,}|\d/\d{8,}(?:/\d+)?:[0-9a-f]{16,}|eyJ[\w-]{10,}\.[\w-]+")
_LONG_RUN = re.compile(r"[A-Za-z0-9_-]{25,}")   # Drive ids are 33 mixed-case characters
_NOTE_LINES = ("URL:", "[sib-key:", "Evidence:")
_NOTE_MARKUP = ("<sib-manifest", "</sib-manifest>", "=== POSTING INFO", "=== END POSTING INFO")
SUBTASK_PLATFORM = {"x-v": "x", "ig-v": "instagram", "fb-v": "facebook"}   # V only; checked against its limits


class ManifestError(Exception):
    """A refusal. The message is for the user and names what to fix."""


def manifest_path(episode: int) -> str:
    return f"episodes/Episode{episode}/SIB_E{episode}_clips_manifest.json"


# ---- validation -------------------------------------------------------------

def _check_text(value: Any, where: str) -> None:
    """A free-text field: nothing private, and nothing that could forge an Asana note line."""
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"{where} is empty or not text")
    if any(mark in value for mark in _NOTE_MARKUP) or any(
            line.lstrip().startswith(_NOTE_LINES) for line in value.splitlines()):
        raise ManifestError(f"{where} holds Asana note markup ({', '.join(_NOTE_LINES + _NOTE_MARKUP)})")

    def public_url(m: re.Match[str]) -> str:
        parts = urlsplit(m.group(0).rstrip(".,;:!)"))
        host = (parts.hostname or "").lower()
        if parts.username or parts.password or not any(host == h or host.endswith("." + h) for h in PUBLIC_HOSTS):
            raise ManifestError(f"{where} links to {host!r}; only the show's public sites may be linked")
        allowed = YOUTUBE_QUERY if host.endswith(("youtube.com", "youtu.be")) else frozenset()
        if set(parse_qs(parts.query, keep_blank_values=True)) - allowed:
            raise ManifestError(f"{where} has a link with a query string; remove the parameters")
        # the path, fragment and every query value are text too: no id, token or email may ride in an allowed link
        _scan_private(unquote(" ".join([parts.path, parts.fragment, *(v for vs in parse_qs(parts.query).values() for v in vs)])),
                      f"{where} link", piecewise=True)
        return " "

    rest = _URL.sub(public_url, value)
    _scan_private(rest, where)


_PIECE = re.compile(r"[A-Za-z0-9]{16,}")   # a name or link part is split at _ - . /; a 16+ character piece is not a word


def _mixed(piece: str) -> bool:
    """Both cases and a digit inside the piece (letter, digit, letter): how a random id looks. A digit at the end of a
    word (Clip1, Final2) is how files are numbered, and does not count."""
    return bool(re.search(r"[a-z]", piece) and re.search(r"[A-Z]", piece) and re.search(r"[A-Za-z]\d+[A-Za-z]", piece))


def _scan_private(text: str, where: str, *, piecewise: bool = False) -> None:
    """Nothing shaped like a file hosting link, email, key, token or Drive id (the repo is public); the show's own
    public ids (SHOW_PUBLIC_IDS) are not private. `piecewise`
    (file names, link paths and anchors) looks at the pieces between separators, so a descriptive name such as
    SIB_E46_clip1_thumbnail_final is not mistaken for an id, while an id with a `_` or `-` inside it still is."""
    for pattern, what in ((_HOSTING, "a file hosting link"), (_EMAIL, "an email address"), (_SECRET, "a key or token")):
        if pattern.search(text):
            raise ManifestError(f"{where} holds {what}; the repo is public")
    for known in SHOW_PUBLIC_IDS:       # only for the id heuristic below, and only the whole id: one character more or less is another id
        text = re.sub(rf"(?<![A-Za-z0-9_-]){re.escape(known)}(?![A-Za-z0-9_-])", " ", text)
    if piecewise:
        for run in _LONG_RUN.findall(text):      # an id cut by 2+ separators: several pieces that each mix digits and cases
            if sum(_mixed(piece) for piece in re.split(r"[_-]", run)) >= 2:
                raise ManifestError(f"{where} holds what looks like a file id or token; the repo is public")
    for run in (_PIECE if piecewise else _LONG_RUN).findall(text):
        if re.search(r"\d", run) and re.search(r"[a-z]", run) and re.search(r"[A-Z]", run):
            raise ManifestError(f"{where} holds what looks like a file id or token; the repo is public")


def _keys(obj: Any, where: str, required: Sequence[str], optional: Sequence[str] = ()) -> None:
    if not isinstance(obj, dict):
        raise ManifestError(f"{where} must be an object")
    unknown = sorted(set(obj) - set(required) - set(optional))
    missing = sorted(set(required) - set(obj))
    if unknown or missing:
        raise ManifestError(f"{where}: " + "; ".join(
            p for p in (f"unknown field(s) {', '.join(unknown)}" if unknown else "",
                        f"missing {', '.join(missing)}" if missing else "") if p))


def _whole(value: Any, where: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ManifestError(f"{where} must be a positive whole number")


def _name_pattern(ep: int, n: int, key: str) -> re.Pattern[str]:
    """The canonical SIB_E<N>_clip<n><key>.<ext> and the real NAS spellings: optional SIB_ prefix, `clip` in any case
    or absent (E33, E34), the V/H letter in any case, ext in mov, mp4, m4v (any case)."""
    exts = "|".join(MANIFEST_EXTS)
    letter, tail = key[0], key[1:]
    return re.compile(rf"(?:SIB_)?E{ep}_(?i:clip)?{n}(?i:{letter}){tail}\.(?i:{exts})")


def _validate_file(ep: int, n: int, key: str, f: Any) -> None:
    where = f"clip {n} {key} file"
    full = key in VARIANTS
    _keys(f, where, ("name", "bytes", "sha256", "duration_s") + (("width", "height") if full else ()),
          () if full else ("width", "height"))
    if not _name_pattern(ep, n, key).fullmatch(str(f["name"])):
        raise ManifestError(f"{where} is not named like SIB_E{ep}_clip{n}{key}.<{'|'.join(MANIFEST_EXTS)}>")
    if not re.fullmatch(r"[0-9a-f]{64}", str(f["sha256"])):
        raise ManifestError(f"{where} sha256 is not 64 hex characters")
    for field in ("bytes", "width", "height"):
        if field in f:
            _whole(f[field], f"{where} {field}")
    d = f["duration_s"]
    if isinstance(d, bool) or not isinstance(d, (int, float)) or not 0 < d < float("inf"):
        raise ManifestError(f"{where} duration_s must be a positive number")


def validate(manifest: Any) -> None:
    _keys(manifest, "manifest", ("schema", "version", "episode", "guest", "guest_title", "youtube_full", "clips"))
    if (manifest["schema"], manifest["version"]) != (SCHEMA, VERSION):
        raise ManifestError(f"not a {SCHEMA} version {VERSION} manifest")
    ep = manifest["episode"]
    _whole(ep, "episode")
    _check_text(manifest["guest"], "guest")
    _check_text(manifest["guest_title"], "guest_title")
    if manifest["youtube_full"] is not None:
        _check_text(manifest["youtube_full"], "youtube_full")
    if not isinstance(manifest["clips"], list) or not manifest["clips"]:
        raise ManifestError("clips must be a non-empty list")
    seen: set[int] = set()
    for clip in manifest["clips"]:
        _keys(clip, "clip", ("clip", "title", "description", "post_date", "thumbnail", "copy", "files"))
        n = clip["clip"]
        _whole(n, "clip number")
        if n in seen:
            raise ManifestError(f"clip {n} appears twice")
        seen.add(n)
        where = f"clip {n}"
        _check_text(clip["title"], f"{where} title")
        _check_text(clip["description"], f"{where} description")
        if clip["post_date"] is not None:
            try:
                date.fromisoformat(clip["post_date"])
            except (TypeError, ValueError):
                raise ManifestError(f"{where} post_date must be YYYY-MM-DD") from None
        thumb = clip["thumbnail"]
        if thumb is not None and not re.fullmatch(rf"SIB_E{ep}_clip{n}(?!\d)[\w.-]*\.(?:png|jpe?g)", str(thumb)):
            raise ManifestError(f"{where} thumbnail must be named SIB_E{ep}_clip{n}*.png or .jpg")
        if thumb is not None:
            _scan_private(str(thumb), f"{where} thumbnail name", piecewise=True)
        _keys(clip["copy"], f"{where} copy", PLATFORMS)
        for platform in PLATFORMS:
            block = clip["copy"][platform]
            _keys(block, f"{where} {platform} copy", ("title", "text") if platform == "youtube" else ("text",))
            for field, value in block.items():
                _check_text(value, f"{where} {platform} {field}")
            over = platform_limits.text_reasons(platform, block["text"])
            if over:
                raise ManifestError(f"{where}: {'; '.join(over)}")
        if len(clip["copy"]["youtube"]["title"]) > YOUTUBE_TITLE_MAX:
            raise ManifestError(f"{where} youtube title is over {YOUTUBE_TITLE_MAX} characters")
        _keys(clip["files"], f"{where} files", VARIANTS, OPTIONAL_FILES)
        for key, f in clip["files"].items():
            _validate_file(ep, n, key, f)


# ---- build ------------------------------------------------------------------

def episode_facts(repo: Path, episode: int) -> dict[str, Any]:
    """Guest name, guest title and full-episode link from the metadata YAML; {} values where it has none."""
    path = repo / "episodes" / f"Episode{episode}" / f"SIB_E{episode}_metadata.yaml"
    meta = (yaml.safe_load(path.read_text()) or {}) if path.is_file() else {}
    ep = meta.get("episode") or {}
    guest = ep.get("guest") or {}
    return {"guest": guest.get("full_name") or None, "guest_title": guest.get("full_title") or None,
            "youtube_full": (ep.get("links") or {}).get("youtube_full") or None}


def _file_entry(path: Path, info: VideoInfo) -> dict[str, Any]:
    return {"name": path.name, "bytes": path.stat().st_size, "sha256": clip_files.sha256_of(path),
            "duration_s": round(info.duration_s, 3), "width": info.width, "height": info.height}


def _find(folder: Path, ep: int, n: int, key: str) -> Optional[Path]:
    """The one file for `key` of clip `n` in `folder`, or None. Refuses several and symlinks."""
    if not folder.is_dir():
        return None
    pattern = _name_pattern(ep, n, key)
    hits = []
    for entry in os.scandir(folder):
        if not pattern.fullmatch(entry.name):
            continue
        if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
            raise ManifestError(f"{entry.name} is a symlink or not a regular file; put the real file there")
        hits.append(Path(entry.path))
    if len(hits) > 1:
        raise ManifestError(f"{len(hits)} files match clip {n} {key} in {folder} "
                            f"({', '.join(sorted(h.name for h in hits))}); keep one")
    return hits[0] if hits else None


def _clip_paths(media_dir: Path, ep: int, n: int) -> dict[str, Path]:
    """V and H (both required) in media_dir; the shortened V cuts in media_dir/short or media_dir, when they exist."""
    if not media_dir.is_dir():
        raise ManifestError(f"episode folder {media_dir} is missing")
    found: dict[str, Path] = {}
    for key in VARIANTS:
        path = _find(media_dir, ep, n, key)
        if path is None:
            raise ManifestError(f"no {key} file for clip {n} of episode {ep} in {media_dir}; both V and H are required")
        found[key] = path
    for key in OPTIONAL_FILES:
        path = _find(media_dir / SHORT_DIR, ep, n, key) or _find(media_dir, ep, n, key)
        if path:
            found[key] = path
    return found


def local_path(media_dir: Path, name: str) -> Path:
    """Where a manifest file name lives locally: the episode folder, or short/ for the shortened cuts."""
    for folder in (media_dir, media_dir / SHORT_DIR):
        if (folder / name).is_file():
            return folder / name
    return media_dir / name


def build_manifest(episode: int, spec: dict[str, Any], media_dir: Path, *,
                   probe: Optional[Callable[[Path], VideoInfo]] = None, facts: Optional[dict[str, Any]] = None,
                   start: Optional[date] = None, skip: tuple[date, date] = NO_SKIP) -> dict[str, Any]:
    """The validated manifest for the clips in `spec`, measured from the files in `media_dir`. With `start`,
    clips without a post_date get the next Mon/Wed slots from it."""
    probe = probe or probe_video
    facts = facts or {}
    clips = []
    if not isinstance(spec, dict) or not isinstance(spec.get("clips"), list) or not all(
            isinstance(c, dict) for c in spec["clips"]):
        raise ManifestError("the spec must be an object with a clips list of objects")
    try:
        for c in spec["clips"]:
            n = c["clip"]
            paths = _clip_paths(media_dir, episode, n)
            thumb = c.get("thumbnail")
            if thumb and not (media_dir / thumb).is_file():
                raise ManifestError(f"thumbnail {thumb} is not in {media_dir}")
            clips.append({"clip": n, "title": c["title"], "description": c["description"],
                          "post_date": c.get("post_date"), "thumbnail": thumb, "copy": c["copy"],
                          "files": {v: _file_entry(p, probe(p)) for v, p in paths.items()}})
    except KeyError as e:
        raise ManifestError(f"the spec is missing {e}") from None
    except ValueError as e:     # ClipFileError, FFProbeError
        raise ManifestError(str(e)) from None
    clips.sort(key=lambda c: c["clip"])
    if start:
        undated = [c for c in clips if not c["post_date"]]
        days = at.clip_post_dates([c["clip"] for c in undated], start=start, skip_from=skip[0], skip_to=skip[1])
        for c in undated:
            c["post_date"] = days[c["clip"]].isoformat()
    manifest = {"schema": SCHEMA, "version": VERSION, "episode": episode,
                **{k: spec.get(k) or facts.get(k) for k in ("guest", "guest_title", "youtube_full")},
                "clips": clips}
    validate(manifest)
    return manifest


def merge(old: Optional[dict[str, Any]], new: dict[str, Any]) -> dict[str, Any]:
    """`new` over `old` by clip number: clips recorded before are kept, and so is a date the new run lacks."""
    if old is None:
        return new
    clips = {c["clip"]: c for c in old["clips"]}
    for c in new["clips"]:
        kept = clips.get(c["clip"], {}).get("post_date")
        clips[c["clip"]] = {**c, "post_date": c["post_date"] or kept}
    return {**new, "youtube_full": new["youtube_full"] or old["youtube_full"],
            "clips": [clips[n] for n in sorted(clips)]}


# ---- Drive ------------------------------------------------------------------

@contextlib.contextmanager
def _only_account() -> Iterator[None]:
    """Pin drive_share to the one configured account. No default and no fallback chain."""
    account = os.environ.get(GWS_CONFIG_ENV, "").strip()
    if not account or "," in account or "gmail" in account.lower():
        raise ManifestError(f"set {GWS_CONFIG_ENV} (in scripts/podcast_lib/.env) to the one work gws config dir "
                            "name under ~/.config that owns the Software_in_Blue folder; a personal mail account "
                            "is never used")
    before = os.environ.get(drive_share.GWS_CONFIGS_ENV)
    os.environ[drive_share.GWS_CONFIGS_ENV] = account
    try:
        yield
    finally:
        if before is None:
            del os.environ[drive_share.GWS_CONFIGS_ENV]
        else:
            os.environ[drive_share.GWS_CONFIGS_ENV] = before


def upload_finals(manifest: dict[str, Any], media_dir: Path) -> None:
    """Every V, H and thumbnail into Drive Episode<NN>. A file already there and identical is reused; one that
    differs is refused. Nothing is shared. All local files are checked against the manifest first."""
    with _only_account():
        for c in manifest["clips"]:
            for f in c["files"].values():
                path = local_path(media_dir, f["name"])
                if not path.is_file() or clip_files.sha256_of(path) != f["sha256"]:
                    raise ManifestError(f"{f['name']} is missing or changed since the manifest was built")
        folder = drive_share.ensure_episode_folder(manifest["episode"], create=True)
        for c in manifest["clips"]:
            for f in c["files"].values():
                drive_share.ensure_uploaded(local_path(media_dir, f["name"]), folder)
            if c["thumbnail"]:
                drive_share.ensure_uploaded(media_dir / c["thumbnail"], folder,
                                            mime=THUMBNAIL_MIME[clip_files.ext_of(c["thumbnail"])])


# ---- git branch -------------------------------------------------------------

def _git(repo: Path, *args: str, stdin: Optional[str] = None, index: Optional[str] = None) -> str:
    env = subprocess_env({"GIT_INDEX_FILE": index} if index else None)
    proc = subprocess.run(["git", *args], cwd=repo, env=env, input=stdin, capture_output=True, text=True,
                          timeout=120)
    if proc.returncode != 0:
        raise ManifestError(f"git {args[0]} failed: {proc.stderr.strip()[-300:]}")
    return proc.stdout


def _branch_head(repo: Path) -> Optional[str]:
    """The fetched head of the manifest branch, or None when the remote has no such branch yet."""
    if not _git(repo, "ls-remote", "--heads", REMOTE, f"refs/heads/{BRANCH}").strip():
        return None
    _git(repo, "fetch", "--quiet", REMOTE, f"refs/heads/{BRANCH}")
    return _git(repo, "rev-parse", "FETCH_HEAD").strip()


def _files_at(repo: Path, head: str) -> list[str]:
    return _git(repo, "ls-tree", "-r", "--name-only", head).splitlines()


def _load(repo: Path, head: str, path: str) -> dict[str, Any]:
    try:
        manifest = json.loads(_git(repo, "show", f"{head}:{path}"))
    except ValueError:
        raise ManifestError(f"{path} on {BRANCH} is not JSON") from None
    validate(manifest)
    if manifest_path(manifest["episode"]) != path:
        raise ManifestError(f"{path} on {BRANCH} names another episode")
    return manifest


def read_manifests(repo: Path) -> list[dict[str, Any]]:
    head = _branch_head(repo)
    if head is None:
        return []
    found = [_load(repo, head, p) for p in _files_at(repo, head) if p.endswith("_clips_manifest.json")]
    return sorted(found, key=lambda m: m["episode"])


def push_manifest(manifest: dict[str, Any], repo: Path) -> bool:
    """Commit the episode's manifest on the manifest branch without touching the working tree, the index or any
    other branch. False when the branch already says the same. Never forces."""
    path = manifest_path(manifest["episode"])
    for attempt in (1, 2):
        head = _branch_head(repo)
        old = _load(repo, head, path) if head and path in _files_at(repo, head) else None
        merged = merge(old, manifest)
        validate(merged)
        if merged == old:
            return False
        blob = _git(repo, "hash-object", "-w", "--stdin",
                    stdin=json.dumps(merged, indent=2, ensure_ascii=False) + "\n").strip()
        with tempfile.TemporaryDirectory(prefix="clipman-") as tmp:
            index = str(Path(tmp) / "index")
            if head:
                _git(repo, "read-tree", head, index=index)
            _git(repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", index=index)
            tree = _git(repo, "write-tree", index=index).strip()
        clips = ", ".join(str(c["clip"]) for c in manifest["clips"])
        message = f"Clip manifest: Episode {manifest['episode']} clips {clips}"
        commit = _git(repo, "commit-tree", tree, *(["-p", head] if head else []), "-m", message).strip()
        try:
            _git(repo, "push", "--quiet", REMOTE, f"{commit}:refs/heads/{BRANCH}")
            return True
        except ManifestError:
            if attempt == 2:
                raise
    raise AssertionError("unreachable")


# ---- Asana ------------------------------------------------------------------

def _notes(manifest: dict[str, Any], clip: dict[str, Any], day: date) -> str:
    ep, n = manifest["episode"], clip["clip"]
    lines = [f"[sib-key: {at.clip_parent_key(ep, n)}]",
             f"Episode {ep} clip {n}: {manifest['guest']}, {manifest['guest_title']}",
             f"Clip title: {clip['title']}",
             f"Clip description: {clip['description']}",
             f"Full episode: {manifest['youtube_full'] or '(not recorded)'}",
             f"Post date: {day.isoformat()} ({at.ZONE_LABEL}), adjust before approving",
             f"Files in Drive Software_in_Blue/Episode{ep:02d}: "
             + ", ".join([clip["files"][k]["name"] for k in FILE_KEYS if k in clip["files"]]
                         + ([clip["thumbnail"]] if clip["thumbnail"] else []))]
    for platform in PLATFORMS:
        block = clip["copy"][platform]
        lines.append(f"--- copy: {platform} ---")
        if "title" in block:
            lines.append(f"Title: {block['title']}")
        lines.append(block["text"])
    return "\n".join(lines)


# the files a platform may use, in the order the owner's rule prefers them (X and Facebook: a short cut first)
PLATFORM_FILES = {"x": ("V_140s", "V_90s", "V"), "facebook": ("V_90s", "V"), "instagram": ("V", "V_90s")}


def _unpostable(clip: dict[str, Any]) -> dict[str, str]:
    """Social subtask slug -> why its platform cannot take any of this clip's V files. A platform that can take
    a shorter cut is not unpostable."""
    files = clip["files"]
    found: dict[str, str] = {}
    for slug, platform in SUBTASK_PLATFORM.items():
        reasons: list[str] = []
        for key in PLATFORM_FILES[platform]:
            f = files.get(key)
            if f is None:
                continue
            info = VideoInfo(f.get("width", files["V"]["width"]), f.get("height", files["V"]["height"]), f["duration_s"])
            why = platform_limits.media_reasons(platform, info, f["bytes"])
            if not why:
                reasons = []
                break
            reasons = reasons or why     # the reason given is the one for the most preferred file
        if reasons:
            found[slug] = "; ".join(reasons)
    return found


def _task(manifest: dict[str, Any], clip: dict[str, Any], due: Any) -> at.Task:
    ep, n = manifest["episode"], clip["clip"]
    key = at.clip_parent_key(ep, n)
    day = due.astimezone(SHOW_ZONE).date() if due else date.today()
    children = tuple(
        at.Task(key=f"{key}/{s.slug}", name=s.name.format(ep=ep, n=n, guest=manifest["guest"]),
                notes=f"[sib-key: {key}/{s.slug}]", due=due, spec=s)
        for s in at.CLIP_SUBTASKS if s.slug not in _unpostable(clip))
    return at.Task(key=key, name=f"Post Episode {ep} clip {n}", notes=_notes(manifest, clip, day), due=due,
                   section="Needs approval", children=children)


def _due_dates(manifests: list[dict[str, Any]], remote: at.Remote, today: date, skip: tuple[date, date],
               hhmm: str) -> dict[str, Any]:
    """The due instant per clip key. An existing parent keeps its own. A new one takes its manifest date when
    that is today or later, else the next Mon/Wed slot after every date already taken."""
    due: dict[str, Any] = {}
    taken = [today]
    taken += [t.due.astimezone(SHOW_ZONE).date() for k, t in remote.by_key.items()
              if at.CLIP_PARENT_RE.fullmatch(k) and t.due and not t.completed]
    undated: list[str] = []
    for m in manifests:
        for c in m["clips"]:
            key = at.clip_parent_key(m["episode"], c["clip"])
            existing = remote.by_key.get(key)
            day = date.fromisoformat(c["post_date"]) if c["post_date"] else None
            if existing:
                due[key] = existing.due
            elif day and day >= today:
                due[key] = at.due_at(day, hhmm)
                taken.append(day)
            else:
                undated.append(key)
    slots = at.clip_post_dates(range(len(undated)), start=max(taken) + timedelta(days=1),
                               skip_from=skip[0], skip_to=skip[1])
    due.update({key: at.due_at(slots[i], hhmm) for i, key in enumerate(undated)})
    return due


def reconcile(client: AsanaClient, manifests: list[dict[str, Any]], *, today: date, apply: bool, out: TextIO,
              skip: tuple[date, date] = NO_SKIP, hhmm: str = at.DEFAULT_TIME) -> int:
    """Create the clip tasks and subtasks the manifests call for and Asana lacks. Returns how many are missing
    (dry run) or were created."""
    remote = at.load_remote(client)
    due = _due_dates(manifests, remote, today, skip, hhmm)
    tasks = [_task(m, c, due[at.clip_parent_key(m["episode"], c["clip"])]) for m in manifests for c in m["clips"]]
    missing_sections, actions = at.plan_actions(tasks, remote)
    # create only: whatever exists stays exactly as it is
    actions = [replace(a, op="noop", changes=None, place=None) if a.op == "update" else a for a in actions]
    creates = [a for a in actions if a.op == "create"]
    if not creates:
        print("Asana: nothing missing", file=out)
        return 0
    by_hand = {t.name for t in remote.open_unmarked}
    for a in creates:
        if a.kind == "parent" and a.task.name in by_hand:
            raise at.TrackingError(f"an open task named {a.task.name!r} has no sib-key marker; add the line "
                                   f"[sib-key: {a.task.key}] at the top of its notes, or delete it")
    wanted = {a.task.key if a.kind == "parent" else a.parent_key for a in creates}
    for m in manifests:
        for c in m["clips"]:
            key = at.clip_parent_key(m["episode"], c["clip"])
            for slug, why in _unpostable(c).items():
                if key in wanted:
                    print(f"SKIPPED {key}/{slug}: {why}", file=out)
    for a in creates:
        print(f"MISSING {a.task.key}  due {at._fmt_due(a.task.due)}  {a.task.name}", file=out)
    if not apply:
        print(f"DRY RUN: {len(creates)} task(s) missing; re-run with --apply to create them", file=out)
        return len(creates)
    counts = at.execute(client, missing_sections, actions, remote, checkpoint=at.first_task_checkpoint(client, out))
    print(f"Asana: created {counts.created} task(s)", file=out)
    return counts.created


# ---- command line -----------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="clip_manifest", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    bld = sub.add_parser("build", help="measure the clip files and write the manifest under --out (never uploads)")
    bld.add_argument("episode", type=int)
    bld.add_argument("--spec", type=Path, required=True)
    bld.add_argument("--media-dir", type=Path, default=None,
                     help="folder with the V/H files and short/ (default ~/Documents/Business/Software_in_Blue/Episode<N>)")
    bld.add_argument("--out", type=Path, required=True,
                     help="writes <out>/episodes/Episode<N>/SIB_E<N>_clips_manifest.json")
    bld.add_argument("--start", type=date.fromisoformat, default=None, help="first Mon/Wed slot for undated clips")
    bld.add_argument("--skip-from", type=date.fromisoformat, default=None, help="no posts from this day")
    bld.add_argument("--skip-to", type=date.fromisoformat, default=None, help="to this day, inclusive")
    pub = sub.add_parser("publish", help="manifest, Drive upload, manifest push and Asana tasks (dry run unless --go)")
    pub.add_argument("episode", type=int)
    pub.add_argument("--spec", type=Path, required=True)
    pub.add_argument("--media-dir", type=Path, default=None,
                     help="folder with the V/H files (default ~/Documents/Business/Software_in_Blue/Episode<N>)")
    pub.add_argument("--start", type=date.fromisoformat, default=None, help="first Mon/Wed slot for undated clips")
    pub.add_argument("--go", action="store_true")
    rec = sub.add_parser("reconcile", help="create the Asana clip tasks the manifests call for and Asana lacks")
    rec.add_argument("--episode", type=int, default=None)
    rec.add_argument("--apply", action="store_true")
    for p in (bld, pub):
        p.add_argument("--allow-missing-quote", action="store_true",
                       help="build although a clip has no approved quote and cards (legacy bypass; lists them)")
    for p in (pub, rec):
        p.add_argument("--skip-from", type=date.fromisoformat, default=None, help="no posts from this day")
        p.add_argument("--skip-to", type=date.fromisoformat, default=None, help="to this day, inclusive")
    return parser


def _gated_spec(args: argparse.Namespace, repo: Path) -> Any:
    """The spec, after every clip in it passed the quote gate (a malformed spec is left for build_manifest to refuse)."""
    spec = json.loads(args.spec.read_text())
    clips = spec.get("clips") if isinstance(spec, dict) else None
    if isinstance(clips, list):
        numbers = [c["clip"] for c in clips if isinstance(c, dict) and isinstance(c.get("clip"), int)]
        clip_quote_gate.require([(args.episode, n) for n in numbers], repo, allow=args.allow_missing_quote)
    return spec


def main(argv: Optional[Sequence[str]] = None, *, client: Optional[AsanaClient] = None, repo: Path = REPO_ROOT,
         today: Optional[date] = None, out: Optional[TextIO] = None, err: Optional[TextIO] = None,
         probe: Optional[Callable[[Path], VideoInfo]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    out, err = out or sys.stdout, err or sys.stderr
    today = today or at.datetime.now(SHOW_ZONE).date()
    if (args.skip_from is None) != (args.skip_to is None):
        parser.error("--skip-from and --skip-to go together")
    skip = (args.skip_from, args.skip_to) if args.skip_from else NO_SKIP
    try:
        if args.command == "build":
            media = args.media_dir or Path.home() / "Documents/Business/Software_in_Blue" / f"Episode{args.episode}"
            manifest = build_manifest(args.episode, _gated_spec(args, repo), media, probe=probe,
                                      facts=episode_facts(repo, args.episode), start=args.start, skip=skip)
            target = args.out / manifest_path(args.episode)
            if target.is_file():
                old = json.loads(target.read_text())
                validate(old)
                manifest = merge(old, manifest)
                validate(manifest)
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
            os.replace(tmp, target)
            print(f"wrote {target} ({len(manifest['clips'])} clips); nothing uploaded or pushed", file=out)
            return 0
        if args.command == "publish":
            media = args.media_dir or Path.home() / "Documents/Business/Software_in_Blue" / f"Episode{args.episode}"
            manifest = build_manifest(args.episode, _gated_spec(args, repo), media, probe=probe,
                                      facts=episode_facts(repo, args.episode), start=args.start, skip=skip)
            if not args.go:
                print(json.dumps(manifest, indent=2, ensure_ascii=False), file=out)
                print(f"DRY RUN: would upload the files to Drive Software_in_Blue/Episode{args.episode:02d}, push "
                      f"{manifest_path(args.episode)} to {BRANCH} and create missing Asana tasks. Add --go.",
                      file=out)
                return 0
            upload_finals(manifest, media)
            print(f"Drive: finals present in Software_in_Blue/Episode{args.episode:02d}", file=out)
            pushed = push_manifest(manifest, repo)
            print(f"Manifest: {'pushed to' if pushed else 'unchanged on'} {BRANCH}", file=out)
        apply = args.go if args.command == "publish" else args.apply
        manifests = [m for m in read_manifests(repo) if args.episode in (None, m["episode"])]
        if not manifests:
            print("no clip manifest found" + (f" for episode {args.episode}" if args.episode else ""), file=out)
            return 0
        client = client or AsanaClient(load_token(), writes_enabled=apply)
        reconcile(client, manifests, today=today, apply=apply, out=out, skip=skip)
        return 0
    except (ManifestError, at.TrackingError, drive_share.DriveError, AsanaError, OSError, ValueError,
            subprocess.TimeoutExpired) as e:
        print(f"refused: {e}", file=err)
        return 1


if __name__ == "__main__":
    load_nonsecret_env(ENV_PATH)
    raise SystemExit(main())
