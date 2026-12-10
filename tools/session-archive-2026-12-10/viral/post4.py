# usage: python3 post2.py V|H raw.mov out.mp4
# Captions inside the video rectangle (lower third); V and H both end with 2.5 s of the owner's full-frame end card
# (0.3 s cross-fade from the last content frame); audio fades out 0.15 s after the last word, then silence.
import sys, json, subprocess, numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter
FMT, SRC, OUT = sys.argv[1:4]
ALPHA = float(sys.argv[4]) if len(sys.argv) > 4 else 0.65
D = "/private/tmp/claude-501/s/030431507006/scratchpad/viral/clipG/"
W, H = (1080, 1920) if FMT == 'V' else (1920, 1080)
if FMT == 'V':
    CX, BOTTOM, MAXW, FS = 540, 1070, 664, 64      # centred on the video (x 540); box <= 696 px wide so its right edge stays <= 888 (right 192 px clear)
else:
    CX, BOTTOM, MAXW, FS = 960, 827, 640, 50       # 48 px inside the video rectangle (bottom 975); x clear of the tab (tab right edge 613)
STROKE = 5
FONT = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Black.ttf", FS)
FPS = 30
CARD = 75; CARDFADE = 9   # 2.5 s end card, 0.3 s fade in
ENDCARD = '/Users/ctindel/Documents/Business/Software_in_Blue/IntroOutroTransitions/' + ('SIB_EndCard_9x16_1080x1920.png' if FMT == 'V' else 'SIB_EndCard_16x9_1920x1080.png')
import os
WORDS = os.environ.get("CAP_WORDS", D + "fa_words.json"); AUDIO = os.environ.get("CAP_AUDIO", D + f"audio_{FMT}.wav")
words = json.load(open(WORDS))
def _w(idxs): return sum(FONT.getlength(words[j]['word']) for j in idxs) + FONT.getlength(" ") * (len(idxs) - 1)
chunks, cur = [], []
for i, w in enumerate(words):
    if cur and _w(cur + [i]) > MAXW:      # never wrap: break the chunk instead (1-3 words, one line)
        chunks.append(cur); cur = []
    cur.append(i)
    nxt = words[i + 1] if i + 1 < len(words) else None
    pause = (nxt['start'] - w['end']) if nxt else 9
    if len(cur) >= 3 or w['word'][-1] in ".,?!" or pause > 0.35:
        chunks.append(cur); cur = []
if cur: chunks.append(cur)
states = []
for ci, ch in enumerate(chunks):
    nxt_start = words[chunks[ci + 1][0]]['start'] if ci + 1 < len(chunks) else 99
    for k, wi in enumerate(ch):
        t0 = words[wi]['start']
        t1 = words[ch[k + 1]]['start'] if k + 1 < len(ch) else min(words[wi]['end'] + 0.25, nxt_start)
        states.append((t0, max(t1, t0 + 0.08), ci, wi))
def render(ch, active):
    parts = [words[j]['word'] for j in ch]
    sp = FONT.getlength(" ")
    wd = [FONT.getlength(p) for p in parts]
    lines, cl, cw = [], [], 0
    for p, w_, j in zip(parts, wd, ch):
        if cl and cw + sp + w_ > MAXW:
            lines.append(cl); cl, cw = [], 0
        cl.append((p, w_, j)); cw += (sp if cw else 0) + w_
    lines.append(cl)
    lh = int(FS * 1.35); bh = lh * len(lines) + 24
    layer = Image.new("RGBA", (W, bh), (0, 0, 0, 0)); shadow = Image.new("RGBA", (W, bh), (0, 0, 0, 0))
    d, sd = ImageDraw.Draw(layer), ImageDraw.Draw(shadow)
    widths = [sum(w_ for _, w_, _ in ln) + sp * (len(ln) - 1) for ln in lines]
    bw2 = max(widths) / 2 + 16
    top = 12 + (lh - FS * 1.15) / 2 - 10; bot = 12 + lh * len(lines) - (lh - FS * 1.15) / 2 + 10
    d.rounded_rectangle((CX - bw2, top, CX + bw2, bot), radius=14, fill=(30, 30, 30, int(255 * ALPHA)))
    for li, ln in enumerate(lines):
        tot = sum(w_ for _, w_, _ in ln) + sp * (len(ln) - 1)
        x = CX - tot / 2; y = 12 + lh * li + lh / 2
        for p, w_, j in ln:
            fill = (255, 226, 20, 255) if j == active else (255, 255, 255, 255)
            sd.text((x + 3, y + 4), p, font=FONT, anchor="lm", fill=(0, 0, 0, 160), stroke_width=STROKE + 1, stroke_fill=(0, 0, 0, 160))
            d.text((x, y), p, font=FONT, anchor="lm", fill=fill, stroke_width=STROKE, stroke_fill=(12, 20, 48, 255))
            x += w_ + sp
    shadow = shadow.filter(ImageFilter.GaussianBlur(3)); shadow.alpha_composite(layer)
    return np.array(shadow), bh
def end_card():
    im = Image.open(ENDCARD).convert("RGB"); assert im.size == (W, H), im.size
    return np.array(im)
CUTW = json.loads(os.environ['CAP_CUTW']) if 'CAP_CUTW' in os.environ else [(316,388),(643,727),(808,886),(1003,1075),(1240,1330),(1435,1495)]
BOTTOM_CUT = 1230 if FMT == 'V' else BOTTOM
cache = {}
nraw = int(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", SRC]).decode().strip().rstrip(','))
last_end = max(w['end'] for w in words); total = (nraw + CARD) / FPS
assert last_end <= nraw / FPS + 0.001, ("last word ends after the content", last_end, nraw / FPS)
fade_at = last_end + 0.15
AF = f"afade=t=out:st={fade_at:.3f}:d=0.3,apad=whole_dur={total:.3f},atrim=0:{total:.3f}"
dec = subprocess.Popen(["ffmpeg", "-v", "error", "-i", SRC, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                        "-i", AUDIO, "-map", "0:v", "-map", "1:a", "-af", AF, "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-pix_fmt", "yuv420p",
                        "-r", str(FPS), "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", OUT], stdin=subprocess.PIPE)
n = 0; fsz = W * H * 3; last = None; stats = {}
while True:
    buf = dec.stdout.read(fsz)
    if len(buf) < fsz: break
    t = n / FPS
    fr = np.frombuffer(buf, np.uint8).reshape(H, W, 3).copy()
    st = [s for s in states if s[0] <= t < s[1]]
    if st:
        s = st[-1]; key = (s[2], s[3])
        if key not in cache: cache[key] = render(chunks[s[2]], s[3])
        arr, bh = cache[key]
        bt = BOTTOM_CUT if any(a_ <= n < b_ for a_, b_ in CUTW) else BOTTOM
        for a_, b_, v_ in json.loads(os.environ.get('CAP_BOTOVR', '[]')): bt = v_ if a_ <= n < b_ else bt   # per-speaker override (a face that sits lower in the crop)
        y0 = int(bt - bh)
        a = arr[..., 3:4].astype(np.float32) / 255.0
        fr[y0:y0 + bh] = (fr[y0:y0 + bh] * (1 - a) + arr[..., :3] * a).astype(np.uint8)
    last = fr; enc.stdin.write(fr.tobytes()); n += 1
c = end_card().astype(np.float32); lf = last.astype(np.float32)
for k in range(CARD):
    al = min(1.0, (k + 1) / CARDFADE); enc.stdin.write((lf * (1 - al) + c * al).astype(np.uint8).tobytes()); n += 1
enc.stdin.close(); enc.wait()
json.dump({"chunks": [[words[j]['word'] for j in c] for c in chunks], "frames": n}, open(os.environ.get("CAP_OUTJSON", D + f"captions_{FMT}.json").replace("{F}", FMT), "w"))
print("frames", n, "content", nraw, "states", len(states), "last word end %.2f" % last_end)
