from com import *
with session() as page:
    seen=[]
    def on(r):
        try:
            if "json" in (r.headers.get("content-type") or "") and "spotify" in r.url or "anchor" in r.url and "json" in (r.headers.get("content-type") or ""):
                seen.append((r.request.method, r.url.split("?")[0], r.json()))
        except Exception: pass
    page.on("response", on)
    for url in sys.argv[1:]:
        seen.clear()
        go(page,url)
        print("=====",url)
        for m,u,j in seen:
            s=json.dumps(j)
            if "Episode" in s or "episode" in u:
                print(m,u,len(s), list(j.keys())[:20] if isinstance(j,dict) else type(j))
        json.dump(seen, open(f"{D}/net_{url.rstrip('/').split('/')[-1]}.json","w"))
        dump(page, "p_"+url.rstrip('/').split('/')[-1])
