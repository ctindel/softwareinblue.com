import wave, json, numpy as np
from crisperwhisper import CrisperWhisperModel
import whisperx
off=dict((a,int(b)) for a,b in (l.split() for l in open('offsets.txt')))
m=CrisperWhisperModel("large", backend="transformers", device="mps")
am,meta=whisperx.load_align_model(language_code='en',device='cpu')
for n,o in off.items():
    w=wave.open(f'c{n}.wav'); x=np.frombuffer(w.readframes(w.getnframes()),np.int16).astype(np.float32)/32768
    r=m.transcribe(x, sr=16000, language="en", word_timestamps=True)
    ws=[(k.word.strip(),k.start,k.end) for k in r.words]
    # forced alignment in short chunks split at pauses
    chunks=[[]]
    for k in ws:
        c=chunks[-1]
        if c and (k[1]-c[0][1]>20 and k[1]-c[-1][2]>0.15 or k[1]-c[0][1]>28): chunks.append([])
        chunks[-1].append(k)
    out=[]
    for c in chunks:
        clean=[k for k in c if not k[0].startswith('[')]
        if not clean: continue
        seg={"text":' '.join(k[0] for k in clean),"start":max(0,c[0][1]-0.5),"end":min(len(x)/16000,c[-1][2]+0.5)}
        a=whisperx.align([seg],am,meta,x,'cpu')['word_segments']
        if len(a)!=len(clean): print('ALIGN MISMATCH',n,len(a),len(clean))
        for i,k in enumerate(clean):
            y=a[i] if len(a)==len(clean) else {}
            out.append({"w":k[0],"s":round(o+y.get('start',k[1]),2),"e":round(o+y.get('end',k[2]),2),"as":round(o+k[1],2),"ae":round(o+k[2],2),"sc":y.get('score')})
    # fillers
    out+= [{"w":k[0],"s":round(o+k[1],2),"e":round(o+k[2],2),"as":round(o+k[1],2),"ae":round(o+k[2],2),"sc":None} for k in ws if k[0].startswith('[')]
    out.sort(key=lambda d:d['as'])
    # rms per 20ms for pause finding
    h=320; rms=[float(np.sqrt(np.mean(x[i:i+h]**2))) for i in range(0,len(x)-h,h)]
    json.dump({"offset":o,"words":out,"rms":rms},open(f'w{n}.json','w'))
    print('DONE',n,len(out),flush=True)
