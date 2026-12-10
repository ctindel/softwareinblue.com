import numpy as np, subprocess
E='/Users/ctindel/Documents/Business/Software_in_Blue/Episode48/editor/source'
files=dict(cloud='streamyard/cloud/SIB_E48_sy_cloud_video.mp4',chad='quicktime/SIB_E48_ctindel_qt_aligned.m4a',steve='quicktime/SIB_E48_steve_qt_aligned.m4a',mel='streamyard/local/SIB_E48_sy_local_melanie_video_aligned.mp4')
A={n:np.frombuffer(subprocess.run(['ffmpeg','-nostdin','-v','error','-t','80','-i',f'{E}/{f}','-vn','-ac','1','-ar','16000','-f','f32le','-'],capture_output=True,check=True).stdout,np.float32) for n,f in files.items()}
for t in [12.42,23.63,27.12,29.76,37.75,73.75]:
    out=[]
    for n,a in A.items():
        i=int((t-.4)*16000); w=np.abs(a[i:i+12800]); pk=w.max(); 
        if pk<.03: out.append(f'{n}:-'); continue
        on=np.argmax(w>pk*.4); out.append(f'{n}:{t-.4+on/16000:.3f}({pk:.2f})')
    print(t,out)
