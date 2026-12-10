from com import *
# read-only: navigate and inspect, no clicks
with session() as page:
    go(page, U.SHOW_PREFIX+"/home", 12000); href=page.eval_on_selector_all("a", "e=>e.filter(a=>a.innerText.trim()===\"Settings\").map(a=>a.href)"); print("SETTINGS", href); go(page, href[0], 15000); print("SUBLINKS", page.eval_on_selector_all("main a", "e=>e.map(a=>[a.innerText.trim().slice(0,40),a.href])"))
    print("URL", page.url)
    print("LINKS", page.eval_on_selector_all("a[href*='settings'], [role=tab]", "e=>e.map(a=>[a.innerText.trim().slice(0,40),a.getAttribute('href')])"))
    print("FIELDS", page.eval_on_selector_all("textarea,input[type=text],[contenteditable=true]", "e=>e.map(x=>[x.tagName,x.id,x.name,(x.value||x.innerText||'').length])"))
    print("BUTTONS", [(b.inner_text().strip() or b.get_attribute("aria-label")) for b in page.locator("button:visible").all()])
    page.screenshot(path=f"{D}/show_ro.png", full_page=True)
