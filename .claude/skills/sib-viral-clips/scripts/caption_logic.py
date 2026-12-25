"""Pure logic for the post-Resolve viral-clip pipeline (no ffmpeg, no fonts, no models)."""
from __future__ import annotations


def words_from_alignment(segments: list[dict]) -> list[dict]:
    """Flatten whisperx aligned segments to [{word,start,end}] (seconds)."""
    out = [{"word": w["word"].strip(), "start": w.get("start"), "end": w.get("end")}
           for s in segments for w in s.get("words", [])]
    for i, w in enumerate(out):
        if w["start"] is not None:
            continue
        prev_end = next((out[j]["end"] for j in range(i - 1, -1, -1) if out[j]["end"] is not None), 0.0)
        nxt = next((out[j]["start"] for j in range(i + 1, len(out)) if out[j]["start"] is not None), prev_end)
        w["start"], w["end"] = prev_end, nxt
    for w in out:
        w["start"], w["end"] = round(float(w["start"]), 3), round(float(w["end"]), 3)
    return out


import math  # noqa: E402
from collections import namedtuple  # noqa: E402


class PipelineError(Exception):
    """A named, user-facing failure (bad input, refused overwrite, tool failure). Scripts exit 2 on it."""


# Values read off the finished Episode 46 clip 7 V and H during the rebuild (the numbers are the
# measurements, not guarantees). Each is pinned by a test in tests/test_viral_post_resolve.py so a
# change shows up there: LINGER test_events_linger_after_the_last_word_then_clear, GAP_BREAK
# test_chunk_breaks_on_a_pause, MAX_WORDS test_chunk_takes_at_most_three_words, BOX_BOTTOM_INSET
# test_box_bottom_is_the_renderer_bottom_minus_8, LINE_H_PER_FS test_box_is_centred_on_cx_and_hugs_the_text_with_the_padding
# and test_box_height_scales_with_the_font_size_for_h, VIDEO_KBPS the encode-spec tests.
LINGER = 0.25            # a block stays this long after its last word, unless the next block starts
GAP_BREAK = 0.35         # a pause longer than this starts a new block
MAX_WORDS = 3
BOX_BOTTOM_INSET = 8     # layout "bottom_*" is the renderer's text bottom; the drawn box ends 8 px higher
LINE_H_PER_FS = 1.17     # box interior height per font px (V 64 -> 75, H 50 -> 58)
DESCENT_PER_FS = 0.175   # baseline sits this far above the box interior bottom (V 11 px, H 9 px);
                         # pinned by test_rendered_box_matches_the_delivered_7v_box_and_highlight (box bottom only)
VIDEO_KBPS = {"V": 2700, "H": 2430}


def validate_words(words):
    """Return `words` if it is a non-empty list of {word,start,end} with finite, ordered times."""
    if not isinstance(words, list):
        raise PipelineError("words JSON must be a list of {word,start,end} objects")
    if not words:
        raise PipelineError("words JSON is empty: nothing to caption and no last word to fade the audio from")
    prev = 0.0
    for i, w in enumerate(words):
        where = f"words[{i}]"
        if not isinstance(w, dict) or not isinstance(w.get("word"), str) or not w["word"].strip():
            raise PipelineError(f"{where}: needs a non-empty string 'word'")
        for k in ("start", "end"):
            v = w.get(k)
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise PipelineError(f"{where}: '{k}' must be a number")
            if not math.isfinite(v) or v < 0:
                raise PipelineError(f"{where}: '{k}' must be finite and not negative (got {v})")
        if w["end"] < w["start"]:
            raise PipelineError(f"{where}: ends ({w['end']}) before it starts ({w['start']})")
        if w["start"] < prev:
            raise PipelineError(f"{where}: starts at {w['start']}, before the previous word ({prev}); times must not go back")
        prev = w["start"]
    return words
SENTENCE_END = (",", ".", "?", "!")

Event = namedtuple("Event", "start end block word")   # frames, end exclusive


def frame_of(t: float, fps: int) -> int:
    """Frame index of a time, rounding half up (pinned by test_frame_of_rounds_half_up_like_the_delivered_clips)."""
    return int(t * fps + 0.5)


def chunk_words(words, measure, maxw, max_words=MAX_WORDS, gap_break=GAP_BREAK):
    """Group words into caption blocks of 1..max_words words, one line each.

    A block ends at max_words, before a word that would make the line wider than
    maxw (a single over-wide word stays alone), at a pause longer than gap_break,
    and after a word that ends with sentence punctuation.
    """
    blocks: list[list[dict]] = []
    cur: list[dict] = []
    for w in words:
        if cur:
            text = " ".join(x["word"] for x in cur + [w])
            if (len(cur) >= max_words or measure(text) > maxw
                    or w["start"] - cur[-1]["end"] > gap_break
                    or cur[-1]["word"].endswith(SENTENCE_END)):
                blocks.append(cur)
                cur = []
        cur.append(w)
    if cur:
        blocks.append(cur)
    return blocks


def caption_events(blocks, fps, linger=LINGER):
    """Frame ranges of every (block, highlighted word) state, in order, no overlaps."""
    out: list[Event] = []
    for b, words in enumerate(blocks):
        starts = [frame_of(w["start"], fps) for w in words]
        hide = frame_of(words[-1]["end"] + linger, fps)
        if b + 1 < len(blocks):
            hide = min(hide, frame_of(blocks[b + 1][0]["start"], fps))
        hide = max(hide, starts[-1] + 1)
        for i, s in enumerate(starts):
            e = starts[i + 1] if i + 1 < len(starts) else hide
            if e > s:
                out.append(Event(s, e, b, i))
    return out


def overlay_plan(events, total_frames):
    """[(key|None, nframes)] covering frames 0..total_frames-1 exactly; key=(block, word)."""
    plan: list[tuple] = []
    pos = 0

    def add(key, n):
        if n <= 0:
            return
        if plan and plan[-1][0] == key:
            plan[-1] = (key, plan[-1][1] + n)
        else:
            plan.append((key, n))

    for e in events:
        if pos >= total_frames:
            break
        s, t = max(e.start, pos), min(e.end, total_frames)
        if t <= s:
            continue
        add(None, s - pos)
        add((e.block, e.word), t - s)
        pos = t
    add(None, total_frames - pos)
    return plan


def box_bottom(frame, cap, cutaway_windows):
    """Bottom pixel row of the caption box at a frame (cutaway > speaker override > talking head)."""
    for a, b in cutaway_windows:
        if a <= frame < b:
            return cap["bottom_cut"] - BOX_BOTTOM_INSET
    for a, b, bottom in cap.get("bottom_override", []):
        if a <= frame < b:
            return bottom - BOX_BOTTOM_INSET
    return cap["bottom_talk"] - BOX_BOTTOM_INSET


def box_rect(text_w, cx, bottom, fs, pad_x, pad_y):
    """(x0, y0, x1, y1), x1/y1 exclusive; `bottom` is the last pixel row of the box."""
    w = round(text_w) + 2 * pad_x
    h = round(LINE_H_PER_FS * fs) + 2 * pad_y
    x0 = round(cx - w / 2)
    y1 = bottom + 1
    return x0, y1 - h, x0 + w, y1


def audio_fade(last_word_end, body_dur, max_d=0.3, min_d=0.05):
    """(start, duration) of the audio fade-out: from the last word, ending at the body end."""
    d = round(max(min_d, min(max_d, body_dur - last_word_end)), 3)
    st = round(min(last_word_end, body_dur - d), 3)
    return st, d


def total_duration(body_frames, fps, card_dur):
    return body_frames / fps + card_dur


def _arg(p):
    """A path as an ffmpeg argument: one starting with '-' would be read as an option."""
    p = str(p)
    return "./" + p if p.startswith("-") else p


def _f(x):
    return f"{x:.3f}".rstrip("0").rstrip(".")


def build_ffmpeg_cmd(*, body, out, fmt, body_frames, fps=30, overlay_pattern=None, overlay_y=0,
                     card=None, card_dur=2.5, card_fade=0.3, fade=None, loudnorm=True):
    """One ffmpeg run: caption overlay + end card dissolve + audio chain + final encode.

    overlay_pattern: image sequence of RGBA band images (one per body frame), placed at overlay_y.
    card: full-frame PNG that dissolves in (card_fade s) over the held last body frame and
          stays card_dur s in total. The dissolve starts on the last body frame (alpha 0), so
          the first card-mixed frame is alpha 1/9 (read off the delivered 7V; pinned by
          test_command_dissolves_the_card_over_the_held_last_frame). fade: (start, duration) of the audio fade-out.
    """
    body_dur = body_frames / fps
    total = total_duration(body_frames, fps, card_dur) if card else body_dur
    cmd = ["ffmpeg", "-hide_banner", "-n", "-i", _arg(body)]
    n_in = 1
    ov_idx = card_idx = None
    if overlay_pattern:
        cmd += ["-framerate", str(fps), "-i", _arg(overlay_pattern)]
        ov_idx, n_in = n_in, n_in + 1
    if card:
        cmd += ["-loop", "1", "-framerate", str(fps), "-t", _f(card_dur + 0.2), "-i", _arg(card)]
        card_idx, n_in = n_in, n_in + 1

    v = ["[0:v]setsar=1[v0]"]
    last = "v0"
    if ov_idx is not None:
        v.append(f"[{last}][{ov_idx}:v]overlay=0:{overlay_y}:format=auto[v1]")
        last = "v1"
    if card:
        v.append(f"[{last}]tpad=stop_mode=clone:stop_duration={_f(card_dur)}[v2]")
        v.append(f"[{card_idx}:v]format=rgba,fade=t=in:st=0:d={_f(card_fade)}:alpha=1,"
                 f"setpts=PTS+{body_dur - 1 / fps:.6f}/TB[cd]")
        v.append("[v2][cd]overlay=0:0:format=auto[v3]")
        last = "v3"
    v.append(f"[{last}]format=yuv420p[v]")

    a_chain = []
    if loudnorm:
        a_chain += ["acompressor=threshold=-24dB:ratio=3:attack=10:release=200",
                    "loudnorm=I=-14:TP=-1.3:LRA=5", "aresample=48000"]
    if fade:
        a_chain.append(f"afade=t=out:st={_f(fade[0])}:d={_f(fade[1])}")
    if card:
        a_chain.append(f"apad=whole_dur={_f(total)}")
    a_chain.append("anull")
    a = f"[0:a]{','.join(a_chain)}[a]"

    cmd += ["-filter_complex", ";".join(v + [a]), "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", str(fps),
            "-b:v", f"{VIDEO_KBPS[fmt]}k",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-movflags", "+faststart", "-write_tmcd", "0", "-map_metadata", "-1",
            "-frames:v", str(body_frames + (round(card_dur * fps) if card else 0)),
            "-t", _f(total), _arg(out)]
    return cmd
