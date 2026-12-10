import json,re,xml.etree.ElementTree as ET
ns={"i":"http://www.itunes.com/dtds/podcast-1.0.dtd"}
eps=json.load(open("episodes.json"))
rss={}
for it in ET.parse("rss.xml").getroot().iter("item"):
    d=it.findtext("description") or ""
    m=re.search(r"Episode\s*#?\s*(\d+(?:\.\d+)?)\s+of",d)
    rss.setdefault(it.findtext("title").strip(),[]).append((it.findtext("i:episode",None,ns), m and m.group(1)))
for k,v in eps.items(): print(k, v["title"][:70], rss.get(v["title"].strip()))
