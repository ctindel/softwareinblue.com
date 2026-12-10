"""Full-episode transcript of the Drive audio (mlx_whisper large-v3), used to locate clips by their sheet quotes."""
import json
import subprocess
from pathlib import Path

import mlx_whisper

BASE = Path("/private/tmp/claude-501/s/030431507006/scratchpad/clipth")
OUT = BASE / "new" / "transcripts"
OUT.mkdir(parents=True, exist_ok=True)
for ep in ("41", "42"):
    dst = OUT / f"full_{ep}.json"
    if dst.exists():
        continue
    wav = OUT / f"full_{ep}.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(BASE / "audio" / f"ep{ep}.m4a"),
                    "-ac", "1", "-ar", "16000", str(wav)], check=True)
    r = mlx_whisper.transcribe(str(wav), path_or_hf_repo="mlx-community/whisper-large-v3-mlx",
                               language="en", condition_on_previous_text=False)
    segs = [{"start": round(s["start"], 2), "end": round(s["end"], 2), "text": s["text"].strip()}
            for s in r["segments"]]
    dst.write_text(json.dumps(segs, indent=0))
    wav.unlink()
    print(ep, len(segs), flush=True)
print("DONE")
