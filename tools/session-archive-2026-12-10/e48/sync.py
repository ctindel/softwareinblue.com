import numpy as np, sys
from scipy.io import wavfile
from scipy import signal
S=sys.argv[1]; SR=16000
sos=signal.butter(4,[150,3500],'bandpass',fs=SR,output='sos')
def load(n):
    _,a=wavfile.read(f'{S}/{n}.wav'); return signal.sosfilt(sos,a.astype(np.float32)/32768).astype(np.float32)
c=load('cloud')
def env(a): 
    e=np.sqrt(np.add.reduceat(a*a,np.arange(0,len(a),160))/160); e=np.log(e+1e-4); return e-e.mean()
ec=env(c)
for n in ['chadv','stevev','melv','chadq','steveq']:
    a=load(n); ea=env(a)
    x=signal.correlate(ec,ea,'full','fft'); lags=signal.correlation_lags(len(ec),len(ea))
    i=np.argmax(x); coarse=lags[i]/100  # cloud_t = src_t + coarse
    print('\n##',n,'coarse',coarse,'dur',len(a)/SR,'maxamp',np.abs(a).max(),flush=True)
    res=[]
    W=15*SR
    for t0 in range(0,len(c)-W,60*SR):
        best=None
        # pick the window in this minute where the source is most active
        for s in range(t0,min(t0+60*SR,len(c)-W),5*SR):
            j=s-int(coarse*SR)
            if j<0 or j+W>len(a): continue
            seg=a[j:j+W]; M=3*SR
            lo=s-M; hi=s+W+M
            if lo<0: lo=0
            ref=c[lo:hi]
            r=signal.correlate(ref,seg,'valid','fft')
            en=np.sqrt(np.maximum(signal.fftconvolve(ref**2,np.ones(W),'valid'),1e-9))
            r=r/(en*np.linalg.norm(seg)+1e-9)
            k=int(np.argmax(r)); pk=r[k]
            if best is None or pk>best[0]:
                y0,y1,y2=r[max(k-1,0)],r[k],r[min(k+1,len(r)-1)]
                d=0.5*(y0-y2)/(y0-2*y1+y2) if 0<k<len(r)-1 else 0
                off=(lo+k+d-j)/SR
                best=(pk,s/SR,off)
        if best: res.append(best)
    good=[r for r in res if r[0]>0.2]
    for pk,t,off in res: print(f'{t:7.0f} {off:9.4f} {pk:.2f}')
    np.save(f'{S}/{n}_res.npy',np.array(res))
