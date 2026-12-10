import sys, re, json, time
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotup")
from scripts.podcast_lib import spotify_cloak_upload as U
from scripts.podcast_lib.spotify_profile_lock import profile_lock
D = "/private/tmp/claude-501/s/030431507006/scratchpad/spart"
from contextlib import contextmanager
@contextmanager
def session():
    with profile_lock(U.LOCK_PATH), U.open_profile(True) as page:
        page.set_viewport_size({"width":1400,"height":1800})
        yield page
def go(page, url, ms=14000):
    page.goto(url, wait_until="domcontentloaded"); page.wait_for_timeout(ms)
INPUTS = """()=>[...document.querySelectorAll('input[type=file]')].map(i=>{let p=i,chain=[];for(let k=0;k<7&&p.parentElement;k++){p=p.parentElement;chain.push((p.id?'#'+p.id+' ':'')+(p.innerText||'').slice(0,90).replace(/\\n/g,' | '))}return [i.id,i.name,i.accept,chain]})"""
def dump(page, name):
    page.screenshot(path=f"{D}/{name}.png", full_page=True)
    print("URL", page.url)
    print(page.inner_text("body")[:3500])
    print("BUTTONS", [(b.inner_text().strip() or b.get_attribute("aria-label")) for b in page.locator("button:visible").all()])
    for i in page.evaluate(INPUTS): print("FILE", i)
    print("IMGS", page.eval_on_selector_all("img","els=>els.map(e=>[e.alt,e.naturalWidth,e.naturalHeight,e.src.slice(0,110)])"))
