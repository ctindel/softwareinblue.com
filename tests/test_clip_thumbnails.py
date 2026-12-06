"""Clip thumbnails: sizes, output layout, and that the highlight is painted.

Uses Episode45's committed BG-removed headshot (robertakang-nobg.png) since
no Episode46 headshot exists yet. Needs SF Pro (macOS), like gen_sib_exports.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from PIL import Image

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "design"))

import gen_clip_thumbnails as gct  # noqa: E402

pytestmark = pytest.mark.skipif(
    not Path("/System/Library/Fonts/SFNS.ttf").exists(),
    reason="SF Pro (SFNS.ttf) is macOS-only; gen_sib_exports requires it",
)

QUOTE = "Standardized tests are a physical violence"
HIGHLIGHT = "physical violence"


@pytest.fixture(scope="module")
def exp():
    return gct.load_exports("45", "robertakang")


def _count(img: Image.Image, rgb: tuple[int, int, int]) -> int:
    return sum(1 for px in img.convert("RGB").getdata() if px == rgb)


def test_sizes_are_exact(exp) -> None:
    for _name, w, h in gct.CLIP_SIZES:
        img = gct.render_clip_quote(exp, QUOTE, HIGHLIGHT, w, h, "d1")
        assert img.size == (w, h)


def test_highlight_is_painted_in_style_color(exp) -> None:
    red = _count(gct.render_clip_quote(exp, QUOTE, HIGHLIGHT, 1080, 1920, "d1"), (220, 38, 38))
    no_hl = _count(gct.render_clip_quote(exp, QUOTE, None, 1080, 1920, "d1"), (220, 38, 38))
    # The "NEW" badge is red in both; the extra red pixels come from the rectangle.
    assert red > no_hl + 2000, (red, no_hl)


def test_d2_uses_cornflower_highlight(exp) -> None:
    corn = _count(gct.render_clip_quote(exp, QUOTE, HIGHLIGHT, 1920, 1080, "d2"), (100, 149, 237))
    none = _count(gct.render_clip_quote(exp, QUOTE, None, 1920, 1080, "d2"), (100, 149, 237))
    assert corn > none + 2000, (corn, none)


def test_highlight_must_be_verbatim_substring(exp) -> None:
    with pytest.raises(ValueError, match="verbatim"):
        gct.render_clip_quote(exp, QUOTE, "not in quote", 1080, 1080, "d1")


def test_render_clip_set_writes_every_quote_style_and_size(exp, tmp_path: Path) -> None:
    quotes = [{"quote": QUOTE, "highlight": HIGHLIGHT},
              {"quote": "Second quote here", "highlight": "Second"},
              {"quote": "Third one", "highlight": "Third"}]
    written = gct.render_clip_set(exp, 4, quotes, out_root=tmp_path)
    assert len(written) == 3 * 2 * 3  # quotes × styles × sizes
    q1 = tmp_path / "clip4" / "q1"
    assert (q1 / "d1-vertical-1080x1920.png").exists()
    assert (q1 / "d2-wide-1920x1080.png").exists()
    assert (q1 / "d1-square-1080x1080.png").exists()


def test_highlight_ending_in_a_symbol_paints_its_rectangle(exp) -> None:
    # The matcher used \\b word boundaries, which never hold after '%' when a
    # space follows, so "6%" silently painted nothing. It must paint now.
    red = _count(gct.render_clip_quote(exp, "Our rate is 6% today", "6%", 1080, 1080, "d1"), (220, 38, 38))
    none = _count(gct.render_clip_quote(exp, "Our rate is 6% today", None, 1080, 1080, "d1"), (220, 38, 38))
    assert red > none + 500, (red, none)


def test_hl_re_matches_whole_words_only_like_the_old_boundary_rule(exp) -> None:
    pat = exp._hl_re("rate")
    assert pat.search("Our rate is") is not None
    assert pat.search("Our rates are") is None
    assert pat.search("Our RATE is") is not None  # case-insensitive
    assert exp._hl_re("6%").search("only 6% of them") is not None
    assert exp._hl_re("6%").search("only 16% of them") is None


# ---- main(): both quotes.json shapes, clip inference, episode validation ---

class _FakeExports:
    OUT_DIR = "unused"


@pytest.fixture
def rendered(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple] = []
    loaded: list[tuple] = []

    def fake_load(ep, slug):
        loaded.append((ep, slug))
        return _FakeExports()

    def fake_render(exp, clip_number, quotes, out_root=None):
        calls.append((clip_number, quotes))
        return [Path(f"/x/clip{clip_number}.png")]

    monkeypatch.setattr(gct, "load_exports", fake_load)
    monkeypatch.setattr(gct, "render_clip_set", fake_render)
    return calls, loaded


def _write_quotes(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload))
    return path


def test_main_accepts_per_clip_quotes_json_and_infers_the_clip(tmp_path: Path, rendered) -> None:
    calls, _ = rendered
    quotes = [{"quote": QUOTE, "highlight": HIGHLIGHT}]
    path = _write_quotes(tmp_path / "clips" / "clip7" / "quotes.json",
                         {"slice_sha256": "abc", "quotes": quotes})
    assert gct.main(["gen", "46", "jennywhite", str(path), "--i-reviewed-these"]) == 0
    assert calls == [(7, quotes)]


def test_main_refuses_quotes_that_are_not_marked_reviewed(tmp_path: Path, rendered) -> None:
    calls, _ = rendered
    path = _write_quotes(tmp_path / "clips" / "clip7" / "quotes.json",
                         {"quotes": [{"quote": QUOTE, "highlight": HIGHLIGHT}]})
    assert gct.main(["gen", "46", "jennywhite", str(path)]) == 2
    assert calls == []


def test_main_accepts_quotes_marked_reviewed_in_the_file(tmp_path: Path, rendered) -> None:
    calls, _ = rendered
    quotes = [{"quote": QUOTE, "highlight": HIGHLIGHT}]
    path = _write_quotes(tmp_path / "clips" / "clip7" / "quotes.json",
                         {"reviewed": True, "quotes": quotes})
    assert gct.main(["gen", "46", "jennywhite", str(path)]) == 0
    assert calls == [(7, quotes)]


def test_main_explicit_clip_overrides_the_inferred_one(tmp_path: Path, rendered) -> None:
    calls, _ = rendered
    quotes = [{"quote": QUOTE, "highlight": HIGHLIGHT}]
    path = _write_quotes(tmp_path / "quotes.json", {"quotes": quotes})
    assert gct.main(["gen", "46", "jennywhite", str(path), "--clip", "3", "--i-reviewed-these"]) == 0
    assert calls == [(3, quotes)]


def test_main_without_a_clip_number_fails_loud(tmp_path: Path, rendered) -> None:
    calls, _ = rendered
    path = _write_quotes(tmp_path / "quotes.json", {"quotes": [{"quote": QUOTE, "highlight": HIGHLIGHT}]})
    assert gct.main(["gen", "46", "jennywhite", str(path)]) == 2
    assert calls == []


def test_main_accepts_the_legacy_dict_keyed_by_clip(tmp_path: Path, rendered) -> None:
    calls, _ = rendered
    quotes = [{"quote": QUOTE, "highlight": HIGHLIGHT}]
    path = _write_quotes(tmp_path / "all.json", {"1": {"quotes": quotes}, "2": {"quotes": quotes}})
    assert gct.main(["gen", "46", "jennywhite", str(path), "--clip", "2", "--i-reviewed-these"]) == 0
    assert [c[0] for c in calls] == [2]


def test_main_rejects_fractional_episode_ids_before_loading_anything(tmp_path: Path, rendered) -> None:
    calls, loaded = rendered
    path = _write_quotes(tmp_path / "clips" / "clip1" / "quotes.json", {"quotes": []})
    assert gct.main(["gen", "23.5", "guest", str(path)]) == 2
    assert loaded == [] and calls == []


def test_main_clip_flag_as_the_last_argument_is_a_clean_error(tmp_path: Path, rendered) -> None:
    calls, _ = rendered
    path = _write_quotes(tmp_path / "clips" / "clip1" / "quotes.json",
                         {"quotes": [{"quote": QUOTE, "highlight": HIGHLIGHT}]})
    assert gct.main(["gen", "46", "jennywhite", str(path), "--clip"]) == 2
    assert calls == []


def test_main_bad_quotes_json_is_a_clean_error(tmp_path: Path, rendered) -> None:
    calls, _ = rendered
    path = tmp_path / "clips" / "clip1" / "quotes.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    assert gct.main(["gen", "46", "jennywhite", str(path)]) == 2
    assert calls == []


def test_main_legacy_keyed_format_ignores_the_reviewed_marker(tmp_path: Path, rendered) -> None:
    calls, _ = rendered
    quotes = [{"quote": QUOTE, "highlight": HIGHLIGHT}]
    path = _write_quotes(tmp_path / "all.json", {"reviewed": True, "1": {"quotes": quotes}})
    assert gct.main(["gen", "46", "jennywhite", str(path), "--clip", "1"]) == 0
    assert calls == [(1, quotes)]

