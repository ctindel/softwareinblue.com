import sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotup")
from scripts.podcast_lib import spotify_cloak_upload as U
from scripts.podcast_lib.spotify_profile_lock import profile_lock
S,url=sys.argv[1],sys.argv[2]
with profile_lock(U.LOCK_PATH), U.open_profile(True) as page:
    page.set_viewport_size({"width":1400,"height":1800})
    page.goto(url, wait_until="domcontentloaded"); page.wait_for_timeout(12000)
    print(page.evaluate("""()=>{const out=[];
      document.querySelectorAll('input[type=file]').forEach(i=>{let p=i,t='';for(let k=0;k<8&&p;k++){p=p.parentElement;t=(p&&p.innerText||'').slice(0,120).replace(/\\n/g,' | ');if(t)break;} out.push(['input',t]);});
      const h=[...document.querySelectorAll('*')].find(e=>e.childElementCount===0&&e.textContent.trim()==='Thumbnails'); let p=h; while(p&&!p.querySelector('img'))p=p.parentElement;
      if(p){p.querySelectorAll('button,[role=button],[role=radio],label,input').forEach(e=>out.push([e.tagName,e.getAttribute('aria-label'),e.getAttribute('data-testid'),e.type||'',(e.innerText||'').slice(0,50)]));}
      return out;}"""))
