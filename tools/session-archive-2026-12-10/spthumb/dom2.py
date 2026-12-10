import sys,re
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotup")
from scripts.podcast_lib import spotify_cloak_upload as U
from scripts.podcast_lib.spotify_profile_lock import profile_lock
S,url=sys.argv[1:3]
with profile_lock(U.LOCK_PATH), U.open_profile(True) as page:
    page.set_viewport_size({"width":1400,"height":1800})
    page.goto(url, wait_until="domcontentloaded"); page.wait_for_timeout(13000)
    html=page.evaluate("""()=>{let p=document.elementFromPoint(388,1070); if(!p)return 'nothing'; let k=0; while(p.parentElement&&!/Select or upload/.test(p.textContent)&&k<15){p=p.parentElement;k++} return p.outerHTML}""")
    html=re.sub(r' (src|d|srcset|style|class)="[^"]*"','',html); html=re.sub(r'<svg.*?</svg>','<svg/>',html,flags=re.S)
    print(len(html)); print(html[:1500]); print("...TAIL...", html[-1200:])
    page.get_by_role("button",name="Tips for custom thumbnails").click(); page.wait_for_timeout(3000)
    print("DIALOG:",[d[:900] for d in page.locator("[role=dialog]:visible").all_inner_texts()])
