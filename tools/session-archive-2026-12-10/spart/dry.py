from com import *
N=int(sys.argv[1]); eid=sys.argv[2]; img=sys.argv[3]; wiz=len(sys.argv)>4
with session() as page:
    ov=[]
    page.on("response", lambda r: ov.append(r.json()) if r.url.split("?")[0].endswith("/overview") and r.request.method=="GET" else None)
    go(page, U.SHOW_PREFIX+f"/episode/{eid}/"+("wizard" if wiz else "details"))
    before=ov[-1]; json.dump(before,open(f"{D}/dry_before_{N}.json","w"))
    print("num",before["podcastEpisodeNumber"],before["title"],"published",before["isPublished"],before["publishOn"])
    print("RADIOS", page.eval_on_selector_all("input[type=radio],input[type=checkbox],input[type=date],input[type=time],input[type=number],input[type=text]","e=>e.map(x=>[x.type,x.id,x.name,x.value.slice(0,60),x.checked])"))
    log=[]
    def onreq(r):
        if r.method not in ("GET","OPTIONS","HEAD") and re.search(r"anchor\.fm|creators|amazonaws|googleapis",r.url):
            log.append((r.method,r.url.split("?")[0]))
    page.on("request",onreq)
    change=page.locator(U.COVER_CHANGE); assert change.count()==1
    with page.expect_file_chooser() as fc: change.click()
    fc.value.set_files(img); page.wait_for_timeout(8000)
    page.screenshot(path=f"{D}/dry_crop_{N}.png")
    dl=page.locator("[role=dialog]:visible"); print("DIALOGS",[d[:200] for d in dl.all_inner_texts()])
    if dl.count():
        b=dl.get_by_role("button",name="Save",exact=True); assert b.count()==1; b.click(); page.wait_for_timeout(10000)
    print("requests during upload", [x for x in log if "graph" not in x[1]])
    page.screenshot(path=f"{D}/dry_set_{N}.png", full_page=True)
    # from here every write is blocked and recorded
    blocked=[]
    def route(rt):
        r=rt.request
        if r.method in ("GET","OPTIONS","HEAD"): return rt.continue_()
        blocked.append((r.method,r.url.split("?")[0],r.post_data if re.search(r"anchor\.fm|creators",r.url) else None)); rt.abort()
    page.route(re.compile(r"anchor\.fm|creators"), route)
    btn=page.get_by_role("button",name="Next" if wiz else "Save",exact=True)
    print("btn",btn.count(), btn.is_enabled())
    btn.click(); page.wait_for_timeout(12000)
    json.dump(blocked,open(f"{D}/dry_blocked_{N}.json","w"))
    for m,u,p in blocked:
        if "graph" not in u and "anchor.fm" in u or "episode" in u: print(m,u,(p or "")[:5000])
    page.screenshot(path=f"{D}/dry_after_{N}.png", full_page=True)
    print("DIALOGS",[d[:300] for d in page.locator("[role=dialog]:visible").all_inner_texts()])
