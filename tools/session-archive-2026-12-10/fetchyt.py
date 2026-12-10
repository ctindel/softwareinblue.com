import sys,re,json,urllib.request
for n,i in [(45,"A06v1mLmFFQ"),(44,"PWuYFU9Hf6Y"),(43,"L_IFhV2pdoI"),(41,"97wtkXPCV0M"),(38,"pYHXfQmmwjU"),(30,"3NbNSAYot-k")]:
    req=urllib.request.Request("https://www.youtube.com/watch?v="+i,headers={"User-Agent":"Mozilla/5.0","Accept-Language":"en-US","Cookie":"CONSENT=YES+1"})
    h=urllib.request.urlopen(req,timeout=30).read().decode()
    m=re.search(r'"shortDescription":"((?:[^"\\]|\\.)*)"',h)
    d=json.loads('"'+m.group(1)+'"') if m else "NOT FOUND"
    open(f"/private/tmp/claude-501/s/030431507006/scratchpad/ytdesc/ep{n}.txt","w").write(d)
    print(n,len(d))
