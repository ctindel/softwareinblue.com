#!/usr/bin/env python3
"""Append the end card (2.5 s, 0.3 s dissolve over the held last frame) and fade the audio out.

    add_end_card.py BODY.mp4 LAYOUT.json OUT.mp4 --words WORDS.json [--card CARD.png] [--loudnorm]

The audio fades out from the last spoken word (WORDS.json) to the end of the body, then the
card plays in silence. The card defaults to layout["end_card_image"]. One re-encode, no
timecode stream. finish_clip.py does captions + this in a single encode.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _pipeline  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("body"); ap.add_argument("layout"); ap.add_argument("out")
    ap.add_argument("--words", required=True)
    ap.add_argument("--card")
    ap.add_argument("--loudnorm", action="store_true")
    a = ap.parse_args(argv)
    return _pipeline.guarded(lambda: _pipeline.finish(a, captions=False, card=True, loudnorm=a.loudnorm))


if __name__ == "__main__":
    sys.exit(main())
