# usage: python3 -I align.py START END [START END ...]  (Final-timeline seconds)
# prints local_time - final_time offsets (s) sampled every 4s; constant offset => no internal cut
import sys, numpy as np
from scipy.signal import fftconvolve
d=2; sr=8000//d; W=6
fin=np.fromfile('final.f32',dtype=np.float32)[::d]
n_=17900000
m=sum(np.fromfile(p+'.f32',dtype=np.float32)[::d][:n_] for p in ['chad','jenny','steve'])
cs=np.concatenate([[0],np.cumsum(m.astype(np.float64)**2)])
def off(t):
    seg=fin[int(t*sr):int((t+W)*sr)].astype(np.float64); seg-=seg.mean()
    c=fftconvolve(m,seg[::-1],mode='valid'); n=len(seg)
    nc=c/(np.sqrt(np.maximum(cs[n:]-cs[:-n],1e-9))*np.sqrt((seg**2).sum()))
    k=int(np.argmax(nc)); return round(k/sr-t,3), round(float(nc[k]),2)
a=list(map(float,sys.argv[1:]))
for s,e in zip(a[0::2],a[1::2]):
    r=[(t,)+off(t) for t in np.arange(s,e-W+0.1,4)]
    offs=[x[1] for x in r if x[2]>=0.5]
    print(f"{s}-{e}: offsets(conf>=.5)={sorted(set(offs))} all={[(int(x[0]),x[1],x[2]) for x in r]}")
