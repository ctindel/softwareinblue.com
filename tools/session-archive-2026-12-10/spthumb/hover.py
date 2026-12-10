import sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotup")
from scripts.podcast_lib import spotify_cloak_upload as U
from scripts.podcast_lib.spotify_profile_lock import profile_lock
S,url=sys.argv[1:3]
with profile_lock(U.LOCK_PATH), U.open_profile(True) as page:
    page.set_viewport_size({"width":1400,"height":1800})
    page.goto(url, wait_until="domcontentloaded"); page.wait_for_timeout(13000)
    page.mouse.move(388,1070); page.wait_for_timeout(2000)
    page.screenshot(path=f"{S}/spthumb/hover.png", clip={"x":290,"y":960,"width":600,"height":180})
    print(page.evaluate("""()=>{const o=[];for(const [x,y] of [[455,1040],[460,1034],[466,1029],[450,1045]]){let e=document.elementFromPoint(x,y);let b=e&&e.closest('button,[role=button]');o.push([x,y,e&&e.tagName,b&&b.tagName,b&&b.getAttribute('aria-label'),b&&b.getBoundingClientRect().width])}return o}"""))
