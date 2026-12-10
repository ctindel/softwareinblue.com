from com import *
from run import pix, VOL, log
from form27 import snapshot, compare
import os
# Ep27 only (owner decision 2026-12-08): set square episode art + 16:9 video thumbnail.
# Guards: (1) form == API before any edit; (2) every write to api-v5.anchor.fm is inspected: JSON bodies may only
# differ from the API values in image/thumbnail keys, otherwise the request is aborted; (3) full before/after diff.
N=27; EID="7d9EpKo5NWsBOee1M571g5"
G="/Users/ctindel/src/softwareinblue.com-wt-spotrun/design/generated/Episode27/d2/"
ART_IMG=G+"podcast-cover-3000x3000.png"; THUMB_IMG=G+"thumbnail-youtube-1920x1080.png"
ALLOWED={"episodeImage","episodeImage400","videoPreviewImage"}
def thumbish(k): return bool(re.search(r"thumb|image|preview", k, re.I))
OK_UNMAPPED={("","HTML",False),("searchInput","Add a shortcut",""),("wizardPublishDateSelection","Now",True),
             ("wizardPublishDateSelection","Schedule",False),("podcastEpisodeContainsSponsoredContent","No",False),
             ("","Episode preview",True),("","Transcript",True),("","Chapters",True)}

def main():
    assert os.path.isfile(ART_IMG) and os.path.isfile(THUMB_IMG)
    with session() as page:
        before, form = snapshot(page, EID)
        json.dump(before, open(f"{D}/before_27.json","w"))
        assert before["title"].strip().startswith("Real-Time Data Streaming") and before["podcastEpisodeNumber"]==27 and before["isPublished"]
        bad=[d for d in compare(before, form) if not (d[0].startswith("UNMAPPED") and (d[1]["name"] or d[1]["id"], d[1]["label"], d[1]["val"]) in OK_UNMAPPED)]
        if bad: return "FAIL", f"form differs from API before edit, nothing saved: {bad}"
        assert not page.locator("[role=dialog]:visible").count(), "unexpected dialog"
        writes=[]; refused=[]; uploads=[]
        def route(rt):
            r=rt.request; u=r.url.split("?")[0]
            if r.method in ("GET","OPTIONS","HEAD"): return rt.continue_()
            body=None
            try: body=json.loads(r.post_data or "")
            except Exception: pass
            if isinstance(body, dict):
                diff=[k for k,v in body.items() if k in before and before[k]!=v and not thumbish(k)]
                extra=[k for k in body if k not in before and not thumbish(k)]
                writes.append((r.method,u,sorted(body)))
                if diff:
                    refused.append((u,{k:(before[k],body[k]) for k in diff})); return rt.abort()
                if extra: writes.append(("NOTE keys not in API", u, extra))
                return rt.continue_()
            if re.search(r"upload|thumbnail|image", u, re.I):
                uploads.append((r.method,u)); return rt.continue_()
            refused.append((u,"non-JSON write to unknown endpoint")); return rt.abort()
        pat=re.compile(r"^https://api-v5\.anchor\.fm/"); page.route(pat, route)
        ok=[]; onresp=lambda r: ok.append(r.status) if r.url.split("?")[0].endswith("/process_upload") and r.request.method=="POST" else None
        page.on("response", onresp)
        try:
            # 1. square episode art: same path as run.py
            chg=page.locator(U.COVER_CHANGE)
            chg.scroll_into_view_if_needed(); page.wait_for_timeout(2500); chg.scroll_into_view_if_needed(); page.wait_for_timeout(1000)
            with page.expect_file_chooser(timeout=15000) as fc: chg.click()
            info=fc.value.element.evaluate("i=>{let p=i;while(p.parentElement&&!p.innerText.includes('Episode art'))p=p.parentElement;return [i.id,i.accept,p.innerText]}")
            assert info[0]=="" and "image/" in info[1] and "Upload new file" not in info[2] and "Thumbnails" not in info[2], f"wrong file input {info}"
            fc.value.set_files(ART_IMG)
            dl=page.locator("[role=dialog]:visible")
            dl.get_by_role("button",name="Save",exact=True).wait_for(timeout=45000); page.wait_for_timeout(2000)
            assert dl.count()==1 and dl.inner_text().split()==["Zoom","Cancel","Save"], f"unexpected dialog {dl.all_inner_texts()}"
            dl.get_by_role("button",name="Save",exact=True).click()
            for _ in range(60):
                page.wait_for_timeout(1000)
                if ok: break
            page.wait_for_timeout(5000)
            assert ok and 200<=ok[0]<300, f"art process_upload status {ok}"
            print("art uploaded; writes so far", writes, uploads, flush=True)
            # 2. 16:9 video thumbnail: same selectors as spotify_cloak_upload (#thumbnail-list input#uploadAreaInput)
            ti=page.locator(U.THUMB_LIST+" input#uploadAreaInput") if hasattr(U,"THUMB_LIST") else page.locator("#thumbnail-list input#uploadAreaInput")
            assert page.locator("#thumbnail-list img[alt='Uploaded thumbnail']").count()==0, "a stored thumbnail exists"
            assert ti.count()==1, f"thumbnail inputs {ti.count()}"
            n0=len(writes)+len(uploads)
            ti.set_input_files(THUMB_IMG)
            for _ in range(30):
                page.wait_for_timeout(2000)
                if page.locator("#thumbnail-list [aria-checked=true] img[alt='Uploaded thumbnail']").count()==1: break
            else: raise AssertionError("uploaded thumbnail not shown as selected")
            page.wait_for_timeout(5000)
            print("thumbnail selected; writes", writes, uploads, flush=True)
            # 3. the thumbnail choice is part of the episode form: page Save (its body is checked by route())
            if refused: return "FAIL", f"refused writes before page Save: {refused}"
            save=page.locator(U._button("Save")); assert save.count()==1 and save.is_enabled(), "page Save not available"
            save.click()
            page.wait_for_timeout(15000)
            page.screenshot(path=f"{D}/saved_27.png", full_page=True)
            print("after Save; writes", writes, "uploads", uploads, "refused", refused, flush=True)
        finally:
            page.remove_listener("response", onresp); page.unroute(pat)
        after, form2 = snapshot(page, EID)
        json.dump(after, open(f"{D}/after_27.json","w"))
        changed=sorted(k for k in set(before)|set(after) if k not in VOL and before.get(k)!=after.get(k))
        thumbs=page.locator("#thumbnail-list [aria-checked=true] img[alt='Uploaded thumbnail']").count()
        print("CHANGED KEYS", changed, "| VOL changed:", [k for k in VOL if before.get(k)!=after.get(k)], flush=True)
        if refused: return "FAIL", f"refused writes {refused}; changed {changed}"
        disallowed=[k for k in changed if k not in ALLOWED and not thumbish(k) and k not in ("modified",)]
        if disallowed: return "FAIL", f"non-image fields changed: {[(k,before.get(k),after.get(k)) for k in disallowed]}; all changed {changed}"
        if "episodeImage" not in changed: return "FAIL", f"art unchanged after reload; changed {changed}"
        mean,hot=pix(after["episodeImage"], ART_IMG)
        if not (mean<6 and hot<400): return "FAIL", f"served art differs from file mean={mean:.2f} hot={hot}"
        tsrc=page.locator("#thumbnail-list [aria-checked=true] img[alt='Uploaded thumbnail']").evaluate_all("e=>e.map(i=>i.src)")
        tm=pix(tsrc[0], THUMB_IMG) if tsrc else None
        if not tsrc or not (tm[0]<8 and tm[1]<800):
            return "FAIL", f"art OK (mean {mean:.2f}) but video thumbnail not confirmed after reload: selected={tsrc} diff={tm}; changed {changed}"
        return "OK", (f"art + video thumbnail set; changed keys {changed}; served art matches file (mean {mean:.2f}, hot {hot}); "
                      f"selected uploaded thumbnail matches file (mean {tm[0]:.2f}, hot {tm[1]})")

if __name__=="__main__":
    try: st,why=main()
    except Exception as e: st,why="FAIL",f"{type(e).__name__}: {str(e)[:400]}"
    log(N,st,why)
