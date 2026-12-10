import numpy as np, subprocess, sys, json, os
from scipy.ndimage import map_coordinates
S=sys.argv[1]; SRC='/Users/ctindel/Documents/Business/Software_in_Blue/Episode48/editor/source'
D=4045.333333
def clean(d):
    d=d[np.argsort(d[:,0])]; keep=[]
    for i,(t,o,_) in enumerate(d):
        nb=d[(np.abs(d[:,0]-t)<=8)&(np.arange(len(d))!=i)]
        if len(nb) and np.min(np.abs(nb[:,1]-o))>0.025: continue
        if not len(nb) and abs(o-np.median(d[:,1]))>0.12: continue
        keep.append(d[i])
    k=np.array(keep)
    # merge duplicate times
    ts=np.unique(k[:,0]); return np.array([(t,np.median(k[k[:,0]==t,1])) for t in ts])
people=dict(chad=('chadv','chadq'),steve=('stevev','steveq'),melanie=('melv',))
traj={}
for p,names in people.items():
    base=np.load(f'{S}/{names[0]}_fine.npy'); pool=[base]; shift={names[0]:0.0}
    for n in names[1:]:
        d=np.load(f'{S}/{n}_fine.npy'); B={round(t,2):o for t,o,_ in base}
        sh=float(np.median([o-B[round(t,2)] for t,o,_ in d if round(t,2) in B])); shift[n]=sh
        d=d.copy(); d[:,1]-=sh; pool.append(d)
    k=clean(np.vstack(pool))
    # source audio for locating quiet points (cloud-rate envelope of first source)
    from scipy.io import wavfile
    _,a=wavfile.read(f'{S}/{names[0]}.wav'); a=a.astype(np.float32)
    knots=[(0.0,k[0,1])]
    for (t0,o0),(t1,o1) in zip(k[:-1],k[1:]):
        knots.append((t0,o0))
        if abs(o1-o0)>0.015 or t1-t0>30:
            if abs(o1-o0)>0.015:
                i0=max(int((t0-o0)*16000),0); i1=int((t1-o1)*16000)
                n=(i1-i0)//1600
                if n>0:
                    e=np.array([np.sqrt(np.mean(a[i0+j*1600:i0+(j+1)*1600]**2)) for j in range(n)])
                    quiet=np.where(e<=np.percentile(e,20))[0]; j=quiet[np.argmin(np.abs(quiet-n/2))]
                    x=(i0+j*1600+800)/16000+o0
                else: x=(t0+t1)/2
                x=min(max(x,t0+.01),t1-.02)
                knots+= [(x,o0),(x+.01,o1)]
    knots.append(tuple(k[-1])); knots.append((D+100,k[-1,1]))
    knots=np.array(knots)
    for n in names: traj[n]=np.c_[knots[:,0],knots[:,1]+shift[n]]
    print(p,'knots',len(knots),'points',len(k),'shift',shift,'range',k[:,1].min(),k[:,1].max())
json.dump({n:v.tolist() for n,v in traj.items()},open(f'{S}/traj.json','w'))
