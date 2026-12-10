"""Locate each Ep41/42 clip in the full transcript by fuzzy-matching the sheet's start/end quotes.
Writes transcripts/clip_<ep>.<n>.txt with the located text and prints the match scores."""
import difflib
import json
import re
from pathlib import Path

BASE = Path("/private/tmp/claude-501/s/030431507006/scratchpad/clipth/new")
defs = json.loads((BASE / "clipdefs.json").read_text())


def norm(s):
    return re.sub(r"[^a-z0-9 ]", "", s.lower().replace("-", " "))


for ep, clips in defs.items():
    p = BASE / "transcripts" / f"full_{ep}.json"
    if not p.exists():
        print(ep, "no transcript yet")
        continue
    segs = json.loads(p.read_text())
    words = []  # (word, approx_time, segment_index)
    for i, s in enumerate(segs):
        ws = s["text"].split()
        for k, w in enumerate(ws):
            t = s["start"] + (s["end"] - s["start"]) * k / max(1, len(ws))
            words.append((w, t, i))
    nw = [norm(w) for w, _, _ in words]

    def find(q, lo=0, hi=None):
        qn = norm(q).split()
        n = len(qn)
        hi = len(nw) if hi is None else hi
        best = (0, None)
        for j in range(lo, max(lo, hi - n) + 1):
            r = difflib.SequenceMatcher(None, qn, nw[j:j + n]).ratio()
            if r > best[0]:
                best = (r, j)
        return best

    for c in clips:
        n = c["number"]
        end_q = c["end_quote"].split('"')[-1] if '"' in c["end_quote"] else c["end_quote"]
        sr, sj = find(c["start_quote"])
        er, ej = find(end_q, lo=sj or 0, hi=(sj or 0) + 1500)
        if sj is None or ej is None:
            print(ep, n, "NOT FOUND")
            continue
        ej_end = ej + len(norm(end_q).split())
        text = " ".join(w for w, _, _ in words[sj:ej_end])
        t0, t1 = words[sj][1], words[min(ej_end, len(words) - 1)][1]
        (BASE / "transcripts" / f"clip_{ep}.{n}.txt").write_text(text + "\n")
        print(f"{ep}.{n} start_score={sr:.2f} end_score={er:.2f} audio {t0:.0f}-{t1:.0f}s "
              f"(sheet {c['start_s']:.0f}-{c['end_s']:.0f}s, dur {t1 - t0:.0f} vs {c['end_s'] - c['start_s']:.0f}) words={ej_end - sj}")
