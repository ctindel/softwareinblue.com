import numpy as np, sys, json
exec(open(f'{sys.argv[1]}/sync.py').read().split("def env")[0])
coarse=dict(chadv=0.73,stevev=0.705,melv=0.745,chadq=-66.09,steveq=31.725)
W=6*SR; M=int(1.5*SR)
for n,co in coarse.items():
    a=load(n); out=[]
    for s in range(0,len(c)-W,2*SR):
        j=s-int(round(co*SR))
        if j<0 or j+W>len(a): continue
        seg=a[j:j+W]; 
        if np.sqrt(np.mean(seg**2))<0.004: continue
        lo=max(0,s-M); ref=c[lo:s+W+M]
        r=signal.correlate(ref,seg,'valid','fft')
        en=np.sqrt(np.maximum(signal.fftconvolve(ref.astype(float)**2,np.ones(W),'valid'),1e-9))
        r=r/(en*np.linalg.norm(seg)+1e-9); k=int(np.argmax(r))
        if r[k]<0.3 or k==0 or k==len(r)-1: continue
        y0,y1,y2=r[k-1],r[k],r[k+1]; d=.5*(y0-y2)/(y0-2*y1+y2)
        out.append(((s+W/2)/SR,(lo+k+d-j)/SR,float(r[k])))
    np.save(f'{S}/{n}_fine.npy',np.array(out)); print(n,len(out),flush=True)
