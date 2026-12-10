#!/usr/bin/env python3
"""Tests for qa_name_overlap.py (run: python3 -I scripts/test_qa_name_overlap.py).

Why each test exists: the script is the mandatory gate that nothing covers a speaker's name, so a gate that
passes when it checked nothing (F-3), false-fails a correct two-speaker clip (F-2), cannot see a foreign
object on the tab (F-11), or reports operational errors with the same exit code as a QA failure (F-12) is
worse than no gate. Needs ffmpeg and ffprobe on PATH, numpy and Pillow. Synthetic 320x568 clips, no network.
Exit codes under test: 0 all pass, 1 a QA check failed, 2 operational error or nothing checked.
"""
import json, os, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "qa_name_overlap.py")
FONT = "/System/Library/Fonts/Supplemental/Arial Black.ttf"
W, H, FPS = 320, 568, 30
FILL = "0x6495ED"


def make_clip(path, filters=""):
    """3 s clip: grey background, a blue tab box with a white 'name' bar at (0,500)-(120,568)."""
    vf = ("drawbox=x=0:y=500:w=120:h=68:color=%s:t=fill,drawbox=x=10:y=520:w=70:h=14:color=white:t=fill" % FILL) + filters
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x303030:s=%dx%d:d=3:r=%d" % (W, H, FPS),
                    "-vf", vf, "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "12", path], check=True)


def layout(tmp, words, **over):
    wj = os.path.join(tmp, "words.json")
    with open(wj, "w") as f: json.dump(words, f)
    L = {"fps": FPS, "margin": 24, "fmt": "V", "W": W, "H": H, "duration_frames": 90, "end_card_start_frame": None,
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
        self.tmp = tempfile.mkdtemp()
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
        # tab filled with the wrong colour (e.g. a halo or a different blue) must fail, not pass vacuously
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
