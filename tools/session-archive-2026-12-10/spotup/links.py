import sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotrun")
from scripts.podcast_lib import spotify_cloak_upload as up
from scripts.podcast_lib.spotify_profile_lock import profile_lock
with profile_lock(up.LOCK_PATH), up.open_profile(True) as page:
    page.goto(up.LIST_URL); page.wait_for_timeout(8000)
    r = page.evaluate("""()=>[...document.querySelectorAll('a[href$="/episode/wizard"]')].map(a=>{const b=a.getBoundingClientRect();const cs=getComputedStyle(a);return {txt:a.innerText.trim(),vis:cs.visibility,disp:cs.display,op:cs.opacity,x:Math.round(b.x),y:Math.round(b.y),w:Math.round(b.width),h:Math.round(b.height),aria:a.getAttribute('aria-hidden'),par:a.parentElement.tagName+'.'+(a.parentElement.className||'').toString().slice(0,50), inMain: !!a.closest('main')}})""")
    for x in r: print(x)
