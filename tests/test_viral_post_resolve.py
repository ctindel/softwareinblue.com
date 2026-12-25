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


# ======================================================================================
# Review round 1 fixes: never overwrite, clear errors, tests for the scripts' main()
# ======================================================================================

import json  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402

import _pipeline as pl  # noqa: E402

HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
def needs_ffmpeg(fn):
    """Runs the real ffmpeg (conftest blocks real processes unless marked) and skips without it."""
    return pytest.mark.real_process(pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg/ffprobe not installed")(fn))

needs_font = pytest.mark.skipif(not ARIAL_BLACK.exists(), reason="Arial Black not installed (macOS font)")


# ---- command: no overwrite, dash paths, defaults, placement ---------------------------

def test_command_never_forces_overwrite_of_the_output():
    cmd = _cmd()
    assert "-y" not in cmd and "-n" in cmd      # ffmpeg itself refuses an existing OUT as a second guard


def test_paths_starting_with_a_dash_are_not_read_as_ffmpeg_options():
    cmd = _cmd(body="-body.mp4", out="-out.mp4", card="-card.png")
    assert "./-body.mp4" in cmd and "./-card.png" in cmd and cmd[-1] == "./-out.mp4"
    assert "-body.mp4" not in cmd and "-out.mp4" not in cmd


def test_card_dissolve_defaults_to_0_3_seconds():
    # V-43 in SKILL.md: 0.3 s fade in. Not passing card_fade must give that.
    args = dict(body="b.mp4", out="o.mp4", fmt="V", body_frames=1361, card="c.png")
    fg = cl.build_ffmpeg_cmd(**args)[cl.build_ffmpeg_cmd(**args).index("-filter_complex") + 1]
    assert "fade=t=in:st=0:d=0.3:alpha=1" in fg


def test_caption_band_is_placed_at_overlay_y():
    fg = _cmd(overlay_y=955)[_cmd(overlay_y=955).index("-filter_complex") + 1]
    assert "overlay=0:955:format=auto" in fg


def test_a_block_exactly_as_wide_as_the_box_still_fits():
    ws = [W("aaaa", 0, .2), W("bbbb", .25, .5)]       # "aaaa bbbb" measures 90
    assert len(cl.chunk_words(ws, measure, maxw=90)) == 1
    assert len(cl.chunk_words(ws, measure, maxw=89)) == 2


# ---- words validation -------------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    {"word": "a", "start": 0, "end": 1},                      # not a list
    [],                                                       # empty
    ["a"],                                                    # not objects
    [{"start": 0, "end": 1}],                                 # no word
    [{"word": "a", "start": 0}],                              # no end
    [{"word": "a", "start": "0", "end": 1}],                  # not numbers
    [{"word": "a", "start": float("nan"), "end": 1}],
    [{"word": "a", "start": 0, "end": float("inf")}],
    [{"word": "a", "start": -0.5, "end": 1}],
    [{"word": "a", "start": 1, "end": 0.5}],                  # ends before it starts
    [{"word": "a", "start": 2, "end": 3}, {"word": "b", "start": 1, "end": 1.5}],   # time goes back
])
def test_bad_words_are_rejected_with_a_named_cause(bad):
    with pytest.raises(cl.PipelineError):
        cl.validate_words(bad)


def test_good_words_pass_through_unchanged():
    ws = [W("a", 0, 1), W("b", 1, 1.5)]
    assert cl.validate_words(ws) == ws


@pytest.mark.parametrize("text", ['[{"word":"a","start":NaN,"end":1}]',
                                  '[{"word":"a","start":0,"end":1e999}]', "not json", "{"])
def test_load_words_rejects_nan_overflow_and_garbage(tmp_path, text):
    pytest.importorskip("PIL")
    import caption_render as cr
    p = tmp_path / "w.json"
    p.write_text(text)
    with pytest.raises(cl.PipelineError):
        cr.load_words(p)


def test_load_words_rejects_the_template_placeholder_path():
    pytest.importorskip("PIL")
    import caption_render as cr
    with pytest.raises(cl.PipelineError, match="placeholder|template"):
        cr.load_words("path/to/clip_words.json")


def test_load_words_names_a_missing_file(tmp_path):
    pytest.importorskip("PIL")
    import caption_render as cr
    with pytest.raises(cl.PipelineError, match="not found"):
        cr.load_words(tmp_path / "nope.json")


# ---- output safety ------------------------------------------------------------------

def test_existing_output_is_refused(tmp_path):
    body, out = tmp_path / "body.mp4", tmp_path / "out.mp4"
    body.write_bytes(b"x"); out.write_bytes(b"delivered")
    with pytest.raises(cl.PipelineError, match="exists"):
        pl.check_output(body, out)
    assert out.read_bytes() == b"delivered"


def test_output_equal_to_the_body_is_refused_even_through_a_different_spelling(tmp_path):
    body = tmp_path / "body.mp4"
    body.write_bytes(b"x")
    with pytest.raises(cl.PipelineError):
        pl.check_output(body, tmp_path / "." / "body.mp4")


def test_symlink_output_is_refused_even_when_dangling(tmp_path):
    body = tmp_path / "body.mp4"; body.write_bytes(b"x")
    link = tmp_path / "link.mp4"; link.symlink_to(tmp_path / "missing.mp4")
    with pytest.raises(cl.PipelineError, match="symlink|exists"):
        pl.check_output(body, link)


def test_output_directory_must_exist(tmp_path):
    body = tmp_path / "body.mp4"; body.write_bytes(b"x")
    with pytest.raises(cl.PipelineError, match="folder|directory"):
        pl.check_output(body, tmp_path / "nodir" / "o.mp4")


def test_write_new_never_replaces_and_leaves_no_temp_file(tmp_path):
    p = tmp_path / "w.json"
    pl.write_new(p, "one")
    with pytest.raises(cl.PipelineError, match="exists"):
        pl.write_new(p, "two")
    assert p.read_text() == "one" and sorted(x.name for x in tmp_path.iterdir()) == ["w.json"]


# ---- probe, layout, errors ---------------------------------------------------------------

class _R:
    def __init__(self, out="", rc=0):
        self.stdout, self.returncode = out, rc


@pytest.mark.parametrize("out", ["N/A", "0", "0.0", "", "-1", "nan"])
def test_unusable_body_duration_is_an_error_not_zero_frames(monkeypatch, out):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _R(out))
    with pytest.raises(cl.PipelineError, match="duration|frames"):
        pl.probe_frames("body.mp4")


def test_ffprobe_failure_is_named(monkeypatch):
    def boom(*a, **k):
        raise subprocess.CalledProcessError(1, "ffprobe", stderr="bad")
    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(cl.PipelineError, match="ffprobe"):
        pl.probe_frames("body.mp4")


def test_missing_ffmpeg_is_named(monkeypatch):
    def gone(*a, **k):
        raise FileNotFoundError("ffmpeg")
    monkeypatch.setattr(subprocess, "run", gone)
    with pytest.raises(cl.PipelineError, match="ffmpeg"):
        pl.run(["ffmpeg", "-i", "x"])


def _layout(tmp_path, **over):
    from PIL import Image
    card = tmp_path / "card.png"
    Image.new("RGB", (108, 192), (0, 0, 255)).save(card)
    words = tmp_path / "w.json"
    words.write_text(json.dumps([W("hi", 0.1, 0.3), W("there", 0.4, 0.8)]))
    lay = {"fmt": "V", "W": 108, "H": 192, "fps": 30, "cutaway_windows": [],
           "end_card_image": str(card),
           "caption": {"font": str(ARIAL_BLACK), "fs": 12, "cx": 54, "maxw": 90, "pad_x": 2, "pad_y": 2,
                       "bottom_talk": 150, "bottom_cut": 150, "words_json": str(words)}}
    lay.update(over)
    return lay


@pytest.mark.parametrize("drop", ["fmt", "W", "H", "caption", "end_card_image"])
def test_missing_layout_key_is_named(tmp_path, drop):
    pytest.importorskip("PIL")
    lay = _layout(tmp_path)
    del lay[drop]
    with pytest.raises(cl.PipelineError, match=drop):
        pl.validate_layout(lay, captions=True, card=True)


def test_missing_caption_key_is_named(tmp_path):
    pytest.importorskip("PIL")
    lay = _layout(tmp_path)
    del lay["caption"]["maxw"]
    with pytest.raises(cl.PipelineError, match="maxw"):
        pl.validate_layout(lay, captions=True, card=False)


def test_format_must_be_v_or_h(tmp_path):
    pytest.importorskip("PIL")
    with pytest.raises(cl.PipelineError, match="fmt"):
        pl.validate_layout(_layout(tmp_path, fmt="X"), captions=False, card=False)


def test_end_card_must_match_the_frame_size(tmp_path):
    pytest.importorskip("PIL")
    with pytest.raises(cl.PipelineError, match="size"):
        pl.validate_layout(_layout(tmp_path, W=1080, H=1920), captions=False, card=True)


def test_missing_end_card_file_is_named(tmp_path):
    pytest.importorskip("PIL")
    with pytest.raises(cl.PipelineError, match="end card"):
        pl.validate_layout(_layout(tmp_path, end_card_image=str(tmp_path / "no.png")), captions=False, card=True)


def test_template_placeholder_end_card_is_named(tmp_path):
    pytest.importorskip("PIL")
    with pytest.raises(cl.PipelineError, match="placeholder|template"):
        pl.validate_layout(_layout(tmp_path, end_card_image="path/to/SIB_EndCard_9x16_1080x1920.png"),
                           captions=False, card=True)


# ---- the scripts end to end (tiny real clips) ------------------------------------------------

def _tiny_body(tmp_path, frames=60):
    body = tmp_path / "body.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=c=0xDDE7FD:s=108x192:r=30",
                    "-f", "lavfi", "-i", "sine=f=300:r=48000", "-frames:v", str(frames), "-t", str(frames / 30),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(body)], check=True)
    return body


def _write_layout(tmp_path, **over):
    lay = _layout(tmp_path, **over)
    p = tmp_path / "layout.json"
    p.write_text(json.dumps(lay))
    return p


def _frames(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries",
                          "stream=nb_read_frames", "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout
    return int(out.strip())


@needs_ffmpeg
@needs_font
def test_finish_clip_builds_captions_card_and_leaves_no_temp_dirs(tmp_path, monkeypatch, capsys):
    import finish_clip
    scratch = tmp_path / "tmp"; scratch.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(scratch))
    body, layout, out = _tiny_body(tmp_path), _write_layout(tmp_path), tmp_path / "out.mp4"
    assert finish_clip.main([str(body), str(layout), str(out)]) == 0
    assert _frames(out) == 60 + 75                      # body + 2.5 s card
    assert list(scratch.iterdir()) == []                  # sequence dir cleaned up
    streams = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                              str(out)], capture_output=True, text=True).stdout.split()
    assert streams == ["video", "audio"]                  # no timecode/data stream


@needs_ffmpeg
@needs_font
@pytest.mark.parametrize("script", ["finish_clip", "burn_captions", "add_end_card"])
def test_scripts_refuse_to_overwrite_and_exit_2(tmp_path, capsys, script):
    mod = __import__(script)
    body, layout = _tiny_body(tmp_path), _write_layout(tmp_path)
    out = tmp_path / "delivered.mp4"
    out.write_bytes(b"delivered clip")
    argv = [str(body), str(layout), str(out)] + (["--words", json.loads(layout.read_text())["caption"]["words_json"]]
                                                 if script == "add_end_card" else [])
    assert mod.main(argv) == 2
    assert out.read_bytes() == b"delivered clip"
    err = capsys.readouterr().err
    assert "exists" in err and "Traceback" not in err


@needs_ffmpeg
@needs_font
def test_script_refuses_out_equal_to_body_and_keeps_the_body(tmp_path):
    import finish_clip
    body, layout = _tiny_body(tmp_path), _write_layout(tmp_path)
    before = body.read_bytes()
    assert finish_clip.main([str(body), str(layout), str(body)]) == 2
    assert body.read_bytes() == before


@needs_ffmpeg
def test_script_reports_a_missing_body_without_a_traceback(tmp_path, capsys):
    import finish_clip
    pytest.importorskip("PIL")
    assert finish_clip.main([str(tmp_path / "nope.mp4"), str(_write_layout(tmp_path)), str(tmp_path / "o.mp4")]) == 2
    err = capsys.readouterr().err
    assert "not found" in err and "Traceback" not in err


@needs_ffmpeg
@needs_font
def test_empty_words_fail_clearly_instead_of_dropping_the_audio_fade(tmp_path, capsys):
    import finish_clip
    body = _tiny_body(tmp_path)
    layout = _write_layout(tmp_path)
    words = Path(json.loads(layout.read_text())["caption"]["words_json"])
    words.write_text("[]")
    assert finish_clip.main([str(body), str(layout), str(tmp_path / "o.mp4")]) == 2
    assert "empty" in capsys.readouterr().err
    assert not (tmp_path / "o.mp4").exists()


@needs_ffmpeg
@needs_font
def test_failed_encode_leaves_no_partial_output(tmp_path, capsys):
    import finish_clip
    body, out = _tiny_body(tmp_path), tmp_path / "o.mp4"
    layout = _write_layout(tmp_path, end_card_image=str(body))        # a video is not a png: ffmpeg fails
    # size check reads the file with Pillow, so this fails earlier with a named cause
    assert finish_clip.main([str(body), str(layout), str(out)]) == 2
    assert not out.exists()


@needs_font
def test_sequence_has_one_link_per_frame_and_blank_outside_captions(tmp_path):
    import caption_render as cr
    lay = _layout(tmp_path)
    words = [W("hi", 0.1, 0.3), W("there", 0.4, 0.8)]
    pattern, y = cr.build_sequence(lay, words, 45, tmp_path / "seq")
    links = sorted((tmp_path / "seq").glob("0*.png"))
    assert len(links) == 45 and all(p.is_symlink() for p in links)
    assert links[0].resolve().name == "blank.png"                     # frame 0 clean
    assert links[4].resolve().name != "blank.png"                     # "hi" from frame 3
    assert pattern.endswith("%05d.png") and 0 <= y < 192


# ---- clip_words.py ---------------------------------------------------------------------------

def test_clip_words_rejects_a_txt_output_name(tmp_path, capsys):
    import clip_words
    assert clip_words.main([str(tmp_path / "c.mp4"), str(tmp_path / "w.txt")]) == 2
    assert ".json" in capsys.readouterr().err


@pytest.mark.parametrize("existing", ["w.json", "w.txt"])
def test_clip_words_refuses_to_overwrite_kept_timings_or_corrected_text(tmp_path, capsys, existing):
    import clip_words
    (tmp_path / existing).write_text("kept")
    (tmp_path / "c.mp4").write_bytes(b"x")
    assert clip_words.main([str(tmp_path / "c.mp4"), str(tmp_path / "w.json")]) == 2
    assert (tmp_path / existing).read_text() == "kept"
    assert "exists" in capsys.readouterr().err


def test_resync_picks_a_dated_then_counted_name(tmp_path):
    import clip_words
    (tmp_path / "w.json").write_text("a")
    first = clip_words.resync_name(tmp_path / "w.json", today="20261225")
    assert first.name == "w.20261225.json"
    first.write_text("b")
    assert clip_words.resync_name(tmp_path / "w.json", today="20261225").name == "w.20261225-2.json"


def test_missing_whisperx_is_a_named_error(monkeypatch):
    import clip_words
    monkeypatch.setitem(sys.modules, "whisperx", None)
    with pytest.raises(cl.PipelineError, match="whisperx"):
        clip_words.align(Path("c.mp4"), None, "large-v3")


def test_failed_ffmpeg_removes_the_partial_output_it_created(tmp_path, monkeypatch):
    out = tmp_path / "o.mp4"

    def fake(cmd, check):
        out.write_bytes(b"partial")
        raise subprocess.CalledProcessError(1, cmd)
    monkeypatch.setattr(subprocess, "run", fake)
    with pytest.raises(cl.PipelineError, match="failed"):
        pl.run(["ffmpeg", "x"], out=out)
    assert not out.exists()
