import numpy as np,sys,matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
S=sys.argv[1]
fig,ax=plt.subplots(3,1,figsize=(20,12))
for k,(p,l) in enumerate([('chad',['chadv','chadq']),('steve',['stevev','steveq']),('mel',['melv'])]):
    base=None
    for n in l:
        d=np.load(f'{S}/{n}_fine.npy')
        if base is None: base=d; sh=0
        else:
            B={round(t,2):o for t,o,_ in base}; sh=np.median([o-B[round(t,2)] for t,o,_ in d if round(t,2) in B]); print(n,'shift',sh)
        ax[k].plot(d[:,0],d[:,1]-sh,'.',ms=3,label=n)
    m=np.median(base[:,1]); ax[k].set_ylim(m-.3,m+.3); ax[k].legend()
plt.tight_layout(); plt.savefig(f'{S}/traj.png',dpi=90)
