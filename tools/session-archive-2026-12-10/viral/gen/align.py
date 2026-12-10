# usage: align.py cfg.json  -> writes <dir>/edl.json: local-feed frame ranges for the Final-timecode keep segments (splits at editor cuts)
import json, sys, numpy as np
from scipy.signal import fftconvolve
V = '/private/tmp/claude-501/s/030431507006/scratchpad/viral/'; R = 8000
cfg = json.load(open(sys.argv[1])); d = sys.argv[1].rsplit('/', 1)[0]
final = np.fromfile(V + 'final.f32', np.float32); feeds = {}
def feed(s):
    if s not in feeds: feeds[s] = np.fromfile(V + s + '.f32', np.float32)
    return feeds[s]
def best(x, y, lo, hi):
    """offset o (s) in [lo,hi] maximising normalised correlation of Final chunk x(t0) against feed y at t0+o"""
    t0, n = x; a = final[int(t0 * R):int(t0 * R) + n]; a = a - a.mean()
    i0 = max(0, int((t0 + lo) * R)); i1 = min(len(y), int((t0 + hi) * R) + n)
    b = y[i0:i1]
    c = fftconvolve(b, a[::-1], 'valid')
    e = np.sqrt(np.maximum(fftconvolve(b.astype(float) ** 2, np.ones(n), 'valid'), 1e-9))
    nc = c / (e * (np.linalg.norm(a) + 1e-9)); k = int(np.argmax(nc))
    return (i0 + k) / R - t0, float(nc[k])
out = []
for spk, a, b, txt in cfg['segs']:
    if spk == 'auto':
        n_ = int(min(6.0, b - a) * R)
        scored = {k: best((a, n_), feed(k), -60, len(feed(k)) / R - a)[1] for k in ('chad', 'steve')}
        spk = max(scored, key=scored.get); print('auto speaker', spk, scored)
    y = feed(spk)
    # coarse: longest chunk (<=6 s) over the whole feed
    n = int(min(6.0, b - a) * R); o0, q = best((a, n), y, -60, len(y) / R - a)
    pts = []
    for t in np.arange(a, max(a + 0.01, b - 0.6), 0.1):
        chunk = final[int(t * R):int((t + 0.6) * R)]
        if np.sqrt((chunk ** 2).mean()) < 0.006: continue
        o, q1 = best((t, int(0.6 * R)), y, o0 - 12, o0 + 12)
        if q1 > (0.6 if spk == 'jenny' else 0.35): pts.append((t, o, q1))
    groups = []
    for t, o, q1 in pts:
        if groups and abs(o - groups[-1][1]) < 0.004: groups[-1][2] = t; groups[-1][3] += 1
        else: groups.append([t, o, t, 1])
    groups = [g for g in groups if g[3] >= 4]
    if not groups: groups = [[a, o0, a, 1]]
    merged = [groups[0]]
    for g in groups[1:]:
        if abs(g[1] - merged[-1][1]) < 0.004: merged[-1][2] = g[2]; merged[-1][3] += g[3]
        elif g[1] < merged[-1][1]: continue            # an editor only removes material: offsets never decrease
        else: merged.append(g)
    cuts = [a]
    def shifted(i0, i1, o):
        k = int(round(o * R)); return y[i0 + k:i1 + k]
    for g0, g1 in zip(merged, merged[1:]):
        i0 = int(max(cuts[-1], g0[2]) * R); i1 = int(min(b, g1[0] + 0.6) * R)
        x = final[i0:i1]; res = []
        for g in (g0, g1):
            z = shifted(i0, i1, g[1]); gain = float(x @ z) / (float(z @ z) + 1e-9); res.append((x - gain * z) ** 2)
        total = np.concatenate([[0], np.cumsum(res[0])]) + (res[1].sum() - np.concatenate([[0], np.cumsum(res[1])]))
        cuts.append((i0 + int(np.argmin(total))) / R)
    cuts.append(b)
    # report stretches of speech that do not match the mapped feed
    bad = []
    for i, g in enumerate(merged):
        for t in np.arange(cuts[i], cuts[i + 1] - 0.2, 0.2):
            x = final[int(t * R):int((t + 0.2) * R)]; z = shifted(int(t * R), int(t * R) + len(x), g[1])
            if np.sqrt((x ** 2).mean()) > 0.02 and len(z) == len(x) and float(np.corrcoef(x, z)[0, 1]) < 0.4: bad.append(round(float(t), 1))
    if bad: print('  unmatched speech at Final', bad[:12], len(bad))
    for i, g in enumerate(merged):
        la, lb = cuts[i] + g[1], cuts[i + 1] + g[1]
        fa, fb = int(round(la * 30)), int(round(lb * 30))
        if fb > fa: out.append([spk, fa, fb, txt if i == 0 else ''])
    print(spk, a, b, 'offsets', [round(g[1], 3) for g in merged], 'q %.2f' % q)
json.dump(out, open(d + '/edl.json', 'w'))
tot = sum(e[2] - e[1] for e in out); print('segments', len(out), 'frames', tot, 'seconds %.2f' % (tot / 30), '(final keep %.2f)' % sum(s[2] - s[1] for s in cfg['segs']))
