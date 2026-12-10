"""Count live clip thumbnails that carry the red NEW badge (top-left red pill)."""
import json
from pathlib import Path

import numpy as np
from PIL import Image

BASE = Path("/private/tmp/claude-501/s/030431507006/scratchpad/clipth")
rows = json.loads((BASE / "rows.json").read_text())
res = []
for (ep, clip), vid, title, tab, dur in rows:
    p = BASE / f"{vid}.jpg"
    if not p.exists():
        res.append((ep, clip, vid, tab, None, "no jpg"))
        continue
    a = np.asarray(Image.open(p).convert("RGB")).astype(int)
    h, w, _ = a.shape
    reg = a[: int(h * 0.45), : int(w * 0.45)]
    red = (reg[..., 0] > 180) & (reg[..., 1] < 80) & (reg[..., 2] < 80)
    res.append((ep, clip, vid, tab, int(red.sum()), f"{w}x{h}"))

json.dump(res, open(BASE / "new" / "badge_scan.json", "w"), indent=0)
good = [r for r in res if r[0] <= 40 and not (r[0] == 40 and r[1] in (8, 10))]
have = [r for r in good if r[4] and r[4] > 40]
print("uploads <=40.7 + 40.9:", len(good), "with badge:", len(have))
print("without badge:", [(r[0], r[1], r[2], r[3], r[4]) for r in good if not (r[4] and r[4] > 40)])
print("all ep>40 or 40.8/40.10 with red:", [(r[0], r[1], r[4]) for r in res if r not in good and r[4]])
