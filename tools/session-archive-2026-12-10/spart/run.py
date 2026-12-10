from com import *
import urllib.request, io, os
from PIL import Image, ImageChops, ImageStat
ART={"episodeImage","episodeImage400","videoPreviewImage"}
VOL={"videoPreviewUrl"}
R="/Users/ctindel/src/softwareinblue.com-wt-spotrun/design/generated/Episode%02d/d2/podcast-cover-3000x3000.png"
E46="/private/tmp/claude-501/s/030431507006/scratchpad/ep46_nobadge/d2/podcast-cover-3000x3000.png"
SKIP={0,27}  # 27: no uploaded video thumbnail, no episode art, Save enabled on load (2026-12-08); needs a decision
eps=json.load(open(f"{D}/episodes.json"))

class Abort(Exception): pass   # something changed or looked wrong: stop the whole run

def load(page, eid, wiz):
    got=[]
    def h(r):
        if r.url.split("?")[0].endswith("/overview") and r.request.method=="GET":
            try: got.append(r.json())
            except Exception: pass
    page.on("response",h)
    page.goto(U.SHOW_PREFIX+f"/episode/{eid}/"+("wizard" if wiz else "details"), wait_until="domcontentloaded")
    for _ in range(60):
        page.wait_for_timeout(1000)
        if got and page.locator(U.COVER_CHANGE).count()==1 and page.locator("img[alt='Uploaded thumbnail']").count(): break
    page.wait_for_timeout(5000)
    page.remove_listener("response",h)
    assert got, "no overview response"
    ui={"thumb":sorted(page.locator("img[alt='Uploaded thumbnail']").evaluate_all("e=>e.map(i=>i.src.split('/').pop().slice(-24))")),
        "date":[l for l in page.inner_text("body").split("\n") if l.startswith(("Published","Scheduled"))]}
    return got[-1], ui

def pix(url_or_path, ref):
    src=io.BytesIO(urllib.request.urlopen(url_or_path,timeout=60).read()) if url_or_path.startswith("http") else url_or_path
    a=Image.open(src).convert("RGB").resize((400,400)); b=Image.open(ref).convert("RGB").resize((400,400))
    d=ImageChops.difference(a,b)
    return sum(ImageStat.Stat(d).mean)/3, sum(1 for p in d.convert("L").getdata() if p>48)

def one(page, n, eid):
    wiz = n==46
    img = E46 if wiz else R%n
    assert os.path.isfile(img), "no image "+img
    before, ui = load(page, eid, wiz)
    json.dump(before,open(f"{D}/before_{n:02d}.json","w"))
    desc=before.get("description") or ""
    m=re.search(r"Episode\s*#\s*(\d+(?:\.\d+)?)",re.sub(r"<[^>]+>|&nbsp;"," ",desc))
    num=before.get("podcastEpisodeNumber")
    assert before["title"].strip()==eps[eid]["title"].strip(), f"title mismatch {before['title']}"
    assert num in (n,None) and (not m or m.group(1)==str(n)) and (num==n or m or eps[eid].get("rss")==n), f"number mismatch field={num} desc={m and m.group(1)}"
    assert bool(before["isPublished"]) == (not wiz), "unexpected published state"
    assert ui["thumb"], "no video thumbnail shown"
    assert not page.locator("[role=dialog]:visible").count(), "unexpected dialog"
    bad=[]; ok=[]
    def route(rt):
        r=rt.request
        if r.method in ("GET","OPTIONS","HEAD"): return rt.continue_()
        if r.url.split("?")[0].endswith("/process_upload"): return rt.continue_()
        bad.append((r.method,r.url.split("?")[0])); rt.abort()
    pat=re.compile(r"^https://api-v5\.anchor\.fm/")
    page.route(pat, route)
    onresp=lambda r: ok.append(r.status) if r.url.split("?")[0].endswith("/process_upload") and r.request.method=="POST" else None
    page.on("response",onresp)
    try:
        # 2026-12-08 fix: the Change button sits ~3400px down an inner scroll container; on some loads the
        # click landed while the layout was still moving and no file chooser opened (fail_04/11/12/37.png
        # show the page scrolled to Topics with the button off-screen). Scroll it in, let layout settle,
        # require it inside the viewport, then click. If the chooser still does not open, use the same
        # Episode-art file input directly (validated by the same checks below).
        chg=page.locator(U.COVER_CHANGE)
        chg.scroll_into_view_if_needed(); page.wait_for_timeout(2500); chg.scroll_into_view_if_needed(); page.wait_for_timeout(1000)
        bb=chg.bounding_box(); vh=page.viewport_size["height"]
        assert bb and 0<=bb["y"] and bb["y"]+bb["height"]<=vh, f"Change button not in viewport {bb}"
        try:
            with page.expect_file_chooser(timeout=10000) as fc: chg.click()
            el=fc.value.element; setf=fc.value.set_files; how="chooser"
        except Exception as e:
            if "filechooser" not in str(e): raise
            el=chg.locator("xpath=ancestor::*[.//input[@type='file']][1]//input[@type='file']")
            assert el.count()==1, f"art inputs near Change: {el.count()}"
            el=el.element_handle(); setf=el.set_input_files; how="direct input"
        print(n,"file set via",how,flush=True)
        info=el.evaluate("i=>{let p=i;while(p.parentElement&&!p.innerText.includes('Episode art'))p=p.parentElement;return [i.id,i.accept,p.innerText]}")
        assert info[0]=="" and "image/" in info[1] and "Upload new file" not in info[2] and "Thumbnails" not in info[2], f"wrong file input {info}"
        setf(img)
        dl=page.locator("[role=dialog]:visible")
        dl.get_by_role("button",name="Save",exact=True).wait_for(timeout=45000)
        page.wait_for_timeout(2000)
        assert dl.count()==1 and dl.inner_text().split()==["Zoom","Cancel","Save"], f"unexpected dialog {dl.all_inner_texts()}"
        dl.get_by_role("button",name="Save",exact=True).click()
        for _ in range(60):
            page.wait_for_timeout(1000)
            if ok: break
        page.wait_for_timeout(8000)
    finally:
        page.remove_listener("response",onresp)
        page.unroute(pat)
    if bad: print(n,"blocked writes",bad)
    after, ui2 = load(page, eid, wiz)
    json.dump(after,open(f"{D}/after_{n:02d}.json","w"))
    diff={k for k in set(before)|set(after) if k not in VOL and before.get(k)!=after.get(k)}
    if diff-ART: raise Abort(f"non-art fields changed: {sorted(diff-ART)}")
    if ui!=ui2: raise Abort(f"thumbnail/date changed {ui} -> {ui2}")
    assert ok and 200<=ok[0]<300, f"process_upload status {ok}"
    assert "episodeImage" in diff, "art unchanged after reload"
    mean,hot=pix(after["episodeImage"], img)
    assert mean<6 and hot<400, f"served art differs from file mean={mean:.2f} hot={hot}"
    return f"art replaced; only {sorted(diff)} changed; served art matches file (mean {mean:.2f}, hot {hot})" + (f"; blocked writes {bad}" if bad else "")

def log(n,status,why):
    line=f"{n} {status} {why}"; print(line,flush=True); open(f"{D}/art.log","a").write(line+"\n")

if __name__=="__main__":
    nums=[int(x) for x in sys.argv[1:]]
    ids={}
    for k,v in eps.items():
        if v.get("rss") is not None: ids.setdefault(v["rss"],[]).append(k)
    fails=0
    with session() as page:
        for n in nums:
            assert n not in SKIP
            c=ids.get(n,[])
            if len(c)!=1: log(n,"SKIP",f"{len(c)} Spotify episodes matched"); continue
            try:
                log(n,"OK",one(page,n,c[0])); fails=0
            except Abort as e:
                log(n,"FAIL",f"STOPPED RUN: {e}"); break
            except Exception as e:
                page.screenshot(path=f"{D}/fail_{n:02d}.png",full_page=True)
                log(n,"FAIL",f"{type(e).__name__}: {str(e)[:300]}"); fails+=1
                if fails>=2: print("two consecutive failures, stopping"); break
