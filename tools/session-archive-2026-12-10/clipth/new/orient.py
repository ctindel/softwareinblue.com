"""Read-only: width/height per uploaded clip video id via yt-dlp metadata (no download)."""
import json
import subprocess
from pathlib import Path

BASE = Path("/private/tmp/claude-501/s/030431507006/scratchpad/clipth")
rows = json.loads((BASE / "rows.json").read_text())
dst = BASE / "new" / "orientation.json"
res = json.loads(dst.read_text()) if dst.exists() else {}
for (ep, clip), vid, title, tab, dur in rows:
    if vid in res and res[vid].get("width"):
        continue
    p = subprocess.run(["python3", "-m", "yt_dlp", "-J", "--skip-download", "--no-warnings",
                        f"https://www.youtube.com/watch?v={vid}"], capture_output=True, text=True, timeout=120)
    try:
        j = json.loads(p.stdout)
        w, h = j.get("width"), j.get("height")
        res[vid] = {"width": w, "height": h, "duration": j.get("duration"),
                    "orientation": ("vertical" if h > w else "horizontal") if w and h else None}
    except Exception:
        res[vid] = {"error": (p.stderr or "")[-300:]}
    dst.write_text(json.dumps(res, indent=0))
    print(vid, res[vid].get("orientation"), res[vid].get("width"), res[vid].get("height"), flush=True)
print("DONE")
