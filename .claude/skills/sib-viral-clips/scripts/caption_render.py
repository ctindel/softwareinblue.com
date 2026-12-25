"""Draw karaoke caption blocks (Pillow) and lay them out as a per-frame RGBA image sequence.

The ffmpeg on this machine has no libass/freetype, so the captions are not an ASS burn:
each distinct caption state (block, highlighted word, box position) is drawn once as a
transparent band image, and one symlink per body frame points at the right state.
ffmpeg then overlays that sequence (see caption_logic.build_ffmpeg_cmd).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

import caption_logic as cl

WHITE = (255, 255, 255, 255)
YELLOW = (255, 225, 15, 255)      # the delivered 7V reads (252,224,18) after its encode (colour not test-pinned)
NAVY = (12, 20, 48, 255)          # the delivered 7V stroke reads (11,19,46) (colour not test-pinned)
BOX_RGBA = (30, 30, 30, 191)      # rgba(30,30,30,0.75)
STROKE = 5
RADIUS = 14
MARGIN = 12                       # band padding above/below the box positions
SHADOW_OFFSET = (2, 3)            # soft drop shadow, matched by eye to the delivered clips (not test-pinned)
SHADOW_BLUR = 2
SHADOW_ALPHA = 0.55
SS = 4                            # supersampling for the rounded box edge


def _no_constant(name):
    raise cl.PipelineError(f"words JSON contains {name}, which is not a time")


def load_words(path) -> list[dict]:
    """Read and validate a words JSON (clip_words.py output). Raises cl.PipelineError with the cause."""
    p = Path(path)
    if "path/to/" in str(path):
        raise cl.PipelineError(f"words_json is still the template placeholder ({path}); point it at the clip's words JSON")
    try:
        text = p.read_text()
    except FileNotFoundError:
        raise cl.PipelineError(f"words JSON not found: {path}") from None
    except OSError as e:
        raise cl.PipelineError(f"cannot read words JSON {path}: {e.strerror}") from None
    try:
        data = json.loads(text, parse_constant=_no_constant)
    except ValueError as e:
        raise cl.PipelineError(f"words JSON {path} is not valid JSON: {e}") from None
    return cl.validate_words(data)


def band_geometry(cap, cutaway_windows, frame_h, fmt_h):
    """(y0, height) of the band image: covers every box position this clip uses."""
    bottoms = {cap["bottom_talk"], cap["bottom_cut"]} | {o[2] for o in cap.get("bottom_override", [])}
    boxh = round(cl.LINE_H_PER_FS * cap["fs"]) + 2 * cap.get("pad_y", 10)
    lo = min(bottoms) - cl.BOX_BOTTOM_INSET - boxh - MARGIN
    hi = max(bottoms) - cl.BOX_BOTTOM_INSET + 1 + MARGIN
    y0 = max(0, lo)
    y1 = min(fmt_h, hi)
    return y0, y1 - y0


def render_state(words, active, bottom, cap, W, band_y0, band_h, font):
    """One RGBA band image: a rounded dark box with `words`, word `active` in yellow."""
    fs, pad_x, pad_y = cap["fs"], cap.get("pad_x", 16), cap.get("pad_y", 10)
    text = " ".join(words)
    tw = font.getlength(text)
    x0, y0, x1, y1 = cl.box_rect(tw, cap["cx"], bottom, fs, pad_x, pad_y)
    img = Image.new("RGBA", (W, band_h), (0, 0, 0, 0))
    # box, supersampled for a smooth corner
    bw, bh = x1 - x0, y1 - y0
    big = Image.new("RGBA", (bw * SS, bh * SS), (0, 0, 0, 0))
    ImageDraw.Draw(big).rounded_rectangle((0, 0, bw * SS - 1, bh * SS - 1), RADIUS * SS, fill=BOX_RGBA)
    img.alpha_composite(big.resize((bw, bh), Image.LANCZOS), (x0, y0 - band_y0))
    text_layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(text_layer)
    base = y1 - pad_y - round(cl.DESCENT_PER_FS * fs) - band_y0
    x = x0 + pad_x
    space = font.getlength(" ")
    for i, w in enumerate(words):
        d.text((x, base), w, font=font, anchor="ls", fill=YELLOW if i == active else WHITE,
               stroke_width=STROKE, stroke_fill=NAVY)
        x += font.getlength(w) + space
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    alpha = text_layer.getchannel("A").point(lambda a: int(a * SHADOW_ALPHA))
    shadow.paste((0, 0, 0, 255), SHADOW_OFFSET, alpha.crop((0, 0) + (img.width - SHADOW_OFFSET[0], img.height - SHADOW_OFFSET[1])))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(SHADOW_BLUR)))
    img.alpha_composite(text_layer)
    return img


def build_sequence(layout, words, body_frames, outdir):
    """Write state PNGs + per-frame symlinks into outdir; return (pattern, band_y0)."""
    cap, fps, W = layout["caption"], layout.get("fps", 30), layout["W"]
    wins = layout.get("cutaway_windows", [])
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    font = ImageFont.truetype(cap["font"], cap["fs"])
    blocks = cl.chunk_words(words, font.getlength, cap["maxw"])
    events = cl.caption_events(blocks, fps)
    plan = cl.overlay_plan(events, body_frames)
    band_y0, band_h = band_geometry(cap, wins, layout["H"], layout["H"])

    blank = outdir / "blank.png"
    Image.new("RGBA", (W, band_h), (0, 0, 0, 0)).save(blank)
    cache: dict[tuple, Path] = {}
    frame = 0
    for key, n in plan:
        for f in range(frame, frame + n):
            if key is None:
                src = blank
            else:
                bottom = cl.box_bottom(f, cap, wins)
                ck = (key, bottom)
                if ck not in cache:
                    b, wi = key
                    img = render_state([w["word"] for w in blocks[b]], wi, bottom, cap, W,
                                       band_y0, band_h, font)
                    cache[ck] = outdir / f"s{len(cache):05d}.png"
                    img.save(cache[ck])
                src = cache[ck]
            link = outdir / f"{f:05d}.png"
            if link.is_symlink() or link.exists():
                link.unlink()
            os.symlink(src.name, link)
        frame += n
    return str(outdir / "%05d.png"), band_y0
