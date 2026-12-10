#!/usr/bin/env python3
"""QA: nothing may overlap or cover the speaker-name tab in a rendered SIB clip.

usage: python3 qa_name_overlap.py CLIP.mp4 LAYOUT.json [--csv out.csv] [--step 0.25]

LAYOUT.json (all pixel numbers in the clip's own resolution):
  fmt, W, H, fps, duration_frames (speech + hold, before an end card), end_card_start_frame (null if none),
  tab [x0,y0,x1,y1]                    the name tab box (flush with the video's bottom-left corner)
  margin                               minimum clear gap between the tab and any overlay (px)
  caption {cx, bottom_talk, bottom_cut, maxw, fs, font, pad_x, pad_y, words_json}   caption box geometry (same as post2.py)
  hook {bbox [x0,y0,x1,y1], frames [first,last]}
  cutaway_windows [[start,end],...]    frames
  art_zone [x0,y0,x1,y1]               area reserved for cutaway art and words

Checks, per sampled frame (every --step seconds plus every caption start and cutaway start/end):
  a) caption box (recomputed from the words json) lies entirely ABOVE the tab top edge by `margin` px, across the full width
  b) hook card keeps `margin` px clear of the tab while it is up
  c) the cutaway art zone keeps `margin` px clear of the tab
  d) end-card elements (layout end_card_boxes) lie above the tab top by `margin`, so even a tab drawn there could not collide
  e) tab pixels intact: on every other frame the tab crop equals the clip's median tab crop (no foreign pixels),
     and the crop contains the tab fill plus white text pixels
Exit code 0 = all pass, 1 = any fail.
"""
import sys, json, csv, subprocess, argparse
import numpy as np
from PIL import Image, ImageFont

ap = argparse.ArgumentParser()
ap.add_argument("clip"); ap.add_argument("layout")
ap.add_argument("--csv", default=None); ap.add_argument("--step", type=float, default=0.25)
a = ap.parse_args()
L = json.load(open(a.layout))
W, H, FPS = L["W"], L["H"], L.get("fps", 30)
tab = L["tab"]; M = L.get("margin", 24)
nspeech = L["duration_frames"]; endc = L.get("end_card_start_frame")
cap = L["caption"]; hook = L["hook"]; cws = L["cutaway_windows"]; art = L["art_zone"]

# ---- caption chunks and states (same logic as the renderer) ----
words = json.load(open(cap["words_json"]))
chunks, cur = [], []
for i, w in enumerate(words):
    cur.append(i); nxt = words[i + 1] if i + 1 < len(words) else None
    pause = (nxt["start"] - w["end"]) if nxt else 9
    if len(cur) >= 3 or w["word"][-1] in ".,?!" or pause > 0.35:
        chunks.append(cur); cur = []
if cur: chunks.append(cur)
states = []
for ci, ch in enumerate(chunks):
    nxt_start = words[chunks[ci + 1][0]]["start"] if ci + 1 < len(chunks) else 99
    for k, wi in enumerate(ch):
        t0 = words[wi]["start"]
        t1 = words[ch[k + 1]]["start"] if k + 1 < len(ch) else min(words[wi]["end"] + 0.25, nxt_start)
        states.append((t0, max(t1, t0 + 0.08), ci))
font = ImageFont.truetype(cap["font"], cap["fs"]); sp = font.getlength(" ")
def caption_box(ci, frame):
    parts = [words[j]["word"] for j in chunks[ci]]
    lines, cl, cw = [], [], 0
    for p in parts:
        w_ = font.getlength(p)
        if cl and cw + sp + w_ > cap["maxw"]: lines.append(cl); cl, cw = [], 0
        cl.append(w_); cw += (sp if cw else 0) + w_
    lines.append(cl)
    wd = max(sum(l) + sp * (len(l) - 1) for l in lines)
    lh = int(cap["fs"] * 1.35); bh = lh * len(lines) + 24
    bt = cap["bottom_cut"] if any(s <= frame < e for s, e in cws) else cap["bottom_talk"]
    y0 = bt - bh
    top = y0 + 12 + (lh - cap["fs"] * 1.15) / 2 - cap.get("pad_y", 10)
    bot = y0 + 12 + lh * len(lines) - (lh - cap["fs"] * 1.15) / 2 + cap.get("pad_y", 10)
    half = wd / 2 + cap.get("pad_x", 16)
    return (cap["cx"] - half, top, cap["cx"] + half, bot)
def above(box, tabbox):
    """vertical clearance of `box` above the tab top edge (the whole width of the frame counts: a box beside the tab but on its level fails)"""
    return tabbox[1] - box[3]
def gap(a_, b_):
    """clear distance between two boxes (negative = overlap depth)"""
    dx = max(b_[0] - a_[2], a_[0] - b_[2]); dy = max(b_[1] - a_[3], a_[1] - b_[3])
    return max(dx, dy) if (dx > 0 or dy > 0) else -min(a_[2] - b_[0], b_[2] - a_[0], a_[3] - b_[1], b_[3] - a_[1])

# ---- sample times ----
dur = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", a.clip]).decode())
ts = set(round(t, 3) for t in np.arange(0, dur - 0.05, a.step))
for t0, t1, ci in states: ts.add(round(t0 + 0.02, 3))
for s, e in cws: ts.update([round(s / FPS + 0.01, 3), round((e - 1) / FPS, 3)])
ts = sorted(t for t in ts if t < dur - 0.02)

rows = []; crops = {}
def grab(t):
    p = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", a.clip, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True)
    import io; return np.array(Image.open(io.BytesIO(p.stdout)).convert("RGB")).astype(int)
tx0, ty0, tx1, ty1 = tab
for t in ts:
    fr = int(round(t * FPS)); im = grab(t)
    is_end = endc is not None and fr >= endc
    # a) caption vs tab
    for s, e, ci in states:
        if s <= t < e and not is_end:
            bx = caption_box(ci, fr); g = above(bx, (tx0, ty0, tx1, ty1))
            rows.append((t, fr, "a_caption_clear_of_tab", "PASS" if g >= M else "FAIL", f"clearance above the tab top {g:.0f}px (need {M}); box {tuple(round(v) for v in bx)}"))
            break
    # b) hook card vs tab
    if hook["frames"][0] <= fr <= hook["frames"][1]:
        g = above(tuple(hook["bbox"]), (tx0, ty0, tx1, ty1))
        rows.append((t, fr, "b_hook_clear_of_tab", "PASS" if g >= M else "FAIL", f"clearance above the tab top {g:.0f}px"))
    # c) art zone vs tab, while a cutaway is up
    if any(s <= fr < e for s, e in cws):
        g = above(tuple(art), (tx0, ty0, tx1, ty1))
        rows.append((t, fr, "c_art_zone_clear_of_tab", "PASS" if g >= M else "FAIL", f"clearance above the tab top {g:.0f}px"))
    crop = im[ty0:ty1, tx0:tx1]
    if is_end:
        # the tab is gone on an end card; check the end-card elements would still clear the (worst-case) tab, so a tab can never collide with them
        worst = min(above(tuple(bx_), (tx0, ty0, tx1, ty1)) for bx_ in L.get("end_card_boxes", [])) if L.get("end_card_boxes") else None
        if worst is not None:
            rows.append((t, fr, "d_end_card_clear_of_tab", "PASS" if worst >= M else "FAIL", f"lowest end-card element clears the tab top by {worst:.0f}px (need {M})"))
    else:
        crops[t] = crop
# e) tab pixel integrity against the clip's median tab crop
if crops:
    stack = np.stack(list(crops.values())); ref = np.median(stack, axis=0)
    fill = np.median(ref.reshape(-1, 3), axis=0)
    white = int(((ref.min(axis=2)) > 225).sum())
    ok_ref = white > 200
    rows.append((0, 0, "e_tab_has_fill_and_white_text", "PASS" if ok_ref else "FAIL", f"fill {fill.round(0).tolist()}, white text px {white}"))
    for t, crop in crops.items():
        bad = float((np.abs(crop - ref).sum(axis=2) > 90).mean())
        rows.append((t, int(round(t * FPS)), "e_tab_pixels_intact", "PASS" if bad < 0.02 else "FAIL", f"{100*bad:.2f}% of tab pixels differ from the median tab"))
fails = [r for r in rows if r[3] == "FAIL"]
by = {}
for r in rows: by.setdefault(r[2], [0, 0]); by[r[2]][r[3] == "FAIL"] += 1
print(f"{a.clip}: {len(ts)} frames sampled")
for k in sorted(by): print(f"  {k:34s} pass {by[k][0]:4d}  fail {by[k][1]:3d}")
if fails:
    print("FAILURES (first 25):")
    for r in fails[:25]: print(f"  t={r[0]:.2f}s frame {r[1]} {r[2]}: {r[4]}")
else:
    print("ALL PASS")
if a.csv:
    with open(a.csv, "w", newline="") as f:
        w = csv.writer(f); w.writerow(["t_s", "frame", "check", "result", "detail"]); w.writerows(rows)
sys.exit(1 if fails else 0)
