from PIL import Image
import numpy as np, glob, os
for f in sorted(glob.glob('img/sibG_b*.png')):
    n=int(f[-6:-4]); out=f'stk/s_b{n:02d}_img.png'
    if os.path.exists(out): continue
    im=Image.open(f).convert('RGBA'); a=np.array(im)[...,3]; ys,xs=np.where(a>8)
    c=im.crop((xs.min(),ys.min(),xs.max()+1,ys.max()+1)); s=max(c.size); sq=Image.new('RGBA',(s,s),(0,0,0,0)); sq.paste(c,((s-c.width)//2,(s-c.height)//2))
    sq.resize((640,640),Image.LANCZOS).save(out); print(out)
