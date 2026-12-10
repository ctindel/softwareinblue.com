import sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotup")
from scripts.podcast_lib import spotify_cloak_upload as U
from scripts.podcast_lib.spotify_profile_lock import profile_lock
S,base,img=sys.argv[1:4]
desc=open(S+"/spthumb/desc.html").read()
def dialogs(p): return [d[:300].replace("\n"," | ") for d in p.locator("[role=dialog]:visible").all_inner_texts()]
with profile_lock(U.LOCK_PATH), U.open_profile(True) as page:
    page.set_viewport_size({"width":1400,"height":1800})
    page.goto(base+"/wizard", wait_until="domcontentloaded"); page.wait_for_timeout(15000)
    lst=page.locator("#thumbnail-list")
    if lst.locator("button[aria-label=Delete]").count():
        lst.locator("button[aria-label=Delete]").click(); page.wait_for_timeout(3000)
        page.locator("[role=dialog]:visible").get_by_role("button",name="Delete",exact=True).click(); page.wait_for_timeout(8000)
    lst.locator("input#uploadAreaInput").set_input_files(img); page.wait_for_timeout(12000)
    assert not dialogs(page), dialogs(page)
    assert lst.locator("[aria-checked=true] img[alt='Uploaded thumbnail']").count()==1, "custom thumbnail not selected"
    U.default_set_description(page, desc); page.wait_for_timeout(3000)
    assert page.locator(U.DESC_TEXTAREA).input_value()==desc
    nxt=page.get_by_role("button",name="Next",exact=True)
    assert nxt.count()==1 and nxt.is_enabled()
    nxt.click(); page.wait_for_timeout(25000)
    page.screenshot(path=f"{S}/spthumb/review.png", full_page=True)
    print("after Next:", page.url[-40:], "| buttons:",[b.strip() for b in page.locator("button:visible").all_inner_texts() if b.strip()])
    # reload the saved draft; nothing on Review is clicked
    page.goto(base+"/details", wait_until="domcontentloaded"); page.wait_for_timeout(15000)
    page.screenshot(path=f"{S}/spthumb/final.png", full_page=True)
    body=page.inner_text("body")
    print("still a draft:", "Drafted" in body)
    print("description persisted:", {k:(k in body) for k in ["Episode #46 of","Our website:","Links mentioned in the episode:","televerde.com"]})
    print("thumb img:", page.locator("#thumbnail-list img[alt='Uploaded thumbnail']").evaluate("i=>[i.naturalWidth,i.naturalHeight,i.src.slice(0,50)]"))
