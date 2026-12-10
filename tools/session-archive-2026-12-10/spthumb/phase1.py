import sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotup")
from scripts.podcast_lib import spotify_cloak_upload as U
from scripts.podcast_lib.spotify_profile_lock import profile_lock
S,url=sys.argv[1:3]
with profile_lock(U.LOCK_PATH), U.open_profile(True) as page:
    page.set_viewport_size({"width":1400,"height":1800})
    page.goto(url, wait_until="domcontentloaded"); page.wait_for_timeout(13000)
    lst=page.locator("#thumbnail-list")
    lst.locator("button[aria-label=Delete]").click(); page.wait_for_timeout(3000)
    page.locator("[role=dialog]:visible").get_by_role("button",name="Delete",exact=True).click(); page.wait_for_timeout(8000)
    print("TILES:",lst.locator("button").evaluate_all("b=>b.map(e=>e.getAttribute('aria-label')||e.innerText||(e.querySelector('img')||{}).alt||'?')"))
    print("LIST HTML:",lst.evaluate("e=>e.innerHTML.replace(/ (class|style|d|src)=\"[^\"]*\"/g,'').replace(/<svg.*?<\\/svg>/g,'<svg/>').slice(0,900)"))
    print("INPUTS:",page.eval_on_selector_all("input[type=file]","e=>e.map(i=>[i.id,!!i.closest('#thumbnail-list'),i.accept.slice(0,24)])"))
    print("BUTTONS:",[b.strip() for b in page.locator("button:visible").all_inner_texts() if b.strip()])
    page.screenshot(path=f"{S}/spthumb/phase1.png", clip={"x":270,"y":960,"width":620,"height":190})
