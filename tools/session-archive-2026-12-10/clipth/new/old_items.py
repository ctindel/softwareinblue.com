"""Quote + highlight for every live clip upload <=40.7 and 40.9.
Quote = text the live thumbnail shows = upload title before " — " (verified against the sheet overlay).
Highlight = sheet "Highlight" column (Ep30-39) or metadata YAML overlay_highlight at 94af690 (Ep40).
Ep29 has no sheet: highlight is recorded as unknown."""
import json
import re
import subprocess
from pathlib import Path

REPO = Path("/Users/ctindel/src/softwareinblue.com")
BASE = Path("/private/tmp/claude-501/s/030431507006/scratchpad/clipth")
rows = json.loads((BASE / "rows.json").read_text())
sheets = json.loads((BASE / "new" / "sheets_old_raw.json").read_text())
import sys  # noqa: E402

import yaml  # noqa: E402

sys.path.insert(0, str(REPO))
from scripts.podcast_lib.episode_meta import highlight_pattern  # noqa: E402

y40 = yaml.safe_load(subprocess.run(["git", "-C", str(REPO), "show", "94af690:episodes/Episode40/SIB_E40_metadata.yaml"],
                                    capture_output=True, text=True, check=True).stdout)
slug = {}
for e in range(29, 41):
    hs = list((REPO / f"hugosite/static/img/episode/Episode{e}/headshots").glob("*-nobg.png"))
    slug[e] = hs[0].name[:-len("-nobg.png")] if len(hs) == 1 else None


def sheet_map(e):
    v = sheets.get(str(e))
    if not v:
        return {}
    h = v[0]
    oi, hi = h.index("Overlay Text"), h.index("Highlight")
    m = {}
    for r in v[1:]:
        o = r[oi].strip() if len(r) > oi else ""
        if o:
            m[o.lower()] = (o, r[hi].strip() if len(r) > hi else "")
    return m


EP29_HL = {1: "no built-in UI", 2: "from scratch", 3: "from the field", 4: "Not every",
           5: "fight over priorities", 6: "measure a Product Manager", 7: "drives engineering",
           8: "not happening", 9: "forces engineers"}
items, notes = [], []
seen = set()
for (ep, clip), vid, title, tab, dur in rows:
    if ep > 40 or (ep == 40 and clip in (8, 10)):
        continue
    quote = title.rsplit(" — ", 1)[0].strip()
    src, hl = "", ""
    if ep == 40:
        c = next(c for c in y40["clips"] if c["number"] == clip)
        src = "metadata YAML clips[].overlay_text/overlay_highlight @94af690"
        hl = c["overlay_highlight"]
        if c["overlay_text"] != quote:
            notes.append(f"{ep}.{clip} {vid}: title {quote!r} != YAML overlay {c['overlay_text']!r}")
    else:
        m = sheet_map(ep)
        if quote.lower() in m:
            src = f"Episode_{ep}_clips sheet Overlay Text/Highlight"
            so, hl = m[quote.lower()]
            if so != quote:
                notes.append(f"{ep}.{clip}: title {quote!r} vs sheet {so!r} (case)")
        elif ep == 29:
            src = "upload title + highlight read off committed render Episode29/Clip<i>/d2 (no Ep29 sheet)"
            hl = EP29_HL[clip]
        else:
            src = "upload title only (no sheet row matched)"
            notes.append(f"{ep}.{clip} {vid}: no sheet overlay row matches title {quote!r}; highlight unknown")
    matches = bool(hl) and any(highlight_pattern(p.strip()).search(quote) for p in hl.split("|") if p.strip())
    if hl and not matches:
        notes.append(f"{ep}.{clip}: highlight {hl!r} does not match quote {quote!r} (live render has no highlight box for it)")
    items.append({"ep": ep, "clip": clip, "video_id": vid, "tab": tab, "slug": slug[ep], "quote": quote,
                  "highlight": hl, "highlight_matches": matches, "source": src})

(BASE / "new" / "old_items_all.json").write_text(json.dumps(items, indent=1))
print(len(items), "uploads;", len({(i['ep'], i['clip']) for i in items}), "distinct clips")
print("\n".join(notes))
