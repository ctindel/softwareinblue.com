"""Optional red pill ("NEW") on the D1/D2 thumbnails: schema, loader and render.

Why: the generator used to hardcode a "NEW" pill on every D1/D2 thumbnail, which looks stale as an
episode ages. The owner decided: no badge unless the episode metadata sets `youtube.thumbnail_badge`.
Renders are in memory only (no file under hugosite/static or design/generated is written); Episode 45
has a tracked headshot, like the other thumbnail tests.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest
import yaml
from PIL import Image

from scripts.podcast_lib.episode_meta import EpisodeMetaError, load_episode_meta
from scripts.podcast_lib.episode_schema import validate_metadata

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "design"))

RED = (220, 38, 38)
BASE = {"schema_version": 1,
        "episode": {"number": 46, "tagline": "Sell like a human", "tagline_highlight": "human"}}


def _with_badge(value) -> dict:
    m = copy.deepcopy(BASE)
    m["youtube"] = {"thumbnail_badge": value}
    return m


# ---- schema and loader (no fonts needed) ----------------------------------------------------

@pytest.mark.parametrize("ok", ["NEW", "EP 46", "A", "x" * 12, "", None])
def test_schema_accepts_short_badge_text_or_empty(ok) -> None:
    assert validate_metadata(_with_badge(ok)) == []


@pytest.mark.parametrize("bad", ["x" * 13, "y" * 40, "A\nB", "A\tB", "A\x00B", "  ", " NEW", "NEW ", 7, True, ["NEW"]])
def test_schema_rejects_bad_badge(bad) -> None:
    errs = validate_metadata(_with_badge(bad))
    assert errs and all(e.startswith("youtube.thumbnail_badge:") for e in errs), errs


def test_defaults_file_may_not_set_a_badge() -> None:
    # Why: a channel default would be silently ignored (the badge is read from the episode only).
    assert validate_metadata({"youtube": {"thumbnail_badge": "NEW"}}, is_defaults=True)


def test_loader_reads_badge_and_defaults_to_none(tmp_path: Path) -> None:
    p = tmp_path / "SIB_E46_metadata.yaml"
    p.write_text(yaml.safe_dump(BASE), encoding="utf-8")
    assert load_episode_meta(p).thumbnail_badge == ""
    p.write_text(yaml.safe_dump(_with_badge("EP 46")), encoding="utf-8")
    assert load_episode_meta(p).thumbnail_badge == "EP 46"
    p.write_text(yaml.safe_dump(_with_badge("x" * 40)), encoding="utf-8")
    with pytest.raises(EpisodeMetaError, match="thumbnail_badge"):
        load_episode_meta(p)


# ---- rendering -------------------------------------------------------------------------------

SIZES = [(1920, 1080), (1080, 1080), (1080, 1920)]


@pytest.fixture(scope="module")
def exp():
    if not Path("/System/Library/Fonts/SFNS.ttf").exists():
        pytest.skip("SF Pro (SFNS.ttf) is macOS-only")
    import gen_clip_thumbnails as gct
    return gct.load_exports("45", "robertakang")


def _red_in_corner(img: Image.Image, w: int, h: int) -> int:
    """Red pixels in the top-left badge region: the first 12% of height and 20% of width."""
    box = img.convert("RGB").crop((0, 0, round(w * 0.20), round(h * 0.12)))
    return sum(1 for px in box.getdata() if all(abs(a - b) <= 6 for a, b in zip(px, RED)))


@pytest.mark.parametrize("variant", ["d1", "d2"])
@pytest.mark.parametrize("w,h", SIZES)
def test_no_badge_by_default_and_badge_when_configured(exp, monkeypatch, variant, w, h) -> None:
    assert exp.BADGE_TEXT == "", "default must be no badge"
    assert _red_in_corner(exp.render(variant, w, h), w, h) == 0
    monkeypatch.setattr(exp, "BADGE_TEXT", "NEW")
    assert _red_in_corner(exp.render(variant, w, h), w, h) > 300


@pytest.mark.parametrize("variant", ["d1", "d2"])
def test_badge_width_follows_the_configured_text(exp, monkeypatch, variant) -> None:
    # Why: the pill is measured from the string, not a fixed "NEW" width.
    def red_cols(text):
        monkeypatch.setattr(exp, "BADGE_TEXT", text)
        img = exp.render(variant, 1920, 1080).convert("RGB").crop((0, 0, 700, 130))
        xs = [x for x in range(img.width) for y in range(img.height) if img.getpixel((x, y)) == RED]
        return max(xs) if xs else 0
    assert red_cols("EP 46 LIVE") > red_cols("NEW") + 40


ALL_SIZES = [(w, h) for _n, w, h in [("", 1920, 1080), ("", 2560, 1440), ("", 1500, 500), ("", 851, 315),
                                    ("", 1128, 191), ("", 3000, 3000), ("", 1080, 1920)]]


@pytest.mark.parametrize("variant", ["d1", "d2"])
@pytest.mark.parametrize("w,h", ALL_SIZES)
def test_every_generator_size_has_no_red_pill_without_badge(exp, variant, w, h) -> None:
    assert exp.RENDER_TARGETS and {(w_, h_) for _n, w_, h_ in exp.RENDER_TARGETS} >= {(w, h)}
    assert _red_in_corner(exp.render(variant, w, h), w, h) == 0


def _tagline_box(exp, img: Image.Image, variant: str, skip_top: float = 0.01) -> tuple[int, int, int, int]:
    """Bounding box of the white tagline pixels, excluding the footer (bottom 16%) and the photo side.
    `skip_top` hides the pill's white text when a badge is drawn."""
    w, h = img.size
    px = img.convert("RGB").load()
    x_max = round(w * 0.58) if w > h * 1.2 else w
    ys, xs = [], []
    for y in range(round(h * skip_top), round(h * 0.84)):
        for x in range(0, x_max, 2):
            if px[x, y] == (255, 255, 255):
                ys.append(y)
                xs.append(x)
    return min(xs), min(ys), max(xs), max(ys)


@pytest.mark.parametrize("variant", ["d1", "d2"])
@pytest.mark.parametrize("w,h", SIZES)
def test_no_badge_tagline_block_is_inside_canvas_and_clear_of_footer(exp, variant, w, h) -> None:
    img = exp.render(variant, w, h)
    x0, y0, x1, y1 = _tagline_box(exp, img, variant)
    assert 0 <= x0 and x1 < w and 0 <= y0 and y1 < h
    # Footer (wordmark + EPISODE #) starts below this line; the tagline must end above it.
    assert y1 < h * 0.84


def test_wide_no_badge_block_is_not_pushed_down_by_a_reserved_badge_gap(exp, monkeypatch) -> None:
    # Why: with no pill, the 16:9 text block is centred in the space the pill used to take, so it moves up
    # by about half the pill's height relative to the badged layout, never down.
    w, h = 1920, 1080
    none = _tagline_box(exp, exp.render("d1", w, h), "d1", skip_top=0.12)
    monkeypatch.setattr(exp, "BADGE_TEXT", "NEW")
    badged = _tagline_box(exp, exp.render("d1", w, h), "d1", skip_top=0.12)
    assert none[1] <= badged[1] - 10 and none[3] <= badged[3] - 10, (none, badged)


@pytest.mark.parametrize("variant", ["d1", "d2"])
@pytest.mark.parametrize("w,h", [(1080, 1920)])
def test_default_render_differs_from_badged_render_only_in_the_badge_box(exp, monkeypatch, variant, w, h) -> None:
    # Why: removing the pill must not disturb anything else on the bottom-anchored layouts.
    plain = exp.render(variant, w, h).convert("RGB")
    monkeypatch.setattr(exp, "BADGE_TEXT", "NEW")
    badged = exp.render(variant, w, h).convert("RGB")
    from PIL import ImageChops
    box = ImageChops.difference(plain, badged).getbbox()
    assert box is not None, "the badge must change something"
    assert box[2] < w * 0.25 and box[3] < h * 0.10, box


@pytest.mark.parametrize("variant", ["d1", "d2"])
def test_square_without_badge_uses_the_room_the_pill_reserved(exp, monkeypatch, variant) -> None:
    # Why: on 1:1 the pill's reserved height limited the tagline size; with no pill the block grows into that
    # room (a layout that still reserved it would not), and must stay inside the canvas.
    w = h = 1080
    none = _tagline_box(exp, exp.render(variant, w, h), variant, skip_top=0.12)
    monkeypatch.setattr(exp, "BADGE_TEXT", "NEW")
    badged = _tagline_box(exp, exp.render(variant, w, h), variant, skip_top=0.12)
    assert (none[3] - none[1]) >= (badged[3] - badged[1]) + 50, (none, badged)
    assert none[3] < h * 0.84
