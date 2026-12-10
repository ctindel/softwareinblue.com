import numpy as np, wave, sys
S=sys.argv[1]
db={}
for n in ['Chad','Lawrence','Steve']:
    w=wave.open(f'{S}/{n}.wav'); x=np.frombuffer(w.readframes(w.getnframes()),np.int16).astype(np.float32)/32768
    h=320; x=x[:len(x)//h*h].reshape(-1,h)
    db[n]=20*np.log10(np.sqrt((x**2).mean(1))+1e-7); np.save(f'{S}/{n}_db.npy',db[n])
for n,d in db.items():
    print(n,'pct',np.percentile(d,[5,25,50,75,90,99]).round(1),'frac>-45',(d>-45).mean().round(3))
L=db['Lawrence']
for o in ['Chad','Steve']:
    m=db[o]>-35
    print('when',o,'loud: Lawrence median',np.median(L[m]).round(1),'frac L>-45',(L[m]>-45).mean().round(3))
for m in range(0,92,5):
    s=slice(m*3000,(m+5)*3000); print(m,'min speech frac L',(L[s]>-45).mean().round(2))
