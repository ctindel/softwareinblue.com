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
        img = gct.render_clip_quote(exp, QUOTE, HIGHLIGHT, w, h, "d2")
        assert img.size == (w, h)


def test_there_is_no_red_highlight_style(exp) -> None:
    # Why: the owner's rule is the blue highlight on every thumbnail; a red card must not be producible.
    assert gct.STYLES == ("d2",)
    with pytest.raises(ValueError, match="unknown style"):
        gct.render_clip_quote(exp, QUOTE, HIGHLIGHT, 1080, 1080, "d1")
    for _name, w, h in gct.CLIP_SIZES:
        assert _count(gct.render_clip_quote(exp, QUOTE, HIGHLIGHT, w, h, "d2"), (220, 38, 38)) == 0


def test_d2_uses_cornflower_highlight(exp) -> None:
    corn = _count(gct.render_clip_quote(exp, QUOTE, HIGHLIGHT, 1920, 1080, "d2"), (100, 149, 237))
    none = _count(gct.render_clip_quote(exp, QUOTE, None, 1920, 1080, "d2"), (100, 149, 237))
    assert corn > none + 2000, (corn, none)


def test_highlight_must_be_verbatim_substring(exp) -> None:
    with pytest.raises(ValueError, match="verbatim"):
        gct.render_clip_quote(exp, QUOTE, "not in quote", 1080, 1080, "d2")


def test_render_clip_set_writes_every_quote_style_and_size(exp, tmp_path: Path) -> None:
    quotes = [{"quote": QUOTE, "highlight": HIGHLIGHT},
              {"quote": "Second quote here", "highlight": "Second"},
              {"quote": "Third one", "highlight": "Third"}]
    written = gct.render_clip_set(exp, 4, quotes, out_root=tmp_path)
    assert len(written) == 3 * 3  # quotes × sizes, blue only
    assert not list(tmp_path.rglob("d1-*"))
    q1 = tmp_path / "clip4" / "q1"
    assert (q1 / "d2-vertical-1080x1920-blue.png").exists()
    assert (q1 / "d2-wide-1920x1080-blue.png").exists()
    assert (q1 / "d2-square-1080x1080-blue.png").exists()


def test_highlight_ending_in_a_symbol_paints_its_rectangle(exp) -> None:
    # The matcher used \\b word boundaries, which never hold after '%' when a
    # space follows, so "6%" silently painted nothing. It must paint now.
    corn = _count(gct.render_clip_quote(exp, "Our rate is 6% today", "6%", 1080, 1080, "d2"), (100, 149, 237))
    none = _count(gct.render_clip_quote(exp, "Our rate is 6% today", None, 1080, 1080, "d2"), (100, 149, 237))
    assert corn > none + 500, (corn, none)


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



# ---- optional badge on clip cards (same rule as the D1/D2 episode thumbnails) ----------------

RED = (220, 38, 38)


def _red_in_corner(img: Image.Image, w: int, h: int) -> int:
    box = img.convert("RGB").crop((0, 0, round(w * 0.30), round(h * 0.12)))
    return sum(1 for px in box.getdata() if px == RED)


@pytest.mark.parametrize("style", ["d2"])
@pytest.mark.parametrize("name,w,h", gct.CLIP_SIZES)
def test_clip_card_has_no_pill_by_default_and_one_when_the_episode_sets_a_badge(
        exp, monkeypatch, style, name, w, h) -> None:
    # Why: the stale-label concern for episode thumbnails applies to clip cards too; the single
    # source is the episode's youtube.thumbnail_badge, exposed as exp.BADGE_TEXT.
    assert exp.BADGE_TEXT == ""
    # no highlight, so any red in the corner can only be the pill
    assert _red_in_corner(gct.render_clip_quote(exp, QUOTE, None, w, h, style), w, h) == 0
    monkeypatch.setattr(exp, "BADGE_TEXT", "EP 46")
    assert _red_in_corner(gct.render_clip_quote(exp, QUOTE, None, w, h, style), w, h) > 300


def test_clip_pill_width_follows_the_configured_text(exp, monkeypatch) -> None:
    def right_edge(text):
        monkeypatch.setattr(exp, "BADGE_TEXT", text)
        img = gct.render_clip_quote(exp, QUOTE, None, 1920, 1080, "d2").convert("RGB").crop((0, 0, 800, 150))
        xs = [x for x in range(img.width) for y in range(img.height) if img.getpixel((x, y)) == RED]
        return max(xs)
    assert right_edge("PART 2 OF 3") > right_edge("NEW") + 40


def test_clip_card_differs_from_the_badged_one_only_in_the_badge_box_on_vertical(exp, monkeypatch) -> None:
    # Why: on 9:16 the text block is bottom-anchored and unconstrained, so removing the pill must not
    # move anything else.
    from PIL import ImageChops
    plain = gct.render_clip_quote(exp, QUOTE, HIGHLIGHT, 1080, 1920, "d2")
    monkeypatch.setattr(exp, "BADGE_TEXT", "NEW")
    badged = gct.render_clip_quote(exp, QUOTE, HIGHLIGHT, 1080, 1920, "d2")
    box = ImageChops.difference(plain, badged).getbbox()
    assert box is not None and box[2] < 1080 * 0.30 and box[3] < 1920 * 0.10, box


def test_wide_clip_card_without_pill_centres_the_block_in_the_freed_space(exp, monkeypatch) -> None:
    def block_top(img):
        px = img.convert("RGB").load()
        bg = px[2, 540]
        return next(y for y in range(img.height) if any(px[x, y] != bg for x in range(0, 1100, 3)))
    none = block_top(gct.render_clip_quote(exp, QUOTE, HIGHLIGHT, 1920, 1080, "d2"))
    monkeypatch.setattr(exp, "BADGE_TEXT", "NEW")
    badged_img = gct.render_clip_quote(exp, QUOTE, HIGHLIGHT, 1920, 1080, "d2")
    # the pill is the first ink when drawn; compare against the first row below it
    px = badged_img.convert("RGB").load()
    pill_bottom = max(y for y in range(300) if px[84, y] == RED)
    badged_top = next(y for y in range(pill_bottom + 2, 1080)
                      if any(px[x, y] != px[2, 540] for x in range(0, 1100, 3)))
    assert none < badged_top - 10, (none, badged_top)


@pytest.mark.parametrize("style", ["d2"])
def test_square_clip_card_without_pill_uses_the_room_the_pill_would_take(exp, style) -> None:
    # Why: on 1:1 the pill's height and 16*s margin limit the tagline size; with no pill the block
    # grows into that room (measured 671 px against 568 px with the pill). A layout that still
    # reserved the margin would be smaller.
    img = gct.render_clip_quote(exp, QUOTE, None, 1080, 1080, style).convert("RGB")
    px = img.load()
    ys = [y for y in range(130, 900) for x in range(0, 1080, 3) if px[x, y] == (255, 255, 255)]
    assert max(ys) - min(ys) >= 640, (min(ys), max(ys))
