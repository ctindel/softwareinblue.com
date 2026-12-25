#!/usr/bin/env python3
"""Word timings for a viral clip by wav2vec2 forced alignment (whisperx).

    clip_words.py CLIP.mp4 OUT_words.json [--text TEXT.txt] [--model large-v3]

Aligns on the clip's OWN audio track (the post-cut audio), so the times are
clip time and never need a cut-offset shift. Never overwrites: an existing words
JSON or .txt (it may hold a corrected text) makes it stop; --resync writes
OUT.YYYYMMDD.json (then -2, -3 ...) instead. OUT must end in .json. Without --text the audio is first
transcribed with whisperx; with --text the given text is aligned as is (use it
to fix names such as "Televerde" and to match the hook wording). Output:

    [{"word": "you're", "start": 0.31, "end": 0.58}, ...]

(a plain list, the shape qa_name_overlap.py reads as caption.words_json). The
text that was aligned is written next to it as OUT_words.txt so a fix such as
"Televerde" can be made there and re-aligned with --text.

Heavy (model load, CPU): run it under the heavy lock, nice -n 15.
"""
import argparse
import datetime
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _pipeline  # noqa: E402
from caption_logic import PipelineError, validate_words, words_from_alignment  # noqa: E402


VERBATIM_PROMPT = "Um, so, like, you know, I mean, uh, like, yeah. Like, how do you, uh, learn?"


def align(clip: Path, text: str | None, model: str, prompt: str | None = None) -> tuple[str, list]:
    try:
        import whisperx  # type: ignore
    except ImportError:
        raise PipelineError("whisperx is not installed in this Python (pip install whisperx)") from None

    audio = whisperx.load_audio(str(clip))
    dur = len(audio) / 16000.0
    if text is None:
        m = whisperx.load_model(model, device="cpu", compute_type="int8",
                                asr_options={"initial_prompt": prompt} if prompt else None)
        res = m.transcribe(audio, batch_size=8)
        segments, lang = res["segments"], res["language"]
        del m
    else:
        segments = [{"text": " ".join(text.split()), "start": 0.0, "end": dur}]
        lang = "en"
    am, meta = whisperx.load_align_model(language_code=lang, device="cpu")
    aligned = whisperx.align(segments, am, meta, audio, "cpu", return_char_alignments=False)
    return (" ".join(" ".join(s["text"].split()) for s in segments),
            words_from_alignment(aligned["segments"]))


def resync_name(out: Path, today: str | None = None) -> Path:
    """A free dated name for a re-sync: w.json -> w.YYYYMMDD.json, then w.YYYYMMDD-2.json ..."""
    day = today or datetime.date.today().strftime("%Y%m%d")
    n = 1
    while True:
        cand = out.with_name(f"{out.stem}.{day}{'' if n == 1 else f'-{n}'}.json")
        if not os.path.lexists(cand) and not os.path.lexists(cand.with_suffix(".txt")):
            return cand
        n += 1


def run(a) -> int:
    if a.out.suffix != ".json":
        raise PipelineError(f"output name must end in .json (the aligned text goes to the matching .txt), got {a.out}")
    if not a.clip.is_file():
        raise PipelineError(f"clip not found: {a.clip}")
    if a.resync:
        a.out = resync_name(a.out)
    txt = a.out.with_suffix(".txt")
    for p in (a.out, txt):
        if os.path.lexists(p):
            raise PipelineError(f"{p} exists: never overwritten (it may hold kept timings or a corrected text); "
                                "use --resync to write a dated copy")
    if not a.out.resolve().parent.is_dir():
        raise PipelineError(f"output folder {a.out.parent} does not exist")
    text = a.text.read_text() if a.text else None
    used, words = align(a.clip, text, a.model, a.prompt)
    validate_words(words)
    _pipeline.write_new(a.out, json.dumps(words, indent=1) + "\n")
    _pipeline.write_new(txt, used + "\n")
    print(f"wrote {a.out} ({len(words)} words) and {txt}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("clip", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--text", type=Path, help="text file to align instead of transcribing")
    ap.add_argument("--resync", action="store_true",
                    help="write to a dated name (w.YYYYMMDD.json) so earlier timings are kept")
    ap.add_argument("--model", default="large-v3")
    ap.add_argument("--prompt", default=VERBATIM_PROMPT,
                    help="whisper initial prompt; the default keeps fillers such as 'like' in the text")
    a = ap.parse_args(argv)
    return _pipeline.guarded(lambda: run(a))


if __name__ == "__main__":
    sys.exit(main())
