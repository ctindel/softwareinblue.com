from com import *
from run import load, eps, pix, R
# read-only: no clicks
with session() as page:
    for n in (37,12,11,10,9,4):
        eid=[k for k,v in eps.items() if v["rss"]==n][0]
        a,ui=load(page,eid,False)
        p=f"{D}/before_{n:02d}.json"
        try: same=json.load(open(p))["episodeImage"]==a["episodeImage"]
        except FileNotFoundError: same="no before record"
        print(n,eid,"art unchanged since attempt:",same,"| diff vs new file (mean,hot):",pix(a["episodeImage"],R%n),flush=True)
        page.screenshot(path=f"{D}/ro_{n:02d}.png",full_page=True)
