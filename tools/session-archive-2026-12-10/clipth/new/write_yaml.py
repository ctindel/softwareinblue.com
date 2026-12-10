"""Add Ep41/42 clips[] to the metadata YAML (in the worktree) via the repo's own cache_clips:
timestamps/quotes/description from the clips sheet, overlay_text = the owner-approved quote.
The schema has no highlight field, so the highlight is not written."""
import json
import sys
from dataclasses import replace
from pathlib import Path

WT = Path("/private/tmp/claude-501/s/030431507006/scratchpad/wt-clipthumbs")
NEW = Path("/private/tmp/claude-501/s/030431507006/scratchpad/clipth/new")
sys.path.insert(0, str(WT))
from scripts.podcast_lib import clips_sheet as cs  # noqa: E402
from scripts.podcast_lib.clip_yaml import cache_clips, update_metadata  # noqa: E402
from scripts.podcast_lib.episode_meta import load_episode_meta  # noqa: E402

raw = json.loads((NEW / "sheets_raw.json").read_text())
for ep in (41, 42):
    quotes = {q["clip"]: q["quote"] for q in json.loads((NEW / f"quotes_{ep}.json").read_text())}
    defs = [replace(c, overlay=quotes[c.number]) for c in cs.parse_clips_sheet(raw[str(ep)]["values"])]
    path = WT / "episodes" / f"Episode{ep}" / f"SIB_E{ep}_metadata.yaml"
    warnings = update_metadata(path, lambda meta: cache_clips(meta, defs))
    print(ep, len(defs), "clips; warnings:", warnings)
    m = load_episode_meta(path, expected_number=str(ep))
    print(ep, "loads OK, tagline:", m.tagline)
