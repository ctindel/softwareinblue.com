from com import *
with session() as page:
    items={}
    def on(r):
        if "graph-pq" in r.url:
            try:
                j=r.json()
                for x in (j if isinstance(j,list) else [j]):
                    for it in (((x.get("data") or {}).get("showByShowUri") or {}).get("episodesV2") or {}).get("items",[]):
                        items[it["uri"].split(":")[-1]]={"title":it["title"],"pub":(it.get("publishedOn") or {}).get("seconds"),"art":it["coverArt"]["large"]["url"] if it.get("coverArt") else None}
            except Exception: pass
    page.on("response",on)
    go(page,U.LIST_URL)
    for k in range(10):
        b=page.get_by_role("button",name="Load the next page of episodes")
        if not b.count() or not b.is_enabled() : break
        b.click(); page.wait_for_timeout(9000)
    page.wait_for_timeout(5000); print(len(items))
    json.dump(items,open(f"{D}/episodes.json","w"),indent=1)
    pass
