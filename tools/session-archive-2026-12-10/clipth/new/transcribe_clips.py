"""Cut each Ep41/42 clip range from the Drive audio and transcribe it (mlx_whisper large-v3)."""
import json
import subprocess
from pathlib import Path

import mlx_whisper

BASE = Path("/private/tmp/claude-501/s/030431507006/scratchpad/clipth")
OUT = BASE / "new" / "transcripts"
OUT.mkdir(parents=True, exist_ok=True)
defs = json.loads((BASE / "new" / "clipdefs.json").read_text())
PAD = 3.0

for ep, clips in defs.items():
    audio = BASE / "audio" / f"ep{ep}.m4a"
    for c in clips:
        n = c["number"]
        dst = OUT / f"{ep}.{n}.json"
        if dst.exists():
            continue
        wav = OUT / f"{ep}.{n}.wav"
        start = max(0.0, c["start_s"] - PAD)
        dur = c["end_s"] - c["start_s"] + 2 * PAD
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(start), "-t", str(dur), "-i", str(audio),
                        "-ac", "1", "-ar", "16000", str(wav)], check=True)
        r = mlx_whisper.transcribe(str(wav), path_or_hf_repo="mlx-community/whisper-large-v3-mlx",
                                   language="en", word_timestamps=False)
        segs = [{"start": round(s["start"] + start, 2), "end": round(s["end"] + start, 2), "text": s["text"].strip()}
                for s in r["segments"]]
        dst.write_text(json.dumps({"ep": ep, "clip": n, "offset": start, "segments": segs}, indent=1))
        wav.unlink()
        print(ep, n, len(segs), flush=True)
print("DONE")
