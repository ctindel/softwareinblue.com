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

@pytest.mark.parametrize("ok", ["NEW", "EP 46", "PART 2", "A", "x" * 12, "~!@#$%^&*()_", "", None])
def test_schema_accepts_short_badge_text_or_empty(ok) -> None:
    assert validate_metadata(_with_badge(ok)) == []


@pytest.mark.parametrize("bad", ["x" * 13, "y" * 40, "A\nB", "A\tB", "A\x00B", "  ", " NEW", "NEW ", "A\x7fB", 7, True, ["NEW"]])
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
def test_no_badge_tagline_block_is_inside_the_canvas(exp, variant, w, h) -> None:
    img = exp.render(variant, w, h)
    x0, y0, x1, y1 = _tagline_box(exp, img, variant)
    assert 0 <= x0 and x1 < w and 0 <= y0 and y1 < h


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


# ---- F-2: the thumbnail font (SF Pro) must be able to draw the text -------------------------------

@pytest.mark.parametrize("bad", ["日本語", "NEW\u2764", "\U0001F525 NEW", "Caf\u00e9", "EP\u00a046", "NEW\u200b"])
def test_schema_rejects_non_ascii_badge_with_a_clear_error(bad) -> None:
    # Why: a CJK, emoji or accented badge passed validation and drew tofu boxes on a published thumbnail.
    errs = validate_metadata(_with_badge(bad))
    assert errs and all("printable ASCII" in e and "thumbnail font" in e for e in errs), errs


# ---- F-3 / F-6: layout pins -------------------------------------------------------------------

NAVY = (11, 31, 63)
CORN = (100, 149, 237)
WIDE = [(1920, 1080), (2560, 1440)]


def _text_panel_clusters(img: Image.Image, text_w: int) -> list[tuple[int, int]]:
    """(top, bottom) of each run of rows holding any non-background pixel in the navy text panel."""
    px = img.convert("RGB").load()
    bg = px[2, img.height // 2]
    rows = [any(px[x, y] != bg for x in range(0, text_w, 3)) for y in range(img.height)]
    out, start = [], None
    for y, on in enumerate(rows + [False]):
        if on and start is None:
            start = y
        if not on and start is not None:
            out.append((start, y - 1))
            start = None
    return out


@pytest.mark.parametrize("variant", ["d1", "d2"])
@pytest.mark.parametrize("w,h", WIDE)
def test_wide_no_badge_block_is_vertically_centred_between_top_and_footer(exp, variant, w, h) -> None:
    # Why: with no pill the block is centred in the panel; a top-aligned block or one that still
    # reserves the pill's height leaves unequal space above and below.
    cl = _text_panel_clusters(exp.render(variant, w, h), round(w * 0.58))
    footer_top = cl[-2][0]            # wordmark row; the last cluster is the EPISODE # row
    block_top, block_bottom = cl[0][0], cl[-3][1]
    above, below = block_top, footer_top - block_bottom
    assert abs(above - below) < 0.04 * h, (above, below)


@pytest.mark.parametrize("variant,w,h,min_h", [("d1", 1080, 1080, 650), ("d2", 1080, 1080, 650),
                                                ("d1", 3000, 3000, 1800), ("d2", 3000, 3000, 1800)])
def test_square_without_badge_gives_the_tagline_all_the_room(exp, variant, w, h, min_h) -> None:
    # Why: pins the size the freed room allows on Episode 45 (measured 665 px and 1852 px). A layout
    # that kept any constant for the pill would shrink it.
    box = _tagline_box(exp, exp.render(variant, w, h), variant, skip_top=0.05)
    assert box[3] - box[1] >= min_h, box


def _ink(img: Image.Image, color) -> "set[int]":
    px = img.convert("RGB").load()
    return {y for y in range(img.height) for x in range(0, img.width, 2)
            if px[x, y] in ((255, 255, 255), color)}


@pytest.mark.parametrize("variant", ["d1", "d2"])
@pytest.mark.parametrize("w,h", ALL_SIZES)
def test_tagline_ends_above_the_real_footer_for_every_size(exp, variant, w, h) -> None:
    # Why: scanning only to 84% of the height ignored exactly the pixels a tagline overlapping the
    # footer would occupy. The footer top is found from its own cornflower "in blue?" (D1 has no other
    # cornflower); the rows just above it must hold no tagline ink.
    d1 = exp.render("d1", w, h).convert("RGB")
    px = d1.load()
    corn_rows = [y for y in range(h // 2, h) for x in range(0, w, 1) if px[x, y] == CORN]
    assert corn_rows, "footer wordmark not found"
    footer_top = min(corn_rows)
    img = exp.render(variant, w, h)
    ink_rows = _ink(img.crop((0, 0, w, footer_top)), (220, 38, 38) if variant == "d1" else CORN)
    gap = max(2, round(h * 0.01))
    clash = [y for y in range(footer_top - gap, footer_top) if y in ink_rows]
    assert not clash, f"tagline ink within {gap}px of the footer top {footer_top}: rows {clash}"
