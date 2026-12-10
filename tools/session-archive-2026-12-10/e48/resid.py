import numpy as np, sys, subprocess, json
exec(open(f'{sys.argv[1]}/sync.py').read().split("def env")[0])
E='/Users/ctindel/Documents/Business/Software_in_Blue/Episode48/editor/source'
files=dict(chad_qt='quicktime/SIB_E48_ctindel_qt_aligned.m4a',steve_qt='quicktime/SIB_E48_steve_qt_aligned.m4a',
 chad_video='streamyard/local/SIB_E48_sy_local_chad_video_aligned.mp4',steve_video='streamyard/local/SIB_E48_sy_local_steve_video_aligned.mp4',melanie_video='streamyard/local/SIB_E48_sy_local_melanie_video_aligned.mp4')
W=6*SR;M=SR//2;out={}
for n,f in files.items():
    raw=subprocess.run(['ffmpeg','-nostdin','-v','error','-i',f'{E}/{f}','-vn','-ac','1','-ar','16000','-f','f32le','-'],capture_output=True,check=True).stdout
    a=signal.sosfilt(sos,np.frombuffer(raw,np.float32)).astype(np.float32)
    res=[]
    for s in range(SR,min(len(c),len(a))-W-SR,2*SR):
        seg=a[s:s+W]
        if np.sqrt(np.mean(seg**2))<.004: continue
        ref=c[s-M:s+W+M]; r=signal.correlate(ref,seg,'valid','fft')
        en=np.sqrt(np.maximum(signal.fftconvolve(ref.astype(float)**2,np.ones(W),'valid'),1e-9)); r=r/(en*np.linalg.norm(seg)+1e-9); k=int(np.argmax(r))
        if r[k]<.4 or k in(0,len(r)-1): continue
        y0,y1,y2=r[k-1:k+2]; d=.5*(y0-y2)/(y0-2*y1+y2)
        res.append(((s+W/2)/SR,(k+d-M)/SR*1000,float(r[k])))
    res=np.array(res); out[n]=res.tolist()
    ab=np.abs(res[:,1])
    print(f'## {n} len {len(a)/SR:.3f} n={len(res)} median|r| {np.median(ab):.1f}ms p95 {np.percentile(ab,95):.1f} >33ms {int((ab>33).sum())}')
    for cp in [30,500,1000,1500,2000,2500,3000,3500,4000]:
        i=np.argmin(np.abs(res[:,0]-cp)); print(f'  {cp}: at {res[i,0]:.0f}s {res[i,1]:+.1f}ms')
    bad=res[ab>33]; print('  over:',[(int(t),int(e)) for t,e,_ in bad][:25])
json.dump(out,open(f'{sys.argv[1]}/resid.json','w'))
# claps / initial transient
def peaks(a,lo,hi):
    seg=a[lo*SR:hi*SR]; n=160; e=np.abs(seg[:len(seg)//n*n]).reshape(-1,n).max(1)
    bg=np.array([np.median(e[max(0,i-50):i+50])+.002 for i in range(len(e))]); q=e/bg
    idx=[]
    for i in np.argsort(-q):
        if e[i]>.08 and all(abs(i-j)>50 for j in idx): idx.append(i)
        if len(idx)==6: break
    return [(round(lo+i/100,2),round(float(q[i])),round(float(e[i]),2)) for i in sorted(idx)]
print('cloud transients 0-120s',peaks(c,0,120))
