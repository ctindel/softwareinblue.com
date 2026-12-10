# usage: python3 post.py V|H in.mp4 out.mp4
# Burns word-highlight captions (PIL-rendered) onto the Resolve render and muxes the cut/crossfaded/loudnormed audio.
import sys, json, subprocess, numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter
FMT, SRC, OUT = sys.argv[1:4]
D = "/private/tmp/claude-501/s/030431507006/scratchpad/viral/clipG/"
W, H = (1080, 1920) if FMT == 'V' else (1920, 1080)
CY = 1600 if FMT == 'V' else 1027
FS = 76 if FMT == 'V' else 56
FONT = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Black.ttf", FS)
FPS = 30
words = json.load(open(D + "fa_words.json"))
# chunks: up to 3 words, <= 42 chars, break after sentence/clause punctuation or a pause > 0.35 s
chunks, cur = [], []
for i, w in enumerate(words):
    cur.append(i)
    nxt = words[i + 1] if i + 1 < len(words) else None
    pause = (nxt['start'] - w['end']) if nxt else 9
    txt = " ".join(words[j]['word'] for j in cur)
    if len(cur) >= 3 or w['word'][-1] in ".,?!" or pause > 0.35 or (nxt and len(txt) + 1 + len(nxt['word']) > 42):
        chunks.append(cur); cur = []
if cur: chunks.append(cur)
states = []  # (t0, t1, chunk_idx, active word idx)
for ci, ch in enumerate(chunks):
    nxt_start = words[chunks[ci + 1][0]]['start'] if ci + 1 < len(chunks) else 99
    for k, wi in enumerate(ch):
        t0 = words[wi]['start']
        t1 = words[ch[k + 1]]['start'] if k + 1 < len(ch) else min(words[wi]['end'] + 0.25, nxt_start)
        states.append((t0, max(t1, t0 + 0.08), ci, wi))
def render(ch, active):
    parts = [words[j]['word'] for j in ch]
    sp = FONT.getlength(" ")
    widths = [FONT.getlength(p) for p in parts]
    total = sum(widths) + sp * (len(parts) - 1)
    bh = int(FS * 1.9)
    layer = Image.new("RGBA", (W, bh), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (W, bh), (0, 0, 0, 0))
    d, sd = ImageDraw.Draw(layer), ImageDraw.Draw(shadow)
    x = (W - total) / 2
    for p, wd, j in zip(parts, widths, ch):
        fill = (255, 226, 20, 255) if j == active else (255, 255, 255, 255)
        sd.text((x + 3, bh / 2 + 5), p, font=FONT, anchor="lm", fill=(0, 0, 0, 150), stroke_width=7, stroke_fill=(0, 0, 0, 150))
        d.text((x, bh / 2), p, font=FONT, anchor="lm", fill=fill, stroke_width=7, stroke_fill=(12, 20, 48, 255))
        x += wd + sp
    shadow = shadow.filter(ImageFilter.GaussianBlur(3))
    shadow.alpha_composite(layer)
    return np.array(shadow), bh
cache = {}
frames_meta = []
dec = subprocess.Popen(["ffmpeg", "-v", "error", "-i", SRC, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                        "-i", D + "audio_final.wav", "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-pix_fmt", "yuv420p",
                        "-r", str(FPS), "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", OUT], stdin=subprocess.PIPE)
n = 0
fsz = W * H * 3
while True:
    buf = dec.stdout.read(fsz)
    if len(buf) < fsz: break
    t = n / FPS
    fr = np.frombuffer(buf, np.uint8).reshape(H, W, 3).copy()
    st = [s for s in states if s[0] <= t < s[1]]
    if st:
        s = st[-1]
        key = (s[2], s[3])
        if key not in cache: cache[key] = render(chunks[s[2]], s[3])
        arr, bh = cache[key]
        y0 = int(CY - bh / 2)
        a = arr[..., 3:4].astype(np.float32) / 255.0
        fr[y0:y0 + bh] = (fr[y0:y0 + bh] * (1 - a) + arr[..., :3] * a).astype(np.uint8)
    enc.stdin.write(fr.tobytes()); n += 1
enc.stdin.close(); enc.wait()
json.dump({"chunks": [[words[j]['word'] for j in c] for c in chunks], "frames": n, "states": len(states)}, open(D + f"captions_{FMT}.json", "w"))
print("frames", n, "states", len(states))
