#!/usr/bin/env python3
"""Generate C1 and C3 thumbnail exports at standard ad/social sizes.

Per-episode design assets live at:
  design/episodes/Episode<N>/
      headshots/<slug>-nobg.png        # rembg outputs, committed to git
      thumbnails/{c1,c3}/<size>.png    # final exports, committed to git

Usage:
  python3 design/gen_sib_exports.py [EPISODE_NUM] [GUEST_SLUG]

Defaults: EPISODE_NUM=45, GUEST_SLUG=robertakang.

Each export is a standalone HTML rendered at exact target W×H, then
screenshotted by headless Chrome. Layout dispatches on aspect ratio:
  ratio < 1.05 → 1:1 stack
  ratio < 2.0  → 16:9 magazine split
  ratio >= 2.0 → wide-banner layout (text-heavy, photo right)
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

EPISODE_NUM = int(sys.argv[1]) if len(sys.argv) > 1 else 45
GUEST_SLUG = sys.argv[2] if len(sys.argv) > 2 else "robertakang"

REPO_ROOT = Path(__file__).resolve().parent.parent
EPISODE_DIR = REPO_ROOT / "design" / "episodes" / f"Episode{EPISODE_NUM}"
OUT_DIR = EPISODE_DIR / "thumbnails"
TMP_DIR = Path("/tmp/sib-exports-html")
TMP_DIR.mkdir(parents=True, exist_ok=True)

# Per-episode BG-removed guest headshot, committed to git.
PHOTO_SRC = EPISODE_DIR / "headshots" / f"{GUEST_SLUG}-nobg.png"
if not PHOTO_SRC.exists():
    raise SystemExit(
        f"Missing headshot at {PHOTO_SRC}. Run rembg on the guest photo first "
        f"(see design/sib-thumbnail-spec-prompt.md §7)."
    )
PHOTO_DST = TMP_DIR / f"{GUEST_SLUG}-nobg.png"
shutil.copy2(PHOTO_SRC, PHOTO_DST)

# Standard target sizes the user requested.
TARGETS = [
    # name, width, height
    ("thumbnail-youtube-1920x1080", 1920, 1080),
    ("banner-youtube-2560x1440",    2560, 1440),
    ("banner-twitter-1500x500",     1500,  500),
    ("banner-facebook-851x315",      851,  315),
    ("banner-linkedin-1128x191",    1128,  191),
    ("podcast-cover-3000x3000",     3000, 3000),
    ("profilepic-twitter-400x400",   400,  400),
    ("profilepic-instagram-320x320", 320,  320),
    ("profilepic-tiktok-200x200",    200,  200),
    ("profilepic-facebook-170x170",  170,  170),
]

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

_PALETTE_TEMPLATE = """
:root {
  --sib-blue:      #6495ED;
  --sib-blue-dark: #3b6cc0;
  --sib-navy:      #0a1f3d;
  --sib-cream:     #f4f1ea;
  --photo: url('__SLUG__-nobg.png');
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; width: 100%; height: 100%; }
body { font-family: -apple-system, "Helvetica Neue", Arial, sans-serif; overflow: hidden; }
.tn { position: relative; overflow: hidden; width: 100vw !important; height: 100vh !important; }

/* Photo panels */
.photo-panel-c1 { background-color: var(--sib-blue); background-image: var(--photo);
                  background-size: contain; background-position: center; background-repeat: no-repeat; }
.photo-panel-c3 { background-color: var(--sib-blue); background-image: var(--photo);
                  background-size: contain; background-position: center; background-repeat: no-repeat; }

/* In-blue highlight */
.title .blue { font-weight: 800; }
.c1 .title .blue { color: var(--sib-blue); }
.c3 .title .blue { color: var(--sib-blue); }

/* Quote-box border */
.quote { display: block; width: fit-content; margin-inline: auto; text-align: center;
         font-weight: 900; line-height: 1.1; letter-spacing: -0.02em; }
.c1 .quote { border-style: solid; border-color: var(--sib-blue); }
.c3 .quote { border-style: solid; border-color: var(--sib-blue); }

/* Common text */
.brand { line-height: 1.2; }
.brand .ep { font-weight: 800; letter-spacing: 0.05em; text-transform: uppercase; opacity: 0.8; }
.brand .title { font-weight: 700; line-height: 1.15; white-space: nowrap; }
.guest .name { font-weight: 800; line-height: 1.15; }
.guest .gtitle { font-weight: 500; line-height: 1.2; opacity: 0.8; }
.footer { line-height: 1.2; }
.footer .url { font-weight: 700; }
.footer .handle { font-weight: 500; opacity: 0.85; }
"""

PALETTE = _PALETTE_TEMPLATE.replace("__SLUG__", GUEST_SLUG)


def aspect_kind(w: int, h: int) -> str:
    r = w / h
    if r < 1.05:
        return "square"
    if r < 2.0:
        return "wide-16-9"
    return "banner"


def html_square(variant: str, w: int, h: int) -> str:
    """1:1 stacked: brand top, quote-box centered, guest bottom, photo bottom-half."""
    if variant == "c1":
        bg, color, photo_class = "var(--sib-cream)", "var(--sib-navy)", "photo-panel-c1"
    else:  # c3
        bg, color, photo_class = "var(--sib-navy)", "#fff", "photo-panel-c3"

    # Decide whether to render full layout or simplified (tiny profile pics).
    # Anything under 600px is too cramped for the full layout — use simplified.
    simplified = w < 600

    if simplified:
        # Tiny profile pic: photo fills the whole canvas with cornflower behind,
        # episode-number pill in a corner.
        badge_size = max(9, w // 12)
        # For C3 use cornflower as the full bg; for C1 also cornflower (since the
        # cream bg + tiny photo would look washed out). Both small pics use
        # cornflower bg + photo + ep badge.
        return f"""<!doctype html><html><head><meta charset='utf-8'><style>
{PALETTE}
.tn {{ background-color: var(--sib-blue);
       background-image: var(--photo);
       background-size: cover; background-position: center;
       background-repeat: no-repeat; }}
.badge {{ position: absolute; bottom: {max(4, w//22)}px; right: {max(4, w//22)}px;
          font-size: {badge_size}px; font-weight: 800; line-height: 1;
          background: var(--sib-navy); color: #fff;
          padding: {max(3, w//40)}px {max(5, w//22)}px;
          border-radius: {max(4, w//22)}px;
          letter-spacing: 0.04em; }}
</style></head><body><div class="tn {variant}">
  <div class="badge">EP #45</div>
</div></body></html>"""

    # Full layout, scaled by W (canvas width).
    s = w / 270.0  # scale factor relative to 270-px reference
    title_size = max(10, round(13 * s))
    ep_size = max(8, round(8 * s))
    quote_size = max(12, round(16 * s))
    name_size = max(8, round(10 * s))
    gtitle_size = max(7, round(8.5 * s))
    pad = round(14 * s)
    border = max(2, round(2.5 * s))
    radius = round(12 * s)
    qpad = f"{round(10*s)}px {round(14*s)}px"

    return f"""<!doctype html><html><head><meta charset='utf-8'><style>
{PALETTE}
body {{ width: {w}px; height: {h}px; }}
.tn {{ width: {w}px; height: {h}px; background: {bg}; color: {color};
       display: grid; grid-template-rows: auto auto auto 1fr; padding: {pad}px {pad}px 0; }}
.tn .header {{ display: flex; flex-direction: column; gap: {round(2*s)}px; margin-bottom: {round(8*s)}px; }}
.tn .header .title {{ font-size: {title_size}px; }}
.tn .header .ep {{ font-size: {ep_size}px; }}
.tn .quote {{ font-size: {quote_size}px;
              border-width: {border}px; border-radius: {radius}px;
              padding: {qpad}; margin: {round(6*s)}px auto; max-width: 90%;
              white-space: normal; }}
.tn .guest {{ margin-top: {round(8*s)}px; padding: 0 {round(2*s)}px; }}
.tn .guest .name {{ font-size: {name_size}px; }}
.tn .guest .gtitle {{ font-size: {gtitle_size}px; }}
.tn .photo {{ grid-row: 4; }}
</style></head><body><div class="tn {variant}">
  <div class="header">
    <div class="title">Can I get that software <span class="blue">in blue?</span></div>
    <div class="ep">Episode #45</div>
  </div>
  <div class="quote">"You can't outsource teaching."</div>
  <div class="guest">
    <div class="name">Dr. Roberta Lenger Kang</div>
    <div class="gtitle">Executive Director · Columbia Teachers College CPET</div>
  </div>
  <div class="photo {photo_class}"></div>
</div></body></html>"""


def html_16_9(variant: str, w: int, h: int) -> str:
    """16:9 magazine split: text left ~62%, photo right ~38%."""
    if variant == "c1":
        bg_left, color_left, photo_class = "var(--sib-cream)", "var(--sib-navy)", "photo-panel-c1"
    else:
        bg_left, color_left, photo_class = "var(--sib-navy)", "#fff", "photo-panel-c3"

    s = h / 270.0  # scale relative to 270-px-tall reference
    title_size = max(12, round(15 * s))
    ep_size = max(8, round(9 * s))
    quote_size = max(14, round(20 * s))
    name_size = max(10, round(12 * s))
    gtitle_size = max(8, round(9.5 * s))
    pad_h = round(22 * s)
    pad_v = round(18 * s)
    border = max(2, round(3 * s))
    radius = round(12 * s)
    qpad = f"{round(10*s)}px {round(14*s)}px"

    return f"""<!doctype html><html><head><meta charset='utf-8'><style>
{PALETTE}
body {{ width: {w}px; height: {h}px; }}
.tn {{ width: {w}px; height: {h}px; display: flex; }}
.tn .left {{ flex: 1.55; padding: {pad_v}px {pad_h}px;
              display: grid; grid-template-rows: auto 1fr auto;
              background: {bg_left}; color: {color_left}; }}
.tn .right {{ flex: 1; }}
.tn .header .title {{ font-size: {title_size}px; }}
.tn .header .ep {{ font-size: {ep_size}px; opacity: .8; }}
.tn .quote-block {{ align-self: center; }}
.tn .quote {{ font-size: {quote_size}px;
              border-width: {border}px; border-radius: {radius}px;
              padding: {qpad}; max-width: 95%; white-space: nowrap; }}
.tn .guest {{ align-self: end; }}
.tn .guest .name {{ font-size: {name_size}px; }}
.tn .guest .gtitle {{ font-size: {gtitle_size}px;
                       {('color: #6c757d;' if variant == 'c1' else 'opacity: .85;')} }}
</style></head><body><div class="tn {variant}">
  <div class="left">
    <div class="header">
      <div class="title">Can I get that software <span class="blue">in blue?</span></div>
      <div class="ep">Episode #45</div>
    </div>
    <div class="quote-block">
      <div class="quote">"You can't outsource teaching."</div>
    </div>
    <div class="guest">
      <div class="name">Dr. Roberta Lenger Kang</div>
      <div class="gtitle">Executive Director · Columbia Teachers College CPET</div>
    </div>
  </div>
  <div class="right {photo_class}"></div>
</div></body></html>"""


def html_banner(variant: str, w: int, h: int) -> str:
    """Wide banner (FB / Twitter / LinkedIn): text panel left, photo right.

    Photo column ~25-30% on extreme widths so the text dominates.
    Layout adapts to extreme ratios.
    """
    if variant == "c1":
        bg_left, color_left, photo_class = "var(--sib-cream)", "var(--sib-navy)", "photo-panel-c1"
    else:
        bg_left, color_left, photo_class = "var(--sib-navy)", "#fff", "photo-panel-c3"

    # Scale by height since width varies wildly across banners.
    s = h / 270.0
    title_size = max(14, round(15 * s))
    ep_size = max(9, round(9 * s))
    quote_size = max(18, round(22 * s))
    name_size = max(11, round(12 * s))
    gtitle_size = max(9, round(9.5 * s))
    pad_h = round(28 * s)
    pad_v = round(20 * s)
    border = max(2, round(3 * s))
    radius = round(12 * s)
    qpad = f"{round(10*s)}px {round(14*s)}px"

    # For very narrow banners (LinkedIn 5.9:1 with h=191), shrink everything aggressively.
    if h < 250:
        title_size = max(10, h // 14)
        ep_size = max(7, h // 22)
        quote_size = max(14, h // 8)
        name_size = max(8, h // 18)
        gtitle_size = max(7, h // 24)
        pad_v = max(8, h // 18)
        pad_h = max(14, h // 12)

    return f"""<!doctype html><html><head><meta charset='utf-8'><style>
{PALETTE}
body {{ width: {w}px; height: {h}px; }}
.tn {{ width: {w}px; height: {h}px; display: flex; }}
.tn .left {{ flex: 2.5; padding: {pad_v}px {pad_h}px;
              display: grid; grid-template-rows: auto 1fr auto;
              background: {bg_left}; color: {color_left}; }}
.tn .right {{ flex: 1; }}
.tn .header {{ display: flex; flex-direction: column; gap: 2px; }}
.tn .header .title {{ font-size: {title_size}px; }}
.tn .header .ep {{ font-size: {ep_size}px; opacity: .8; }}
.tn .quote-block {{ align-self: center; }}
.tn .quote {{ font-size: {quote_size}px;
              border-width: {border}px; border-radius: {radius}px;
              padding: {qpad}; max-width: 95%; white-space: nowrap; }}
.tn .guest {{ align-self: end; }}
.tn .guest .name {{ font-size: {name_size}px; }}
.tn .guest .gtitle {{ font-size: {gtitle_size}px;
                       {('color: #6c757d;' if variant == 'c1' else 'opacity: .85;')} }}
</style></head><body><div class="tn {variant}">
  <div class="left">
    <div class="header">
      <div class="title">Can I get that software <span class="blue">in blue?</span></div>
      <div class="ep">Episode #45</div>
    </div>
    <div class="quote-block">
      <div class="quote">"You can't outsource teaching."</div>
    </div>
    <div class="guest">
      <div class="name">Dr. Roberta Lenger Kang</div>
      <div class="gtitle">Columbia Teachers College CPET</div>
    </div>
  </div>
  <div class="right {photo_class}"></div>
</div></body></html>"""


def render_one(variant: str, name: str, w: int, h: int) -> Path:
    kind = aspect_kind(w, h)
    if kind == "square":
        html = html_square(variant, w, h)
    elif kind == "wide-16-9":
        html = html_16_9(variant, w, h)
    else:
        html = html_banner(variant, w, h)

    html_path = TMP_DIR / f"{variant}-{name}.html"
    html_path.write_text(html)

    out_path = OUT_DIR / variant / f"{name}.png"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        CHROME, "--headless", "--disable-gpu", "--hide-scrollbars",
        f"--window-size={w},{h}",
        f"--screenshot={out_path}",
        f"file://{html_path}",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        print(f"FAILED {variant}/{name}: {res.stderr[:200]}")
    else:
        size = out_path.stat().st_size if out_path.exists() else 0
        print(f"  {variant}/{name}.png  ({size:,} bytes)")
    return out_path


if __name__ == "__main__":
    for variant in ("c1", "c3"):
        print(f"=== {variant.upper()} ===")
        for name, w, h in TARGETS:
            render_one(variant, name, w, h)

    print()
    print("Outputs in", OUT_DIR)
