import numpy as np, subprocess, sys, json
from scipy.ndimage import map_coordinates
S=sys.argv[1]; name,src,ch,out=sys.argv[2],sys.argv[3],int(sys.argv[4]),sys.argv[5]
D=4045.333333; R=48000
k=np.array(json.load(open(f'{S}/traj.json'))[name])
raw=subprocess.run(['ffmpeg','-nostdin','-v','error','-i',src,'-vn','-af','aresample=async=1:first_pts=0','-f','f32le','-ar',str(R),'-ac',str(ch),'-'],capture_output=True,check=True).stdout
a=np.frombuffer(raw,np.float32).reshape(-1,ch)
t=np.arange(int(round(D*R)))/R
s=(t-np.interp(t,k[:,0],k[:,1]))*R
o=np.stack([map_coordinates(a[:,c],[s],order=3,mode='constant',cval=0,prefilter=True).astype(np.float32) for c in range(ch)],1)
o=np.clip(o,-1,1)
o.tofile(out)
