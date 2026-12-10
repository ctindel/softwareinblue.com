import numpy as np, subprocess, sys, json
S=sys.argv[1]; name,src,out,br=sys.argv[2:6]
D=4045.333333
k=np.array(json.load(open(f'{S}/traj.json'))[name])
def dp(a,b):
    if b-a<2: return [a,b]
    x,y=k[a:b+1,0],k[a:b+1,1]; e=np.abs(y-np.interp(x,[x[0],x[-1]],[y[0],y[-1]])); i=int(np.argmax(e))
    if e[i]<0.008: return [a,b]
    return dp(a,a+i)[:-1]+dp(a+i,b) if 0<i<b-a else [a,b]
sys.setrecursionlimit(10000)
K=k[dp(0,len(k)-1)]
# knots in source time
x=K[:,0]-K[:,1]; y=K[:,1]; x=np.maximum.accumulate(x)
def tree(lo,hi):
    if hi-lo==1:
        sl=(y[hi]-y[lo])/(x[hi]-x[lo]) if x[hi]>x[lo] else 0
        return f'({y[lo]:.5f}+({sl:.8f})*(T-({x[lo]:.4f})))'
    m=(lo+hi)//2
    return f'if(lt(T,{x[m]:.4f}),{tree(lo,m)},{tree(m,hi)})'
vf=f"setpts='PTS+({tree(0,len(K)-1)})/TB',fps=30:start_time=0,tpad=stop_mode=clone:stop_duration=5,format=yuv420p"
open(f'{S}/{name}.vf','w').write(vf)
print(name,'knots',len(K))
wav=f'{S}/{name}.f32'
subprocess.run(['python3',f'{S}/audio.py',S,name,src,'2',wav],check=True)
subprocess.run(['ffmpeg','-nostdin','-n','-v','error','-i',src,'-f','f32le','-ar','48000','-ac','2','-i',wav,'-map','0:v:0','-map','1:a:0','-/filter:v',f'{S}/{name}.vf','-c:v','h264_videotoolbox','-b:v',br,'-c:a','aac','-b:a','256k','-t',str(D),'-movflags','+faststart',out],check=True)
import os; os.remove(wav)
