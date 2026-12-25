#!/usr/bin/env python3
"""Post-Resolve finish of a viral clip in ONE ffmpeg encode.

    finish_clip.py BODY.mp4 LAYOUT.json OUT.mp4 [--words WORDS.json] [--card CARD.png] [--no-loudnorm]

BODY.mp4 is the Resolve render (name tab, cutaways, hook card; no captions, no end card).
Steps in one command: karaoke captions on a dark rounded box (burn_captions logic), audio
chain (compress + loudnorm to about -14 LUFS, fade out from the last word), end card
dissolve (add_end_card logic), then H.264 High yuv420p 30 fps (V 2700k, H 2430k) + AAC-LC
48 kHz, faststart, only the video and audio streams (no timecode). See SKILL.md.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _pipeline  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("body"); ap.add_argument("layout"); ap.add_argument("out")
    ap.add_argument("--words")
    ap.add_argument("--card")
    ap.add_argument("--no-loudnorm", action="store_true")
    a = ap.parse_args(argv)
    return _pipeline.guarded(lambda: _pipeline.finish(a, captions=True, card=True, loudnorm=not a.no_loudnorm))


if __name__ == "__main__":
    sys.exit(main())
