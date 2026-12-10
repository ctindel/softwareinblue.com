import sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotup")
from scripts.podcast_lib import spotify_cloak_upload as U
from scripts.podcast_lib.spotify_profile_lock import profile_lock
S,url=sys.argv[1],sys.argv[2]
with profile_lock(U.LOCK_PATH), U.open_profile(True) as page:
    page.set_viewport_size({"width":1400,"height":1800})
    page.goto(url, wait_until="domcontentloaded"); page.wait_for_timeout(12000)
    for _ in range(4):
        page.mouse.click(702,946); page.wait_for_timeout(1500)   # carousel "next" arrow
    page.screenshot(path=f"{S}/spthumb/carousel.png", clip={"x":200,"y":830,"width":560,"height":200})
    print(page.url)
