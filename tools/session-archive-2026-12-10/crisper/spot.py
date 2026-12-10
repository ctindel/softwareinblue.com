import sys,csv,wave,random,numpy as np
from crisperwhisper import CrisperWhisperModel
S,OUT=sys.argv[1],sys.argv[2]
w=wave.open(f'{S}/e47/Lawrence.wav'); x=np.frombuffer(w.readframes(w.getnframes()),np.int16).astype(np.float32)/32768
R=[r for r in csv.DictReader(open(f'{OUT}/SIB_E47_Lawrence_um_uh.csv')) if r['possible_other_mic']=='no']
m=CrisperWhisperModel("large",backend="transformers",device="mps")
hit=0; random.seed(47); pick=random.sample(R,15)
for r in sorted(pick,key=lambda r:float(r['start_s'])):
    a,b=float(r['start_s']),float(r['end_s'])
    t=m.transcribe(x[int((a-0.15)*16000):int((b+0.15)*16000)],sr=16000,language="en").text
    ok='[UH]' in t or '[UM]' in t; hit+=ok
    print("SPOT",r['start'],r['text'],'->',repr(t),ok)
print("SPOT_TOTAL",hit,"of",len(pick))
