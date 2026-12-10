from com import *
VOL={"videoPreviewUrl"}
with session() as page:
    ov=[]
    page.on("response", lambda r: ov.append(r.json()) if r.url.split("?")[0].endswith("/overview") and r.request.method=="GET" else None)
    go(page, U.SHOW_PREFIX+f"/episode/{sys.argv[2]}/details")
    a=ov[-1]; b=json.load(open(sys.argv[1]))
    for k in sorted(set(a)|set(b)):
        if k not in VOL and a.get(k)!=b.get(k): print("DIFF",k,str(b.get(k))[:200],"=>",str(a.get(k))[:200])
    print("done")
