"""Full badge-free D2 set (all 7 render targets + 4 profile pics) per clip, same code path as render_clips.py
(render_diary("d2") with BADGE_TEXT empty). Usage: render_full.py ITEMS_JSON OUT_DIR"""
import json
import sys
from pathlib import Path

from PIL import Image

REPO = Path("/Users/ctindel/src/softwareinblue.com")
sys.path.insert(0, str(REPO / "design"))
import gen_clip_thumbnails as gct  # noqa: E402

items = json.loads(Path(sys.argv[1]).read_text())
out = Path(sys.argv[2])
cache = {}
for it in items:
    key = (it["ep"], it["slug"])
    if key not in cache:
        cache[key] = gct.load_exports(f"{it['ep']:02d}", it["slug"])
    exp = cache[key]
    quote, hl = it["quote"], it.get("highlight") or ""
    exp.QUOTE_TAGLINE = quote
    exp.QUOTE_HIGHLIGHTS = [p.strip() for p in hl.split("|") if p.strip()]
    exp.QUOTE_FULL_TEXT = f'"{quote}"'
    exp.BADGE_TEXT = ""
    d = out / f"Episode{it['ep']:02d}" / f"Clip{it['clip']}" / "d2"
    d.mkdir(parents=True, exist_ok=True)
    for name, w, h in exp.RENDER_TARGETS:
        img = exp.render_diary("d2", w, h).convert("RGB")
        assert img.size == (w, h)
        img.save(d / exp.render_filename("d2", name), format="PNG", optimize=True)
    cover = d / exp.render_filename("d2", exp.COVER_KEY)
    with Image.open(cover) as src:
        for name, sz in exp.PROFILE_PIC_SIZES:
            src.resize((sz, sz), Image.LANCZOS).save(d / exp.render_filename("d2", name), format="PNG")
    print(f"{it['ep']}.{it['clip']} done", flush=True)
