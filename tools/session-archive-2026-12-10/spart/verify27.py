from com import *
from run import pix, VOL, log
from form27 import snapshot, compare
# Read-only verification of the Ep27 result (no clicks).
G="/Users/ctindel/src/softwareinblue.com-wt-spotrun/design/generated/Episode27/d2/"
with session() as page:
    a, form = snapshot(page, "7d9EpKo5NWsBOee1M571g5")
    b = json.load(open(f"{D}/before_27.json"))
    changed = sorted(k for k in set(a)|set(b) if k not in VOL and a.get(k)!=b.get(k))
    sel = page.locator("#thumbnail-list [aria-checked=true] img[alt='Uploaded thumbnail']").evaluate_all("e=>e.map(i=>i.src)")
    allup = page.locator("#thumbnail-list img[alt='Uploaded thumbnail']").count()
    mean, hot = pix(a["episodeImage"], G+"podcast-cover-3000x3000.png")
    tm = pix(sel[0], G+"thumbnail-youtube-1920x1080.png") if sel and sel[0].startswith("http") else None
    fd = [d for d in compare(a, form) if not d[0].startswith("UNMAPPED")]
    print("changed vs before:", changed, "| form-vs-API diffs:", fd, "| publishOn", a["publishOn"], b["publishOn"])
    print("uploaded thumbs:", allup, "selected:", sel, "thumb diff:", tm, "art diff:", (mean, hot))
    page.screenshot(path=f"{D}/verify_27.png", full_page=True)
    ok = set(changed) <= {"episodeImage","episodeImage400","videoPreviewImage"} and "episodeImage" in changed and mean<6 and hot<400 and tm and tm[0]<8 and tm[1]<800 and not fd
    log(27, "VERIFY-OK" if ok else "VERIFY-FAIL",
        f"read-only re-check after the run above: changed keys {changed}; served art matches file (mean {mean:.2f}, hot {hot}); "
        f"selected uploaded video thumbnail {'matches file (mean %.2f, hot %d)' % tm if tm else 'NOT confirmed: '+str(sel)}; form==API: {not fd}")
