from com import *
import html as H
# Read-only: compare every form field on the episode details page with the API (overview) values. No clicks.
FORM = """()=>[...document.querySelectorAll('#details-form input, #details-form textarea, #details-form select, #details-form [contenteditable=true]')]
 .filter(x=>x.type!=='file').map(x=>({tag:x.tagName,type:x.type||'',id:x.id,name:x.name||'',
   val:x.isContentEditable?x.innerText:(x.type==='checkbox'||x.type==='radio'?x.checked:x.value),
   label:(x.labels&&x.labels[0]?x.labels[0].innerText:'').trim().slice(0,40)}))"""
def txt(s): return re.sub(r"\s+"," ",H.unescape(re.sub(r"<[^>]+>"," ",s or ""))).strip()

def snapshot(page, eid):
    got=[]
    def h(r):
        if r.url.split("?")[0].endswith("/overview") and r.request.method=="GET":
            try: got.append(r.json())
            except Exception: pass
    page.on("response",h)
    page.goto(U.SHOW_PREFIX+f"/episode/{eid}/details", wait_until="domcontentloaded")
    for _ in range(60):
        page.wait_for_timeout(1000)
        if got and page.locator("#details-form").count() and page.locator(U.COVER_CHANGE).count()==1: break
    page.wait_for_timeout(6000); page.remove_listener("response",h)
    assert got, "no overview response"
    return got[-1], page.evaluate(FORM)

def compare(api, form):
    """Return a list of (field, form value, api value) that differ. Unknown form fields are reported too."""
    diffs=[]; seen=set()
    for f in form:
        key=f["name"] or f["id"]; v=f["val"]
        if f["tag"]=="DIV" or key in ("description",) or f["type"]=="textarea" and key=="description":
            if txt(v)!=txt(api.get("description")): diffs.append(("description",txt(v)[:120],txt(api.get("description"))[:120]))
            seen.add("description"); continue
        if key in ("title","title-input"):
            if v!=api.get("title"): diffs.append(("title",v,api.get("title")))
        elif key in ("podcastEpisodeIsExplicit","isVideoEighteenPlus"):
            if bool(v)!=bool(api.get(key)): diffs.append((key,v,api.get(key)))
        elif key in ("season-number","podcastSeasonNumber"):
            if str(v or "")!=str(api.get("podcastSeasonNumber") or ""): diffs.append(("season",v,api.get("podcastSeasonNumber")))
        elif key in ("episode-number","podcastEpisodeNumber"):
            if str(v or "")!=str(api.get("podcastEpisodeNumber") or ""): diffs.append(("episodeNumber",v,api.get("podcastEpisodeNumber")))
        elif f["type"]=="radio" and key in ("podcastEpisodeType","episodeType"):
            if v and f["id"].lower().split("-")[-1]!=str(api.get("podcastEpisodeType")).lower() and f["label"].lower()!=str(api.get("podcastEpisodeType")).lower():
                diffs.append(("episodeType",f["id"]+"/"+f["label"],api.get("podcastEpisodeType")))
        else:
            diffs.append(("UNMAPPED "+key,f,None))
        seen.add(key)
    return diffs

if __name__=="__main__":
    eid=sys.argv[1]
    with session() as page:
        api,form=snapshot(page,eid)
        for f in form: print("FIELD",f)
        print("SAVE enabled:", [b.is_enabled() for b in page.locator(U._button("Save")).all()])
        for d in compare(api,form): print("DIFF",d)
