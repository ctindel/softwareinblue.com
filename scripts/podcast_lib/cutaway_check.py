"""Done-check for clip builds: every Fusion Loader path in the clip timelines is permanent cutaway art.

Cutaway art is re-render source material. It lives in the archive at
~/Documents/Business/Software_in_Blue/Episode<N>/editor/source/cutaways/c<clip>/ with a cutaways-manifest.csv (the NEWEST copy, cutaways-manifest.YYYYMMDD[-N|-HHMM].csv, when it changed), and is
synced add-only to the NAS and Drive under the same layout. A Loader that points anywhere else (a scratchpad, /tmp)
renders black once that folder is cleaned.

usage: python3 -m scripts.podcast_lib.cutaway_check --episode N --loaders loaders.json [--nas-root DIR] [--drive-root DIR]

loaders.json is a list of paths or of {"timeline": ..., "path": ...}; the Resolve snippet
.claude/skills/sib-viral-clips/scripts/resolve_loader_paths.py prints it.
Exit codes: 0 all clear; 1 problems found (FAIL lines); 2 bad input, also a FAIL line, never a traceback: unreadable or
malformed loaders.json (not a list, an entry without a string "path"), a path over 4000 characters or with a null byte,
a symlinked cutaways folder or manifest, JSON nested too deeply, bad usage. A manifest that is unreadable, not UTF-8 or malformed (short rows
included) and an unreadable loader file are FAIL lines with exit 1. A symlinked NAS or Drive manifest copy is not a copy. Enforced by tests/test_cutaway_check.py (test_malformed_loaders_exit_2_*,
test_symlinked_cutaways_dir_*, test_symlinked_*_manifest_*, test_fuzzed_manifests_*, test_missing_loaders_file_exits_2, test_cli_exit_codes_and_loader_json_shapes).
Read-only: it never copies, writes or deletes; enforced by test_check_never_changes_the_archive_nas_or_drive. The
prefix check resolves symlinks and ".."; enforced by test_symlink_inside_cutaways_pointing_outside_fails,
test_dotdot_escape_fails, test_dotdot_that_stays_inside_passes. An empty loader list is a failure, not a pass.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from pathlib import Path

DEFAULT_ARCHIVE = Path.home() / "Documents/Business/Software_in_Blue"
DEFAULT_NAS = Path("/Volumes/Public/Backup/Chad/Business/Software_in_Blue")
MANIFEST_NAME = "cutaways-manifest.csv"
MANIFEST_COLUMNS = ["clip", "file", "start_s", "end_s", "sha256", "size", "how_produced", "prompt_or_source"]
MAX_PATH_CHARS = 4000
_TEMP_MARKS = ("/tmp/", "/private/tmp/", "/var/folders/", "scratchpad", "/claude-501/")


class BadInput(Exception):
    """The input cannot be checked at all (exit 2), as opposed to a check that found problems (exit 1)."""


def cutaways_dir(root: Path, episode: int) -> Path:
    return Path(root) / f"Episode{episode}" / "editor" / "source" / "cutaways"


def _sha(p: Path) -> str | None:
    """sha256 hex of a file, or None when it cannot be read (the caller reports that as a FAIL line)."""
    h = hashlib.sha256()
    try:
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def _cell(row: dict, key: str) -> str:
    """A manifest cell as a string; a short row leaves it None, which reads as empty."""
    v = row.get(key)
    return v.strip() if isinstance(v, str) else ""


_DATED_MANIFEST = re.compile(r"cutaways-manifest\.(\d{8})(?:-(\d{1,6}))?\.csv")


def _newest_manifest(d: Path) -> Path:
    """The archive manifest is add-only: a changed one is saved under a dated name, never overwritten. The newest copy is
    the manifest: the plain name is the oldest, dated names order by date, then by the -N counter or -HHMM suffix as a
    number (no suffix first). Returns the plain path when there is no copy at all, so the caller reports it as missing."""
    best, best_key = d / MANIFEST_NAME, (0, 0, "")
    try:
        names = sorted(f.name for f in d.iterdir()) if d.is_dir() else []
    except OSError:
        names = []
    for n in names:
        m = _DATED_MANIFEST.fullmatch(n)
        if m:
            key = (int(m.group(1)), int(m.group(2) or 0), n)
            if key > best_key:
                best, best_key = d / n, key
    return best


def _manifest(m: Path) -> tuple[dict[str, dict], list[str]]:
    if m.is_symlink():
        raise BadInput(f"{m} is a symlink: the manifest must be a real file")
    if not m.is_file():
        return {}, [f"manifest missing: {m}"]
    try:
        with m.open(newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            absent = [c for c in MANIFEST_COLUMNS if c not in (reader.fieldnames or [])]
            if absent:
                return {}, [f"manifest {m} lacks columns: {', '.join(absent)}"]
            return {_cell(r, "file"): r for r in reader}, []
    except (OSError, UnicodeError, csv.Error, ValueError) as e:
        return {}, [f"manifest {m} cannot be read ({type(e).__name__})"]


def parse_loaders(raw) -> list[tuple[str, str]]:
    """(timeline, path) pairs from decoded loaders.json; BadInput for anything that is not a list of paths."""
    if not isinstance(raw, list):
        raise BadInput(f"loaders must be a JSON list, got {type(raw).__name__}")
    items = []
    for n, p in enumerate(raw):
        tl, path = ("?", p)
        if isinstance(p, dict):
            tl, path = str(p.get("timeline", "?")), p.get("path")
        if not isinstance(path, str) or not path:
            raise BadInput(f"loader entry {n} has no string path")
        if len(path) > MAX_PATH_CHARS:
            raise BadInput(f"loader entry {n}: path is over {MAX_PATH_CHARS} characters")
        if "\x00" in path:
            raise BadInput(f"loader entry {n}: path contains a null byte")
        items.append((tl, path))
    return items


def _manifest_copy_problem(label: str, root: Path, episode: int, want: str, newest_name: str) -> str | None:
    """NAS and Drive keep the archive manifest add-only: the original name, or a dated name cutaways-manifest.YYYYMMDD.csv
    once it changed (cutaways-manifest.YYYYMMDD-HHMM.csv or -N when it changed more than once that day). One real file
    (a symlink is not a copy) with the sha256 of the archive's NEWEST manifest, under the plain or any dated name, is enough."""
    d = cutaways_dir(root, episode)
    names = [MANIFEST_NAME] + (sorted(f.name for f in d.iterdir() if _DATED_MANIFEST.fullmatch(f.name))
                               if d.is_dir() else [])
    if any((d / n).is_file() and not (d / n).is_symlink() and _sha(d / n) == want for n in names):
        return None
    return f"{label} has no copy of the newest archive manifest with the archive's hash (original or dated name) in {d}; the archive's newest is {newest_name}"


def check(episode: int, paths: list, archive_root: Path, nas_root: Path | None = None,
          drive_root: Path | None = None) -> list[str]:
    """Return one problem string per failure; an empty list means the clip build may be declared done.
    Raises BadInput when the input cannot be checked (see the module docstring)."""
    items = parse_loaders(paths)
    if not items:
        return ["no Loader paths given: nothing was checked"]
    arc_dir = cutaways_dir(archive_root, episode)
    if arc_dir.is_symlink():
        raise BadInput(f"{arc_dir} is a symlink: the cutaways folder must be a real folder")
    ep_dir = Path(archive_root) / f"Episode{episode}"
    newest = _newest_manifest(arc_dir)
    mname = newest.name
    manifest, problems = _manifest(newest)
    if not problems:
        want = _sha(newest)
        if want is None:
            problems.append(f"manifest {newest} cannot be read")
        else:
            for label, root in (("NAS", nas_root), ("Drive", drive_root)):
                if root is not None:
                    bad = _manifest_copy_problem(label, Path(root), episode, want, mname)
                    if bad:
                        problems.append(bad)
    for tl, raw in items:
        path = str(raw)
        tag = f"{tl}: {path}"
        try:
            rel_to_arc = Path(path).resolve().relative_to(arc_dir.resolve())
        except (OSError, RuntimeError) as e:
            raise BadInput(f"{tag}: cannot resolve path ({type(e).__name__})") from e
        except ValueError:
            temp = any(m in path.lower() + "/" for m in _TEMP_MARKS)
            problems.append(f"{tag}: temp or scratchpad path, not under {arc_dir}" if temp
                            else f"{tag}: not under {arc_dir}")
            continue
        p = Path(path)
        if not p.is_file():
            problems.append(f"{tag}: file missing")
            continue
        p_sha = _sha(p)
        if p_sha is None:
            problems.append(f"{tag}: file unreadable")
            continue
        row = manifest.get(rel_to_arc.as_posix())
        if row is None:
            problems.append(f"{tag}: not listed in {mname}")
        else:
            if _cell(row, "sha256").lower() != p_sha:
                problems.append(f"{tag}: sha256 differs from {mname}")
            try:
                size_ok = int(_cell(row, "size")) == p.stat().st_size
            except (ValueError, OSError):
                size_ok = False
            if not size_ok:
                problems.append(f"{tag}: size differs from {mname} ({row.get('size')!r})")
            if rel_to_arc.parts[0] != f"c{_cell(row, 'clip')}":
                problems.append(f"{tag}: manifest clip {row.get('clip')!r} does not match folder {rel_to_arc.parts[0]}")
        rel = Path("editor/source/cutaways") / rel_to_arc
        for label, root in (("NAS", nas_root), ("Drive", drive_root)):
            if root is None:
                continue
            copy = Path(root) / f"Episode{episode}" / rel
            if not copy.is_file():
                problems.append(f"{tag}: {label} copy missing ({copy})")
            elif _sha(copy) != p_sha:
                problems.append(f"{tag}: {label} copy differs ({copy})")
    return problems


def _say(line: str) -> None:
    """print() that cannot raise on a lone surrogate or other unencodable text from a loader path."""
    print(line.encode("utf-8", "backslashreplace").decode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--episode", type=int, required=True)
    ap.add_argument("--loaders", required=True, help="JSON list of Loader paths from the clip timelines")
    ap.add_argument("--archive-root", type=Path, default=DEFAULT_ARCHIVE)
    ap.add_argument("--nas-root", type=Path, default=DEFAULT_NAS)
    ap.add_argument("--drive-root", type=Path, default=None, help="Drive for desktop mount of Software_in_Blue (optional)")
    a = ap.parse_args(argv)
    try:
        paths = json.loads(Path(a.loaders).read_text())
    except (OSError, ValueError, RecursionError) as e:
        _say(f"FAIL bad input: cannot read loaders: {type(e).__name__}")
        return 2
    try:
        problems = check(a.episode, paths, a.archive_root, a.nas_root, a.drive_root)
    except BadInput as e:
        _say(f"FAIL bad input: {e}")
        return 2
    except (OSError, UnicodeError, ValueError, TypeError, RecursionError) as e:  # safety net: unforeseen input is exit 2, no traceback
        _say(f"FAIL bad input: {type(e).__name__} while checking")
        return 2
    for x in problems:
        _say(f"FAIL {x}")
    _say(f"{len(paths)} loader path(s), {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
