#!/usr/bin/env python3
"""QA: nothing may overlap or cover the speaker-name tab in a rendered SIB clip.

usage: python3 -I qa_name_overlap.py CLIP.mp4 LAYOUT.json [--csv out.csv] [--step 0.25]

Exit codes: 0 = every expected check ran and passed; 1 = at least one QA check FAILED;
            2 = operational error (bad layout or arguments, ffmpeg or ffprobe failure, frame size not W x H)
                or an expected check produced no rows (printed as SKIPPED). A check that did not run is never a pass.

What is measured where: checks a to d compute geometry from LAYOUT.json (and the words json for caption boxes);
they verify the layout the renderer was told to use, not pixels of the render. Check e measures the rendered frames.
Keep the layout in step with the real build (re-measure the boxes on a frame grab) and verify cutaway words in Fusion
by frame grabs: this script only knows the art zone.

LAYOUT.json (pixel numbers in the clip's own resolution):
  fmt, W, H, fps, duration_frames (speech + hold, before the end card), end_card_start_frame (required),
  end_card_image                      the end card PNG for this ratio
  tab [x0,y0,x1,y1]                    the name tab box (flush with the video's bottom-left corner)
  tab_segments (optional)              [[first_frame, last_frame, [x0,y0,x1,y1]], ...] when the box changes with the active speaker
  margin                               minimum clear gap between the tab and any overlay (px)
  caption {cx, bottom_talk, bottom_cut, maxw, fs, font, pad_x, pad_y, words_json}   text-block geometry used by the renderer
                                       (the backdrop box bottom is slightly above bottom_talk / bottom_cut)
  hook {bbox [x0,y0,x1,y1], frames [first,last]}
  cutaway_windows [[start,end],...]    frames
  art_zone [x0,y0,x1,y1]               area reserved for cutaway art and words

Checks, per sampled frame (every --step seconds, every caption start, every cutaway start and end, the last frame):
  a) caption box (recomputed from the words json) lies entirely ABOVE the tab top edge by `margin` px, across the full width
  b) hook card keeps `margin` px clear of the tab while it is up
  c) the cutaway art zone keeps `margin` px clear of the tab while a cutaway is up
  d) the clip ends on the full-frame end card: the layout has end_card_start_frame, the clip runs 2.5 s (+/- 0.1 s) past it,
     every sampled frame after the 0.3 s fade in matches end_card_image (overall and in each block of an 8x8 grid, so a
     name tab left on the card fails), and the frame 0.05 s into the card does not yet equal it (a hard cut fails; known blind spot: a dark last scene fading into a dark card is within 8 of the card already, so it false-fails: judge it by eye). The
     card image must be exactly W x H. The audio fade after the last word is not checked here: listen to it
  e) tab pixels intact (measured on the render): at most 4% of tab pixels off the fill-to-white blend line (so a foreign
     color, halo or wrong fill fails), at least 65% of the pixels are the tab fill (100,149,237) itself, and between 1% and 30%
     are near white (the name; a white or light card over the tab fails). It does not depend on the name, so a speaker change
     does not fail it. Known blind spot: the tolerances must absorb anti-aliasing and chroma subsampling in real renders, so a
     foreign patch under 4% of the tab, a thin halo, or a light card over up to about a fifth of the tab can still pass.
"""
import sys, os, io, json, csv, subprocess, argparse
import numpy as np
from PIL import Image, ImageFont

FILL = np.array([100, 149, 237], dtype=np.float32)
WHITE = np.array([255, 255, 255], dtype=np.float32)
TOL = 60.0          # RGB distance allowed from the fill-white blend line (encoder noise, chroma subsampling)
FOREIGN_MAX = 0.04  # share of tab pixels allowed off that line
TEXT_MIN = 0.01     # share of tab pixels that must be near white (the name)
WHITE_MAX = 0.30    # share of tab pixels that may be near white: a white card over the tab is not a name
FILL_MIN = 0.65     # share of tab pixels that must be the tab fill itself (within FILL_TOL of it)
FILL_TOL = 30.0
CARD_SECONDS = 2.5
CARD_FADE = 0.3
CARD_TOL = 8.0      # mean absolute RGB difference allowed between a card frame and the card image (encoder noise)
CARD_BLOCK_TOL = 24.0  # the same, per block of an 8x8 grid: a name tab or other patch left on the card moves one block far more than the mean
CARD_PROBE = 0.05   # s into the card: a real 0.3 s fade is still far from the card here, a hard cut already equals it


def die(msg):
    print("ERROR: " + msg, file=sys.stderr)
    sys.exit(2)


def _unexpected(etype, value, tb):
    """any uncaught exception is an operational error (exit 2), never exit 1, which is reserved for a failed QA check"""
    print("ERROR: unexpected %s: %s" % (etype.__name__, value), file=sys.stderr)
    os._exit(2)


sys.excepthook = _unexpected


ap = argparse.ArgumentParser()
ap.add_argument("clip"); ap.add_argument("layout")
ap.add_argument("--csv", default=None); ap.add_argument("--step", type=float, default=0.25)
a = ap.parse_args()
if not (a.step > 0):
    die("--step must be greater than 0")
if not os.path.isfile(a.clip):
    die("clip not found: " + a.clip)
try:
    with open(a.layout) as f:
        L = json.load(f)
except (OSError, ValueError) as e:
    die("cannot read layout %s: %s" % (a.layout, e))


def need(d, key, where="layout"):
    if not isinstance(d, dict) or key not in d:
        die("missing key '%s' in %s" % (key, where))
    return d[key]


W, H = need(L, "W"), need(L, "H")
FPS = L.get("fps", 30)
tab = need(L, "tab"); M = L.get("margin", 24)
endc = L.get("end_card_start_frame")
card = None
if endc is not None:
    try:
        card_im = Image.open(need(L, "end_card_image")).convert("RGB")
    except (OSError, ValueError) as e:
        die("cannot load end_card_image: %s" % e)
    if card_im.size != (need(L, "W"), need(L, "H")):
        die("end_card_image is %dx%d but the layout says %dx%d (wrong ratio card?)" % (card_im.size[0], card_im.size[1], L["W"], L["H"]))
    card = np.array(card_im, dtype=np.float32)
cap = need(L, "caption")
for k in ("font", "words_json", "cx", "bottom_talk", "bottom_cut", "maxw", "fs"):
    need(cap, k, "layout.caption")
hook = need(L, "hook"); need(hook, "bbox", "layout.hook"); need(hook, "frames", "layout.hook")
cws = need(L, "cutaway_windows"); art = need(L, "art_zone")
segs = L.get("tab_segments") or [[0, 10 ** 9, tab]]
if not (FPS > 0):
    die("fps must be greater than 0")
for _box in [tab] + [s[2] for s in segs]:
    if len(_box) != 4 or not (0 <= _box[0] < _box[2] <= W and 0 <= _box[1] < _box[3] <= H):
        die("tab box %s is empty or outside the %dx%d frame" % (_box, W, H))


def tab_at(fr):
    for s, e, box in segs:
        if s <= fr <= e:
            return box
    return tab


# ---- caption chunks and states (same logic as the renderer) ----
try:
    with open(cap["words_json"]) as f:
        words = [w for w in json.load(f) if w.get("word")]
    font = ImageFont.truetype(cap["font"], cap["fs"])
except (OSError, ValueError) as e:
    die("cannot load words_json or font (replace the template paths): %s" % e)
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
sp = font.getlength(" ")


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
    """vertical clearance of `box` above the tab top edge (the whole width counts: a box beside the tab but on its level fails)"""
    return tabbox[1] - box[3]


# ---- sample times ----
try:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", a.clip],
                         capture_output=True, text=True)
    dur = float(out.stdout.strip())
except (OSError, ValueError):
    die("ffprobe could not read the duration of %s (is ffprobe installed and the file a video?)" % a.clip)
if out.returncode != 0 or not dur > 0:
    die("ffprobe failed on %s: %s" % (a.clip, out.stderr.strip()[:200]))
ts = set(round(float(t), 3) for t in np.arange(0, dur - 0.05, a.step))
for t0, t1, ci in states: ts.add(round(t0 + 0.02, 3))
for s, e in cws: ts.update([round(s / FPS + 0.01, 3), round((e - 1) / FPS, 3)])
ts.add(round(max(dur - 0.1, 0), 3))
if endc is not None:
    ts.add(round(endc / FPS + CARD_FADE + 0.05, 3))
    PROBE_T = round(endc / FPS + CARD_PROBE, 3)
    ts.add(PROBE_T)
ts = sorted(t for t in ts if 0 <= t < dur - 0.02)
if not ts:
    die("no frames to sample (clip %.3f s)" % dur)


def grab(t):
    p = subprocess.run(["ffmpeg", "-v", "error", "-ss", "%.3f" % t, "-i", a.clip, "-frames:v", "1",
                        "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True)
    if p.returncode != 0 or not p.stdout:
        die("ffmpeg could not decode a frame at %.3f s: %s" % (t, p.stderr.decode(errors="replace").strip()[:200]))
    im = np.array(Image.open(io.BytesIO(p.stdout)).convert("RGB"))
    if im.shape[0] != H or im.shape[1] != W:
        die("frame is %dx%d but the layout says %dx%d (wrong layout for this clip?)" % (im.shape[1], im.shape[0], W, H))
    return im


def tab_pixels(crop):
    """(share off the fill-white blend line, share near white, share that is the fill) for a tab crop (uint8 HxWx3)"""
    d = crop.astype(np.float32) - FILL
    v = WHITE - FILL
    tt = np.clip((d @ v) / float(v @ v), 0.0, 1.0)
    dist = np.linalg.norm(d - tt[..., None] * v, axis=2)
    near_fill = np.linalg.norm(d, axis=2) <= FILL_TOL
    return float((dist > TOL).mean()), float(((tt > 0.85) & (dist <= TOL)).mean()), float(near_fill.mean())


rows = []
if endc is None:
    rows.append((0, 0, "d_end_card", "FAIL", "layout has no end_card_start_frame: every clip must end on the %.1f s end card" % CARD_SECONDS))
else:
    shown = dur - endc / FPS
    rows.append((0, endc, "d_end_card", "PASS" if abs(shown - CARD_SECONDS) <= 0.1 else "FAIL", "end card lasts %.2f s (need %.1f)" % (shown, CARD_SECONDS)))
for t in ts:
    fr = int(round(t * FPS)); im = grab(t)
    tb = tab_at(fr); tx0, ty0, tx1, ty1 = tb
    is_end = endc is not None and fr >= endc
    # a) caption vs tab
    for s, e, ci in states:
        if s <= t < e and not is_end:
            bx = caption_box(ci, fr); g = above(bx, tb)
            rows.append((t, fr, "a_caption_clear_of_tab", "PASS" if g >= M else "FAIL", "clearance above the tab top %.0fpx (need %d); box %s" % (g, M, tuple(round(v) for v in bx))))
            break
    # b) hook card vs tab
    if hook["frames"][0] <= fr <= hook["frames"][1]:
        g = above(tuple(hook["bbox"]), tb)
        rows.append((t, fr, "b_hook_clear_of_tab", "PASS" if g >= M else "FAIL", "clearance above the tab top %.0fpx" % g))
    # c) art zone vs tab, while a cutaway is up
    if any(s <= fr < e for s, e in cws):
        g = above(tuple(art), tb)
        rows.append((t, fr, "c_art_zone_clear_of_tab", "PASS" if g >= M else "FAIL", "clearance above the tab top %.0fpx" % g))
    if is_end:
        ad = np.abs(im.astype(np.float32) - card)
        diff = float(ad.mean())
        if t >= endc / FPS + CARD_FADE:
            blk = float(max(b.mean() for r_ in np.array_split(ad, 8, axis=0) for b in np.array_split(r_, 8, axis=1)))
            rows.append((t, fr, "d_end_card", "PASS" if diff <= CARD_TOL and blk <= CARD_BLOCK_TOL else "FAIL",
                         "frame differs from the end card by %.1f (max %.0f), worst block %.1f (max %.0f)" % (diff, CARD_TOL, blk, CARD_BLOCK_TOL)))
        elif t == PROBE_T:
            rows.append((t, fr, "d_end_card_fade", "PASS" if diff > CARD_TOL else "FAIL",
                         "%.2f s into the card the frame differs from it by %.1f (need more than %.0f: the 0.3 s fade in is missing if it already equals the card)" % (CARD_PROBE, diff, CARD_TOL)))
    else:
        # e) tab pixels, measured on the render
        foreign, white, fill = tab_pixels(im[ty0:ty1, tx0:tx1])
        ok = foreign <= FOREIGN_MAX and TEXT_MIN <= white <= WHITE_MAX and fill >= FILL_MIN
        rows.append((t, fr, "e_tab_pixels_intact", "PASS" if ok else "FAIL",
                     "%.2f%% not fill/white/blend (max %.0f%%); %.2f%% near white (%.0f%% to %.0f%%); %.1f%% fill (min %.0f%%)" % (100 * foreign, 100 * FOREIGN_MAX, 100 * white, 100 * TEXT_MIN, 100 * WHITE_MAX, 100 * fill, 100 * FILL_MIN)))

expected = {"a_caption_clear_of_tab": True, "b_hook_clear_of_tab": True,
            "c_art_zone_clear_of_tab": bool(cws), "d_end_card": True, "d_end_card_fade": endc is not None,
            "e_tab_pixels_intact": True}
by = {}
for r in rows:
    by.setdefault(r[2], [0, 0]); by[r[2]][r[3] == "FAIL"] += 1
skipped = [k for k, need_ in expected.items() if need_ and k not in by]
fails = [r for r in rows if r[3] == "FAIL"]
print("%s: %d frames sampled" % (a.clip, len(ts)))
for k in sorted(by): print("  %-34s pass %4d  fail %3d" % (k, by[k][0], by[k][1]))
for k in skipped: print("  SKIPPED: %s produced no rows (empty words, hook frames outside the clip, or no cutaway frame sampled)" % k)
if fails:
    print("FAILURES (first 25):")
    for r in fails[:25]: print("  t=%.2fs frame %d %s: %s" % (r[0], r[1], r[2], r[4]))
elif skipped:
    print("NOT A PASS: %d expected check(s) did not run" % len(skipped))
else:
    print("ALL PASS")
if a.csv:
    with open(a.csv, "w", newline="") as f:
        w = csv.writer(f); w.writerow(["t_s", "frame", "check", "result", "detail"]); w.writerows(rows)
sys.exit(1 if fails else (2 if skipped else 0))
