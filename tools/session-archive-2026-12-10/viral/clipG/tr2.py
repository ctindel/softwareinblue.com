import sys, wave, json, numpy as np
from crisperwhisper import CrisperWhisperModel
m=CrisperWhisperModel("large", backend="transformers", device="mps")
for f in sys.argv[1:]:
    w=wave.open(f); x=np.frombuffer(w.readframes(w.getnframes()),np.int16).astype(np.float32)/32768
    r=m.transcribe(x, sr=16000, language="en", word_timestamps=True)
    print("RES",f,"|",r.text)
