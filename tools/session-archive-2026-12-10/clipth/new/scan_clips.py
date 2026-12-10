"""Scan Clip*/ images for the red NEW pill (pixels near (220,38,38) in the top-left 30% x 25%).
Usage: scan_clips.py <img/episode root>"""
import sys
from collections import Counter
from pathlib import Path
import numpy as np
from PIL import Image

root = Path(sys.argv[1])
hits, total, by = [], 0, Counter()
for p in sorted(root.glob("Episode*/Clip*/**/*.png")):
    total += 1
    a = np.asarray(Image.open(p).convert("RGB")).astype(int)
    h, w, _ = a.shape
    reg = a[: max(1, int(h * 0.25)), : max(1, int(w * 0.30))]
    red = (np.abs(reg[..., 0] - 220) <= 25) & (np.abs(reg[..., 1] - 38) <= 25) & (np.abs(reg[..., 2] - 38) <= 25)
    if int(red.sum()) > 20:
        hits.append(str(p.relative_to(root)))
        by[p.parts[-4]] += 1
print(f"scanned {total} Clip* files; with badge: {len(hits)}")
print("by episode:", dict(sorted(by.items())))
for f in hits[:0]:
    print(" ", f)
Path(sys.argv[2]).write_text("\n".join(hits) + "\n") if len(sys.argv) > 2 else None
