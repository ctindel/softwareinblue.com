import json
import sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com")
from scripts.podcast_lib import clips_sheet as cs

out = {}
for e in range(29, 40):
    try:
        vals = cs.fetch_clips_values(cs.find_clips_sheet_id(e))
        out[e] = vals
        hdr = vals[0] if vals else []
        overl = [r[4] for r in vals[1:] if len(r) > 4 and r[4].strip()]
        print(e, "header:", hdr, "| rows:", len(vals) - 1, "| non-empty col E:", len(overl), overl[:2])
    except Exception as ex:
        print(e, "ERR", ex)
json.dump(out, open("/private/tmp/claude-501/s/030431507006/scratchpad/clipth/new/sheets_old_raw.json", "w"), indent=1)
