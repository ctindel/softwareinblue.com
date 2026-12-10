import sys, time, wave, numpy as np
from crisperwhisper import CrisperWhisperModel
S=sys.argv[1]
w=wave.open(f'{S}/e47/Lawrence.wav'); SR=w.getframerate(); assert SR==16000 and w.getnchannels()==1
print("duration_s", w.getnframes()/SR)
x=np.frombuffer(w.readframes(w.getnframes()),np.int16).astype(np.float32)/32768
x=x[1200*SR:1380*SR]
t=time.time(); m=CrisperWhisperModel("large", backend="transformers", device="mps"); print("load", round(time.time()-t))
t=time.time(); r=m.transcribe(x, sr=SR, language="en", word_timestamps=True, word_confidence=True); print("transcribe", round(time.time()-t),"s for 180s")
print(r.text)
print("nwords", len(r.words), r.words[:3])
