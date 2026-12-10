"""Locate clips by start quote (searched after the previous clip), then take sheet-duration worth of
transcript from there. Prints each clip's text for quote selection."""
import difflib
import json
import re
import sys
from pathlib import Path

BASE = Path("/private/tmp/claude-501/s/030431507006/scratchpad/clipth/new")
defs = json.loads((BASE / "clipdefs.json").read_text())
ep = sys.argv[1]


def norm(s):
    return re.sub(r"[^a-z0-9 ]", "", s.lower().replace("-", " "))


segs = json.loads((BASE / "transcripts" / f"full_{ep}.json").read_text())
words = []
for s in segs:
    ws = s["text"].split()
    for k, w in enumerate(ws):
        words.append((w, s["start"] + (s["end"] - s["start"]) * k / max(1, len(ws))))
nw = [norm(w) for w, _ in words]


def find(q, lo):
    qn = norm(q).split()
    n = len(qn)
    best = (0, None)
    for j in range(lo, len(nw) - n + 1):
        r = difflib.SequenceMatcher(None, qn, nw[j:j + n]).ratio()
        if r > best[0]:
            best = (r, j)
    return best


lo = 0
out = {}
for c in defs[ep]:
    sr, sj = find(c["start_quote"], lo)
    t0 = words[sj][1]
    dur = c["end_s"] - c["start_s"]
    ej = sj
    while ej < len(words) and words[ej][1] <= t0 + dur + 8:
        ej += 1
    text = " ".join(w for w, _ in words[sj:ej])
    out[c["number"]] = {"start_score": round(sr, 2), "t0": round(t0), "t1": round(t0 + dur), "text": text}
    print(f"### {ep}.{c['number']} score={sr:.2f} audio {t0:.0f}s +{dur:.0f}s | sheet end quote: {c['end_quote']!r}")
    print(text)
    lo = sj + 1
(BASE / "transcripts" / f"located_{ep}.json").write_text(json.dumps(out, indent=1))
