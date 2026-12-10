from com import *
import xml.etree.ElementTree as ET
eps=json.load(open(f"{D}/episodes.json"))
with session() as page:
    for k,v in eps.items():
        if not v["title"].isdigit(): continue
        got=[]
        def h(r):
            if r.url.split("?")[0].endswith("/overview") and r.request.method=="GET":
                try: got.append(r.json())
                except Exception: pass
        page.on("response",h); page.goto(U.SHOW_PREFIX+f"/episode/{k}/details", wait_until="domcontentloaded")
        for _ in range(45):
            page.wait_for_timeout(1000)
            if got: break
        page.wait_for_timeout(2000); page.remove_listener("response",h)
        j=got[-1]; eps[k]={"title":j["title"],"num":j.get("podcastEpisodeNumber")}
        print(k,j.get("podcastEpisodeNumber"),j["title"],flush=True)
        json.dump(eps,open(f"{D}/episodes.json","w"),indent=1)
ns={"i":"http://www.itunes.com/dtds/podcast-1.0.dtd"}
rss={}
for it in ET.parse(f"{D}/rss.xml").getroot().iter("item"):
    rss.setdefault(it.findtext("title").strip(),set()).add(it.findtext("i:episode",None,ns))
for k,v in eps.items():
    s=rss.get(v["title"].strip(),set())
    x=next(iter(s)) if len(s)==1 else None
    v["rss"]=int(x) if x and x.isdigit() else (46 if k=="25LoMVTGSoy8eWxHSrtSo2" else None)
    if v["rss"] is None: print("NO NUMBER", v["title"], s)
json.dump(eps,open(f"{D}/episodes.json","w"),indent=1)
n=[v["rss"] for v in eps.values()]
print("missing", [i for i in range(1,47) if i not in n], "dups", sorted({i for i in n if i is not None and n.count(i)>1}))
