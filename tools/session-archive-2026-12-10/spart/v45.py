from com import *
with session() as page:
    ov=[]
    page.on("response", lambda r: ov.append(r.json()) if r.url.split("?")[0].endswith("/overview") and r.request.method=="GET" else None)
    go(page, U.SHOW_PREFIX+"/episode/1gT8U3JHXYqVVh1Xaj0wpp/details")
    a=ov[-1]; json.dump(a,open(f"{D}/after_45.json","w"))
    print(page.locator("img[alt='Uploaded thumbnail']").evaluate_all("e=>e.map(i=>i.src)"))
    print([l for l in page.inner_text("body").split("\n") if l.startswith("Published")])
    print(a["modified"], a["publishOn"])
