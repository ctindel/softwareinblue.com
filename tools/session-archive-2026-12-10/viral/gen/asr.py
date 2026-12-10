import sys, wave, numpy as np
from crisperwhisper import CrisperWhisperModel
m = CrisperWhisperModel("large", backend="transformers", device="mps")
for d in sys.argv[1:]:
    w = wave.open(d + '/cut_raw16.wav'); x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    t = m.transcribe(x, sr=16000, language="en").text
    open(d + '/asr.txt', 'w').write(t); print(d, t, flush=True)
