import sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotup")
from scripts.podcast_lib import spotify_cloak_upload as U
from scripts.podcast_lib.spotify_profile_lock import profile_lock
S,url=sys.argv[1:3]
with profile_lock(U.LOCK_PATH), U.open_profile(True) as page:
    page.set_viewport_size({"width":1400,"height":1800})
    page.goto(url, wait_until="domcontentloaded"); page.wait_for_timeout(13000)
    lst=page.locator("#thumbnail-list")
    lst.locator("div:has(> button[role=radio] img[alt='Uploaded thumbnail']) > button[aria-label=Delete]").click(); page.wait_for_timeout(5000)
    print("DIALOGS:",[d[:300] for d in page.locator("[role=dialog]:visible").all_inner_texts()])
    print("TILES:",lst.locator("button").evaluate_all("b=>b.map(e=>e.getAttribute('aria-label')||e.innerText||(e.querySelector('img')||{}).alt||'?')"))
    print("LIST TEXT:",lst.inner_text()[:200])
    print("INPUTS:",page.eval_on_selector_all("input[type=file]","e=>e.map(i=>[i.id,i.closest('#thumbnail-list')?'IN-THUMBS':'',i.accept.slice(0,20)])"))
    page.screenshot(path=f"{S}/spthumb/deleted.png", clip={"x":270,"y":960,"width":620,"height":190})
