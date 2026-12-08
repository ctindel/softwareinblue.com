#!/usr/bin/env python3
"""Per-clip quote thumbnails in the D-series (DOAC-style) look.

For each clip and each of its three quotes this renders the D2 style (cornflower
#6495ED highlight rectangle; there is no red style)
at 9:16 (1080x1920), 16:9 (1920x1080) and 1:1 (1080x1080).

Output:
  design/generated/Episode<NN>/clips/clip<I>/q<k>/d2-<name>-<W>x<H>-blue.png  (gitignored)

Everything (fonts, palette, photo, the highlight rectangle, scrim, footer
wordmark) comes from design/gen_sib_exports.py. That module reads sys.argv and
the episode YAML at import time, so it is loaded via `load_exports`, which
sets argv for the duration of the import.

Usage (quotes JSON as written by `podcast quotes`):
  python3 design/gen_clip_thumbnails.py EPISODE GUEST_SLUG QUOTES_JSON [--clip N]
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Optional

from PIL import Image, ImageDraw

DESIGN_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(DESIGN_DIR.parent))
from scripts.podcast_lib.render_names import render_filename  # noqa: E402
CLIP_SIZES = [
    ("vertical", 1080, 1920),
    ("wide", 1920, 1080),
    ("square", 1080, 1080),
]
STYLES = ("d2",)


def load_exports(episode_id: str, guest_slug: str) -> ModuleType:
    """Import gen_sib_exports for one episode. Its import-time code parses
    sys.argv[1:3] as (episode, guest), so argv is swapped during the import."""
    saved = sys.argv
    sys.argv = ["gen_sib_exports.py", episode_id, guest_slug]
    try:
        name = f"gen_sib_exports_ep{episode_id.replace('.', '_')}_{guest_slug}"
        spec = importlib.util.spec_from_file_location(name, DESIGN_DIR / "gen_sib_exports.py")
        if spec is None or spec.loader is None:
            raise RuntimeError("cannot load design/gen_sib_exports.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        sys.argv = saved
    return mod


def _fit_big_lines(exp: ModuleType, draw: ImageDraw.ImageDraw, lines: list[str],
                   max_w: int, max_h: int, start: int, min_size: int = 18):
    """Largest HN_BLACK size where every line fits max_w and the block fits max_h."""
    size = start
    while True:
        f = exp.font(exp.HN_BLACK, size)
        ascent, descent = f.getmetrics()
        font_h = ascent + descent
        gap = max(round(size * 0.10), 3)
        pad_y = max(round(size * 0.04), 2)
        block_h = len(lines) * (font_h + 2 * pad_y) + (len(lines) - 1) * gap
        longest = max(exp.text_size(draw, ln, f)[0] for ln in lines)
        if (longest <= max_w and block_h <= max_h) or size <= min_size:
            return f, font_h, gap, pad_y, block_h
        size -= 1


def _badge_and_footer(exp, draw, canvas, s: float, pad_h: int, pad_v: int, max_w: int):
    """Optional badge (top-left; only when the episode sets youtube.thumbnail_badge, exp.BADGE_TEXT)
    and the wordmark + EPISODE # footer (bottom-left). Returns (badge_bottom_y, footer_top_y);
    badge_bottom_y is pad_v when there is no badge, so no space is reserved for it."""
    badge_bottom = pad_v
    if exp.BADGE_TEXT:
        badge_size = max(round(11 * s), 9)
        f_badge = exp.font(exp.HN_BLACK, badge_size)
        b_w, b_h = exp.text_size(draw, exp.BADGE_TEXT, f_badge)
        bpx, bpy = max(round(7 * s), 4), max(round(4 * s), 3)
        exp.rounded_rect_fill(canvas, (pad_h, pad_v, pad_h + b_w + 2 * bpx, pad_v + b_h + 2 * bpy),
                              radius=max(round(4 * s), 3), fill=exp.DIARY_RED)
        draw.text((pad_h + bpx, pad_v + bpy), exp.BADGE_TEXT, font=f_badge, fill=exp.WHITE, anchor="lt")
        badge_bottom = pad_v + b_h + 2 * bpy

    title_size = max(round(11 * s), 9)
    f_title = exp.font(exp.HN_BOLD, title_size)
    f_ep = exp.font(exp.HN_BOLD, max(round(9 * s), 8))
    runs = [("Can I get that software ", f_title, exp.WHITE), ("in blue?", f_title, exp.CORN)]
    while exp.measure_runs(draw, runs)[0] > max_w and title_size > 8:
        title_size -= 1
        f_title = exp.font(exp.HN_BOLD, title_size)
        runs = [("Can I get that software ", f_title, exp.WHITE), ("in blue?", f_title, exp.CORN)]
    title_h = f_title.getmetrics()[0]
    ep_h = exp.text_size(draw, "EPISODE #", f_ep)[1]
    foot_y = canvas.size[1] - pad_v - (title_h + max(round(4 * s), 3) + ep_h)
    exp.draw_runs(draw, (pad_h, foot_y), runs)
    draw.text((pad_h, foot_y + title_h + max(round(4 * s), 3)),
              f"EPISODE #{exp.EPISODE_DISPLAY}", font=f_ep, fill=(220, 220, 230), anchor="lt")
    return badge_bottom, foot_y


def render_clip_quote(exp: ModuleType, quote: str, highlight: Optional[str],
                      w: int, h: int, style: str) -> Image.Image:
    """One quote card. `highlight` must be a verbatim substring of `quote`, or
    None for no highlight rectangle."""
    if style not in STYLES:
        raise ValueError(f"unknown style {style!r}")
    if highlight is not None and highlight not in quote:
        raise ValueError(f"highlight {highlight!r} is not a verbatim substring of the quote (verbatim)")
    hl_color = exp.CORN
    kind = exp.aspect_kind(w, h)
    s = min(w, h) / 270.0
    lines = exp._diary_split_lines(quote, max_lines=4)
    canvas = Image.new("RGBA", (w, h), exp.NAVY + (255,))
    draw = ImageDraw.Draw(canvas)
    pad = max(round(20 * s), 14)

    if kind in ("wide", "banner"):
        text_w = round(w * 0.58)
        photo = exp.fit_cover(exp._PHOTO.convert("RGBA"), (w - text_w, h))
        exp.paste_image(canvas, photo, (text_w, 0))
        draw = ImageDraw.Draw(canvas)
        badge_bottom, foot_y = _badge_and_footer(exp, draw, canvas, s, pad, pad, text_w - 2 * pad)
        avail_w, avail_v = text_w - 2 * pad, foot_y - badge_bottom - max(round(24 * s), 16)
        f, font_h, gap, pad_y, block_h = _fit_big_lines(
            exp, draw, lines, avail_w, avail_v, start=max(round(40 * s), 22))
        y0 = badge_bottom + (avail_v - block_h) // 2
    else:
        photo = exp.fit_cover(exp._PHOTO.convert("RGBA"), (w, h))
        exp.paste_image(canvas, photo, (0, 0))
        # Badge + footer go on their own layer so they are composited AFTER the
        # scrim; drawing them on the canvas first would ghost through it.
        layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        badge_bottom, foot_y = _badge_and_footer(exp, ImageDraw.Draw(layer), layer, s, pad, pad, w - 2 * pad)
        gap_to_footer = max(round(20 * s), 14)
        avail_w = w - 2 * pad
        avail_v = foot_y - gap_to_footer - (badge_bottom + (max(round(16 * s), 10) if exp.BADGE_TEXT else 0))
        f, font_h, gap, pad_y, block_h = _fit_big_lines(
            exp, ImageDraw.Draw(layer), lines, avail_w, avail_v,
            start=max(round((72 if kind == "vertical" else 58) * s), 24))
        block_y = foot_y - gap_to_footer - block_h
        solid_top = max(round(h * 0.30), block_y - max(round(36 * s), 24))
        fade = max(round(80 * s), 50)
        scrim_top = max(0, solid_top - fade)
        canvas.alpha_composite(exp._diary_scrim(w, h - scrim_top, fade_h=solid_top - scrim_top),
                               (0, scrim_top))
        canvas.alpha_composite(layer)
        draw = ImageDraw.Draw(canvas)
        y0 = block_y

    hl_pad_x = max(round(f.size * 0.18), 4)
    advance = font_h + 2 * pad_y + gap
    for i, ln in enumerate(lines):
        exp._draw_diary_line(draw, (pad, y0 + pad_y + i * advance), ln, f,
                             [highlight] if highlight else [],
                             hl_color, exp.WHITE, hl_pad_x=hl_pad_x, hl_pad_y=pad_y)
    return canvas.convert("RGB")


def clip_dir(exp: ModuleType, out_root: Optional[Path], clip_number: int, quote_index: int) -> Path:
    root = out_root if out_root is not None else exp.OUT_DIR / "clips"
    return root / f"clip{clip_number}" / f"q{quote_index}"


def render_clip_set(exp: ModuleType, clip_number: int, quotes: list[dict],
                    out_root: Optional[Path] = None) -> list[Path]:
    """Render every quote × style × size. Returns the written paths."""
    written: list[Path] = []
    for k, q in enumerate(quotes, start=1):
        out_dir = clip_dir(exp, out_root, clip_number, k)
        out_dir.mkdir(parents=True, exist_ok=True)
        for style in STYLES:
            for name, w, h in CLIP_SIZES:
                img = render_clip_quote(exp, q["quote"], q["highlight"], w, h, style)
                path = out_dir / render_filename(style, f"{style}-{name}-{w}x{h}")
                img.save(path, format="PNG", optimize=True)
                written.append(path)
    return written


def _clip_from_path(path: Path) -> Optional[int]:
    """clips/clip<I>/quotes.json → I."""
    m = re.fullmatch(r"clip([0-9]+)", path.parent.name)
    return int(m.group(1)) if m else None


def main(argv: list[str]) -> int:
    """Accepts one clip's quotes.json as written by `podcast quotes`
    ({"quotes": [...]}, clip taken from --clip or the clip<I> folder), or the
    older dict keyed by clip number."""
    if len(argv) < 4:
        print(__doc__)
        return 2
    episode, slug, quotes_path = argv[1], argv[2], Path(argv[3])
    if not re.fullmatch(r"[0-9]+", episode):
        print(f"episode must be a whole number, got {episode!r}", file=sys.stderr)
        return 2
    clip_number = None
    if "--clip" in argv:
        i = argv.index("--clip")
        if i + 1 >= len(argv) or not argv[i + 1].isdigit():
            print("--clip needs a clip number, e.g. --clip 3", file=sys.stderr)
            return 2
        clip_number = int(argv[i + 1])
    try:
        data = json.loads(quotes_path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        print(f"cannot read quotes from {quotes_path}: {e}", file=sys.stderr)
        return 2
    if not isinstance(data, dict):
        print(f"{quotes_path} must hold a JSON object", file=sys.stderr)
        return 2
    # Refuse unreviewed quotes. This is a guard against a careless run, NOT a security
    # boundary: anyone can pass --i-reviewed-these or set "reviewed": true by hand.
    # The pipeline's own review record lives in the metadata YAML (see `podcast posts`).
    if not (data.get("reviewed") is True or "--i-reviewed-these" in argv):
        print(f"{quotes_path} is not marked reviewed. Review the quotes with `podcast posts EPISODE --drafts` "
              "in a normal terminal window, then pass --i-reviewed-these to render them here.",
              file=sys.stderr)
        return 2
    if "quotes" in data:
        num = clip_number if clip_number is not None else _clip_from_path(quotes_path)
        if num is None:
            print(f"cannot tell which clip {quotes_path} is; pass --clip N", file=sys.stderr)
            return 2
        targets = {num: data}
    else:
        # Legacy form keyed by clip number. Other keys (such as a "reviewed" marker) are not clips.
        targets = {int(k): v for k, v in data.items()
                   if k.isdigit() and (clip_number is None or int(k) == clip_number)}
    exp = load_exports(episode, slug)
    for num, quotes in targets.items():
        for path in render_clip_set(exp, int(num), quotes["quotes"]):
            print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
