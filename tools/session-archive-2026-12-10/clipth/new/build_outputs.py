"""upload_map.json, quotes.csv, live|new side-by-side sheets for old uploads, contact sheets for new clips,
and automatic difference flags (live thumbnail aspect vs video orientation, photo vs committed render,
highlight typos)."""
import csv
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

REPO = Path("/Users/ctindel/src/softwareinblue.com")
BASE = Path("/private/tmp/claude-501/s/030431507006/scratchpad/clipth")
NEW = BASE / "new"
rows = json.loads((BASE / "rows.json").read_text())
orient = json.loads((NEW / "orientation.json").read_text())
old_items = {(i["ep"], i["clip"], i["video_id"]): i for i in json.loads((NEW / "old_items_all.json").read_text())}
FN = {"horizontal": "thumbnail-youtube-1920x1080-blue.png", "vertical": "short-tiktok-1080x1920-blue.png"}
FONT = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 16)

new_q = {}
for ep in (41, 42):
    for q in json.loads((NEW / f"quotes_{ep}.json").read_text()):
        new_q[(ep, q["clip"])] = (q["quote"], q["highlight"], "transcript (verbatim, full-episode audio from Drive)", True)
new_q[(40, 8)] = ("Stop telling customers what to do", "Stop telling", "metadata YAML clips[].overlay_text @94af690", False)
new_q[(40, 10)] = ("$2.5M and six people is enough", "$2.5M", "metadata YAML clips[].overlay_text @94af690", False)


def live_aspect(vid):
    """'vertical' when the live hqdefault frame is pillarboxed (black side columns), else 'horizontal'."""
    a = np.asarray(Image.open(BASE / f"{vid}.jpg").convert("L")).astype(int)
    h, w = a.shape
    side = np.concatenate([a[:, : w // 8], a[:, -w // 8:]], axis=1)
    return "vertical" if side.mean() < 12 else "horizontal"


def photo_differs(ep, clip, path):
    """Compare the photo panel (right 42%) of the new 16:9 render with the committed Clip render."""
    ref = REPO / f"hugosite/static/img/episode/Episode{ep:02d}/Clip{clip}/d2/thumbnail-youtube-1920x1080-blue.png"
    if not ref.exists():
        return None
    a = np.asarray(Image.open(path).convert("RGB")).astype(int)[:, 1120:]
    b = np.asarray(Image.open(ref).convert("RGB")).astype(int)[:, 1120:]
    return bool((np.abs(a - b).sum(2) > 30).mean() > 0.01)


umap, flags = [], []
for (ep, clip), vid, title, tab, dur in rows:
    if ep == 999:
        continue
    o = orient[vid]
    ori = o["orientation"]
    is_new = ep > 40 or (ep == 40 and clip in (8, 10))
    root = NEW / ("render" if is_new else "old")
    f = root / f"Episode{ep:02d}" / f"Clip{clip}" / "d2" / FN[ori]
    assert f.exists(), f
    e = {"video_id": vid, "ep": ep, "clip": clip, "tab": tab, "orientation": ori,
         "width": o["width"], "height": o["height"], "file": str(f), "set": "new" if is_new else "old"}
    if is_new:
        q, hl, src, appr = new_q[(ep, clip)]
        e.update(quote=q, highlight=hl, source=src, needs_approval=appr)
    else:
        it = old_items[(ep, clip, vid)]
        e.update(quote=it["quote"], highlight=it["highlight"], source=it["source"], needs_approval=False)
        la = live_aspect(vid)
        e["live_thumbnail_aspect"] = la
        if la != ori:
            flags.append(f"{ep}.{clip} {vid}: LAYOUT live thumbnail is {la} but the video is {ori}; new render is {ori}")
        if not it["highlight_matches"]:
            flags.append(f"{ep}.{clip} {vid}: HIGHLIGHT sheet highlight {it['highlight']!r} is not in the quote; "
                         "live and new both render without a highlight box")
        pd = photo_differs(ep, clip, root / f"Episode{ep:02d}" / f"Clip{clip}" / "d2" / FN["horizontal"])
        if pd:
            flags.append(f"{ep}.{clip}: PHOTO new 16:9 photo panel differs from the committed render")
        if pd is None:
            flags.append(f"{ep}.{clip}: no committed render to compare the photo against")
    umap.append(e)

(NEW / "upload_map.json").write_text(json.dumps(umap, indent=1))
(NEW / "flags.txt").write_text("\n".join(sorted(set(flags))) + "\n")

# quotes.csv: one row per clip (Ep40.8/40.10, 41, 42) needing a new thumbnail
with open(NEW / "quotes.csv", "w", newline="") as fh:
    w = csv.writer(fh)
    w.writerow(["ep", "clip", "quote", "highlight", "source", "needs_approval"])
    for (ep, clip), (q, hl, src, appr) in sorted(new_q.items()):
        w.writerow([ep, clip, q, hl, src, "NEEDS OWNER APPROVAL" if appr else "no"])


def label(d, xy, text, width):
    words, line, y = text.split(), "", xy[1]
    for wd in words:
        t = f"{line} {wd}".strip()
        if d.textlength(t, font=FONT) > width and line:
            d.text((xy[0], y), line, font=FONT, fill="black")
            y += 19
            line = wd
        else:
            line = t
    d.text((xy[0], y), line, font=FONT, fill="black")


def fit(im, box):
    im = im.convert("RGB")
    im.thumbnail(box, Image.LANCZOS)
    return im


# Old: live | new pairs, 12 pairs per sheet (3 columns x 4 rows)
old = [e for e in umap if e["set"] == "old"]
PW, PH, LH = 300, 225, 62
per, cols = 12, 3
for page in range((len(old) + per - 1) // per):
    chunk = old[page * per:(page + 1) * per]
    rws = (len(chunk) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * (2 * PW + 40) + 20, rws * (PH + LH + 20) + 20), "white")
    d = ImageDraw.Draw(sheet)
    for i, e in enumerate(chunk):
        x = 20 + (i % cols) * (2 * PW + 40)
        y = 20 + (i // cols) * (PH + LH + 20)
        live = fit(Image.open(BASE / f"{e['video_id']}.jpg"), (PW, PH))
        new = fit(Image.open(e["file"]), (PW, PH))
        sheet.paste(live, (x, y))
        sheet.paste(new, (x + PW + 6, y))
        label(d, (x, y + PH + 3), f"{e['ep']}.{e['clip']} {e['quote']}  [live | new, {e['video_id']}, {e['orientation']}]",
              2 * PW)
    sheet.save(NEW / f"review_old_live_vs_new_{page + 1:02d}.png")

# New clips: one sheet per episode with both formats per clip
for grp, sel in (("ep40_8_10", [(40, 8), (40, 10)]), ("ep41", [(41, c) for c in range(1, 14)]),
                 ("ep42", [(42, c) for c in range(1, 21)])):
    TW, TH, VW, LH2, cols = 400, 225, 127, 82, 3
    rws = (len(sel) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * (TW + VW + 40) + 20, rws * (TH + LH2 + 20) + 20), "white")
    d = ImageDraw.Draw(sheet)
    for i, (ep, clip) in enumerate(sel):
        x = 20 + (i % cols) * (TW + VW + 40)
        y = 20 + (i // cols) * (TH + LH2 + 20)
        dd = NEW / "render" / f"Episode{ep:02d}" / f"Clip{clip}" / "d2"
        sheet.paste(fit(Image.open(dd / FN["horizontal"]), (TW, TH)), (x, y))
        sheet.paste(fit(Image.open(dd / FN["vertical"]), (VW, TH)), (x + TW + 6, y))
        q, hl, src, appr = new_q[(ep, clip)]
        label(d, (x, y + TH + 3), f"{ep}.{clip} {q}  [highlight: {hl}]" + (" NEEDS OWNER APPROVAL" if appr else ""),
              TW + VW)
    sheet.save(NEW / f"review_{grp}.png")

print(len(umap), "uploads mapped;", len(old), "old;", len(umap) - len(old), "new")
print(open(NEW / "flags.txt").read())
