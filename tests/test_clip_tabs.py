"""The burned-in speaker tab is checked on the rendered clip, because nothing upstream guarantees it.

Why: E42 clip 14 V had three name tabs stacked for the whole clip, several clips showed the wrong speaker for a few
seconds, and some had a first name only or no tab. The rule (owner): exactly one tab, showing the active speaker's
first and last name, switching within 1 s of the speaker changing.
"""
from __future__ import annotations

import io
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from scripts.podcast_lib import clip_tabs as ct

CHAD, STEVE = "Chad Tindel", "Steve Mayzak"
TL = [{"start": 0.0, "end": 4.0, "speaker": CHAD}, {"start": 4.0, "end": 8.0, "speaker": STEVE}]
KNOWN = (CHAD, STEVE)
BOX = (0, 0, 200, 40)


def _check(shown, timeline=TL, duration=8.0):
    """shown(t) -> list of lines the OCR reads at time t."""
    return ct.check_name_tab(Path("clip.mp4"), BOX, timeline, duration_s=duration, known_names=KNOWN,
                             frame_at=lambda clip, t, box: t, ocr=shown)


def test_correct_tab_that_switches_with_the_speaker_passes() -> None:
    assert _check(lambda t: [CHAD] if t < 4.3 else [STEVE]) == []


def test_three_stacked_tabs_fail_as_in_e42_clip_14() -> None:
    problems = _check(lambda t: [CHAD, STEVE, "Dr. Roberta Kang"])
    assert any("more than one name" in p for p in problems)


def test_two_names_run_together_in_one_line_count_as_overprint() -> None:
    assert any("more than one name" in p for p in _check(lambda t: [f"{CHAD} {STEVE}"]))


def test_wrong_speakers_name_for_a_few_seconds_fails() -> None:
    problems = _check(lambda t: [STEVE] if 1.0 <= t <= 3.0 else ([CHAD] if t < 4.3 else [STEVE]))
    assert any("expected Chad Tindel" in p and "Steve Mayzak" in p for p in problems)


def test_first_name_only_fails_because_the_tab_needs_first_and_last() -> None:
    assert _check(lambda t: ["Chad"] if t < 4.3 else [STEVE])


def test_no_tab_while_someone_speaks_fails() -> None:
    assert any("no name" in p for p in _check(lambda t: [] if t > 5 else [CHAD]))


def test_name_that_lags_a_change_by_more_than_1s_fails() -> None:
    assert any("lag" in p or "expected Steve" in p for p in _check(lambda t: [CHAD] if t < 5.5 else [STEVE]))


def test_name_that_lags_a_change_by_under_1s_passes() -> None:
    assert _check(lambda t: [CHAD] if t < 4.6 else [STEVE]) == []


def test_a_name_may_stay_up_while_nobody_is_speaking() -> None:
    tl = [{"start": 0.0, "end": 2.0, "speaker": CHAD}, {"start": 5.0, "end": 8.0, "speaker": STEVE}]
    # (round 3, M5: the name must be gone by the time the next speaker starts after a gap over 1 s)
    assert _check(lambda t: [CHAD] if t < 5.0 else [STEVE], tl) == []


def test_s4_ocr_noise_in_one_letter_is_not_the_name() -> None:
    # Why: a fuzzy match let "Roberta Kana" stand in for "Roberta Kang"; a wrong tab must fail, so only case,
    # whitespace and punctuation may differ.
    assert _check(lambda t: ["Chad Tindei"] if t < 4.3 else [STEVE])


def test_samples_include_every_half_second_and_each_speaker_change() -> None:
    seen: list[float] = []
    ct.check_name_tab(Path("c.mp4"), BOX, TL, duration_s=8.0, known_names=KNOWN,
                      frame_at=lambda c, t, b: seen.append(t) or t, ocr=lambda t: [CHAD] if t < 4.3 else [STEVE])
    assert {0.5, 1.0, 7.5} <= set(seen) and 4.0 in seen and any(4.0 < t <= 5.1 for t in seen)


def test_s3_samples_every_quarter_second_and_inside_each_segment() -> None:
    seen: list[float] = []
    tl = [{"start": 0.0, "end": 4.1, "speaker": CHAD}, {"start": 4.1, "end": 8.0, "speaker": STEVE}]
    ct.check_name_tab(Path("c.mp4"), BOX, tl, duration_s=8.0, known_names=KNOWN,
                      frame_at=lambda c, t, b: seen.append(t) or t, ocr=lambda t: [CHAD] if t < 4.4 else [STEVE])
    assert {0.25, 0.75, 7.75} <= set(seen)
    assert {4.1, 4.15, 6.05, 7.9} <= {round(t, 2) for t in seen}   # start, start+0.05, middle, end-0.1


def test_an_empty_timeline_is_refused_rather_than_passed() -> None:
    with pytest.raises(ct.TabCheckError, match="timeline"):
        _check(lambda t: [CHAD], [])


# ---- real pixels: Pillow frames, a tiny ffmpeg clip, the template backend ----------------------------------

def _font() -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return ImageFont.load_default(size=22)


def _tab(*names: str) -> Image.Image:
    img = Image.new("RGB", (200, 40), (100, 149, 237))
    d = ImageDraw.Draw(img)
    for i, n in enumerate(names):
        d.text((6 + 3 * i, 6 + 3 * i), n, fill="white", font=_font())   # a second name overprints the first
    return img


def _template_ocr():
    return ct.template_ocr({CHAD: _tab(CHAD), STEVE: _tab(STEVE)}, blank=_tab())


def test_template_backend_reads_a_clean_tab_and_a_blank_tab() -> None:
    ocr = _template_ocr()
    assert ocr(_tab(CHAD)) == [CHAD]
    assert ocr(_tab(STEVE)) == [STEVE]
    assert ocr(_tab()) == []


def test_template_backend_flags_an_overprinted_tab_as_not_a_clean_name() -> None:
    assert _template_ocr()(_tab(CHAD, STEVE)) != [CHAD]


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None,
                                  reason="ffmpeg is not installed: the rendered-clip tests were NOT run")


def _make_clip(path: Path, tab_at) -> None:
    """A 8 s 320x240 clip at 10 fps whose top-left 200x40 holds tab_at(t)."""
    frames = io.BytesIO()
    for i in range(80):
        img = Image.new("RGB", (320, 240), (20, 20, 20))
        img.paste(tab_at(i / 10), (0, 0))
        img.save(frames, "PNG")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "image2pipe", "-framerate", "10", "-c:v", "png",
                    "-i", "-", "-c:v", "libx264", "-crf", "10", "-pix_fmt", "yuv420p", str(path)],
                   input=frames.getvalue(), check=True)


@needs_ffmpeg
@pytest.mark.real_process
def test_rendered_clip_with_correct_tabs_passes(tmp_path: Path) -> None:
    clip = tmp_path / "ok.mp4"
    _make_clip(clip, lambda t: _tab(CHAD) if t < 4.25 else _tab(STEVE))
    assert ct.check_name_tab(clip, BOX, TL, duration_s=8.0, known_names=KNOWN, ocr=_template_ocr()) == []


@needs_ffmpeg
@pytest.mark.real_process
def test_rendered_clip_with_a_stacked_tab_fails(tmp_path: Path) -> None:
    clip = tmp_path / "bad.mp4"
    _make_clip(clip, lambda t: _tab(CHAD, STEVE) if t < 4.25 else _tab(STEVE))
    assert ct.check_name_tab(clip, BOX, TL, duration_s=8.0, known_names=KNOWN, ocr=_template_ocr())


@needs_ffmpeg
@pytest.mark.real_process
def test_rendered_clip_with_the_wrong_name_fails(tmp_path: Path) -> None:
    clip = tmp_path / "wrong.mp4"
    _make_clip(clip, lambda t: _tab(STEVE))
    assert any("expected Chad Tindel" in p for p in
               ct.check_name_tab(clip, BOX, TL, duration_s=8.0, known_names=KNOWN, ocr=_template_ocr()))


@pytest.mark.real_process
@pytest.mark.skipif(shutil.which("swift") is None,
                    reason="swift is not installed: the macOS Vision OCR test was NOT run")
def test_macos_vision_reads_a_rendered_name(tmp_path: Path) -> None:
    lines = ct.vision_ocr(_tab(CHAD).resize((800, 160)))
    assert any("tindel" in ln.lower() for ln in lines), lines


def test_cli_exits_nonzero_and_names_the_problem(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import json
    tl = tmp_path / "tl.json"
    tl.write_text(json.dumps(TL))
    argv = ["check-clip-tabs", "--clip", "x.mp4", "--box", "0,0,200,40", "--timeline", str(tl), "--duration", "8"]
    rc = ct.main(argv, ocr=lambda t: [STEVE], frame_at=lambda c, t, b: t)
    assert rc == 1 and "expected Chad Tindel" in capsys.readouterr().err
    assert ct.main(argv, ocr=lambda t: [CHAD] if t < 4.3 else [STEVE], frame_at=lambda c, t, b: t) == 0


# ---- review round 1 (S1, S3, S4) ----------------------------------------------------------------------------

THIRD = "Roberta Kang"
KNOWN3 = (CHAD, STEVE, THIRD)


def _check3(shown, timeline=TL, duration=8.0, known=KNOWN3):
    return ct.check_name_tab(Path("clip.mp4"), BOX, timeline, duration_s=duration, known_names=known,
                             frame_at=lambda clip, t, box: t, ocr=shown)


def _right(t):
    return [CHAD] if t < 4.3 else [STEVE]


def test_s3_a_wrong_name_for_only_0_3_s_fails() -> None:
    # Why: viewers see a 0.3 s wrong tab; 0.5 s sampling could step over it.
    assert _check3(lambda t: [STEVE] if 2.1 <= t < 2.4 else _right(t))


def test_s3_a_stacked_tab_for_only_0_3_s_fails() -> None:
    problems = _check3(lambda t: [CHAD, STEVE] if 6.1 <= t < 6.4 else _right(t))
    assert any("more than one name" in p for p in problems)


def test_s3_a_wrong_name_for_0_6_s_in_the_second_segment_fails() -> None:
    assert _check3(lambda t: [CHAD] if 5.1 <= t < 5.7 else _right(t))


def test_s3_a_short_segment_must_show_its_own_name() -> None:
    # Steve speaks 0.9 s, entirely inside the 1 s lag grace; the tab never leaves Chad. That is still wrong.
    tl = [{"start": 0.0, "end": 4.0, "speaker": CHAD}, {"start": 4.0, "end": 4.9, "speaker": STEVE},
          {"start": 4.9, "end": 8.0, "speaker": CHAD}]
    assert any("never shows" in p for p in _check3(lambda t: [CHAD], tl))
    assert _check3(lambda t: [STEVE] if 4.1 <= t < 5.0 else [CHAD], tl) == []


def test_s3_a_one_second_segment_must_show_its_own_name() -> None:
    tl = [{"start": 0.0, "end": 3.0, "speaker": CHAD}, {"start": 3.0, "end": 4.0, "speaker": STEVE},
          {"start": 4.0, "end": 8.0, "speaker": CHAD}]
    assert _check3(lambda t: [CHAD], tl)


def test_s3_a_name_that_is_not_a_known_tab_name_fails_in_a_gap() -> None:
    tl = [{"start": 0.0, "end": 2.0, "speaker": CHAD}, {"start": 5.0, "end": 8.0, "speaker": STEVE}]
    problems = _check3(lambda t: ["Pat Garbage"] if 3.0 <= t < 3.5 else (_right(t) if t >= 5 else [CHAD]), tl)
    assert any("3." in p and "Pat Garbage" in p for p in problems)


def test_s3_a_known_name_that_is_neither_neighbour_fails_in_a_gap() -> None:
    tl = [{"start": 0.0, "end": 2.0, "speaker": CHAD}, {"start": 5.0, "end": 8.0, "speaker": STEVE}]
    problems = _check3(lambda t: [THIRD] if 3.0 <= t < 3.5 else ([STEVE] if t >= 4.5 else [CHAD]), tl)
    assert any("Roberta Kang" in p for p in problems)


def test_s3_either_neighbour_may_stay_up_in_a_gap() -> None:
    tl = [{"start": 0.0, "end": 2.0, "speaker": CHAD}, {"start": 5.0, "end": 8.0, "speaker": STEVE}]
    assert _check3(lambda t: [CHAD] if t < 3.5 else [STEVE], tl) == []


def test_s4_a_title_on_the_tab_fails() -> None:
    tl = [{"start": 0.0, "end": 4.0, "speaker": "Roberta Kang"}, {"start": 4.0, "end": 8.0, "speaker": STEVE}]
    assert _check3(lambda t: ["Dr. Roberta Kang"] if t < 4.3 else [STEVE], tl)


@pytest.mark.parametrize("shown, want", [("Steven Mayzak", STEVE), ("Roberta Kana", THIRD),
                                         ("Dr. Roberta Kang", THIRD)])
def test_s4_near_misses_of_the_name_fail(shown: str, want: str) -> None:
    tl = [{"start": 0.0, "end": 8.0, "speaker": want}]
    assert _check3(lambda t: [shown], tl)


def test_s4_case_whitespace_and_punctuation_may_differ() -> None:
    tl = [{"start": 0.0, "end": 8.0, "speaker": "Maria de la Cruz Jr."}]
    assert _check3(lambda t: ["  MARIA  de la  cruz, JR "], tl, known=KNOWN3) == []


def test_s3_a_segment_tab_override_is_what_the_tab_must_show() -> None:
    tl = [{"start": 0.0, "end": 8.0, "speaker": "Dr. Roberta Lenger Kang", "tab": "Bert Kang"}]
    assert _check3(lambda t: ["Bert Kang"], tl) == []
    assert _check3(lambda t: ["Roberta Kang"], tl)


def test_s1_main_passes_every_host_and_guest_tab_name_as_known(tmp_path: Path,
                                                               capsys: pytest.CaptureFixture[str]) -> None:
    # Why: only Chad and Steve speak in this clip, but the guest's name stuck on the same line as Chad's must still be
    # recognised as a second name; the timeline alone does not know the guest.
    import json
    tl = tmp_path / "tl.json"
    tl.write_text(json.dumps(TL))
    meta = tmp_path / "meta.yaml"
    meta.write_text("episode:\n  hosts: [Chad Tindel, Steve Mayzak]\n  guest:\n    full_name: Dr. Roberta Kang\n")
    argv = ["check-clip-tabs", "--clip", "x.mp4", "--box", "0,0,200,40", "--timeline", str(tl), "--meta", str(meta),
            "--duration", "8"]
    rc = ct.main(argv, ocr=lambda t: [f"{CHAD} {THIRD}"] if t < 4.3 else [STEVE], frame_at=lambda c, t, b: t)
    assert rc == 1 and "more than one name" in capsys.readouterr().err


# ---- review round 1 (S7, S8, S9) ----------------------------------------------------------------------------

def test_s7_the_vision_helper_is_built_in_a_private_directory_and_moved_into_place(tmp_path: Path) -> None:
    # Why: compiling straight to the shared cache path lets a second run execute a half-written binary.
    import os
    import stat
    cache = tmp_path / "sib" / "vision_ocr"
    seen: dict[str, object] = {}

    def fake_swiftc(argv, **kw):
        out = Path(argv[argv.index("-o") + 1])
        seen["out"], seen["mode"] = out, stat.S_IMODE(os.stat(out.parent).st_mode)
        out.write_text("binary")
        return subprocess.CompletedProcess(argv, 0)

    ct._build_vision_helper(cache, run=fake_swiftc)
    assert seen["out"] != cache and seen["mode"] == 0o700
    assert cache.read_text() == "binary" and not Path(seen["out"]).exists()


def test_s7_a_failed_build_never_leaves_a_binary_at_the_cache_path(tmp_path: Path) -> None:
    cache = tmp_path / "sib" / "vision_ocr"

    def failing_swiftc(argv, **kw):
        Path(argv[argv.index("-o") + 1]).write_text("partial")
        raise subprocess.CalledProcessError(1, argv)

    with pytest.raises(ct.TabCheckError, match="swiftc"):
        ct._build_vision_helper(cache, run=failing_swiftc)
    assert not cache.exists()


def _auto_args(templates: Path | None) -> list[str]:
    return ["check-clip-tabs", "--clip", "x.mp4", "--box", "0,0,200,40", "--duration", "8", "--ocr", "auto",
            *(["--templates", str(templates)] if templates else [])]


def _no_swiftc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import sys
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(ct.shutil, "which", lambda name: None)
    monkeypatch.setattr(ct, "VISION_CACHE", tmp_path / "no-such-helper")


def test_s8_auto_without_swiftc_falls_back_to_templates(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    import json
    _no_swiftc(monkeypatch, tmp_path)
    tpl = tmp_path / "tpl"
    tpl.mkdir()
    _tab().save(tpl / "blank.png")
    _tab(CHAD).save(tpl / f"{CHAD}.png")
    _tab(STEVE).save(tpl / f"{STEVE}.png")
    tl = tmp_path / "tl.json"
    tl.write_text(json.dumps(TL))
    frames = lambda c, t, b: _tab(CHAD) if t < 4.3 else _tab(STEVE)   # noqa: E731
    assert ct.main([*_auto_args(tpl), "--timeline", str(tl)], frame_at=frames) == 0


def test_s8_auto_without_swiftc_and_without_templates_fails_loudly(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                   capsys: pytest.CaptureFixture[str]) -> None:
    import json
    _no_swiftc(monkeypatch, tmp_path)
    tl = tmp_path / "tl.json"
    tl.write_text(json.dumps(TL))
    assert ct.main([*_auto_args(None), "--timeline", str(tl)], frame_at=lambda c, t, b: t) == 1
    assert "swiftc" in capsys.readouterr().err


@pytest.mark.parametrize("body, message", [("not json {", "not valid JSON"), ('{"start": 0}', "list"),
                                           ('[{"start": 0, "end": 4}]', "speaker"),
                                           ('[{"start": 5, "end": 4, "speaker": "Chad Tindel"}]', "end"),
                                           ('["Chad Tindel"]', "entry 0")])
def test_s9_a_malformed_timeline_file_gets_a_clear_error(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                         body: str, message: str) -> None:
    tl = tmp_path / "tl.json"
    tl.write_text(body)
    rc = ct.main(["check-clip-tabs", "--clip", "x.mp4", "--box", "0,0,200,40", "--timeline", str(tl),
                  "--duration", "8"], ocr=lambda t: [CHAD], frame_at=lambda c, t, b: t)
    err = capsys.readouterr().err
    assert rc == 1 and "--timeline" in err and message in err and "KeyError" not in err


# ---- review round 2 (N1, N2, N3): timing window of the tab around a speaker change ---------------------------------

def _short_steve(switch_at: float):
    """Chad 0-4, Steve 4-4.85 (0.85 s), Chad 4.85-8. The tab shows Steve from switch_at for 0.6 s, else Chad."""
    tl = [{"start": 0.0, "end": 4.0, "speaker": CHAD}, {"start": 4.0, "end": 4.85, "speaker": STEVE},
          {"start": 4.85, "end": 8.0, "speaker": CHAD}]
    return tl, (lambda t: [STEVE] if switch_at <= t < switch_at + 0.6 else [CHAD])


def test_n1_a_085_s_segment_whose_tab_switches_at_0_9_s_passes() -> None:
    # Why: the tab may lag a change by 1 s, so a clean edit whose switch lands 0.9 s after Steve starts is legal; the
    # own-name rule must look at the lag window too, else a lag-compliant clean edit fails.
    tl, shown = _short_steve(4.9)
    assert _check3(shown, tl) == []


def test_n1_a_085_s_segment_that_never_shows_its_name_still_fails() -> None:
    tl, _ = _short_steve(4.9)
    assert any("never shows" in p for p in _check3(lambda t: [CHAD], tl))


def test_n1_the_own_name_must_appear_inside_the_window_not_long_after_it() -> None:
    tl, shown = _short_steve(6.2)   # Steve's tab at 6.2 s: 1.35 s after he stopped
    assert _check3(shown, tl)


def _preroll_check(switch_at: float):
    # Chad 0-4, Steve 4-8; the tab shows Steve from switch_at (before the 4.0 s boundary).
    return _check3(lambda t: [STEVE] if t >= switch_at else [CHAD])


def test_n2_a_tab_that_pre_rolls_the_next_speaker_by_0_4_s_passes() -> None:
    assert _preroll_check(3.6) == []


def test_n2_a_tab_that_pre_rolls_the_next_speaker_by_0_7_s_fails() -> None:
    assert any("Steve Mayzak" in p for p in _preroll_check(3.3))


def test_n2_a_pre_roll_of_exactly_0_5_s_passes() -> None:
    assert _preroll_check(3.5) == []


def test_n2_a_name_that_is_not_the_next_speaker_never_passes_in_the_pre_roll() -> None:
    assert _check3(lambda t: [THIRD] if 3.7 <= t < 4.0 else _right(t))


def test_n2_stacked_names_for_0_3_s_in_the_pre_roll_still_fail() -> None:
    assert any("more than one name" in p for p in _check3(lambda t: [CHAD, STEVE] if 3.7 <= t < 4.0 else _right(t)))


_N3_TL = [{"start": 0.0, "end": 2.0, "speaker": CHAD}, {"start": 2.2, "end": 2.5, "speaker": STEVE},
          {"start": 5.0, "end": 8.0, "speaker": STEVE}]


def test_n3_in_a_gap_the_name_of_a_speaker_active_within_1_s_may_stay_up() -> None:
    # Chad 0-2, Steve 2.2-2.5 (blip), gap, Steve 5-8. At 2.9 s Chad was active 0.9 s ago but is not a direct neighbour.
    assert _check3(lambda t: [CHAD] if t < 2.95 else ([STEVE] if t >= 4.5 else []), _N3_TL) == []


def test_n3_in_a_gap_a_known_name_not_active_within_1_s_fails() -> None:
    assert any("Roberta Kang" in p for p in _check3(lambda t: [THIRD] if 3.5 <= t < 3.8 else
                                                    ([CHAD] if t < 2.95 else ([STEVE] if t >= 4.5 else [])), _N3_TL))


def test_n3_in_a_gap_a_speaker_last_active_over_1_s_ago_that_is_not_a_neighbour_fails() -> None:
    assert any("Chad Tindel" in p for p in _check3(lambda t: [CHAD] if t < 3.6 else ([STEVE] if t >= 4.5 else []),
                                                   _N3_TL))


# ---- review round 2 (N5): Unicode and punctuation folding ----------------------------------------------------------

@pytest.mark.parametrize("shown, want", [
    ("Jos\u00e9 Garc\u00eda", "Jose\u0301 Garcia\u0301"),     # NFC vs NFD
    ("Jose\u0301 Garcia\u0301", "Jos\u00e9 Garc\u00eda"),
    ("Jose Garcia", "Jos\u00e9 Garc\u00eda"),               # an accent dropped by OCR
    ("Pat ONeil", "Pat O'Neil"), ("Pat O\u2019Neil", "Pat O'Neil"),
    ("Ann Krihely Price", "Ann Krihely-Price"),
    ("AnnKrihelyPrice", "Ann Krihely-Price"),
])
def test_n5_unicode_apostrophes_hyphens_and_spaces_do_not_make_a_wrong_tab(shown: str, want: str) -> None:
    tl = [{"start": 0.0, "end": 8.0, "speaker": want}]
    assert _check3(lambda t: [shown], tl) == []


def test_n5_a_different_letter_is_still_a_wrong_tab() -> None:
    tl = [{"start": 0.0, "end": 8.0, "speaker": "Pat O'Neil"}]
    assert _check3(lambda t: ["Pat O'Neill"], tl)


def test_n5_a_hyphenated_tab_matches_the_same_name_with_a_space() -> None:
    tl = [{"start": 0.0, "end": 8.0, "speaker": "Ann Krihely Price", "tab": "Ann Krihely Price"}]
    assert _check3(lambda t: ["Ann Krihely-Price"], tl) == []


# ---- review round 2 (N6, N7, N8) -----------------------------------------------------------------------------------

def _stale_helper(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body: bytes, mode: int) -> None:
    _no_swiftc(monkeypatch, tmp_path)
    cache = tmp_path / "vision_ocr"
    cache.write_bytes(body)
    cache.chmod(mode)
    tmp_path.chmod(0o700)   # a cached helper is only trusted in a private directory
    monkeypatch.setattr(ct, "VISION_CACHE", cache)


@pytest.mark.real_process
@pytest.mark.parametrize("body, mode", [(b"not a binary", 0o644), (b"not a binary", 0o755), (b"#!/bin/sh\nexit 3\n", 0o755)])
def test_n6_a_cached_vision_helper_that_cannot_run_is_not_chosen_in_auto_mode(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
        body: bytes, mode: int) -> None:
    # Why: with no swiftc, a stale or broken cached helper made --ocr auto pick Vision and then die on the first frame.
    import json
    _stale_helper(monkeypatch, tmp_path, body, mode)
    tl = tmp_path / "tl.json"
    tl.write_text(json.dumps(TL))
    assert ct._vision_available() is False
    assert ct.main([*_auto_args(None), "--timeline", str(tl)], frame_at=lambda c, t, b: t) == 1
    assert "swiftc" in capsys.readouterr().err
    tpl = tmp_path / "tpl"
    tpl.mkdir()
    _tab().save(tpl / "blank.png")
    _tab(CHAD).save(tpl / f"{CHAD}.png")
    _tab(STEVE).save(tpl / f"{STEVE}.png")
    frames = lambda c, t, b: _tab(CHAD) if t < 4.3 else _tab(STEVE)   # noqa: E731
    assert ct.main([*_auto_args(tpl), "--timeline", str(tl)], frame_at=frames) == 0


@pytest.mark.real_process
def test_n6_a_cached_vision_helper_that_runs_is_chosen(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _stale_helper(monkeypatch, tmp_path, b"#!/bin/sh\nexit 0\n", 0o755)
    assert ct._vision_available() is True


def test_n6_metadata_overrides_apply_to_timeline_segments(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import json
    tl = tmp_path / "tl.json"
    tl.write_text(json.dumps([{"start": 0.0, "end": 8.0, "speaker": "Dr. Roberta Lenger Kang"}]))
    meta = tmp_path / "meta.yaml"
    meta.write_text("episode:\n  hosts: [Chad Tindel]\n  guest:\n    full_name: Dr. Roberta Lenger Kang\n"
                    "    tab_name: Bert Kang\n")
    argv = ["check-clip-tabs", "--clip", "x.mp4", "--box", "0,0,200,40", "--timeline", str(tl), "--meta", str(meta),
            "--duration", "8"]
    assert ct.main(argv, ocr=lambda t: ["Bert Kang"], frame_at=lambda c, t, b: t) == 0
    assert ct.main(argv, ocr=lambda t: ["Roberta Kang"], frame_at=lambda c, t, b: t) == 1
    assert "expected Bert Kang" in capsys.readouterr().err


def test_n6_a_segment_tab_beats_the_metadata_override(tmp_path: Path) -> None:
    import json
    tl = tmp_path / "tl.json"
    tl.write_text(json.dumps([{"start": 0.0, "end": 8.0, "speaker": "Pat Doe", "tab": "Patty Doe"}]))
    meta = tmp_path / "meta.yaml"
    meta.write_text("episode:\n  hosts: [Chad Tindel]\n  tab_names:\n    Pat Doe: Pat D Doe\n")
    argv = ["check-clip-tabs", "--clip", "x.mp4", "--box", "0,0,200,40", "--timeline", str(tl), "--meta", str(meta),
            "--duration", "8"]
    assert ct.main(argv, ocr=lambda t: ["Patty Doe"], frame_at=lambda c, t, b: t) == 0


def test_nit_a_non_string_tab_in_the_timeline_gets_a_clear_error(tmp_path: Path,
                                                                 capsys: pytest.CaptureFixture[str]) -> None:
    tl = tmp_path / "tl.json"
    tl.write_text('[{"start": 0, "end": 8, "speaker": "Chad Tindel", "tab": 5}]')
    rc = ct.main(["check-clip-tabs", "--clip", "x.mp4", "--box", "0,0,200,40", "--timeline", str(tl),
                  "--duration", "8"], ocr=lambda t: [CHAD], frame_at=lambda c, t, b: t)
    err = capsys.readouterr().err
    assert rc == 1 and "tab" in err and "AttributeError" not in err and "Traceback" not in err


def test_n8_a_failed_install_of_the_built_helper_is_a_clear_error(monkeypatch: pytest.MonkeyPatch,
                                                                  tmp_path: Path) -> None:
    cache = tmp_path / "sib" / "vision_ocr"

    def swiftc(argv, **kw):
        Path(argv[argv.index("-o") + 1]).write_text("binary")
        return subprocess.CompletedProcess(argv, 0)

    def boom(src, dst):
        raise PermissionError("read-only cache")

    monkeypatch.setattr(ct.os, "replace", boom)
    with pytest.raises(ct.TabCheckError, match="read-only cache"):
        ct._build_vision_helper(cache, run=swiftc)


def test_n8_an_unwritable_cache_directory_is_a_clear_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def boom(*a, **k):
        raise OSError("no space left")

    monkeypatch.setattr(ct.tempfile, "mkdtemp", boom)
    with pytest.raises(ct.TabCheckError, match="no space left"):
        ct._build_vision_helper(tmp_path / "sib" / "vision_ocr", run=lambda *a, **k: None)


@needs_ffmpeg
@pytest.mark.real_process
def test_n7_sample_times_stop_at_the_last_video_frame_when_the_audio_is_longer(tmp_path: Path) -> None:
    # Why: the container reports 10 s because the audio runs on, but the video ends at 7.9 s; sampling there made
    # ffmpeg return no frame and a clean clip could not be checked.
    clip = tmp_path / "long_audio.mp4"
    frames = io.BytesIO()
    for i in range(80):
        img = Image.new("RGB", (320, 240), (20, 20, 20))
        img.paste(_tab(CHAD) if i / 10 < 4.25 else _tab(STEVE), (0, 0))
        img.save(frames, "PNG")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "image2pipe", "-framerate", "10", "-c:v", "png",
                    "-i", "-", "-f", "lavfi", "-i", "sine=d=10", "-c:v", "libx264", "-crf", "10", "-pix_fmt",
                    "yuv420p", "-c:a", "aac", str(clip)], input=frames.getvalue(), check=True)
    assert 7.8 <= ct.last_video_frame_s(clip) <= 7.95
    tl = [{"start": 0.0, "end": 4.0, "speaker": CHAD}, {"start": 4.0, "end": 10.0, "speaker": STEVE}]
    assert ct.check_name_tab(clip, BOX, tl, duration_s=10.0, known_names=KNOWN, ocr=_template_ocr()) == []


def test_n7_samples_are_clamped_to_the_given_last_frame_time() -> None:
    seen: list[float] = []
    ct.check_name_tab(Path("c.mp4"), BOX, TL, duration_s=8.0, known_names=KNOWN, last_frame_s=7.0,
                      frame_at=lambda c, t, b: seen.append(t) or t, ocr=lambda t: [CHAD] if t < 4.3 else [STEVE])
    assert max(seen) == 7.0


# ---- review round 3 (M1, M4, M5, M7) ---------------------------------------------------------------------------------

def _ann():
    tl = [{"start": 0.0, "end": 4.0, "speaker": "Ann Lee", "tab": "Ann Lee"},
          {"start": 4.0, "end": 8.0, "speaker": "Jo Ann Lee", "tab": "Jo Ann Lee"}]
    return tl, ("Ann Lee", "Jo Ann Lee")


def test_m1_a_085_s_segment_shown_only_in_the_pre_roll_then_the_other_name_fails() -> None:
    # Why: Steve's name in the 0.5 s before his turn is not Steve's turn; Chad's name for all of it is a wrong tab.
    tl, _ = _short_steve(4.9)
    problems = _check3(lambda t: [STEVE] if 3.6 <= t < 4.0 else [CHAD], tl)
    assert any("never shows" in p for p in problems)


def test_m1_a_085_s_segment_shown_only_after_it_ended_fails() -> None:
    tl = [{"start": 0.0, "end": 4.0, "speaker": CHAD}, {"start": 4.0, "end": 4.85, "speaker": STEVE},
          {"start": 7.0, "end": 8.0, "speaker": CHAD}]
    shown = lambda t: ([CHAD] if t < 4.9 else [STEVE] if 5.5 <= t < 5.85 else [CHAD] if t >= 6.6 else [])  # noqa: E731
    assert any("never shows" in p for p in _check3(shown, tl))


def test_m1_a_name_half_a_second_after_the_segment_ended_still_counts() -> None:
    tl = [{"start": 0.0, "end": 4.0, "speaker": CHAD}, {"start": 4.0, "end": 4.85, "speaker": STEVE},
          {"start": 7.0, "end": 8.0, "speaker": CHAD}]
    shown = lambda t: ([CHAD] if t < 4.9 else [STEVE] if 4.9 <= t < 5.3 else [CHAD] if t >= 6.6 else [])  # noqa: E731
    assert _check3(shown, tl) == []


def test_m1_clean_edits_still_pass() -> None:
    assert _preroll_check(3.6) == []                                             # tab switches 0.4 s early
    assert _check3(lambda t: [STEVE] if t >= 4.9 else [CHAD]) == []              # tab switches 0.9 s late


def test_m4_a_known_name_nested_in_another_known_name_is_not_an_overprint() -> None:
    tl, known = _ann()
    shown = lambda t: ["Ann Lee"] if t < 4.0 else ["Jo Ann Lee"]  # noqa: E731
    assert _check3(shown, tl, known=known) == []


def test_m4_two_different_names_in_one_line_still_overprint() -> None:
    tl, known = _ann()
    problems = _check3(lambda t: ["Ann Lee Jo Ann Lee"] if 1.0 <= t < 1.3 else
                       (["Ann Lee"] if t < 4.0 else ["Jo Ann Lee"]), tl, known=(*known, CHAD))
    assert problems
    problems = _check3(lambda t: ["Ann Lee Chad Tindel"] if 1.0 <= t < 1.3 else
                       (["Ann Lee"] if t < 4.0 else ["Jo Ann Lee"]), tl, known=(*known, CHAD))
    assert any("more than one name" in p for p in problems)


def test_m5_an_empty_tab_in_the_first_second_of_the_first_segment_passes() -> None:
    assert _check3(lambda t: [] if t < 1.0 else _right(t)) == []
    late = [{"start": 2.0, "end": 4.0, "speaker": CHAD}, {"start": 4.0, "end": 8.0, "speaker": STEVE}]
    assert _check3(lambda t: [] if t < 3.0 else _right(t), late) == []


def test_m5_an_empty_tab_later_in_the_first_segment_or_a_wrong_name_early_fails() -> None:
    assert _check3(lambda t: [] if t < 1.5 else _right(t))
    assert _check3(lambda t: [STEVE] if 0.4 <= t < 0.7 else _right(t))


_M5_GAP = [{"start": 0.0, "end": 2.0, "speaker": CHAD}, {"start": 5.0, "end": 8.0, "speaker": STEVE}]


def _m5_shown(gap_s_start: float):
    return lambda t: [CHAD] if t < 3.0 or gap_s_start <= t < gap_s_start + 0.6 else ([] if t < gap_s_start else [STEVE])


def test_m5_the_previous_speakers_name_after_a_gap_longer_than_1_s_fails() -> None:
    problems = _check3(_m5_shown(5.0), _M5_GAP)
    assert any("expected Steve Mayzak" in p for p in problems)


def test_m5_the_previous_speakers_name_after_a_gap_of_up_to_1_s_may_linger() -> None:
    tl = [{"start": 0.0, "end": 4.0, "speaker": CHAD}, {"start": 4.8, "end": 8.0, "speaker": STEVE}]
    assert _check3(lambda t: [CHAD] if t < 5.5 else [STEVE], tl) == []


# ---- review round 3 (M7): the cached Vision helper is only run when it is ours and private -----------------------

def _cached(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: int, dir_mode: int = 0o700):
    """A cached helper that, if executed, leaves a marker file."""
    import sys
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(ct.shutil, "which", lambda name: None)
    d = tmp_path / "cache"
    d.mkdir()
    cache = d / "vision_ocr"
    marker = tmp_path / "ran"
    cache.write_text(f"#!/bin/sh\ntouch {marker}\nexit 0\n")
    cache.chmod(mode)
    d.chmod(dir_mode)
    monkeypatch.setattr(ct, "VISION_CACHE", cache)
    return cache, marker


@pytest.mark.real_process
def test_m7_an_owned_private_cached_helper_is_trusted_and_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, marker = _cached(monkeypatch, tmp_path, 0o755)
    assert ct._vision_available() is True and marker.exists()


@pytest.mark.real_process
@pytest.mark.parametrize("mode, dir_mode", [(0o775, 0o700), (0o757, 0o700), (0o777, 0o700), (0o755, 0o755),
                                            (0o755, 0o770), (0o755, 0o707)])
def test_m7_a_writable_helper_or_a_shared_directory_is_not_executed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                    mode: int, dir_mode: int) -> None:
    # Why: another user could replace the file and get code run as the owner by the next tab check.
    _, marker = _cached(monkeypatch, tmp_path, mode, dir_mode)
    assert ct._vision_available() is False and not marker.exists()


@pytest.mark.real_process
def test_m7_a_helper_owned_by_someone_else_is_not_executed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import os
    _, marker = _cached(monkeypatch, tmp_path, 0o755)
    monkeypatch.setattr(os, "getuid", lambda: os.stat(tmp_path).st_uid + 1)
    assert ct._vision_available() is False and not marker.exists()


@pytest.mark.real_process
def test_m7_an_untrusted_cached_helper_is_rebuilt_not_executed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from PIL import Image as PILImage
    cache, marker = _cached(monkeypatch, tmp_path, 0o777)
    monkeypatch.setattr(ct, "_vision_bin", None)
    built: list[Path] = []

    def fake_build(path, run=None):
        built.append(path)
        path.write_text("#!/bin/sh\necho 'Chad Tindel'\n")
        path.chmod(0o700)

    monkeypatch.setattr(ct, "_build_vision_helper", fake_build)
    assert ct.vision_ocr(PILImage.new("RGB", (40, 20), "white")) == ["Chad Tindel"]
    assert built == [cache] and not marker.exists()


@pytest.mark.real_process
def test_m7_a_helper_that_is_still_untrusted_after_the_rebuild_is_an_error(monkeypatch: pytest.MonkeyPatch,
                                                                           tmp_path: Path) -> None:
    from PIL import Image as PILImage
    _, marker = _cached(monkeypatch, tmp_path, 0o777)
    monkeypatch.setattr(ct, "_vision_bin", None)
    monkeypatch.setattr(ct, "_build_vision_helper", lambda path, run=None: None)
    with pytest.raises(ct.TabCheckError, match="trust|owned|writable"):
        ct.vision_ocr(PILImage.new("RGB", (40, 20), "white"))
    assert not marker.exists()


def test_m7_a_built_helper_is_private_and_its_directory_is_made_0700(tmp_path: Path) -> None:
    import os
    import stat
    cache = tmp_path / "sib" / "vision_ocr"
    cache.parent.mkdir(mode=0o755)
    os.chmod(cache.parent, 0o755)

    def swiftc(argv, **kw):
        out = Path(argv[argv.index("-o") + 1])
        out.write_text("binary")
        out.chmod(0o777)
        return subprocess.CompletedProcess(argv, 0)

    ct._build_vision_helper(cache, run=swiftc)
    assert stat.S_IMODE(cache.stat().st_mode) & 0o077 == 0
    assert stat.S_IMODE(cache.parent.stat().st_mode) == 0o700
    assert ct._helper_trusted(cache)
