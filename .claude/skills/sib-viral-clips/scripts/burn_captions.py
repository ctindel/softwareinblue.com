#!/usr/bin/env python3
"""Burn word-by-word karaoke captions into a rendered clip (one re-encode).

    burn_captions.py BODY.mp4 LAYOUT.json OUT.mp4 [--words WORDS.json] [--loudnorm]

LAYOUT.json is the clip layout (see qa_name_overlap.py): fmt, W, H, fps,
cutaway_windows, caption{font, fs, cx, maxw, pad_x, pad_y, bottom_talk, bottom_cut,
bottom_override, words_json}. Words come from clip_words.py (clip time).
No end card here: use finish_clip.py for the whole post-Resolve step.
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
    ap.add_argument("--loudnorm", action="store_true", help="also normalise audio to about -14 LUFS")
    a = ap.parse_args(argv)
    a.card = None
    return _pipeline.guarded(lambda: _pipeline.finish(a, captions=True, card=False, loudnorm=a.loudnorm))


if __name__ == "__main__":
    sys.exit(main())
