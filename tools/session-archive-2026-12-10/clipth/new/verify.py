import sys,io,time,urllib.request
from PIL import Image, ImageChops, ImageStat
vid,f=sys.argv[1],sys.argv[2]
ref=Image.open(f).convert('RGB'); vert=ref.height>ref.width
best=None
for i in range(5):
    try:
        u=f'https://i.ytimg.com/vi/{vid}/maxresdefault.jpg?cb={int(time.time())}{i}'
        im=Image.open(io.BytesIO(urllib.request.urlopen(u,timeout=20).read())).convert('RGB')
    except Exception as e:
        print('fetch err',e); time.sleep(4); continue
    if vert:
        w=round(im.height*ref.width/ref.height); x=(im.width-w)//2
        im=im.crop((x+4,0,x+w-4,im.height)); r=ref.resize((w,im.height)).crop((4,0,w-4,im.height))
    else: r=ref.resize(im.size)
    d=sum(ImageStat.Stat(ImageChops.difference(im,r)).mean)/3
    best=(im.size,round(d,2))
    if d<6: break
    time.sleep(5)
import os
old=None
p=f'/tmp/pre_{vid}.jpg'
if os.path.exists(p):
    o=Image.open(p).convert('RGB')
    if vert:
        w=round(o.height*ref.width/ref.height); x=(o.width-w)//2
        o=o.crop((x+4,0,x+w-4,o.height)); rr=ref.resize((w,o.height)).crop((4,0,w-4,o.height))
    else: rr=ref.resize(o.size)
    old=round(sum(ImageStat.Stat(ImageChops.difference(o,rr)).mean)/3,2)
print('old_diff',old)
print(vid,ref.size,best,'PASS' if best and best[1]<6 else 'FAIL')
