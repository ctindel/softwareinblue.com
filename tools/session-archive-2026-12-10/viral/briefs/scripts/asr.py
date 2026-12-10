import sys, wave, json, numpy as np
from crisperwhisper import CrisperWhisperModel
m=CrisperWhisperModel("large", backend="transformers", device="mps")
OFF={'08':1526,'09':1598,'10':1755,'11':2007,'12':2510}
for f in sys.argv[1:]:
    w=wave.open(f); x=np.frombuffer(w.readframes(w.getnframes()),np.int16).astype(np.float32)/32768
    r=m.transcribe(x, sr=16000, language="en", word_timestamps=True)
    o=OFF[f.split('/c')[-1][:2]]
    json.dump([{"word":k.word,"start":round(k.start+o,3),"end":round(k.end+o,3)} for k in r.words],open(f.replace('.wav','.json'),'w'))
    print("DONE",f,len(r.words),flush=True)
