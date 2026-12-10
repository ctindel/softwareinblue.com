from com import *
import os
# Edit only the show description. Without --go: read and print the planned change, no clicks.
GO = "--go" in sys.argv
URL = U.SHOW_PREFIX + "/podcast/edit"
TA = "textarea#podcastDescription"
EDITS = [("a podcast by and for people engaged in technology sales",
          "a podcast hosted by Chad Tindel and Steve Mayzak for people engaged in technology sales"),
         ("presales, sales, support", "presales, solution architecture, sales, support")]
STATE = """()=>[...document.querySelectorAll('main input, main textarea, main select')].filter(x=>x.type!=='file'&&x.id!=='podcastDescription')
 .map(x=>[x.tagName,x.type,x.id||x.name,x.type==='checkbox'||x.type==='radio'?x.checked:x.value])"""

def read(page):
    go(page, URL, 15000)
    page.locator(TA).wait_for(timeout=30000)
    return page.locator(TA).input_value(), page.evaluate(STATE)

with session() as page:
    before, st = read(page)
    if not os.path.exists(f"{D}/show_desc_before.txt"):
        open(f"{D}/show_desc_before.txt", "w").write(before)
    print("BEFORE:", repr(before))
    new = before
    for a, b in EDITS:
        print("phrase", repr(a), "count", before.count(a))
        if before.count(a) == 1: new = new.replace(a, b)
    if new == before: print("neither phrase found / nothing to change"); sys.exit(0)
    assert len(new) <= 4000
    print("NEW:", repr(new))
    if not GO: sys.exit(0)
    writes = []
    page.on("request", lambda r: writes.append((r.method, r.url.split("?")[0])) if r.method not in ("GET", "OPTIONS", "HEAD") and "anchor" in r.url else None)
    page.locator(TA).fill(new)
    page.wait_for_timeout(1000)
    assert page.locator(TA).input_value() == new
    assert page.evaluate(STATE) == st, "other fields changed before save"
    save = page.locator(U._button("Save"))
    assert save.count() == 1, f"Save buttons {save.count()}"
    save.click()
    page.wait_for_timeout(10000)
    print("WRITES", writes)
    print("DIALOGS", page.locator("[role=dialog]:visible").all_inner_texts())
    page.screenshot(path=f"{D}/show_desc_saved.png", full_page=True)
    after, st2 = read(page)
    open(f"{D}/show_desc_after.txt", "w").write(after)
    print("AFTER:", repr(after))
    print("after == planned:", after == new, "| other fields unchanged:", st2 == st)
    if st2 != st: print("STATE DIFF", [(a, b) for a, b in zip(st, st2) if a != b])
