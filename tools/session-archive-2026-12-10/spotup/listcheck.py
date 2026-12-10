import re, sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotrun")
from scripts.podcast_lib import spotify_cloak_upload as up
from scripts.podcast_lib.spotify_profile_lock import profile_lock
with profile_lock(up.LOCK_PATH), up.open_profile(True) as page:
    page.goto(up.LIST_URL); page.wait_for_timeout(8000)
    lines=[l.strip() for l in page.inner_text("body").splitlines() if l.strip()]
    print("rows with Draft/Scheduled status:")
    for i,l in enumerate(lines):
        if l in ("Draft","Scheduled","Processing") and i>0: print("  ", lines[i-1], "|", l)
    print("Ep46-like titles:", [l for l in lines if re.search(r"Episode 46|Jenny|Televerde", l)])
    print("first row:", lines[lines.index("Audience")+1] if "Audience" in lines else None)
