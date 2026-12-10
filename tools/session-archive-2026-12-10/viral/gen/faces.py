import json, subprocess
from PIL import Image, ImageDraw
S = "/Users/ctindel/Documents/Business/Software_in_Blue/Episode46/editor/source/streamyard/local/SIB_E46_sy_local_%s_video.mp4"
rows = []
for n in range(2, 13):
    e = json.load(open(f'c{n:02d}/edl.json')); by = {}
    for s, a, b, _ in e: by.setdefault(s, []).append((a + b) // 2)
    for s, m in by.items():
        pick = [m[0], m[len(m) // 2], m[-1]]
        rows.append((n, s, pick))
cell = (320, 180)
sheet = Image.new('RGB', (cell[0] * 6, cell[1] * ((len(rows) + 1) // 2)))
for i, (n, s, pick) in enumerate(rows):
    for k, f in enumerate(pick):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{f/30:.3f}", "-i", S % s, "-frames:v", "1", "/tmp/f.png"])
        im = Image.open('/tmp/f.png').convert('RGB').resize(cell); d = ImageDraw.Draw(im)
        d.line((160, 0, 160, 180), fill=(255, 255, 0)); d.line((190, 0, 190, 180), fill=(255, 0, 0)); d.line((0, 40, 320, 40), fill=(0, 255, 0))
        d.text((4, 4), f"{n} {s}", fill=(255, 255, 255))
        sheet.paste(im, (((i % 2) * 3 + k) * cell[0], (i // 2) * cell[1]))
sheet.save('faces.png'); print(len(rows))
