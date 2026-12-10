import sys,re
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotup")
from scripts.podcast_lib import spotify_cloak_upload as U
from scripts.podcast_lib.spotify_profile_lock import profile_lock
S,url=sys.argv[1:3]
with profile_lock(U.LOCK_PATH), U.open_profile(True) as page:
    page.set_viewport_size({"width":1400,"height":1500})
    page.goto(url, wait_until="domcontentloaded"); page.wait_for_timeout(12000)
    html=page.evaluate("""()=>{const h=[...document.querySelectorAll('*')].find(e=>e.childElementCount===0&&/^Select or upload a thumbnail/.test(e.textContent.trim())||(e.textContent||'').trim()==='Thumbnails'&&e.childElementCount===0);
      let p=h; for(let k=0;k<8&&p&&p.querySelectorAll('img').length<3;k++)p=p.parentElement; return p?p.outerHTML:'none'}""")
    html=re.sub(r'(src|d|srcset|style)="[^"]*"','',html); html=re.sub(r'class="[^"]*"','',html); html=re.sub(r'<svg.*?</svg>','<svg/>',html,flags=re.S)
    print(len(html)); print(html[:3000])
    el=page.get_by_text("Thumbnails",exact=True).first; el.scroll_into_view_if_needed(); box=el.bounding_box()
    page.screenshot(path=f"{S}/spthumb/details_thumb.png", clip={"x":box["x"]-20,"y":box["y"]-20,"width":900,"height":260})
