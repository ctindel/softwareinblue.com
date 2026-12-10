"""Badge-free D2 (blue) clip thumbnails in the exact look of the committed Clip<i>/d2 renders.

The committed renders came from the legacy `podcast thumbnail-clip`, which ran
design/gen_sib_exports.py with the clip overlay as the tagline. This loads that
module for the episode (via gen_clip_thumbnails.load_exports, which does not write
anything), swaps the tagline/highlight globals per clip, forces BADGE_TEXT = "",
and calls render_diary("d2", w, h). Nothing is written inside the repo.

Usage: python3 render_clips.py ITEMS_JSON OUT_DIR
ITEMS_JSON: [{"ep": 41, "clip": 1, "slug": "niellevonius", "quote": "...", "highlight": "...",
              "sizes": ["wide", "vertical"]}, ...]
"""
import json
import sys
from pathlib import Path

REPO = Path("/Users/ctindel/src/softwareinblue.com")
sys.path.insert(0, str(REPO / "design"))
import gen_clip_thumbnails as gct  # noqa: E402

SIZES = {"wide": (1920, 1080), "vertical": (1080, 1920)}
NAMES = {"wide": "thumbnail-youtube-1920x1080-blue.png", "vertical": "short-tiktok-1080x1920-blue.png"}


def main(items_path: str, out_dir: str) -> int:
    items = json.loads(Path(items_path).read_text())
    out = Path(out_dir)
    cache = {}
    for it in items:
        key = (it["ep"], it["slug"])
        if key not in cache:
            cache[key] = gct.load_exports(f"{it['ep']:02d}", it["slug"])
        exp = cache[key]
        quote, hl = it["quote"], it.get("highlight") or ""
        if hl and not exp._hl_re(hl).search(quote):
            print(f"WARN {it['ep']}.{it['clip']}: highlight {hl!r} does not match quote {quote!r}", flush=True)
        exp.QUOTE_TAGLINE = quote
        exp.QUOTE_HIGHLIGHTS = [p.strip() for p in hl.split("|") if p.strip()]
        exp.QUOTE_FULL_TEXT = f'"{quote}"'
        exp.BADGE_TEXT = ""
        # Optional forced line breaks: "lines" must join (with spaces) back to the quote exactly.
        if not hasattr(exp, "_orig_split"):
            exp._orig_split = exp._diary_split_lines
        if it.get("lines"):
            assert " ".join(it["lines"]) == quote, (it["lines"], quote)
            exp._diary_split_lines = lambda text, max_lines=4, _l=list(it["lines"]): list(_l)
        else:
            exp._diary_split_lines = exp._orig_split
        # Optional: highlight only whole-phrase matches (no per-word fallback on other lines).
        if not hasattr(exp, "_orig_draw_line"):
            exp._orig_draw_line = exp._draw_diary_line
        if it.get("whole_phrase_only"):
            def _draw(draw, xy, line, fnt, hl_phrases, *a, _o=exp._orig_draw_line, _re=exp._hl_re, **k):
                keep = [p for p in hl_phrases if _re(p).search(line)]
                return _o(draw, xy, line, fnt, keep, *a, **k)
            exp._draw_diary_line = _draw
        else:
            exp._draw_diary_line = exp._orig_draw_line
        d = out / f"Episode{it['ep']:02d}" / f"Clip{it['clip']}" / "d2"
        d.mkdir(parents=True, exist_ok=True)
        for kind in it.get("sizes", ["wide", "vertical"]):
            w, h = SIZES[kind]
            img = exp.render_diary("d2", w, h).convert("RGB")
            assert img.size == (w, h)
            p = d / NAMES[kind]
            img.save(p, format="PNG", optimize=True)
            print(p, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1], sys.argv[2]))
