"""Post-Resolve viral clip pipeline: word timing -> caption events, line breaking,
caption placement, audio fade and the ffmpeg command (captions + end card + encode).

Every expected number below was measured on the finished Episode 46 clip 7 V/H
(see .claude/skills/sib-viral-clips/SKILL.md, "Post-Resolve pipeline"), so a
change that makes the rebuilt clips drift from the delivered ones fails here.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / ".claude" / "skills" / "sib-viral-clips" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import caption_logic as cl  # noqa: E402


def W(word, start, end):
    return {"word": word, "start": start, "end": end}


def measure(text: str) -> float:
    """Fake font: 10 px per character, so widths are easy to reason about."""
    return 10.0 * len(text)


# ---- words from the aligner -------------------------------------------------

def test_words_from_alignment_flattens_segments_and_strips_spaces():
    segs = [{"words": [{"word": " Like,", "start": 0.021, "end": 0.16}]},
            {"words": [{"word": "how", "start": 0.18, "end": 0.28}]}]
    assert cl.words_from_alignment(segs) == [W("Like,", 0.021, 0.16), W("how", 0.18, 0.28)]


def test_words_from_alignment_times_an_untimed_token_between_its_neighbours():
    # wav2vec2 cannot time digits; the caption must still appear in order
    segs = [{"words": [{"word": "in", "start": 1.0, "end": 1.2},
                       {"word": "2026"},
                       {"word": "we", "start": 1.6, "end": 1.8}]}]
    out = cl.words_from_alignment(segs)
    assert (out[1]["start"], out[1]["end"]) == (1.2, 1.6)


# ---- frames and line breaking -----------------------------------------------

def test_frame_of_rounds_half_up_like_the_delivered_clips():
    # measured on 7V: "Like" 0.02 s -> frame 1, "how" 0.18 s -> 5, "about" 2.73 s -> 82
    assert [cl.frame_of(t, 30) for t in (0.02, 0.18, 0.30, 2.73)] == [1, 5, 9, 82]


def test_chunk_takes_at_most_three_words():
    ws = [W(w, i * 0.2, i * 0.2 + 0.15) for i, w in enumerate("a b c d e".split())]
    assert [[x["word"] for x in b] for b in cl.chunk_words(ws, measure, maxw=1000)] == [["a", "b", "c"], ["d", "e"]]


def test_chunk_breaks_before_a_word_that_would_overflow_the_box():
    # "you're incarcerated" (684 px at 64 px) overflows the 664 px cap, so the
    # delivered 7V shows "you're" and "incarcerated" as two blocks
    ws = [W("aaaa", 0, .2), W("bbbbbbbb", .25, .5)]
    assert [[x["word"] for x in b] for b in cl.chunk_words(ws, measure, maxw=100)] == [["aaaa"], ["bbbbbbbb"]]


def test_chunk_keeps_a_single_word_wider_than_the_box():
    ws = [W("x" * 30, 0, 1)]
    assert len(cl.chunk_words(ws, measure, maxw=100)) == 1


def test_chunk_breaks_on_a_pause():
    # "about like" | pause 0.68 s | "the industry and" in the delivered 7V
    ws = [W("about", 2.72, 2.98), W("like", 3.02, 3.22), W("the", 3.90, 4.04)]
    assert [[x["word"] for x in b] for b in cl.chunk_words(ws, measure, maxw=1000)] == [["about", "like"], ["the"]]


def test_chunk_breaks_after_sentence_punctuation():
    ws = [W("tough.", 0, .3), W("They", .32, .5), W("have", .52, .7)]
    assert [[x["word"] for x in b] for b in cl.chunk_words(ws, measure, maxw=1000)] == [["tough."], ["They", "have"]]


# ---- caption events: when each block and highlight shows ---------------------

def _blocks():
    return [[W("Like", 0.02, 0.16), W("how", 0.18, 0.28), W("do", 0.30, 0.36)],
            [W("incarcerated", 1.28, 2.00)],
            [W("about", 2.72, 2.98)]]


def test_events_highlight_one_word_at_a_time_from_its_start_frame():
    ev = cl.caption_events(_blocks(), fps=30)
    first = [e for e in ev if e.block == 0]
    assert [(e.start, e.word) for e in first] == [(1, 0), (5, 1), (9, 2)]


def test_events_linger_after_the_last_word_then_clear():
    # delivered 7V: "incarcerated" ends 2.00 s, caption gone at 2.23 s (frame 67)
    ev = cl.caption_events(_blocks(), fps=30)
    last = [e for e in ev if e.block == 1][-1]
    assert last.end in (67, 68)
    assert last.end < cl.frame_of(2.72, 30)  # blank gap before the next block


def test_events_never_overlap_and_next_block_cuts_the_linger_short():
    blocks = [[W("a", 0.0, 0.5)], [W("b", 0.6, 0.9)]]
    ev = cl.caption_events(blocks, fps=30)
    assert ev[0].end == ev[1].start == 18
    for a, b in zip(ev, ev[1:]):
        assert a.end <= b.start


def test_overlay_plan_covers_every_frame_exactly_once():
    ev = cl.caption_events(_blocks(), fps=30)
    plan = cl.overlay_plan(ev, total_frames=100)
    assert sum(n for _, n in plan) == 100
    assert plan[0][0] is None          # frame 0 is clean (delivered 7V frame 0 has no caption)
    assert (0, 0) in [k for k, _ in plan] and (1, 0) in [k for k, _ in plan]


def test_overlay_plan_clips_events_past_the_end_of_the_clip():
    ev = cl.caption_events([[W("late", 3.0, 3.2)]], fps=30)
    assert sum(n for _, n in cl.overlay_plan(ev, total_frames=60)) == 60


# ---- placement ----------------------------------------------------------------

CAP_V = {"bottom_talk": 1070, "bottom_cut": 1230, "bottom_override": [[0, 214, 1290]]}


def test_box_bottom_is_the_renderer_bottom_minus_8():
    # layout says 1070/1230/1290, the measured boxes end at 1062/1222/1282
    assert cl.box_bottom(500, CAP_V, cutaway_windows=[]) == 1062
    assert cl.box_bottom(300, CAP_V, cutaway_windows=[[245, 338]]) == 1222
    assert cl.box_bottom(100, CAP_V, cutaway_windows=[]) == 1282


def test_cutaway_window_is_half_open_and_beats_the_override():
    wins = [[245, 338]]
    assert cl.box_bottom(244, CAP_V, wins) == 1062
    assert cl.box_bottom(245, CAP_V, wins) == 1222
    assert cl.box_bottom(337, CAP_V, wins) == 1222
    assert cl.box_bottom(338, CAP_V, wins) == 1062
    assert cl.box_bottom(100, {**CAP_V, "bottom_override": [[0, 400, 1290]]}, wins) == 1282
    assert cl.box_bottom(300, {**CAP_V, "bottom_override": [[0, 400, 1290]]}, wins) == 1222


def test_box_is_centred_on_cx_and_hugs_the_text_with_the_padding():
    # delivered 7V "restrictions": text 405 px, box x 322-758 (437 wide) on cx 540
    x0, y0, x1, y1 = cl.box_rect(text_w=405, cx=540, bottom=1222, fs=64, pad_x=16, pad_y=10)
    assert (x1 - x0, y1 - y0) == (437, 95)
    assert abs((x0 + x1) / 2 - 540) <= 1
    assert y1 == 1223


def test_box_height_scales_with_the_font_size_for_h():
    # delivered 7H (50 px): box 593 x 78
    x0, y0, x1, y1 = cl.box_rect(text_w=561, cx=960, bottom=820, fs=50, pad_x=16, pad_y=10)
    assert (x1 - x0, y1 - y0) == (593, 78)


# ---- audio fade ----------------------------------------------------------------

def test_audio_fade_starts_at_the_last_word_and_never_runs_past_the_body():
    st, d = cl.audio_fade(last_word_end=40.0, body_dur=45.367)
    assert (st, d) == (40.0, 0.3)
    st, d = cl.audio_fade(last_word_end=45.30, body_dur=45.367)
    assert abs((st + d) - 45.367) < 1e-6 and d >= 0.05


# ---- ffmpeg command --------------------------------------------------------------

def _cmd(**kw):
    args = dict(body="body.mp4", out="out.mp4", fmt="V", body_frames=1361, fps=30,
                overlay_pattern="ov/%05d.png", overlay_y=1000, card="card.png",
                card_dur=2.5, card_fade=0.3, fade=(45.3, 0.067))
    args.update(kw)
    return cl.build_ffmpeg_cmd(**args)


def test_command_dissolves_the_card_over_the_held_last_frame():
    cmd = _cmd()
    fg = cmd[cmd.index("-filter_complex") + 1]
    assert "tpad=stop_mode=clone:stop_duration=2.5" in fg
    assert "fade=t=in:st=0:d=0.3:alpha=1" in fg       # 0.3 s fade in
    assert "overlay" in fg
    # the dissolve starts ON the last body frame (delivered 7V: alpha 0, 1/9, 2/9 ...), so the
    # card input is one frame longer and shifted one frame earlier than the body end
    assert cmd[cmd.index("-t", cmd.index("-loop")) + 1] == "2.7"
    assert "setpts=PTS+45.333333/TB" in fg


def test_command_fades_audio_pads_to_the_full_length_and_normalises_loudness():
    fg = _cmd()[_cmd().index("-filter_complex") + 1]
    assert "afade=t=out:st=45.3:d=0.067" in fg
    assert "loudnorm=I=-14" in fg                     # V-24: about -14 LUFS
    assert "apad=whole_dur=47.867" in fg


def test_command_encodes_to_the_delivered_specs_and_drops_data_streams():
    cmd = _cmd()
    joined = " ".join(cmd)
    for part in ("-c:v libx264", "-profile:v high", "-pix_fmt yuv420p", "-r 30", "-b:v 2700k",
                 "-c:a aac", "-ar 48000", "-movflags +faststart", "-write_tmcd 0",
                 "-map_metadata -1"):
        assert part in joined, part
    assert "-map [v]" in joined and "-map [a]" in joined   # nothing else, so no tmcd stream
    assert cmd[-1] == "out.mp4"


def test_h_clip_uses_the_h_video_bitrate():
    assert "-b:v 2430k" in " ".join(_cmd(fmt="H"))


def test_total_duration_is_body_plus_card():
    # delivered 7: 1361 frames + 2.5 s = 47.867 s
    assert cl.total_duration(1361, 30, 2.5) == pytest.approx(47.867, abs=1e-3)


def test_without_card_or_overlay_the_graph_has_neither():
    fg = _cmd(card=None, overlay_pattern=None)[_cmd(card=None, overlay_pattern=None).index("-filter_complex") + 1]
    assert "tpad" not in fg and "overlay" not in fg


# ---- renderer (needs Pillow and the Arial Black font the clips use) ---------------------

ARIAL_BLACK = Path("/System/Library/Fonts/Supplemental/Arial Black.ttf")


@pytest.mark.skipif(not ARIAL_BLACK.exists(), reason="Arial Black not installed (macOS font)")
def test_rendered_box_matches_the_delivered_7v_box_and_highlight():
    import numpy as np
    from PIL import ImageFont
    import caption_render as cr

    cap = {"font": str(ARIAL_BLACK), "fs": 64, "cx": 540, "pad_x": 16, "pad_y": 10,
           "bottom_talk": 1070, "bottom_cut": 1230, "maxw": 664}
    font = ImageFont.truetype(cap["font"], 64)
    y0, h = cr.band_geometry(cap, [], 1920, 1920)
    img = cr.render_state(["sales", "acumen,"], 0, 1222, cap, 1080, y0, h, font)
    a = np.array(img)
    box = a[..., 3] > 150
    ys, xs = np.where(box)
    assert ys.max() + y0 == 1222                           # delivered cutaway box bottom
    assert abs((xs.min() + xs.max()) / 2 - 540) <= 2         # centred on the video
    # yellow only on the spoken word: left half yellow, right half white
    yellow = (a[..., 0] > 240) & (a[..., 1] > 200) & (a[..., 2] < 60) & (a[..., 3] > 250)
    white = (a.min(axis=2) > 245) & (a[..., 3] > 250)
    yx = np.where(yellow)[1]; wx = np.where(white)[1]
    assert yx.max() < wx.min()
