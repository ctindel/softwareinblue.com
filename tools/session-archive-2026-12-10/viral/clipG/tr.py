import sys, wave, json, numpy as np
from crisperwhisper import CrisperWhisperModel
w=wave.open(sys.argv[1]); x=np.frombuffer(w.readframes(w.getnframes()),np.int16).astype(np.float32)/32768
m=CrisperWhisperModel("large", backend="transformers", device="mps")
r=m.transcribe(x, sr=16000, language="en", word_timestamps=True, word_confidence=True)
print(r.text)
out=[]
for k in r.words: out.append({a:(getattr(k,a) if isinstance(getattr(k,a),(int,float,str,type(None))) else str(getattr(k,a))) for a in dir(k) if not a.startswith('_') and not callable(getattr(k,a))})
json.dump(out, open(sys.argv[2],'w'), indent=0)
print(out[:3])
