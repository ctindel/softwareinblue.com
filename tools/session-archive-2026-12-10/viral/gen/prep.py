# usage: prep.py <clipdir>  -> params.json (layout numbers for build.py) from cfg/edl/words and the cutaway images
import json, sys, os
from PIL import Image, ImageFont
import numpy as np
d = os.path.abspath(sys.argv[1]); cfg = json.load(open(d + '/cfg.json')); edl = json.load(open(d + '/edl.json')); words = json.load(open(d + '/words.json'))
av = ImageFont.truetype("/System/Library/Fonts/Avenir Next Condensed.ttc", 100, index=8)
fut = ImageFont.truetype(os.path.expanduser("~/Library/Fonts/Futurama-Bold.ttf") if os.path.exists(os.path.expanduser("~/Library/Fonts/Futurama-Bold.ttf")) else "/Library/Fonts/Futurama-Bold.ttf", 80)
NAMES = {'steve': 'Steve Mayzak', 'jenny': 'Jenny White', 'chad': 'Chad Tindel'}
FACEX = {'steve': 690, 'jenny': 730, 'chad': 640}; FACEX.update(cfg.get('facex', {}))
nfr = sum(e[2] - e[1] for e in edl)
spk = []; c = 0; zoom = [[0, 0]]; z = 0
for s, a, b, _ in edl:
    if spk and spk[-1][2] == s: spk[-1][1] = c + b - a
    else: spk.append([c, c + b - a, s])
    if c - zoom[-1][0] >= 45: z ^= 1; zoom.append([c, z])
    c += b - a
# longer stretches without a cut also get a punch change
extra = []
for (f0, z0), nx in zip(zoom, zoom[1:] + [[nfr, 0]]):
    if nx[0] - f0 > 300: extra.append([f0 + (nx[0] - f0) // 2, z0 ^ 1])
zoom = sorted(zoom + extra)
fr_ref = fut.getlength("Jenny White")
def tab(sp, F):
    tw = fut.getlength(NAMES[sp]) / fr_ref * 350.0
    if F == 'V': return dict(name=NAMES[sp], w=int(round(tw + 96)), h=144, size=0.0854, dy=20.0)
    return dict(name=NAMES[sp], w=int(round(tw * 0.9 + 86)), h=130, size=0.0433, dy=16.0)
l1, l2 = cfg['hook']; w100 = max(av.getlength(l1), av.getlength(l2))
P = {'frames': nfr, 'spk': spk, 'zoom': zoom, 'hook': [l1, l2], 'facex': FACEX}
for F in 'VH':
    if F == 'V':
        # V: wrap the longest line (once) when that buys a clearly bigger card; card height capped at 370 px so it stays off the face
        def size_of(hv):
            nl = sum(t_.count('\n') + 1 for t_ in hv); w_ = max(av.getlength(x) for t_ in hv for x in t_.split('\n'))
            return min(0.1453, 880 / (w_ * 11.15), 370.0 / (880 * nl + 300)), w_, nl
        def wrap(t_):
            ws = t_.split(' ')
            k = min(range(1, len(ws)), key=lambda k: max(av.getlength(' '.join(ws[:k])), av.getlength(' '.join(ws[k:]))))
            return ' '.join(ws[:k]) + '\n' + ' '.join(ws[k:])
        hv = list(cfg.get('hook_v', cfg['hook']))
        i_ = max((0, 1), key=lambda i: max(av.getlength(x) for x in hv[i].split('\n')))
        if '\n' not in hv[i_] and ' ' in hv[i_]:
            alt = list(hv); alt[i_] = wrap(alt[i_])
            if size_of(alt)[0] > size_of(hv)[0] * 1.12: hv = alt
        size, w100v, nl = size_of(hv); ink = w100v * size * 11.15
        pitch = size * 880; pad = size * 300; hh = int(round(pitch * nl + pad)); hw = int(round(ink + 72)); n1 = hv[0].count('\n') + 1
        hook = dict(size=size, box=[540 - hw // 2, 195, hw, hh], fr=[(pad / 2 + pitch * n1 / 2) / hh, (pad / 2 + pitch * n1 + pitch * (nl - n1) / 2) / hh], text=hv)
    else:
        size = min(0.0709, 1440 / (w100 * 11.15)); ink = w100 * size * 11.15
        hh = round(163 * size / 0.0709); hw = int(round(ink + 48)); hook = dict(size=size, box=[960 - hw // 2, 256 - hh, hw, hh], fr=[0.264, 0.736])
    P[F] = {'hook': hook, 'tabs': {s: tab(s, F) for s in set(x[2] for x in spk)}}
# cutaways anchored on spoken words
def norm(s): return ''.join(ch for ch in s.lower() if ch.isalnum())
wn = [norm(w['word']) for w in words]
cuts = []
for k, c_ in enumerate(cfg['cutaways']):
    key = [norm(x) for x in c_['at'].split()]
    hit = [i for i in range(len(wn)) if wn[i:i + len(key)] == key]
    assert hit, ('anchor not found', c_['at'])
    f0 = max(236, int(round((words[hit[0]]['start'] - 0.2) * 30))); f1 = min(nfr - 45, f0 + int(round(c_['dur'] * 30)))
    p = f"{d}/img/{c_['img']}.png"; item = dict(f0=f0, f1=f1, kind=c_['kind'], seq=c_.get('seq', []), path=p, name=c_['img'])
    if os.path.exists(p):
        im = Image.open(p).convert('RGBA'); a = np.array(im)[..., 3]; ys, xs = np.where(a > 20)
        item['size'] = im.size; item['bbox'] = [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]
    cuts.append(item)
cuts.sort(key=lambda x: x['f0'])
for a, b in zip(cuts, cuts[1:]): a['f1'] = min(a['f1'], b['f0'] - 30)
P['cuts'] = [x for x in cuts if x['f1'] - x['f0'] >= 36]
json.dump(P, open(d + '/params.json', 'w'))
tot = sum(x['f1'] - x['f0'] for x in P['cuts']); anim = sum(x['f1'] - x['f0'] for x in P['cuts'] if x['kind'] != 'art')
print('frames', nfr, 'cutaways', len(P['cuts']), 'of', len(cuts), 'share %.0f%%' % (100 * tot / nfr), 'animated %.0f%%' % (100 * anim / max(tot, 1)), 'missing images', [x['name'] for x in P['cuts'] if 'bbox' not in x])
print([(x['name'], x['f0'], x['f1']) for x in P['cuts']], 'hook V %.3f H %.3f' % (P['V']['hook']['size'], P['H']['hook']['size']), 'spk', spk)
