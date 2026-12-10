import numpy as np
from scipy.signal import fftconvolve
sr=8000; d=2
fin=np.fromfile('final.f32',dtype=np.float32)[::d]; sr//=d
m=sum(np.fromfile(p+'.f32',dtype=np.float32)[::d][:17900000] for p in ['chad','jenny','steve'])
cs=np.concatenate([[0],np.cumsum(m.astype(np.float64)**2)])
W=12
res=[]
for t in range(0,3600,20):
    seg=fin[t*sr:(t+W)*sr].astype(np.float64)
    if len(seg)<W*sr or seg.std()<1e-4: res.append((t,None,0));continue
    seg-=seg.mean()
    c=fftconvolve(m,seg[::-1],mode='valid')
    n=len(seg); en=np.sqrt(np.maximum(cs[n:]-cs[:-n],1e-9))
    nc=c/(en*np.sqrt((seg**2).sum()))
    k=int(np.argmax(nc)); res.append((t,round(k/sr-t,2),round(float(nc[k]),2)))
prev=None
for r in res:
    print(r)
