import sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotup")
from scripts.podcast_lib import spotify_cloak_upload as U
from scripts.podcast_lib.spotify_profile_lock import profile_lock
S=sys.argv[1]; url=sys.argv[2]
with profile_lock(U.LOCK_PATH), U.open_profile(True) as page:
    page.set_viewport_size({"width":1400,"height":1800})
    page.goto(url, wait_until="domcontentloaded"); page.wait_for_timeout(12000)
    print("URL", page.url)
    page.screenshot(path=f"{S}/spthumb/look.png", full_page=True)
    print(page.inner_text("body")[:3500])
    print("BUTTONS", [b.strip() for b in page.locator("button:visible").all_inner_texts() if b.strip()])
    print("FILE INPUTS", page.eval_on_selector_all("input[type=file]","els=>els.map(e=>[e.id,e.name,e.accept])"))
