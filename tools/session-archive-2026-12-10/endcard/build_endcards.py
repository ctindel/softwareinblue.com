#!/usr/bin/env python3
"""Build the two Software in Blue end-card PNGs (16:9 and 9:16).

Run with: python3 -I build_endcards.py
Inputs are read-only. No video is read or rendered. Outputs overwrite the two PNGs.
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont

BG = (100, 149, 237)  # #6495ED cornflower blue
WHITE = (255, 255, 255)
BLACK = (0, 0, 0)  # #000000 site/handle text
INK = (16, 24, 48)  # dark heading colour on the white panel
SS = 4  # supersampling factor for anti-aliased rounded masks

ART = Path("/Users/ctindel/Documents/Business/Software_in_Blue/Logos/SIB_Podcast_Cover_3000x3000_with_overlay.png")
FONT = Path("/Users/ctindel/src/softwareinblue.com/design/fonts/Futurama-Bold.ttf")
# Futurama's own "@" has overlapping inner contours that render as a double image.
# Only that glyph is taken from a clean bold fallback; everything else stays Futurama.
FALLBACK_AT_FONT = Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf")
LOGOS = Path("/Users/ctindel/Documents/Business/Software_in_Blue/IntroOutroTransitions/Service_Logos")
OUT = Path("/Users/ctindel/Documents/Business/Software_in_Blue/IntroOutroTransitions")

# (label, source file, crop mode). "circle" keeps the badge of a wordmark; "rightmost_square" keeps the 'in' square.
ICONS = [
    ("YouTube", LOGOS / "Official/yt_logo_rgb_dark.png", None),
    ("Spotify", LOGOS / "Spotify_Logo/Spotify_Primary_Logo_RGB_Green.png", None),
    ("Apple Podcasts", LOGOS / "Apple_Podcasts_Logo/Apple_Podcasts_Icon_RGB_CI_082526.png", None),
    ("Facebook", LOGOS / "Facebook/Primary Logo/Facebook_Logo_Primary.png", None),
    ("Instagram", LOGOS / "Instagram/01 Gradient Glyph/Instagram_Glyph_Gradient.png", None),
    ("LinkedIn", LOGOS / "LinkedIn/LI-Logo.png", "rightmost_square"),
]
MISSING_LOGOS: list[str] = []


@dataclass
class Layout:
    name: str
    w: int
    h: int
    art_xy: tuple[int, int]
    art_size: int
    art_radius_frac: float  # 0 = square corners
    col_x: int  # left edge of the content column
    col_w: int  # width of the content column
    col_pad: int  # inner padding on each side of the column
    site_max_size: int
    handle_max_size: int
    heading_max_size: int
    icon_box: int
    icon_gap: int
    panel_pad_x: int
    panel_pad_y: int
    panel_gap: int  # heading -> icons
    gap_site: int  # gap above website line (portrait only uses stack_top)
    gap_handle: int  # website -> handle
    gap_panel: int  # handle -> panel
    stack_top: int | None  # explicit top of text stack; None = vertically centred
    notes: dict = field(default_factory=dict)


def font(size: int, path: Path = FONT) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(path), size)


def ink_ls(f: ImageFont.FreeTypeFont, text: str) -> tuple[float, float, float, float]:
    """Ink (left, top, right, bottom) relative to the baseline origin (anchor 'ls')."""
    return f.getbbox(text, anchor="ls")


def fit_font(text: str, max_w: int, max_size: int) -> ImageFont.FreeTypeFont:
    """Largest Futurama size (<= max_size) whose ink width fits max_w."""
    for size in range(max_size, 8, -1):
        f = font(size)
        left, _, right, _ = ink_ls(f, text)
        if right - left <= max_w:
            return f
    raise ValueError(f"cannot fit {text!r} in {max_w}px")


def draw_line(draw: ImageDraw.ImageDraw, cx: float, top: float, text: str,
              f: ImageFont.FreeTypeFont, fill: tuple[int, ...]) -> float:
    """Ink-centre text on cx with its ink top at `top`. Returns the ink bottom."""
    left, t, right, b = ink_ls(f, text)
    baseline = top - t
    draw.text((cx - (left + right) / 2, baseline), text, font=f, fill=fill, anchor="ls")
    return top + (b - t)


def draw_handle(draw: ImageDraw.ImageDraw, cx: float, top: float, text: str,
                f: ImageFont.FreeTypeFont, fill: tuple[int, ...]) -> float:
    """Like draw_line, but the leading '@' comes from the fallback font, drawn once.

    The '@' is scaled to Futurama's '@' ink height and aligned to its ink box,
    so the handle keeps one consistent baseline and cap height.
    """
    if not text.startswith("@"):
        return draw_line(draw, cx, top, text, f, fill)
    rest = text[1:]
    fl, ft, fr, fb = ink_ls(f, "@")  # Futurama '@' ink box, relative to baseline
    at_h = fb - ft
    probe = font(f.size, FALLBACK_AT_FONT)
    pl, pt, pr, pb = ink_ls(probe, "@")
    scale_size = max(8, round(f.size * at_h / (pb - pt)))
    at = font(scale_size, FALLBACK_AT_FONT)
    al, at_t, ar, at_b = ink_ls(at, "@")

    adv = f.getlength("@")
    rl, rt, rr, rb = ink_ls(f, rest)
    # Full ink extent relative to the origin of the '@' (Futurama advance starts at 0).
    ink_left = min(fl, adv + rl)
    ink_right = max(fr, adv + rr)
    ink_top = min(ft, rt)
    ink_bottom = max(fb, rb)
    origin_x = cx - (ink_left + ink_right) / 2
    baseline = top - ink_top

    # Fallback '@': same ink bottom and horizontal centre as the Futurama '@'.
    at_baseline = baseline + fb - at_b
    at_origin_x = origin_x + (fl + fr) / 2 - (al + ar) / 2
    draw.text((at_origin_x, at_baseline), "@", font=at, fill=fill, anchor="ls")
    draw.text((origin_x + adv, baseline), rest, font=f, fill=fill, anchor="ls")
    return top + (ink_bottom - ink_top)


def rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    w, h = size
    big = Image.new("L", (w * SS, h * SS), 0)
    ImageDraw.Draw(big).rounded_rectangle(
        (0, 0, w * SS - 1, h * SS - 1), radius=radius * SS, fill=255
    )
    return big.resize((w, h), Image.LANCZOS)


def make_art(size: int, radius_frac: float) -> Image.Image:
    art = Image.open(ART).convert("RGBA").resize((size, size), Image.LANCZOS)
    if radius_frac > 0:
        mask = rounded_mask((size, size), round(size * radius_frac))
        art.putalpha(ImageChops.multiply(art.getchannel("A"), mask))
    return art


def load_icon(path: Path, mode: str | None) -> Image.Image:
    im = Image.open(path).convert("RGBA")
    if mode == "rightmost_square":
        # LinkedIn wordmark: the 'in' square is the rightmost opaque run on a row near the top.
        alpha = im.getchannel("A")
        row = 20
        xs = [x for x in range(im.width) if alpha.getpixel((x, row)) >= 128]
        x1 = xs[-1]
        x0 = x1
        run = set(xs)
        while x0 - 1 in run:
            x0 -= 1
        im = im.crop((x0, 0, x1 + 1, im.height))
    opaque = im.getchannel("A").point(lambda v: 255 if v >= 128 else 0)
    # Some sources carry opaque white padding (e.g. YouTube PNG); a pixel counts as ink only if
    # it is opaque and not white, so trimming removes both transparent and white margins.
    not_white = ImageChops.difference(
        im.convert("RGB"), Image.new("RGB", im.size, WHITE)
    ).convert("L").point(lambda v: 255 if v > 24 else 0)
    im = im.crop(ImageChops.multiply(opaque, not_white).getbbox())
    if mode == "circle":
        # Spotify wordmark: the badge circle is as tall as the content, so keep a square at the left.
        side = im.height
        im = im.crop((0, 0, side, side))
    return im


def fit_box(im: Image.Image, box: int) -> Image.Image:
    out = im.copy()
    out.thumbnail((box, box), Image.LANCZOS)
    return out


def paste_panel(canvas: Image.Image, xy: tuple[int, int], w: int, h: int, radius: int) -> None:
    panel = Image.new("RGBA", (w, h), WHITE + (255,))
    panel.putalpha(rounded_mask((w, h), radius))
    canvas.alpha_composite(panel, xy)


def build(lay: Layout) -> tuple[Image.Image, dict]:
    canvas = Image.new("RGBA", (lay.w, lay.h), BG + (255,))
    cx = lay.col_x + lay.col_w / 2
    text_w = lay.col_w - 2 * lay.col_pad

    site = "softwareinblue.com"
    handle = "@softwareinblue"
    f_site = fit_font(site, text_w, lay.site_max_size)
    f_handle = fit_font(handle, text_w, lay.handle_max_size)
    f_head = fit_font("Find us on:", text_w - 2 * lay.panel_pad_x, lay.heading_max_size)
    panel_w = text_w

    def ink_h(f: ImageFont.FreeTypeFont, t: str) -> int:
        l, tp, r, b = ink_ls(f, t)
        return round(b - tp)

    site_h = ink_h(f_site, site)
    handle_h = ink_h(f_handle, handle)
    head_h = ink_h(f_head, "Find us on:")
    panel_h = lay.panel_pad_y + head_h + lay.panel_gap + lay.icon_box + lay.panel_pad_y
    block_h = site_h + lay.gap_handle + handle_h + lay.gap_panel + panel_h

    top = (lay.h - block_h) // 2 if lay.stack_top is None else lay.stack_top

    art = make_art(lay.art_size, lay.art_radius_frac)
    canvas.alpha_composite(art, lay.art_xy)
    draw = ImageDraw.Draw(canvas)

    y = top
    y = draw_line(draw, cx, y, site, f_site, BLACK) + lay.gap_handle
    y = draw_handle(draw, cx, y, handle, f_handle, BLACK) + lay.gap_panel

    panel_x = round(cx - panel_w / 2)
    panel_y = y
    paste_panel(canvas, (panel_x, panel_y), panel_w, panel_h, radius=round(panel_h * 0.14))
    draw = ImageDraw.Draw(canvas)
    draw_line(draw, cx, panel_y + lay.panel_pad_y, "Find us on:", f_head, INK)

    n = len(ICONS)
    row_w = n * lay.icon_box + (n - 1) * lay.icon_gap
    row_x0 = cx - row_w / 2
    row_top = panel_y + lay.panel_pad_y + head_h + lay.panel_gap
    placed = []
    for i, (label, path, mode) in enumerate(ICONS):
        icon = fit_box(load_icon(path, mode), lay.icon_box)
        slot_x = row_x0 + i * (lay.icon_box + lay.icon_gap)
        ix = round(slot_x + (lay.icon_box - icon.width) / 2)
        iy = round(row_top + (lay.icon_box - icon.height) / 2)
        canvas.alpha_composite(icon, (ix, iy))
        placed.append({"logo": label, "xy": [ix, iy], "size": [icon.width, icon.height]})

    info = {
        "canvas": [lay.w, lay.h],
        "art": {"xy": list(lay.art_xy), "size": [lay.art_size, lay.art_size]},
        "site_font_px": f_site.size,
        "handle_font_px": f_handle.size,
        "heading_font_px": f_head.size,
        "text_top": top,
        "site_ink_h": site_h,
        "handle_ink_h": handle_h,
        "panel": {"xy": [panel_x, panel_y], "size": [panel_w, panel_h]},
        "icon_row": {"top": row_top, "box": lay.icon_box, "gap": lay.icon_gap, "row_w": row_w},
        "icons": placed,
        "stack_bottom": panel_y + panel_h,
        "gap_art_to_site": (top - (lay.art_xy[1] + lay.art_size)),
        "gap_site_to_handle": lay.gap_handle,
        "gap_handle_to_panel": lay.gap_panel,
    }
    return canvas, info


def check(lay: Layout, info: dict, img: Image.Image) -> None:
    """Hard checks; raise if the layout breaks the brief."""
    w, h = lay.w, lay.h
    mx, my = round(w * 0.05), round(h * 0.05)
    ax, ay = info["art"]["xy"]
    aw, ah = info["art"]["size"]
    px, py = info["panel"]["xy"]
    pw, ph = info["panel"]["size"]
    assert img.size == (w, h), img.size
    assert ax >= 0 and ax + aw <= w and ay >= 0 and ay + ah <= h, "art outside canvas"
    for ic in info["icons"]:
        ix, iy = ic["xy"]
        iw, ih = ic["size"]
        assert px <= ix and ix + iw <= px + pw, f"{ic['logo']} outside panel"
        assert py <= iy and iy + ih <= py + ph, f"{ic['logo']} outside panel vertically"
    assert info["icon_row"]["row_w"] <= pw - 2 * 30, "icon row side padding under 30"
    if lay.name == "landscape":
        assert ax == 0 and ay == 0 and aw == h and ah == h, "landscape art must be full-height flush left"
        assert ax + aw <= lay.col_x, "art overlaps the text column"
        assert lay.col_x + lay.col_w <= w, "column past right edge"
        assert lay.col_x + lay.col_pad >= aw, "text starts inside art"
        assert px >= lay.col_x and px + pw <= w, "panel outside column"
    else:
        assert ax == 0 and aw == w, "portrait art must be full width edge to edge"
        assert 100 <= ay <= 130, f"portrait art top {ay} outside ~120"
        assert info["gap_art_to_site"] == 58, "portrait art-to-website gap must be 58"
        assert info["panel"]["size"][1] >= 230, "portrait panel shorter than 230"
        assert px - 0 >= 0 and (pw - info["icon_row"]["row_w"]) / 2 >= 30, "portrait icon row side padding under 30"
        assert px >= mx and px + pw <= w - mx, "panel violates 5% side margin"
        assert info["stack_bottom"] <= 1750, f"portrait stack bottom {info['stack_bottom']} past 1750"
    assert info["stack_bottom"] <= h - my, "content past bottom margin"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)

    landscape = Layout(
        name="landscape", w=1920, h=1080,
        art_xy=(0, 0), art_size=1080, art_radius_frac=0.0,
        col_x=1080, col_w=840, col_pad=48,
        site_max_size=110, handle_max_size=80, heading_max_size=52,
        icon_box=96, icon_gap=16, panel_pad_x=36, panel_pad_y=30, panel_gap=28,
        gap_site=0, gap_handle=20, gap_panel=60, stack_top=None,
    )
    portrait = Layout(
        name="portrait", w=1080, h=1920,
        art_xy=(0, 120), art_size=1080, art_radius_frac=0.0,
        col_x=0, col_w=1080, col_pad=54,
        site_max_size=130, handle_max_size=64, heading_max_size=44,
        icon_box=110, icon_gap=40, panel_pad_x=24, panel_pad_y=30, panel_gap=30,
        gap_site=58, gap_handle=58, gap_panel=58, stack_top=1200 + 58,
    )

    results = {}
    only = sys.argv[1:]  # optional: "16x9" and/or "9x16" to rebuild a subset
    targets = [(landscape, "SIB_EndCard_16x9_1920x1080.png"),
               (portrait, "SIB_EndCard_9x16_1080x1920.png")]
    for lay, fname in targets:
        if only and not any(tag in fname for tag in only):
            continue
        canvas, info = build(lay)
        check(lay, info, canvas)
        out = OUT / fname
        canvas.convert("RGB").save(out, format="PNG", optimize=True)
        info["file"] = str(out)
        results[lay.name] = info

    print(json.dumps(results, indent=2))
    print("MISSING LOGOS:", *MISSING_LOGOS, sep="\n  ")


if __name__ == "__main__":
    main()
