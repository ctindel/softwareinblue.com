from com import *
with session() as page:
    go(page,U.LIST_URL)
    found={}
    for k in range(6):
        for h,t in page.eval_on_selector_all("main a[href*='/episode/']","e=>e.map(a=>[a.getAttribute('href'),a.innerText.trim()])"):
            m=re.search(r"/episode/([A-Za-z0-9]{22})",h)
            if m and t: found[m.group(1)]=t
        b=page.get_by_role("button",name="Load the next page of episodes")
        if not b.count() or not b.is_enabled(): break
        b.click(); page.wait_for_timeout(10000)
    known=json.load(open(f"{D}/episodes.json"))
    new={k:v for k,v in found.items() if k not in known}
    print(len(found), len(new))
    for k,v in new.items(): known[k]={"title":v}; 
    json.dump(known,open(f"{D}/episodes.json","w"),indent=1)
