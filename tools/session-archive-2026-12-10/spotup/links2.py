import sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotup")
from scripts.podcast_lib import spotify_cloak_upload as up
from scripts.podcast_lib.spotify_profile_lock import profile_lock
with profile_lock(up.LOCK_PATH), up.open_profile(True) as page:
    page.goto(up.LIST_URL); page.wait_for_timeout(5000)
    loc = page.locator(up.NEW_EPISODE)
    print("count", loc.count())
    for i in range(loc.count()):
        print(loc.nth(i).evaluate("""a=>{const b=a.getBoundingClientRect();return {txt:a.innerText.trim(),x:b.x,y:b.y,w:b.width,h:b.height,outer:a.outerHTML.replace(/class="[^"]*"/g,'').slice(0,200)}}"""))
    print("all", page.locator(up.NEW_EPISODE_ANY).count())
