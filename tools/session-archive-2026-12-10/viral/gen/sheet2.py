import sys, json, subprocess
from PIL import Image
O = '/Users/ctindel/Documents/Business/Software_in_Blue/Episode46/editor/output/viral/'
n = int(sys.argv[1]); P = json.load(open(f'c{n:02d}/params.json'))
fr = [0, 90] + [c['f0'] + int((c['f1'] - c['f0']) * 0.8) for c in P['cuts']] + [P['frames'] - 40, P['frames'] + 40]
fr += [a + 20 for a, b, s in P['spk'][1:]]
fr = sorted(set(min(f, P['frames'] + 74) for f in fr))[:12]
for F, (w, h) in (('V', (270, 480)), ('H', (480, 270))):
    cols = 6 if F == 'V' else 4; S = Image.new('RGB', (w * cols, h * ((len(fr) + cols - 1) // cols)))
    for i, f in enumerate(fr):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{f/30:.3f}", "-i", O + f'SIB_E46_clip{n}{F}.mp4', "-frames:v", "1", "/tmp/q.png"])
        S.paste(Image.open('/tmp/q.png').convert('RGB').resize((w, h)), ((i % cols) * w, (i // cols) * h))
    S.save(f'c{n:02d}/sheet_{F}.png')
