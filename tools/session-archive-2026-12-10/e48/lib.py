import numpy as np, json, subprocess, re
S='/private/tmp/claude-501/s/030431507006/scratchpad/e48'
E='/Users/ctindel/Documents/Business/Software_in_Blue/Episode48/editor/source'
SPK=['Chad','Steve','Melanie']
def tc(t): 
    t=max(t,0); return f'{int(t//3600)}:{int(t//60%60):02d}:{t%60:05.2f}'
def words():
    out=[]
    for n in SPK:
        for w in json.load(open(f'{S}/{n}_words.json'))['words']:
            out.append(dict(spk=n,**w))
    return sorted(out,key=lambda w:w['s'])
def db_env(n):  # 10 ms RMS dB
    x=np.load(f'{S}/{n}_16k.npy'); m=len(x)//160
    return 20*np.log10(np.sqrt((x[:m*160].reshape(m,160)**2).mean(1))+1e-6)
