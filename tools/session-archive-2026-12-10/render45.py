import sys, yaml
sys.path.insert(0, ".")
from scripts.podcast_lib import posting, youtube_description as yd
meta = yaml.safe_load(open(sys.argv[1]))
out = []
for label, body in posting.iter_all_posts(meta) if hasattr(posting, "iter_all_posts") else []:
    out.append(body)
for n in [c["number"] for c in meta["clips"]]:
    out.append(posting.render_clip_post(meta, n)); out.append(posting.render_clip_post(meta, n, short=True))
for fn in ("render", "render_description", "build_description"):
    if hasattr(yd, fn):
        try: out.append(getattr(yd, fn)(meta))
        except Exception as e: out.append(f"ERR {fn} {e}")
print("\n=====\n".join(map(str, out)))
