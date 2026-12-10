import subprocess, wave, numpy as np, sys
from crisperwhisper import CrisperWhisperModel
S="/Users/ctindel/Documents/Business/Software_in_Blue/Episode46/editor/source/streamyard/local/SIB_E46_sy_local_%s_audio.wav"
m=CrisperWhisperModel("large", backend="transformers", device="mps")
def build(feed,a0,ea,sb,b1,d=0.02):
    f=f"[0:a]atrim={a0}:{ea},asetpts=PTS-STARTPTS[a];[0:a]atrim={sb-d}:{b1},asetpts=PTS-STARTPTS[b];[a][b]acrossfade=d={d}:c1=tri:c2=tri[o]"
    subprocess.run(["ffmpeg","-v","error","-y","-i",S%feed,"-filter_complex",f,"-map","[o]","-ac","1","-ar","16000","tmp_cand.wav"])
    w=wave.open("tmp_cand.wav"); x=np.frombuffer(w.readframes(w.getnframes()),np.int16).astype(np.float32)/32768
    return m.transcribe(x, sr=16000, language="en").text
tests=[("jenny",383.0,385.30,sb,391.0,"UM") for sb in (386.467,386.533,386.600)]
tests+=[("jenny",409.9,412.30,sb,416.0,"s-") for sb in (412.733,412.767,412.800)]
for feed,a0,ea,sb,b1,tag in tests:
    print("CAND",tag,sb,"|",build(feed,a0,ea,sb,b1),flush=True)
