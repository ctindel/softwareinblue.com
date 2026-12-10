import sys, time, json, subprocess, numpy as np
from crisperwhisper import CrisperWhisperModel
S=sys.argv[1]; E='/Users/ctindel/Documents/Business/Software_in_Blue/Episode48/editor/source'
files={'Chad':'quicktime/SIB_E48_ctindel_qt_aligned.m4a','Steve':'quicktime/SIB_E48_steve_qt_aligned.m4a','Melanie':'streamyard/local/SIB_E48_sy_local_melanie_video_aligned.mp4'}
m=CrisperWhisperModel("large", backend="transformers", device="mps")
for n,f in files.items():
    raw=subprocess.run(['ffmpeg','-nostdin','-v','error','-i',f'{E}/{f}','-vn','-ac','1','-ar','16000','-f','f32le','-'],capture_output=True,check=True).stdout
    x=np.frombuffer(raw,np.float32).copy(); np.save(f'{S}/{n}_16k.npy',x)
    t=time.time(); r=m.transcribe(x,sr=16000,language="en",word_timestamps=True,word_confidence=True)
    words=[{"w":q.word,"s":q.start,"e":q.end,"p":q.probability,"kind":q.kind} for q in r.words]
    json.dump({"duration":len(x)/16000,"words":words},open(f'{S}/{n}_words.json','w'))
    print(n,round(time.time()-t),'s',len(words),flush=True)
