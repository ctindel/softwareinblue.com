"""Check every Ep41/42 quote is a contiguous span of the full transcript within its clip's located range
(case and punctuation ignored), and that the highlight is a substring of the quote."""
import json
import re
from pathlib import Path

BASE = Path("/private/tmp/claude-501/s/030431507006/scratchpad/clipth/new")


def norm(s):
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", s.lower().replace("-", " ")).split())


bad = 0
for ep in ("41", "42"):
    segs = json.loads((BASE / "transcripts" / f"full_{ep}.json").read_text())
    loc = json.loads((BASE / "transcripts" / f"located_{ep}.json").read_text())
    for q in json.loads((BASE / f"quotes_{ep}.json").read_text()):
        L = loc[str(q["clip"])]
        win = norm(" ".join(s["text"] for s in segs if L["t0"] - 30 <= s["start"] <= L["t1"] + 30))
        ok = norm(q["quote"]) in win
        hl_ok = q["highlight"].lower() in q["quote"].lower()
        if not (ok and hl_ok):
            bad += 1
        print(f"{ep}.{q['clip']} verbatim={ok} highlight_in_quote={hl_ok} {q['quote']!r}")
print("problems:", bad)
