import numpy as np
from scipy.signal import fftconvolve
sr=8000
fin=np.fromfile('final.f32',dtype=np.float32)
def nz(x): x=x-x.mean(); return x/(x.std()+1e-9)
for p in ['chad','jenny','steve']:
    a=np.fromfile(p+'.f32',dtype=np.float32)
    out=[]
    for t in [60,900,1800,2700,3450]:
        seg=nz(fin[t*sr:(t+40)*sr])
        c=fftconvolve(a,seg[::-1],mode='valid')
        # normalize roughly
        k=np.argmax(c); off=k/sr-t
        out.append((t,round(off,3),round(float(c[k]/len(seg)/a.std()),3)))
    print(p,out)
