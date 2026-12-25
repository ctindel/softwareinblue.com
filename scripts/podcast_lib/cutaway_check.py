"""Done-check for clip builds: every Fusion Loader path in the clip timelines is permanent cutaway art.

Cutaway art is re-render source material. It lives in the archive at
~/Documents/Business/Software_in_Blue/Episode<N>/editor/source/cutaways/c<clip>/ with a cutaways-manifest.csv, and is
synced add-only to the NAS and Drive under the same layout. A Loader that points anywhere else (a scratchpad, /tmp)
renders black once that folder is cleaned.

usage: python3 -m scripts.podcast_lib.cutaway_check --episode N --loaders loaders.json [--nas-root DIR] [--drive-root DIR]

loaders.json is a list of paths or of {"timeline": ..., "path": ...}; the Resolve snippet
.claude/skills/sib-viral-clips/scripts/resolve_loader_paths.py prints it. Exit 0 all clear; 1 a problem; 2 bad usage.
Read-only: it never copies, writes or deletes. An empty loader list is a failure, not a pass.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

DEFAULT_ARCHIVE = Path.home() / "Documents/Business/Software_in_Blue"
DEFAULT_NAS = Path("/Volumes/Public/Backup/Chad/Business/Software_in_Blue")
MANIFEST_NAME = "cutaways-manifest.csv"
MANIFEST_COLUMNS = ["clip", "file", "start_s", "end_s", "sha256", "size", "how_produced", "prompt_or_source"]
_TEMP_MARKS = ("/tmp/", "/private/tmp/", "/var/folders/", "scratchpad", "/claude-501/")


def cutaways_dir(root: Path, episode: int) -> Path:
    return Path(root) / f"Episode{episode}" / "editor" / "source" / "cutaways"


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _manifest(arc_dir: Path) -> tuple[dict[str, dict], list[str]]:
    m = arc_dir / MANIFEST_NAME
    if not m.is_file():
        return {}, [f"manifest missing: {m}"]
    with m.open(newline="") as f:
        reader = csv.DictReader(f)
        absent = [c for c in MANIFEST_COLUMNS if c not in (reader.fieldnames or [])]
        if absent:
            return {}, [f"manifest {m} lacks columns: {', '.join(absent)}"]
        return {r["file"]: r for r in reader}, []


def check(episode: int, paths: list, archive_root: Path, nas_root: Path | None = None,
          drive_root: Path | None = None) -> list[str]:
    """Return one problem string per failure; an empty list means the clip build may be declared done."""
    items = [(p.get("timeline", "?"), p["path"]) if isinstance(p, dict) else ("?", p) for p in paths]
    if not items:
        return ["no Loader paths given: nothing was checked"]
    arc_dir = cutaways_dir(archive_root, episode)
    ep_dir = Path(archive_root) / f"Episode{episode}"
    manifest, problems = _manifest(arc_dir)
    for tl, raw in items:
        path = str(raw)
        tag = f"{tl}: {path}"
        try:
            rel_to_arc = Path(path).resolve().relative_to(arc_dir.resolve())
        except ValueError:
            temp = any(m in path.lower() + "/" for m in _TEMP_MARKS)
            problems.append(f"{tag}: temp or scratchpad path, not under {arc_dir}" if temp
                            else f"{tag}: not under {arc_dir}")
            continue
        p = Path(path)
        if not p.is_file():
            problems.append(f"{tag}: file missing")
            continue
        row = manifest.get(rel_to_arc.as_posix())
        if row is None:
            problems.append(f"{tag}: not listed in {MANIFEST_NAME}")
        elif row["sha256"] != _sha(p):
            problems.append(f"{tag}: sha256 differs from {MANIFEST_NAME}")
        rel = p.resolve().relative_to(ep_dir.resolve())
        for label, root in (("NAS", nas_root), ("Drive", drive_root)):
            if root is None:
                continue
            copy = Path(root) / f"Episode{episode}" / rel
            if not copy.is_file():
                problems.append(f"{tag}: {label} copy missing ({copy})")
            elif _sha(copy) != _sha(p):
                problems.append(f"{tag}: {label} copy differs ({copy})")
    return problems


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
    except (OSError, ValueError) as e:
        print(f"cannot read loaders: {e}", file=sys.stderr)
        return 2
    problems = check(a.episode, paths, a.archive_root, a.nas_root, a.drive_root)
    for x in problems:
        print("FAIL", x)
    print(f"{len(paths)} loader path(s), {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
