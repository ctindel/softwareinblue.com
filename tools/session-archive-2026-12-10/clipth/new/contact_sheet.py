"""Review contact sheets: one PNG per (group, aspect), each tile labeled "<ep>.<clip> quote".
Usage: python3 contact_sheet.py ITEMS_JSON RENDER_DIR OUT_PREFIX"""
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

items = json.loads(Path(sys.argv[1]).read_text())
render = Path(sys.argv[2])
prefix = sys.argv[3]
FONT = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 20)
NAMES = {"wide": "thumbnail-youtube-1920x1080-blue.png", "vertical": "short-tiktok-1080x1920-blue.png"}
TILE = {"wide": (480, 270), "vertical": (240, 427)}
COLS = {"wide": 3, "vertical": 5}


def wrap(draw, text, width):
    lines, cur = [], ""
    for w in text.split():
        t = f"{cur} {w}".strip()
        if draw.textlength(t, font=FONT) <= width:
            cur = t
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines


for kind in ("wide", "vertical"):
    sel = [it for it in items if kind in it.get("sizes", [])]
    if not sel:
        continue
    tw, th = TILE[kind]
    cols = COLS[kind]
    label_h = 110
    rows = (len(sel) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * (tw + 16) + 16, rows * (th + label_h + 16) + 16), "white")
    d = ImageDraw.Draw(sheet)
    for i, it in enumerate(sel):
        x = 16 + (i % cols) * (tw + 16)
        y = 16 + (i // cols) * (th + label_h + 16)
        p = render / f"Episode{it['ep']:02d}" / f"Clip{it['clip']}" / "d2" / NAMES[kind]
        sheet.paste(Image.open(p).convert("RGB").resize((tw, th), Image.LANCZOS), (x, y))
        flag = " [NEEDS OWNER APPROVAL]" if it.get("needs_approval") else ""
        label = f"{it['ep']}.{it['clip']} {it['quote']}{flag}"
        for k, ln in enumerate(wrap(d, label, tw)[:4]):
            d.text((x, y + th + 4 + k * 24), ln, font=FONT, fill="black")
    out = f"{prefix}_{kind}.png"
    sheet.save(out)
    print(out, len(sel))
