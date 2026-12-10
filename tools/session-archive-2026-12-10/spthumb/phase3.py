import sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotup")
from scripts.podcast_lib import spotify_cloak_upload as U
from scripts.podcast_lib.spotify_profile_lock import profile_lock
S,url,img=sys.argv[1:4]
desc=open(S+"/spthumb/desc.html").read()
def dialogs(p): return [d[:300].replace("\n"," | ") for d in p.locator("[role=dialog]:visible").all_inner_texts()]
def load(page):
    page.goto(url, wait_until="domcontentloaded"); page.wait_for_timeout(13000)
with profile_lock(U.LOCK_PATH), U.open_profile(True) as page:
    page.set_viewport_size({"width":1400,"height":1800}); load(page)
    lst=page.locator("#thumbnail-list")
    if lst.locator("button[aria-label=Delete]").count():
        print("old thumbnail still there after reload; deleting")
        lst.locator("button[aria-label=Delete]").click(); page.wait_for_timeout(3000)
        page.locator("[role=dialog]:visible").get_by_role("button",name="Delete",exact=True).click(); page.wait_for_timeout(8000)
    else: print("earlier delete had already persisted")
    lst.locator("input#uploadAreaInput").set_input_files(img); page.wait_for_timeout(10000)
    d=dialogs(page); print("DIALOGS after upload:",d)
    if d:
        btns=page.locator("[role=dialog]:visible button:visible").all_inner_texts(); print("DIALOG BUTTONS:",btns)
        ok=[b for b in btns if b.strip() in ("Save","Finish","Done","Confirm")]
        assert len(ok)==1, "unclear crop dialog"
        page.locator("[role=dialog]:visible").get_by_role("button",name=ok[0].strip(),exact=True).click(); page.wait_for_timeout(10000)
    assert lst.locator("img[alt='Uploaded thumbnail']").count()==1, "custom thumbnail not shown"
    net=[]
    page.on("response", lambda r: net.append((r.request.method, r.url.split("?")[0][-110:], r.status)) if r.request.method not in ("GET","OPTIONS","HEAD") and "spotify" in r.url and "event" not in r.url and "log" not in r.url else None)
    lst.scroll_into_view_if_needed(); page.screenshot(path=f"{S}/spthumb/uploaded.png", full_page=True)
    print("UPLOADED img natural:", lst.locator("img[alt='Uploaded thumbnail']").evaluate("i=>[i.naturalWidth,i.naturalHeight,i.src.slice(0,40)]"))
    print("net after upload:", net); net.clear()
    U.default_set_description(page, desc); page.wait_for_timeout(2000)
    got=page.locator(U.DESC_TEXTAREA).input_value(); print("description in editor matches sent:", got==desc, len(got))
    assert got==desc
    save=page.get_by_role("button",name="Save draft",exact=True)
    print("save enabled:",save.is_enabled())
    page.evaluate("window.scrollTo(0,0)"); page.wait_for_timeout(1000)
    if save.is_enabled():
        save.click(); page.wait_for_timeout(4000); page.screenshot(path=f"{S}/spthumb/aftersave.png"); page.wait_for_timeout(20000)
    print("net after save:", net)
    print("save enabled after:", save.is_enabled())
    print("alerts:", [a[:200] for a in page.locator("[role=alert]:visible, [role=status]:visible, #thumbnail-error").all_inner_texts()])
    print("URL after save:",page.url, "| dialogs:",dialogs(page))
    load(page)
    page.screenshot(path=f"{S}/spthumb/final.png", full_page=True)
    body=page.inner_text("body")
    print("BUTTONS:",[b.strip() for b in page.locator("button:visible").all_inner_texts() if b.strip()])
    print("still a draft:", "Drafted" in body, "| uploaded thumbnail shown:", page.locator("#thumbnail-list img[alt='Uploaded thumbnail']").count(), "| checked:", page.locator("#thumbnail-list [aria-checked=true] img[alt='Uploaded thumbnail']").count())
    print("description has new text:", all(k in body for k in ["Episode #46 of","Our website:","Links mentioned in the episode:","Televerde: https://televerde.com"]))
