"""Shared plumbing for burn_captions.py, add_end_card.py and finish_clip.py."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import caption_logic as cl


def probe_frames(path, fps=30) -> int:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=duration", "-of", "csv=p=0", str(path)],
                         check=True, capture_output=True, text=True).stdout.strip()
    return round(float(out) * fps)


def run(cmd):
    print(" ".join(cmd), file=sys.stderr)
    subprocess.run(cmd, check=True)


def finish(args, *, captions: bool, card: bool, loudnorm: bool):
    """Common driver: args has body, layout, out, words (optional), card (optional)."""
    layout = json.loads(Path(args.layout).read_text())
    fps = layout.get("fps", 30)
    body_frames = probe_frames(args.body, fps)
    words = None
    if args.words or captions:
        from caption_render import load_words
        words = load_words(args.words or layout["caption"]["words_json"])
    fade = cl.audio_fade(words[-1]["end"], body_frames / fps) if (card and words) else None
    with tempfile.TemporaryDirectory(prefix="sibcap_") as tmp:
        pattern, y = (None, 0)
        if captions:
            from caption_render import build_sequence
            pattern, y = build_sequence(layout, words, body_frames, tmp)
        cmd = cl.build_ffmpeg_cmd(
            body=args.body, out=args.out, fmt=layout["fmt"], body_frames=body_frames, fps=fps,
            overlay_pattern=pattern, overlay_y=y,
            card=(args.card or layout["end_card_image"]) if card else None,
            fade=fade, loudnorm=loudnorm)
        run(cmd)
    return 0
