import sys, time, wave, json, numpy as np
from crisperwhisper import CrisperWhisperModel
S=sys.argv[1]
w=wave.open(f'{S}/e47/Lawrence.wav'); SR=w.getframerate()
x=np.frombuffer(w.readframes(w.getnframes()),np.int16).astype(np.float32)/32768
m=CrisperWhisperModel("large", backend="transformers", device="mps")
t=time.time(); r=m.transcribe(x, sr=SR, language="en", word_timestamps=True, word_confidence=True)
words=[{"w":q.word,"s":q.start,"e":q.end,"p":q.probability,"kind":q.kind} for q in r.words]
json.dump({"duration":len(x)/SR,"text":r.text,"words":words}, open(f'{S}/crisper/full.json','w'))
print("done", round(time.time()-t), "s", len(words), "words, last word end", words[-1]["e"])
