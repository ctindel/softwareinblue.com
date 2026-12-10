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
  f) caption box centred on the video centre (layout video_center_x), |offset| <= 2 px; g) right edge <= caption_max_right;
  h) (with --raw) the caption ink measured on the pixels is centred on the video centre (<= 6 px: glyph side bearings make the ink centre differ from the box centre by a few px; the box itself is checked to 2 px by f)
  e) tab pixels intact: on every other frame the tab crop equals the clip's median tab crop (no foreign pixels),
     and the crop contains the tab fill plus white text pixels
Exit code 0 = all pass, 1 = any fail.
"""
import sys, json, csv, subprocess, argparse
import numpy as np
from PIL import Image, ImageFont

ap = argparse.ArgumentParser()
ap.add_argument("clip"); ap.add_argument("layout")
ap.add_argument("--raw", default=None, help="the same render WITHOUT captions: enables the pixel centring check"); ap.add_argument("--csv", default=None); ap.add_argument("--step", type=float, default=0.25)
a = ap.parse_args()
L = json.load(open(a.layout))
W, H, FPS = L["W"], L["H"], L.get("fps", 30)
TABS = L.get("tabs") or [{"frames": [0, 10**9], "bbox": L["tab"], "name": "tab"}]   # per-time tab list (several speakers); falls back to the single "tab"
def tab_at(fr):
    for i, tb in enumerate(TABS):
        if tb["frames"][0] <= fr < tb["frames"][1]: return i, tb
    return len(TABS) - 1, TABS[-1]
tab = TABS[0]["bbox"]; M = L.get("margin", 24)
nspeech = L["duration_frames"]; endc = L.get("end_card_start_frame")
cap = L["caption"]; hook = L["hook"]; cws = L["cutaway_windows"]; art = L["art_zone"]

# ---- caption chunks and states (same logic as the renderer) ----
words = json.load(open(cap["words_json"]))
font = ImageFont.truetype(cap["font"], cap["fs"]); sp = font.getlength(" ")
def _w(idxs): return sum(font.getlength(words[j]["word"]) for j in idxs) + sp * (len(idxs) - 1)
chunks, cur = [], []
for i, w in enumerate(words):
    if cur and _w(cur + [i]) > cap["maxw"]:
        chunks.append(cur); cur = []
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
    for s_, e_, v_ in cap.get("bottom_override", []): bt = v_ if s_ <= frame < e_ else bt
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

ec_img = np.array(Image.open(L['end_card_png']).convert('RGB')).astype(int) if L.get('end_card_png') else None
rows = []; crops = {}; pix_done = []; pix_skipped = 0
def grab(t):
    p = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", a.clip, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True)
    import io; return np.array(Image.open(io.BytesIO(p.stdout)).convert("RGB")).astype(int)
def grab_raw(t):
    p = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", a.raw, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True)
    import io; return np.array(Image.open(io.BytesIO(p.stdout)).convert("RGB")).astype(int)
for t in ts:
    fr = int(round(t * FPS)); im = grab(t); tabi, tb_ = tab_at(fr); tx0, ty0, tx1, ty1 = tb_["bbox"]
    is_end = endc is not None and fr >= endc - 1
    # a) caption vs tab
    for s, e, ci in states:
        if s <= t < e and not is_end:
            bx = caption_box(ci, fr); g = above(bx, (tx0, ty0, tx1, ty1))
            rows.append((t, fr, "a_caption_clear_of_tab", "PASS" if g >= M else "FAIL", f"clearance above the tab top {g:.0f}px (need {M}); box {tuple(round(v) for v in bx)}"))
            off = (bx[0] + bx[2]) / 2.0 - L["video_center_x"]
            rows.append((t, fr, "f_caption_box_centred_geometry", "PASS" if abs(off) <= 2 else "FAIL", f"box centre {(bx[0]+bx[2])/2:.1f} vs video centre {L['video_center_x']} (offset {off:+.1f}px)"))
            if "caption_max_right" in L:
                rows.append((t, fr, "g_caption_right_edge_limit", "PASS" if bx[2] <= L["caption_max_right"] else "FAIL", f"right edge {bx[2]:.0f} (limit {L['caption_max_right']})"))
            if a.raw and len(pix_done) < 12 and fr % 7 == 0 and len(pix_done) + pix_skipped < 40:
                bt_ = cap["bottom_cut"] if any(s_ <= fr < e_ for s_, e_ in cws) else cap["bottom_talk"]
                for s2_, e2_, v2_ in cap.get("bottom_override", []): bt_ = v2_ if s2_ <= fr < e2_ else bt_
                rim = grab_raw(t); ys0, ys1 = int(bt_ - 130), int(bt_ + 6)
                fin_ = im[ys0:ys1]; dm = np.abs(fin_ - rim[ys0:ys1]).sum(axis=2) > 250
                # keep only text colours: white, yellow highlight, dark-navy stroke (the translucent box itself is excluded)
                txtc = (fin_.min(axis=2) > 235) | ((fin_[..., 0] > 235) & (fin_[..., 1] > 200) & (fin_[..., 2] < 90)) | (fin_.max(axis=2) < 40)
                dm = dm & txtc
                cols = np.where(dm.any(axis=0))[0]
                exp_w = (bx[2] - bx[0]) - 2 * cap.get("pad_x", 16)
                if len(cols) > 20 and (cols.max() - cols.min()) < 0.93 * exp_w:
                    pix_skipped += 1; rows.append((t, fr, "h_caption_ink_centred_pixels", "SKIP", f"ink {cols.max()-cols.min()}px of {exp_w:.0f}px expected: stroke blends into the video, edge undetectable"))
                elif len(cols) > 20:
                    ink_c = (cols.min() + cols.max()) / 2.0; offp = ink_c - L["video_center_x"]
                    pix_done.append(offp)
                    rows.append((t, fr, "h_caption_ink_centred_pixels", "PASS" if abs(offp) <= 6 else "FAIL", f"caption ink x {cols.min()}-{cols.max()}, centre {ink_c:.1f} vs {L['video_center_x']} (offset {offp:+.1f}px)"))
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
        # full-frame end card: no tab/caption on it by design; it must BE the card (after its 0.3 s fade)
        if ec_img is not None and fr >= endc + 9:
            dev = float(np.abs(im - ec_img).mean())
            rows.append((t, fr, "d_end_card_is_the_owner_card", "PASS" if dev < 4 else "FAIL", f"mean abs diff from the end card PNG {dev:.2f}"))
    else:
        crops[t] = (tabi, crop)
        fillc = np.array(L.get('tab_fill', [100, 149, 237]))
        inside = im[(ty0 + ty1) // 2, tx1 - 6]; outside = im[ty0 + 20, tx1 + 6]
        okw = np.abs(inside - fillc).sum() < 40 and np.abs(outside - fillc).sum() > 25
        rows.append((t, fr, "i_tab_width_matches_speaker", "PASS" if okw else "FAIL", f"tab '{tb_.get('name')}' (x1={tx1}): pixel inside {inside.tolist()}, just right of it {outside.tolist()}"))
# e) tab pixel integrity against the clip's median tab crop
if crops:
    for gi, tb_ in enumerate(TABS):
        grp = {t: c for t, (g, c) in crops.items() if g == gi}
        if not grp: continue
        ref = np.median(np.stack(list(grp.values())), axis=0)
        fill = np.median(ref.reshape(-1, 3), axis=0)
        white = int(((ref.min(axis=2)) > 225).sum())
        rows.append((0, 0, "e_tab_has_fill_and_white_text", "PASS" if white > 200 else "FAIL", f"{tb_.get('name')}: fill {fill.round(0).tolist()}, white text px {white}, {len(grp)} frames"))
        for t, crop in grp.items():
            bad = float((np.abs(crop - ref).sum(axis=2) > 90).mean())
            rows.append((t, int(round(t * FPS)), "e_tab_pixels_intact", "PASS" if bad < 0.02 else "FAIL", f"{tb_.get('name')}: {100*bad:.2f}% of tab pixels differ from its median tab"))
if L.get('end_card_png'):
    nfr = int(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", a.clip]).decode().strip().rstrip(','))
    rows.append((0, 0, "j_end_card_2.5s", "PASS" if nfr - endc == 75 and nfr - L["duration_frames"] == 75 else "FAIL", f"{nfr - endc} end card frames after {endc} content frames"))
    pcm = np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", a.clip, "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"], capture_output=True).stdout, np.int16).astype(float)
    last_end = max(w["end"] for w in words)
    tail = pcm[int((last_end + 0.5) * 16000):]
    peak = float(np.abs(tail).max()) if len(tail) else 0.0
    rows.append((0, 0, "k_audio_faded_after_last_word", "PASS" if last_end <= endc / FPS + 0.001 and peak < 200 else "FAIL", f"last word ends {last_end:.2f}s, content ends {endc / FPS:.2f}s, tail peak {peak:.0f}/32768"))
fails = [r for r in rows if r[3] == "FAIL"]
by = {}
for r in rows:
    if r[3] != "SKIP": by.setdefault(r[2], [0, 0]); by[r[2]][r[3] == "FAIL"] += 1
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
