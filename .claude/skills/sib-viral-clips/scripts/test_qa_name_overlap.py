#!/usr/bin/env python3
"""Tests for qa_name_overlap.py (run: python3 -I scripts/test_qa_name_overlap.py).

Why each test exists: the script is the mandatory gate that nothing covers a speaker's name, so a gate that
passes when it checked nothing (F-3), false-fails a correct two-speaker clip (F-2), cannot see a foreign
object on the tab (F-11), or reports operational errors with the same exit code as a QA failure (F-12) is
worse than no gate. Needs ffmpeg and ffprobe on PATH, numpy and Pillow. Synthetic 320x568 clips, no network.
Exit codes under test: 0 all pass, 1 a QA check failed, 2 operational error or nothing checked.
"""
import json, os, shutil, subprocess, sys, tempfile, unittest
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "qa_name_overlap.py")
FONT_CANDIDATES = ["/System/Library/Fonts/Supplemental/Arial Black.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf",
                   "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"]
FONT = next((f for f in FONT_CANDIDATES if os.path.isfile(f)), FONT_CANDIDATES[0])
W, H, FPS = 320, 568, 30
FILL = "0x6495ED"


CARD = "0x102040"


def make_clip(path, filters="", card_seconds=2.5, card=CARD, fade=True, tab_over_card=False, card_frame=90):
    """3 s of speech (gray background, blue tab box with a white 'name' bar at (0,500)-(120,568)) then a 2.5 s end card.
    fade: the card fades in over 0.3 s (the first 0.15 s at 40%); False is a hard cut. tab_over_card: the tab survives on the card."""
    t0 = "%d/%d" % (card_frame, FPS)  # exact fractions (a card frame like 91 is not a whole second)
    t1 = "(%d/%d+0.15)" % (card_frame, FPS)
    tab = "drawbox=x=0:y=500:w=120:h=68:color=%s:t=fill,drawbox=x=10:y=520:w=70:h=14:color=white:t=fill" % FILL
    if fade:
        cardf = ",drawbox=x=0:y=0:w=%d:h=%d:color=%s@0.4:t=fill:enable='between(t,%s,%s)',drawbox=x=0:y=0:w=%d:h=%d:color=%s:t=fill:enable='gte(t,%s)'" % (W, H, card, t0, t1, W, H, card, t1)
    else:
        cardf = ",drawbox=x=0:y=0:w=%d:h=%d:color=%s:t=fill:enable='gte(t,%s)'" % (W, H, card, t0)
    vf = tab + filters + cardf + ((",drawbox=x=0:y=500:w=120:h=68:color=%s:t=fill:enable='gte(t,%s)'" % (FILL, t0)) if tab_over_card else "")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x303030:s=%dx%d:d=%s:r=%d" % (W, H, card_frame / FPS + card_seconds, FPS),
                    "-vf", vf, "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "12", path], check=True)


def layout(tmp, words, **over):
    wj = os.path.join(tmp, "words.json")
    with open(wj, "w") as f: json.dump(words, f)
    card_png = os.path.join(tmp, "card.png")
    Image.new("RGB", (W, H), "#102040").save(card_png)
    L = {"fps": FPS, "margin": 24, "fmt": "V", "W": W, "H": H, "duration_frames": 90, "end_card_start_frame": 90,
         "end_card_image": card_png,
         "tab": [0, 500, 120, 568], "cutaway_windows": [[30, 60]],
         "caption": {"font": FONT, "pad_x": 4, "pad_y": 3, "words_json": wj, "cx": 160, "bottom_talk": 440,
                     "bottom_cut": 440, "maxw": 200, "fs": 16},
         "hook": {"bbox": [20, 100, 300, 160], "frames": [0, 60]}, "art_zone": [10, 60, 310, 300]}
    L.update(over)
    p = os.path.join(tmp, "layout.json")
    with open(p, "w") as f: json.dump(L, f)
    return p


WORDS = [{"word": "hello", "start": 0.2, "end": 0.5}, {"word": "there.", "start": 0.6, "end": 0.9},
         {"word": "again", "start": 1.5, "end": 1.8}]


def run(*args):
    return subprocess.run([sys.executable, "-I", SCRIPT, *args], capture_output=True, text=True)


class T(unittest.TestCase):
    def setUp(self):
        if not os.path.isfile(FONT):
            self.skipTest("no usable TrueType font found (set one in FONT_CANDIDATES)")
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.clip = os.path.join(self.tmp, "c.mp4")

    def write(self, obj, name):
        p = os.path.join(self.tmp, name)
        with open(p, "w") as f:
            json.dump(obj, f)
        return p

    def load(self, p):
        with open(p) as f:
            return json.load(f)

    def test_clean_clip_passes(self):
        make_clip(self.clip)
        r = run(self.clip, layout(self.tmp, WORDS), "--step", "0.5")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_foreign_object_on_tab_fails(self):
        # a red box over half the tab in the second half of the clip must be caught (tab pixels covered)
        make_clip(self.clip, ",drawbox=x=0:y=500:w=120:h=40:color=red:t=fill:enable='gte(t,1.2)'")
        r = run(self.clip, layout(self.tmp, WORDS), "--step", "0.5")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_changed_name_width_is_not_a_failure(self):
        # active speaker changes: a different white name bar at t>=1.5 (still blue fill and white text) must pass
        make_clip(self.clip, ",drawbox=x=10:y=520:w=70:h=14:color=0x6495ED:t=fill:enable='gte(t,1.5)',"
                             "drawbox=x=10:y=520:w=100:h=14:color=white:t=fill:enable='gte(t,1.5)'")
        r = run(self.clip, layout(self.tmp, WORDS), "--step", "0.5")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_wrong_tab_fill_fails(self):
        # tab filled with the wrong color (e.g. a halo or a different blue) must fail, not pass vacuously
        make_clip(self.clip, ",drawbox=x=0:y=500:w=120:h=68:color=0x208020:t=fill,drawbox=x=10:y=520:w=70:h=14:color=white:t=fill")
        r = run(self.clip, layout(self.tmp, WORDS), "--step", "0.5")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_caption_overlapping_tab_fails(self):
        make_clip(self.clip)
        lay = self.load(layout(self.tmp, WORDS))
        lay["caption"]["bottom_talk"] = 520  # caption box bottom below the tab top (500)
        lay["caption"]["bottom_cut"] = 520
        p = self.write(lay, "l2.json")
        r = run(self.clip, p, "--step", "0.5")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_nothing_checked_is_not_a_pass(self):
        make_clip(self.clip)
        r = run(self.clip, layout(self.tmp, []), "--step", "0.5")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("SKIPPED", r.stdout + r.stderr)

    def test_missing_clip_is_operational_error(self):
        r = run(os.path.join(self.tmp, "nope.mp4"), layout(self.tmp, WORDS))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_missing_layout_key_is_operational_error(self):
        make_clip(self.clip)
        lay = self.load(layout(self.tmp, WORDS))
        del lay["hook"]
        p = self.write(lay, "l3.json")
        r = run(self.clip, p)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_bad_step_is_operational_error(self):
        make_clip(self.clip)
        r = run(self.clip, layout(self.tmp, WORDS), "--step", "0")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_empty_word_token_does_not_crash(self):
        make_clip(self.clip)
        words = WORDS + [{"word": "", "start": 2.0, "end": 2.1}]
        r = run(self.clip, layout(self.tmp, words), "--step", "0.5")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_frame_size_mismatch_is_operational_error(self):
        make_clip(self.clip)
        r = run(self.clip, layout(self.tmp, WORDS, W=640, H=1136), "--step", "0.5")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def _fails(self, filters, **over):
        make_clip(self.clip, filters)
        r = run(self.clip, layout(self.tmp, WORDS, **over), "--step", "0.5")
        return r

    def test_white_card_with_small_text_over_tab_fails(self):
        # N-1: a white card (like the hook card) covering the tab with a little black text must not pass as 'white text'
        r = self._fails(",drawbox=x=0:y=500:w=120:h=68:color=white:t=fill:enable='gte(t,1.2)',drawbox=x=20:y=520:w=20:h=6:color=black:t=fill:enable='gte(t,1.2)'")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_light_gray_cover_over_tab_fails(self):
        r = self._fails(",drawbox=x=0:y=500:w=120:h=40:color=0xC8C8C8:t=fill:enable='gte(t,1.2)'")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_fifth_white_card_over_tab_fails(self):
        # N-1: a white card over a fifth of the tab (white share about 32%, fill about 68%) must fail; passes under WHITE_MAX 0.35, fails under 0.30
        r = self._fails(",drawbox=x=96:y=500:w=24:h=68:color=white:t=fill:enable='gte(t,1.2)'")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_near_white_gray_card_over_tab_fails(self):
        # N-2: a near-white gray card (0xF0F0F0) over the whole tab: fails on the white and fill guards, not on 'no text'
        r = self._fails(",drawbox=x=0:y=500:w=120:h=68:color=0xF0F0F0:t=fill:enable='gte(t,1.2)',drawbox=x=10:y=520:w=70:h=14:color=white:t=fill:enable='gte(t,1.2)'")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_mid_gray_cover_over_nearly_half_the_tab_fails(self):
        # N-2: gray (200,200,200) over 45% of the tab: not near white, so only the minimum fill share (FILL_MIN) can catch it, text stays visible
        r = self._fails(",drawbox=x=0:y=500:w=120:h=31:color=0xC8C8C8:t=fill:enable='gte(t,1.2)'")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_ten_percent_red_patch_on_tab_fails(self):
        # N-2: a foreign color covering 10% leaves 80+% fill and the text, so only the off-blend-line guard (TOL, FOREIGN_MAX) can catch it
        r = self._fails(",drawbox=x=84:y=530:w=30:h=27:color=red:t=fill:enable='gte(t,1.2)'")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_hook_card_overlapping_tab_fails(self):
        make_clip(self.clip)
        r = run(self.clip, layout(self.tmp, WORDS, hook={"bbox": [20, 400, 300, 520], "frames": [0, 60]}), "--step", "0.5")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_art_zone_overlapping_tab_fails(self):
        make_clip(self.clip)
        r = run(self.clip, layout(self.tmp, WORDS, art_zone=[10, 60, 310, 520]), "--step", "0.5")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_missing_end_card_in_layout_fails(self):
        # owner rule: BOTH ratios end on the full-frame end card; a layout that has none must fail, not skip
        make_clip(self.clip)
        r = run(self.clip, layout(self.tmp, WORDS, end_card_start_frame=None), "--step", "0.5")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_wrong_end_card_image_fails(self):
        make_clip(self.clip, card="0x802020")
        r = run(self.clip, layout(self.tmp, WORDS), "--step", "0.5")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_one_second_end_card_fails(self):
        # the old 16:9 rule was 1.0 s; the card must now last 2.5 s
        make_clip(self.clip, card_seconds=1.0)
        r = run(self.clip, layout(self.tmp, WORDS), "--step", "0.5")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_hard_cut_to_the_end_card_fails(self):
        # V-43 asks for a 0.3 s fade in; a frame 0.05 s into the card must not already equal the card
        make_clip(self.clip, fade=False)
        r = run(self.clip, layout(self.tmp, WORDS), "--step", "0.5")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("fade", r.stdout)

    def test_fade_probe_runs_when_the_card_starts_between_whole_seconds(self):
        # F-45 follow-up: at 30 fps a card frame like 91 (3.0333 s) is a repeating decimal; the probe must still run
        make_clip(self.clip, fade=False, card_frame=91)
        r = run(self.clip, layout(self.tmp, WORDS, end_card_start_frame=91, duration_frames=91), "--step", "0.5")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("fade", r.stdout)
        make_clip(self.clip, fade=True, card_frame=91)
        r = run(self.clip, layout(self.tmp, WORDS, end_card_start_frame=91, duration_frames=91), "--step", "0.5")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_name_tab_left_over_the_end_card_fails(self):
        # the card must be full frame: a tab (about 4% of the frame) still showing leaves the mean difference under CARD_TOL
        make_clip(self.clip, tab_over_card=True)
        r = run(self.clip, layout(self.tmp, WORDS), "--step", "0.5")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_end_card_image_of_the_wrong_size_is_operational_error(self):
        # a wrong-ratio card must not be silently stretched to the frame
        make_clip(self.clip)
        small = os.path.join(self.tmp, "small.png")
        Image.new("RGB", (W // 2, H // 2), "#102040").save(small)
        r = run(self.clip, layout(self.tmp, WORDS, end_card_image=small), "--step", "0.5")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_unreadable_end_card_image_is_operational_error(self):
        make_clip(self.clip)
        r = run(self.clip, layout(self.tmp, WORDS, end_card_image="/nonexistent.png"), "--step", "0.5")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_tab_segments_box_per_speaker(self):
        # the tab is 120 wide until 1.5 s and 120 wide after (same box): segments must be honoured, a wrong segment box must fail
        make_clip(self.clip)
        ok = run(self.clip, layout(self.tmp, WORDS, tab_segments=[[0, 44, [0, 500, 120, 568]], [45, 90, [0, 500, 120, 568]]]), "--step", "0.5")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        bad = run(self.clip, layout(self.tmp, WORDS, tab_segments=[[0, 44, [0, 500, 120, 568]], [45, 90, [150, 500, 300, 568]]]), "--step", "0.5")
        self.assertEqual(bad.returncode, 1, bad.stdout + bad.stderr)

    def test_tab_outside_frame_is_operational_error(self):
        make_clip(self.clip)
        for box in ([0, 600, 120, 700], [0, 500, 120, 900], [50, 500, 50, 568]):
            r = run(self.clip, layout(self.tmp, WORDS, tab=box), "--step", "0.5")
            self.assertEqual(r.returncode, 2, "%s: %s" % (box, r.stdout + r.stderr))

    def test_malformed_input_never_exits_1_with_traceback(self):
        make_clip(self.clip)
        for name, kw, words in (("fps0", {"fps": 0}, WORDS), ("word_without_start", {}, [{"word": "x"}]),
                                ("words_not_dicts", {}, ["a", "b"])):
            r = run(self.clip, layout(self.tmp, words, **kw), "--step", "0.5")
            self.assertEqual(r.returncode, 2, "%s: %s" % (name, r.stdout + r.stderr))
            self.assertNotIn("Traceback", r.stderr, name)

    def test_failure_plus_skip_exits_1(self):
        make_clip(self.clip, ",drawbox=x=0:y=500:w=120:h=40:color=red:t=fill:enable='gte(t,1.2)'")
        r = run(self.clip, layout(self.tmp, [], hook={"bbox": [20, 100, 300, 160], "frames": [0, 60]}), "--step", "0.5")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("SKIPPED", r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
