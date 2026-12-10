from com import *
from run import load, eps
# read-only: no clicks. Compare the cover-art area of failing vs a succeeded episode.
J = """()=>{const out=[];for(const b of document.querySelectorAll('button')){const t=(b.innerText||'').trim();if(t!=='Change')continue;
let p=b,ctx='';for(let k=0;k<6&&p.parentElement;k++){p=p.parentElement}ctx=(p.innerText||'').slice(0,300).replace(/\\n/g,' | ');
const r=b.getBoundingClientRect();out.push({vis:!!(b.offsetParent),dis:b.disabled,aria:b.getAttribute('aria-disabled'),r:[r.x,r.y,r.width,r.height],html:b.outerHTML.slice(0,300),ctx,
inputs:[...p.querySelectorAll('input[type=file]')].map(i=>[i.id,i.accept,i.disabled])})}return out}"""
with session() as page:
    for n in [int(x) for x in sys.argv[1:]]:
        eid=[k for k,v in eps.items() if v["rss"]==n][0]
        a,ui=load(page,eid,False)
        print("==",n,eid,"count",page.locator(U.COVER_CHANGE).count(),"dialogs",page.locator("[role=dialog]:visible").count())
        for x in page.evaluate(J): print(json.dumps(x)[:900])
        for i in page.evaluate(INPUTS): print("FILE",i)
        print("episodeImage", a.get("episodeImage"))
        page.screenshot(path=f"{D}/diag_{n:02d}.png",full_page=True)
