#!/usr/bin/env python3
"""Word timings for a viral clip by wav2vec2 forced alignment (whisperx).

    clip_words.py CLIP.mp4 OUT_words.json [--text TEXT.txt] [--model large-v3]

Aligns on the clip's OWN audio track (the post-cut audio), so the times are
clip time and never need a cut-offset shift. Without --text the audio is first
transcribed with whisperx; with --text the given text is aligned as is (use it
to fix names such as "Televerde" and to match the hook wording). Output:

    [{"word": "you're", "start": 0.31, "end": 0.58}, ...]

(a plain list, the shape qa_name_overlap.py reads as caption.words_json). The
text that was aligned is written next to it as OUT_words.txt so a fix such as
"Televerde" can be made there and re-aligned with --text.

Heavy (model load, CPU): run it under the heavy lock, nice -n 15.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from caption_logic import words_from_alignment  # noqa: E402


VERBATIM_PROMPT = "Um, so, like, you know, I mean, uh, like, yeah. Like, how do you, uh, learn?"


def align(clip: Path, text: str | None, model: str, prompt: str | None = None) -> tuple[str, list]:
    import whisperx  # type: ignore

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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("clip", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--text", type=Path, help="text file to align instead of transcribing")
    ap.add_argument("--model", default="large-v3")
    ap.add_argument("--prompt", default=VERBATIM_PROMPT,
                    help="whisper initial prompt; the default keeps fillers such as 'like' in the text")
    a = ap.parse_args(argv)
    text = a.text.read_text() if a.text else None
    used, words = align(a.clip, text, a.model, a.prompt)
    a.out.write_text(json.dumps(words, indent=1) + "\n")
    a.out.with_suffix(".txt").write_text(used + "\n")
    print(f"wrote {a.out} ({len(words)} words) and {a.out.with_suffix('.txt')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
